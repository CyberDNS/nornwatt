"""Control loop — executes the active EnergyPlan against live device states.

Architecture overview
---------------------
The fast control loop runs on a short interval (e.g. every 30 s).  On each
tick it:

1. Receives a ``LiveSituation`` snapshot (grid power, spot price, elapsed dt).
2. Finds the *active* ``ControlIntent`` for each registered contributor
   (the most recent intent whose ``timestep ≤ now`` and whose slot has not
   ended — sparse intent sets like EVs have gaps between charging slots).
3. Asks each contributor for its **desired power setpoint**.
4. Sends a ``DeviceCommand(set_power_w=…)`` for every non-None setpoint.
5. Updates the ``BatteryCostLedger`` based on the *actual* measured power
   of each controlled device.
6. Applies gradual spot-floor decay to every storage contributor.

Contributor model
-----------------
Any device that participates in the fast loop implements ``ControlContributor``.
The protocol is intentionally minimal so that storage devices, EV chargers,
heat pumps, and other controllable loads can all plug in the same way without
changing the loop itself.

Current implementations
~~~~~~~~~~~~~~~~~~~~~~~
``StorageControlContributor``
    Battery / home storage.  Follows ``grid_fill`` / ``discharge`` intents
    from the MILP optimizer and absorbs PV overflow when idle.

Future extension points
~~~~~~~~~~~~~~~~~~~~~~~
To add EV chargers, heat pumps, or other controllable loads:
- Implement ``ControlContributor`` (duck-typed; no inheritance needed).
- Supply the contributor's charge price via ``price_eur_per_kwh()`` so the
  ledger update uses the right marginal cost (e.g. export price for PV
  overflow vs. import price for grid-fill).
- Register with ``ControlLoop.register_contributor()``.

No changes to ``ControlLoop`` itself are required.

PV overflow
-----------
When the optimizer issues an ``idle`` intent (or no plan covers the current
slot), ``StorageControlContributor`` inspects ``live.grid_power_w``:

- ``grid_power_w < 0`` (grid is exporting surplus): absorb up to
  ``min(|surplus|, max_charge_kw × 1000)`` W in the battery.
- Otherwise: send 0 W (hold charge).

This keeps the battery opportunistically full during sunny periods without
the optimizer needing to forecast every PV spike.

Ledger update
-------------
After sending commands the loop reads back ``state.power_w`` for each
contributor and records the actual energy flow in ``BatteryCostLedger``:

- Positive power (charging): ``record_charge(price=intent_price)``
- Negative power (discharging): ``record_discharge``
- Zero / unavailable: no ledger update

The effective charge price passed to the ledger depends on *how* the energy
arrived:
- ``grid_fill`` intent → ``live.current_price_eur_per_kwh`` (grid import)
- ``idle`` / PV overflow → the PV opportunity price: the export rate you
  forgo by self-consuming, or — with separately billed loads (Messkonzept
  8) — the price those loads would otherwise pay for the surplus (see
  ``surplus_opportunity_price``)

After all devices are updated, gradual spot-floor decay is applied to every
``StorageControlContributor``'s ledger entry using the battery's max charge
rate and the tick duration.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..models import (
    Behaviour,
    ControlIntent,
    DeviceCommand,
    EnergyPlan,
    StorageConstraints,
    intent_display_mode,
    resolve_behaviour,
)
from ..money_scale import money_scale
from .grid_limit import GridLimit, GridLimitGuard
from .ledger import BatteryCostLedger
from .realtime_slice_optimizer import StorageSliceInput, optimize_storage_slice
from .types import (  # noqa: F401  (re-exported)
    ControlContributor,
    LiveSituation,
    _SlotEnergy,
    contributor_kind,
    surplus_opportunity_price,
)

if TYPE_CHECKING:
    from ..registry import DeviceRegistry


_log = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# StorageControlContributor
# ──────────────────────────────────────────────────────────────────────────────


class StorageControlContributor:
    """Control contributor for battery / home-storage devices.

    Execution rules per intent
    --------------------------
    ``power_kw > 0``
        Charge at the optimizer-planned rate: ``setpoint = power_kw * 1000 W``.
    ``power_kw < 0``
        Discharge at the optimizer-planned rate: ``setpoint = power_kw * 1000 W``.
    ``power_kw == 0`` / ``None`` (no covering intent)
        **PV overflow**: if the grid is currently exporting
        (``live.grid_power_w < 0``), absorb up to
        ``min(|surplus|, max_charge_kw × 1000)`` W.
        Otherwise hold at 0 W (no charge, no discharge).

    The realtime slice optimizer (``realtime_slice_optimizer``) applies the
    same rules: ``idle`` never discharges, and a planned discharge follows
    the live load up to ``DISCHARGE_FOLLOW_HEADROOM`` × the plan, or up to
    the device limit while the import price is above what the plan says the
    stored energy is worth.

    The actual setpoint sent to the device respects physical limits
    declared in ``StorageConstraints`` (``max_charge_kw``).
    """

    kind = "storage"

    def __init__(self, constraints: StorageConstraints) -> None:
        self._constraints = constraints

    # ------------------------------------------------------------------
    # ControlContributor protocol
    # ------------------------------------------------------------------

    @property
    def device_id(self) -> str:
        return self._constraints.device_id

    @property
    def constraints(self) -> StorageConstraints:
        """The battery's limits."""
        return self._constraints

    def desired_setpoint_w(
        self,
        intent: ControlIntent | None,
        live: LiveSituation,
    ) -> float | None:
        # Respect SoC limits before any charging decision.
        live_state = live.device_states.get(self.device_id)
        live_soc = live_state.soc_pct if live_state is not None else None
        at_max_soc = live_soc is not None and live_soc >= self._constraints.max_soc_pct
        at_min_soc = live_soc is not None and live_soc <= self._constraints.min_soc_pct

        power_kw = intent.power_kw if intent is not None else 0.0

        if power_kw > 0.001:
            # Charging planned
            if at_max_soc:
                return 0.0
            return power_kw * 1000.0

        if power_kw < -0.001:
            # Discharge / feed-in planned
            if at_min_soc:
                return 0.0
            return power_kw * 1000.0

        # power_kw == 0 → idle: absorb whatever PV surplus arrives —
        # minus the share reserved for PV-planned EVs (openWB PV mode needs
        # to see the export to start charging).
        if at_max_soc:
            return 0.0
        max_charge_w = self._constraints.max_charge_kw * 1000.0
        surplus_w = max(0.0, -live.grid_power_w - live.ev_pv_reserved_w)
        return min(surplus_w, max_charge_w) if surplus_w > 1.0 else 0.0

    def behaviour_for(
        self,
        setpoint_w: float | None,
        intent: ControlIntent | None,
        live: LiveSituation,
        *,
        curtailed: bool = False,
    ) -> Behaviour | None:
        """What *setpoint_w* is for (see ``Behaviour``).

        * planned charge from the grid → ``CHARGE`` (``HOLD`` when nothing can
          be charged, e.g. full); a PV-only planned charge → ``ABSORB_SURPLUS``
        * planned discharge → ``DISCHARGE`` when it may export, else
          ``SELF_CONSUMPTION`` (follow the load, absorb surplus)
        * idle or no plan → ``ABSORB_SURPLUS`` (never discharge)
        * curtailed by the grid limit → forced: ``CHARGE`` at the lower
          power, or ``HOLD``
        * the battery charges on its own (``DeviceState.forced_charge_w``)
          → ``HOLD``
        """
        if setpoint_w is None:
            return None
        if _forced_charge(live, self.device_id):
            return Behaviour.HOLD
        if curtailed:
            if setpoint_w > 0.5:
                return Behaviour.CHARGE
            return Behaviour.DISCHARGE if setpoint_w < -0.5 else Behaviour.HOLD
        planned_kw = intent.power_kw if intent is not None else 0.0
        if planned_kw > 0.001:
            pv_only = (intent is not None and not intent.grid_allowed) or self._constraints.no_grid_charge
            if pv_only:
                return Behaviour.ABSORB_SURPLUS
            return Behaviour.CHARGE if setpoint_w > 0.5 else Behaviour.HOLD
        if planned_kw < -0.001:
            export = intent is not None and intent.export_allowed and setpoint_w < -0.5
            return Behaviour.DISCHARGE if export else Behaviour.SELF_CONSUMPTION
        return Behaviour.DISCHARGE if setpoint_w < -0.5 else Behaviour.ABSORB_SURPLUS

    # Grid limit participation (see core/control/grid_limit.py).

    def expected_draw_w(self, setpoint_w: float, live: LiveSituation) -> float | None:
        return setpoint_w

    def curtail_setpoint_w(
        self, setpoint_w: float, reduce_by_w: float, live: LiveSituation
    ) -> float:
        """Reduce charging, down to 0 W — never into discharge."""
        if setpoint_w <= 0.0:
            return setpoint_w
        return max(0.0, setpoint_w - reduce_by_w)

    def charge_price_eur_per_kwh(
        self, intent: ControlIntent | None, live: LiveSituation
    ) -> float:
        """Blended market price (€/kWh) for energy stored this tick.

        Uses ``live.market_price_eur_per_kwh`` — the site-level blend of
        PV feed-in price and grid import price, weighted by each source's
        share of total site consumption:

            total_w     = pv_power_w + max(0, grid_power_w)
            pv_fraction = pv_power_w / total_w
            price       = pv_fraction × feed_in + (1 − pv_fraction) × tibber

        Example: PV=750W, grid=250W → 75% feed-in, 25% Tibber.  This is the
        same price that applies to any other load on the site at this moment.
        """
        return live.market_price_eur_per_kwh


def _forced_charge(live: LiveSituation, device_id: str) -> bool:
    """Whether the battery charges on its own right now, whatever it is sent."""
    state = live.device_states.get(device_id)
    return state is not None and state.forced_charge_w is not None


#: Display mode of a device under a self-test (``ControlLoop.set_override``).
SELF_TEST_MODE = "self_test"


@dataclass(frozen=True)
class Override:
    """A setpoint the control loop sends a device instead of the plan's
    (the device self-test, ``core/self_test.py``)."""

    setpoint_w: float
    behaviour: Behaviour
    token: int = 0
    """Identifies the request; returned with ``ControlLoop.override_sent``."""


@dataclass(frozen=True)
class OverrideSent:
    """What a tick made of an override: the setpoint after the grid limit
    and the power charges (None: no command), and when."""

    token: int
    setpoint_w: float | None
    at: datetime


class _OverrideCurtail:
    """Grid limit participant for a device under an override: the setpoint
    is what it draws; curtailing lowers a charge (a charger to 0 W below its
    minimum, an on/off load to off), never into discharge."""

    def __init__(self, contributor: Any) -> None:
        self._c = contributor

    @property
    def device_id(self) -> str:
        return self._c.device_id

    @property
    def kind(self) -> str | None:
        return contributor_kind(self._c)

    def expected_draw_w(self, setpoint_w: float, live: LiveSituation) -> float | None:
        return setpoint_w

    def curtail_setpoint_w(
        self, setpoint_w: float, reduce_by_w: float, live: LiveSituation
    ) -> float:
        if setpoint_w <= 0.0:
            return setpoint_w
        new_w = max(0.0, setpoint_w - reduce_by_w)
        if isinstance(self._c, StorageControlContributor):
            return new_w
        asset = getattr(self._c, "asset", None)
        if asset is not None:
            min_w = max(asset.min_charge_kw * 1000.0, 1.0)
            return new_w if new_w >= min_w else 0.0
        return 0.0  # on/off


# ──────────────────────────────────────────────────────────────────────────────
# ControlLoop
# ──────────────────────────────────────────────────────────────────────────────


class ControlLoop:
    """Fast control loop that executes an ``EnergyPlan`` against live device states.

    Typical usage
    -------------
    ::

        ledger = BatteryCostLedger()
        loop = ControlLoop(ledger=ledger)
        loop.register_contributor(StorageControlContributor(battery_constraints))

        # Every new plan:
        loop.update_plan(plan)

        # In the scheduler / async task:
        while True:
            live = LiveSituation(
                timestamp=datetime.now(timezone.utc),
                grid_power_w=grid_meter.power_w,
                dt_hours=30 / 3600,
                device_states=registry.latest_states(),
                current_price_eur_per_kwh=tariff.current_price(),
                pv_opportunity_price_eur_per_kwh=tariff.export_price(),
            )
            await loop.tick(live, registry)
            await asyncio.sleep(30)

    Modularity
    ----------
    Add new device types by calling ``register_contributor()`` with any object
    satisfying the ``ControlContributor`` protocol.  The loop is unaware of
    device specifics — it only calls ``desired_setpoint_w`` and routes the
    resulting command to the registry.
    """

    def __init__(
        self,
        ledger: BatteryCostLedger,
        contributors: list[ControlContributor] | None = None,
        grid_limit: GridLimit | None = None,
    ) -> None:
        self._ledger = ledger
        # Site import limit, enforced on every tick (see core/control/grid_limit.py).
        self._grid_guard = GridLimitGuard(grid_limit) if grid_limit is not None else None
        # Power charges (core/power_charge.py): the same curtailment against
        # an import limit that changes every tick, see set_power_charge_limit.
        self._power_guard: GridLimitGuard | None = None
        self._curtail_order: tuple[str, ...] = grid_limit.curtail_order if grid_limit else ()
        self._contributors: list[ControlContributor] = list(contributors or [])
        self._active_plan: EnergyPlan | None = None
        # Factor on the euro-calibrated amounts of the realtime slice
        # (core/money_scale), from the active plan's import prices.
        self._money_scale = 1.0
        self._last_storage_setpoints_w: dict[str, float] = {}
        # Setpoint per device from the most recent tick() / describe_setpoints()
        # (None = no command).  Empty until the first tick with a plan.
        self.last_setpoints: dict[str, float | None] = {}
        # Display mode and active intent per device from the same tick
        # (used by the execution log, see core/execution_log.py).
        self.last_modes: dict[str, str] = {}
        self.last_intents: dict[str, ControlIntent | None] = {}
        # Behaviour per device from the same tick (None = not a battery or
        # charger, or no command).
        self.last_behaviours: dict[str, Behaviour | None] = {}
        # Energy delivered per storage device in the current charge slot
        # (see _slot_energy_target_w).
        self._slot_energy: dict[str, _SlotEnergy] = {}
        # Devices whose last command failed (logged once until it works again).
        self._failing: set[str] = set()
        # Setpoints sent instead of the plan's (device self-test) and what
        # the last tick made of them.
        self._overrides: dict[str, Override] = {}
        self.override_sent: dict[str, OverrideSent] = {}

    # ------------------------------------------------------------------
    # Overrides (device self-test, core/self_test.py)
    # ------------------------------------------------------------------

    def set_override(
        self, device_id: str, setpoint_w: float, behaviour: Behaviour | str, token: int = 0,
    ) -> None:
        """Send *setpoint_w* to *device_id* from the next tick on, instead of
        what the plan asks — also when the device is observed.  The other
        batteries are planned without it; the grid limit and the power
        charges still hold it down."""
        self._overrides[device_id] = Override(setpoint_w, Behaviour(behaviour), token)

    def clear_override(self, device_id: str) -> None:
        """Back to the plan (the caller releases the device)."""
        self._overrides.pop(device_id, None)
        self.override_sent.pop(device_id, None)

    @property
    def overrides(self) -> dict[str, Override]:
        return dict(self._overrides)

    # ------------------------------------------------------------------
    # Plan management
    # ------------------------------------------------------------------

    def update_plan(self, plan: EnergyPlan) -> None:
        """Replace the current EnergyPlan.

        The change takes effect on the *next* tick — any command already in flight
        for the current tick is not affected.
        """
        self._active_plan = plan
        self._money_scale = money_scale(f.import_price for f in plan.flows)
        _log.info(
            "ControlLoop: new plan  created_at=%s  intents=%d",
            plan.created_at.isoformat(),
            len(plan.intents),
        )
        # Log the next 2 upcoming intents per device so the operator can see
        # what the optimizer has decided without digging into the plan object.
        now = datetime.now(UTC)
        upcoming = sorted(
            (i for i in plan.intents if i.timestep >= now),
            key=lambda i: i.timestep,
        )
        slots_logged: dict[str, int] = {}
        for intent in upcoming:
            if slots_logged.get(intent.device_id, 0) >= 2:
                continue
            slots_logged[intent.device_id] = slots_logged.get(intent.device_id, 0) + 1
            _log.debug(
                "  plan  %s  %-14s  power=%+.0f W  grid=%s  export=%s",
                intent.timestep.strftime("%H:%M"),
                intent.device_id,
                intent.power_kw * 1000.0,
                "yes" if intent.grid_allowed else "no",
                "yes" if intent.export_allowed else "no",
            )

    # ------------------------------------------------------------------
    # Contributor registry
    # ------------------------------------------------------------------

    def register_contributor(self, contributor: ControlContributor) -> None:
        """Add a contributor to the control loop.

        Contributors are processed in registration order.  For devices
        that share a common constraint (e.g. multiple batteries competing
        for the same grid connection), register them together and let the
        individual contributors arbitrate via their ``desired_setpoint_w``
        implementations.
        """
        self._contributors.append(contributor)

    # ------------------------------------------------------------------
    # Tick
    # ------------------------------------------------------------------

    async def tick(
        self,
        live: LiveSituation,
        registry: DeviceRegistry,
        *,
        send_commands: bool = True,
        observed: frozenset[str] | set[str] = frozenset(),
    ) -> None:
        """Execute one control tick.

        For each registered contributor:
        1. Resolve the active ``ControlIntent`` (most recent intent ≤ now).
        2. Ask the contributor for its desired setpoint.
        3. Send ``DeviceCommand(set_power_w=…)`` when the setpoint is not None.
        4. Update the ``BatteryCostLedger`` from the *actual* measured power
           in ``live.device_states`` (not from the setpoint sent).

        After all devices are processed, apply gradual spot-floor decay to
        every ``StorageControlContributor``'s ledger entry.

        Parameters
        ----------
        live:
            Current energy situation snapshot.
        registry:
            Device registry used to look up and command devices.
        send_commands:
            False while the devices are released (``core/control/failsafe.py``):
            no command is sent and no setpoint is reported, but the ledger
            still books the measured energy.
        observed:
            Devices in observe mode (``control: observe``): their setpoint is
            computed and reported in ``last_setpoints`` ("would send"), but
            no command is sent to them.
        """
        if self._active_plan is None:
            # No plan has been computed yet (e.g. the first tick right after
            # startup, before the optimizer's first solve lands). Without a
            # plan every contributor resolves ``intent=None`` and would fall
            # back to an arbitrary default (e.g. threshold devices default to
            # standby) — sending a real, unplanned command. For threshold
            # devices this is worse than a no-op: it also arms the
            # compressor min-offtime lockout, forcing the device off for up
            # to ``min_offtime_h`` even after the real plan says to run.
            # Hold every device in its current state instead.
            return
        rows = self._compute_setpoints(live)
        setpoints = {
            device_id: (setpoint_w, intent)
            for device_id, setpoint_w, _mode, intent in rows
        }
        self._remember(rows, live)
        for device_id, ov in self._overrides.items():
            if device_id in setpoints:
                self.override_sent[device_id] = OverrideSent(
                    ov.token, setpoints[device_id][0] if send_commands else None, live.timestamp,
                )
        if not send_commands:
            self.last_setpoints = {}
            self.last_behaviours = {}

        for contributor in self._contributors:
            setpoint_w, intent = setpoints[contributor.device_id]

            if (setpoint_w is not None and send_commands
                    and (contributor.device_id not in observed
                         or contributor.device_id in self._overrides)):
                device = registry.get(contributor.device_id)
                if device is not None:
                    await self._send(device, contributor.device_id, setpoint_w,
                                     self.last_behaviours.get(contributor.device_id))
                else:
                    _log.warning(
                        "ControlLoop: device %r not found in registry — skipping",
                        contributor.device_id,
                    )

            # Update the battery ledger from *actual* measured power, not from
            # the setpoint (partial delivery, SoC clamping, …).  Only batteries
            # store energy whose cost matters later; cars and thermal loads
            # are accounted for by the savings (core/savings/).
            state = live.device_states.get(contributor.device_id)
            if (
                isinstance(contributor, StorageControlContributor)
                and state is not None and state.power_w is not None and live.dt_hours > 0
            ):
                actual_kwh = state.power_w / 1000.0 * live.dt_hours
                if actual_kwh > 0.0:
                    price = contributor.charge_price_eur_per_kwh(intent, live)
                    # Share of the AC energy that ends up stored: the
                    # efficiency, after the fixed loss while converting.
                    sc = contributor.constraints
                    eta_c = sc.stored_from_ac_kwh(actual_kwh, live.dt_hours) / actual_kwh
                    if eta_c > 0.0:
                        self._ledger.record_charge(
                            contributor.device_id,
                            delta_kwh=actual_kwh,
                            price_eur_per_kwh=price,
                            charge_efficiency=eta_c,
                        )
                elif actual_kwh < 0.0:
                    self._ledger.record_discharge(
                        contributor.device_id,
                        delta_kwh=abs(actual_kwh),
                    )

        # Gradual spot-floor decay for all storage contributors.
        for contributor in self._contributors:
            if isinstance(contributor, StorageControlContributor):
                self._ledger.apply_spot_floor(
                    contributor.device_id,
                    spot_price=live.current_price_eur_per_kwh,
                    dt_hours=live.dt_hours,
                    max_charge_kw=contributor.constraints.max_charge_kw,
                    charge_efficiency=contributor.constraints.charge_efficiency,
                )

    async def _send(
        self, device: Any, device_id: str, setpoint_w: float, behaviour: Behaviour | None,
    ) -> None:
        """Command one device.  A failure is logged and does not stop the tick:
        the other devices still get their commands, the ledger is still
        updated, and the device is commanded again on the next tick.

        The behaviour is narrowed to what the device supports (its optional
        ``supported_behaviours``, see ``resolve_behaviour``)."""
        behaviour = resolve_behaviour(
            behaviour, setpoint_w, getattr(device, "supported_behaviours", None))
        try:
            await device.send_command(DeviceCommand(
                device_id=device_id, command="set_power_w", value=round(setpoint_w, 1),
                behaviour=behaviour,
            ))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — one device must not block the others
            if device_id in self._failing:
                _log.debug("ControlLoop: command to %r still failing: %s", device_id, exc)
            else:
                self._failing.add(device_id)
                _log.warning("ControlLoop: command to %r failed, retrying every tick: %s",
                             device_id, exc)
            return
        if device_id in self._failing:
            self._failing.discard(device_id)
            _log.info("ControlLoop: commands to %r work again", device_id)

    # ------------------------------------------------------------------
    # Dry-run helper
    # ------------------------------------------------------------------

    @property
    def active_plan(self) -> EnergyPlan | None:
        """The plan the loop follows right now (None until the first plan)."""
        return self._active_plan

    @property
    def money_scale(self) -> float:
        """The active plan's money scale (``core/money_scale``; 1.0 for the
        euro and without a plan)."""
        return self._money_scale

    @property
    def contributors(self) -> list[ControlContributor]:
        """The contributors the loop asks for setpoints, in their order."""
        return self._contributors

    def compute_setpoints(self, live: LiveSituation):
        """The setpoints the loop would send for ``live``, without sending them."""
        return self._compute_setpoints(live)

    def describe_setpoints(
        self,
        live: LiveSituation,
    ) -> list[tuple[str, float | None, str]]:
        """Compute what ``tick()`` *would* send without touching any device.

        Returns a list of ``(device_id, setpoint_w, mode)`` tuples — one per
        registered contributor.  Discharge setpoints are capped to the
        current grid import demand (same logic as ``tick()``).
        """
        full = self._compute_setpoints(live)
        self._remember(full, live)
        return [(device_id, setpoint_w, mode) for device_id, setpoint_w, mode, _intent in full]

    def _remember(
        self, rows: list[tuple[str, float | None, str, ControlIntent | None]],
        live: LiveSituation,
    ) -> None:
        self.last_setpoints = {did: sp for did, sp, _m, _i in rows}
        self.last_modes = {did: mode for did, _sp, mode, _i in rows}
        self.last_intents = {did: intent for did, _sp, _m, intent in rows}
        self.last_behaviours = self.behaviours(rows, live)

    def behaviours(
        self,
        rows: list[tuple[str, float | None, str, ControlIntent | None]],
        live: LiveSituation,
    ) -> dict[str, Behaviour | None]:
        """The behaviour of each row's setpoint (``behaviour_for`` of its
        contributor; ``None`` without one, or without a setpoint)."""
        curtailed = {
            did
            for guard in (self._grid_guard, self._power_guard) if guard is not None
            for did in guard.curtailed
        }
        by_id = {c.device_id: c for c in self._contributors}
        out: dict[str, Behaviour | None] = {}
        for did, sp, _mode, intent in rows:
            ov = self._overrides.get(did)
            if ov is not None:
                out[did] = self._override_behaviour(ov, sp, by_id.get(did))
                continue
            behaviour_for = getattr(by_id.get(did), "behaviour_for", None)
            out[did] = (
                behaviour_for(sp, intent, live, curtailed=did in curtailed)
                if behaviour_for is not None and sp is not None else None
            )
        return out

    @staticmethod
    def _override_behaviour(ov: Override, sp: float | None, contributor: Any) -> Behaviour | None:
        """The override's behaviour; held down to 0 W, hold (a battery) or stop."""
        if sp is None:
            return None
        if abs(sp - ov.setpoint_w) <= 1.0 or abs(sp) > 0.5:
            return ov.behaviour
        return Behaviour.HOLD if isinstance(contributor, StorageControlContributor) else Behaviour.STOP

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _compute_setpoints(
        self,
        live: LiveSituation,
    ) -> list[tuple[str, float | None, str, ControlIntent | None]]:
        """Resolve setpoints for all contributors.

        First tries a one-step realtime MILP for storage contributors using
        current live conditions plus the active plan slice. If that fails,
        falls back to the legacy sequential capping logic.

        Returns ``(device_id, setpoint_w, mode, intent)`` for every contributor.
        """
        intents: dict[str, ControlIntent | None] = {
            c.device_id: self._find_intent(c.device_id, live.timestamp)
            for c in self._contributors
        }
        # A battery charging on its own (it calibrates its state of charge,
        # ``DeviceState.forced_charge_w``) follows nothing it is sent: it is
        # held at 0 W, so that it does nothing unplanned the moment it is
        # done, and the other batteries are planned without it.  A plan that
        # counted on that charge is not carried out by Nornwatt once the
        # device has stopped: the battery is idle until the next plan.
        forced_ids: set[str] = set()
        # A device under a self-test gets its override; the other batteries
        # are planned without it, and its power is load like any other.
        override_ids = set(self._overrides)
        for c in self._contributors:
            if not isinstance(c, StorageControlContributor) or c.device_id in override_ids:
                continue
            intent = intents[c.device_id]
            if _forced_charge(live, c.device_id):
                forced_ids.add(c.device_id)
            elif intent is not None and intent.device_forced:
                intents[c.device_id] = intent.model_copy(update={
                    "power_kw": 0.0, "grid_allowed": False, "reserved_kwh": 0.0,
                    "device_forced": False,
                })
        # Which EV chargers hold a PV-sourced charging slot right now —
        # lets unplanned EV contributors yield the surplus (see LiveSituation).
        live.ev_pv_planned_ids = {
            c.device_id
            for c in self._contributors
            if contributor_kind(c) == "ev" and c.device_id not in override_ids
            # Not for a car that is only expected (the plan's expected session).
            and getattr(c, "car_present", True)
            and (i := intents[c.device_id]) is not None
            and i.power_kw > 0.001
            and not i.grid_allowed
        }
        # Surplus reserved for those EVs: the part of each allocation the EV
        # has not yet ramped up to.  Batteries must leave this exported so
        # openWB PV mode can start charging (see LiveSituation docstring).
        live.ev_pv_reserved_w = sum(
            max(
                0.0,
                intents[did].power_kw * 1000.0
                - max(0.0, (st.power_w or 0.0) if (st := live.device_states.get(did)) else 0.0),
            )
            for did in live.ev_pv_planned_ids
        )
        grid_ref_w = (
            live.default_zone_grid_power_w
            if live.default_zone_grid_power_w is not None
            else live.grid_power_w
        )
        # Recover the true base grid power by removing the current battery
        # contribution from the live meter reading.
        # Discharge: grid import appears lower than real demand — add it back so
        #   the optimizer doesn't self-cancel to zero on the next tick.
        # Charge: grid export appears lower than real PV surplus — subtract it
        #   back so the optimizer sees the full surplus available for charging
        #   (e.g. -1000 W grid + 789 W battery charge → -1789 W true base).
        # Only storage contributions are removed: the slice optimizer re-adds
        # storage power itself, whereas EV / threshold consumption is real
        # load that stays on the grid regardless of what we command.
        storage_contributors = [
            c for c in self._contributors if isinstance(c, StorageControlContributor)
        ]
        current_discharge_w = sum(
            -live.device_states[c.device_id].power_w
            for c in storage_contributors
            if c.device_id in live.device_states
            and live.device_states[c.device_id].power_w is not None
            and live.device_states[c.device_id].power_w < 0
        )
        current_charge_w = sum(
            live.device_states[c.device_id].power_w
            for c in storage_contributors
            if c.device_id in live.device_states
            and live.device_states[c.device_id].power_w is not None
            and live.device_states[c.device_id].power_w > 0
        )
        # A battery under a self-test counts at its test setpoint: its
        # discharge covers that much of the load, so the other batteries
        # step back for it (one that only discharges to cover the load has
        # nothing to discharge into otherwise); its charge is no load for
        # them to cover.
        override_discharge_w = sum(
            min(0.0, ov.setpoint_w) for did, ov in self._overrides.items()
            if any(c.device_id == did for c in storage_contributors)
        )
        effective_grid_w = grid_ref_w + current_discharge_w - current_charge_w + override_discharge_w

        storage_inputs: list[StorageSliceInput] = []
        for contributor in self._contributors:
            if not isinstance(contributor, StorageControlContributor):
                continue
            if contributor.device_id in forced_ids or contributor.device_id in override_ids:
                continue
            intent = intents[contributor.device_id]
            planned_w = (intent.power_kw * 1000.0) if intent is not None else 0.0
            if planned_w > 1.0:
                planned_w = self._slot_energy_target_w(
                    contributor, intent, live, planned_w
                )

            # Soften discharge tracking when live PV surplus exists so the
            # realtime layer may absorb otherwise-exported PV instead.
            # Don't soften for export_allowed intents — they must discharge to grid.
            # Surplus is judged without the batteries' own power: export that
            # is only the battery overshooting a load that just dropped is no
            # PV surplus, and dropping the plan for it switched the discharge
            # off for a tick (and, repeated, on and off).
            export_allowed = intent.export_allowed if intent is not None else False
            base_grid_w = (live.grid_power_w + current_discharge_w - current_charge_w
                           + override_discharge_w)
            if intent is not None and intent.power_kw < -0.001 and base_grid_w < -1.0 and not export_allowed:
                planned_w = 0.0

            no_grid_charge = not (intent.grid_allowed if intent is not None else True)
            # Device-level no_grid_charge flag overrides the intent permission.
            no_grid_charge_effective = no_grid_charge or contributor.constraints.no_grid_charge

            # Clamp charge/discharge capacity to 0 when the battery is at its
            # SoC limits so the slice optimizer doesn't assign power to a
            # battery that physically cannot accept or deliver it.
            live_state = live.device_states.get(contributor.device_id)
            live_soc_pct = live_state.soc_pct if live_state is not None else None
            at_min_soc = (
                live_soc_pct is not None
                and live_soc_pct <= contributor.constraints.min_soc_pct
            )
            at_max_soc = (
                live_soc_pct is not None
                and live_soc_pct >= contributor.constraints.max_soc_pct
            )
            effective_max_charge_w = (
                0.0 if at_max_soc else contributor.constraints.max_charge_kw * 1000.0
            )
            effective_max_discharge_w = (
                0.0 if at_min_soc else contributor.constraints.max_discharge_kw * 1000.0
            )

            storage_inputs.append(
                StorageSliceInput(
                    device_id=contributor.device_id,
                    max_charge_w=effective_max_charge_w,
                    max_discharge_w=effective_max_discharge_w,
                    no_grid_charge=no_grid_charge_effective,
                    export_allowed=export_allowed,
                    planned_w=planned_w,
                    reserved_kwh=(intent.reserved_kwh if intent is not None and intent.reserved_kwh is not None else 0.0),
                    prev_setpoint_w=self._last_storage_setpoints_w.get(contributor.device_id, 0.0),
                    energy_value_eur_per_kwh=(intent.energy_value_eur_per_kwh if intent is not None else None),
                    discharge_efficiency=contributor.constraints.discharge_efficiency,
                )
            )

        optimized_storage = None
        if storage_inputs:
            optimized_storage = optimize_storage_slice(
                storage_inputs,
                grid_power_w=effective_grid_w,
                # Surplus available to storage = live surplus minus what the
                # PV-planned EVs still need to ramp up to.
                pv_surplus_w=max(0.0, -effective_grid_w - live.ev_pv_reserved_w),
                dt_hours=max(1e-6, live.dt_hours),
                import_price_eur_per_kwh=live.current_price_eur_per_kwh,
                export_price_eur_per_kwh=live.pv_opportunity_price_eur_per_kwh,
                cost_basis_eur_per_kwh=self._ledger.all_cost_bases(),
                money_scale=self._money_scale,
            )
            if optimized_storage is None:
                _log.warning("ControlLoop: realtime slice optimizer infeasible — using legacy capping")

        # Available headroom for battery discharge = grid import + whatever the
        # batteries are already contributing.  If the batteries are currently
        # supplying 1 kW and the heat pump is using 2 kW, grid import is only
        # 1 kW — but the house load is 3 kW, so we can safely discharge up to
        # 3 kW total without pushing anything back to the grid.
        remaining_import_w = max(0.0, grid_ref_w + current_discharge_w + override_discharge_w)

        result: list[tuple[str, float | None, str, ControlIntent | None]] = []
        for contributor in self._contributors:
            intent = intents[contributor.device_id]
            is_threshold = contributor_kind(contributor) == "threshold"
            mode = "no_plan" if intent is None else intent_display_mode(intent, is_threshold=is_threshold)

            ov = self._overrides.get(contributor.device_id)
            if ov is not None:
                if isinstance(contributor, StorageControlContributor):
                    self._last_storage_setpoints_w[contributor.device_id] = ov.setpoint_w
                result.append((contributor.device_id, ov.setpoint_w, SELF_TEST_MODE, intent))
                continue

            if contributor.device_id in forced_ids:
                self._last_storage_setpoints_w[contributor.device_id] = 0.0
                result.append((contributor.device_id, 0.0, mode, intent))
                continue

            if (
                optimized_storage is not None
                and isinstance(contributor, StorageControlContributor)
                and contributor.device_id in optimized_storage
            ):
                setpoint_w = optimized_storage[contributor.device_id]
                self._last_storage_setpoints_w[contributor.device_id] = setpoint_w
                result.append((contributor.device_id, setpoint_w, mode, intent))
                continue

            raw_w = contributor.desired_setpoint_w(intent, live)
            if raw_w is not None and raw_w < 0:
                allow_export = (intent.export_allowed if intent is not None else False) and self._export_profitable(contributor, live)
                if allow_export:
                    setpoint_w = raw_w
                else:
                    # Cap: don't discharge more than remaining grid import
                    capped = max(raw_w, -remaining_import_w)
                    if capped != raw_w:
                        _log.debug(
                            "ControlLoop: discharge capped  %s  %.0f → %.0f W"
                            "  (grid_import=%.0f W)",
                            contributor.device_id, raw_w, capped, grid_ref_w,
                        )
                    remaining_import_w = max(0.0, remaining_import_w + capped)
                    setpoint_w = capped
            else:
                setpoint_w = raw_w

            if isinstance(contributor, StorageControlContributor) and setpoint_w is not None:
                self._last_storage_setpoints_w[contributor.device_id] = setpoint_w

            result.append((contributor.device_id, setpoint_w, mode, intent))
        return self._apply_grid_limit(result, live)

    def set_power_charge_limit(self, max_import_w: float | None) -> None:
        """Import (W) the power charges allow on this tick, None = no limit.

        Set before every tick: it follows the running 15-minute interval
        (``PowerChargeMeter.allowed_import_w``).  Flexible loads are curtailed
        to it like to the grid connection limit; the curtailment is kept
        across ticks, so the hysteresis still works.
        """
        if max_import_w is None:
            self._power_guard = None
            return
        limit = GridLimit(
            max_import_w=max_import_w,
            curtail_order=self._curtail_order,
            hysteresis_w=max(200.0, 0.05 * abs(max_import_w)),
        )
        if self._power_guard is None:
            self._power_guard = GridLimitGuard(limit)
        else:
            self._power_guard.limit = limit

    @property
    def power_charge_curtailed(self) -> dict[str, float]:
        """Setpoints currently held down by the power charges."""
        return self._power_guard.curtailed if self._power_guard is not None else {}

    def _apply_grid_limit(
        self,
        rows: list[tuple[str, float | None, str, ControlIntent | None]],
        live: LiveSituation,
    ) -> list[tuple[str, float | None, str, ControlIntent | None]]:
        """Curtail flexible loads so site import stays below the grid limit
        and the import the power charges allow."""
        guards = [g for g in (self._grid_guard, self._power_guard) if g is not None]
        if not guards:
            return rows
        limited: dict[str, float | None] = {did: sp for did, sp, _m, _i in rows}
        participants = [
            _OverrideCurtail(c) if c.device_id in self._overrides else c
            for c in self._contributors
        ]
        for guard in guards:
            limited = guard.apply(
                limited, participants, live, previous=self.last_setpoints,
            )
        out: list[tuple[str, float | None, str, ControlIntent | None]] = []
        storage_ids = {
            c.device_id for c in self._contributors if isinstance(c, StorageControlContributor)
        }
        for did, sp, mode, intent in rows:
            new_sp = limited.get(did, sp)
            if new_sp != sp and did in storage_ids and new_sp is not None:
                self._last_storage_setpoints_w[did] = new_sp
            out.append((did, new_sp, mode, intent))
        return out

    def _slot_energy_target_w(
        self,
        contributor: StorageControlContributor,
        intent: ControlIntent,
        live: LiveSituation,
        planned_w: float,
    ) -> float:
        """Charge power that delivers the slot's planned energy by its end.

        The plan's charge power is an average over the slot.  Whatever the
        battery fell behind (ramp-up, a short PV dip on a PV-only intent,
        device inaccuracy) or got ahead (absorbed extra surplus) since the
        tracking of this intent began is spread over the rest of the slot:

            target = planned + (planned × tracked_h − delivered) / remaining_h

        Tracking restarts for every new slot and every new plan (the new
        plan already accounts for the energy stored so far).  Energy is only
        counted on real control ticks (``dt_hours > 0``), not on status
        previews.  The result is clamped to ``[0, max_charge]``.
        """
        assert self._active_plan is not None
        did = contributor.device_id
        key = (intent.timestep, self._active_plan.created_at)
        tracker = self._slot_energy.get(did)
        if tracker is None or tracker.key != key:
            # New slot or new plan: start counting from this tick on.
            tracker = self._slot_energy[did] = _SlotEnergy(key=key)
        elif live.dt_hours > 0:
            state = live.device_states.get(did)
            measured_w = state.power_w if state is not None and state.power_w is not None else 0.0
            tracker.tracked_h += live.dt_hours
            tracker.delivered_kwh += max(0.0, measured_w) / 1000.0 * live.dt_hours

        slot_end = intent.timestep + timedelta(minutes=self._active_plan.step_minutes)
        remaining_h = (slot_end - live.timestamp).total_seconds() / 3600.0
        # Never spread a deficit over less than one control tick.
        remaining_h = max(remaining_h, live.dt_hours, 1e-6)
        deficit_kwh = planned_w / 1000.0 * tracker.tracked_h - tracker.delivered_kwh
        target_w = planned_w + deficit_kwh * 1000.0 / remaining_h
        max_w = contributor.constraints.max_charge_kw * 1000.0
        return min(max(0.0, target_w), max_w)

    def _export_profitable(
        self,
        contributor: ControlContributor,
        live: LiveSituation,
    ) -> bool:
        """Return True when exporting is economically justified this tick."""
        basis = self._ledger.cost_basis(contributor.device_id)
        if basis is None:
            return False
        return basis <= live.pv_opportunity_price_eur_per_kwh

    def _find_intent(
        self,
        device_id: str,
        now: datetime,
    ) -> ControlIntent | None:
        """Return the active ``ControlIntent`` for *device_id* at *now*.

        "Active" means the intent with the *greatest* ``timestep`` that is
        still ≤ *now* AND whose slot has not ended (``timestep +
        step_minutes > now``).  The expiry matters for sparse intent sets —
        EVs only get intents for their charging slots, so without it a
        finished PV-charging slot would stay "active" until the end of the
        plan and e.g. keep claiming the PV surplus allocation.
        Returns ``None`` when no plan is active or no matching intent exists.
        """
        if self._active_plan is None:
            return None

        relevant = [
            intent
            for intent in self._active_plan.intents
            if intent.device_id == device_id and intent.timestep <= now
        ]
        if not relevant:
            return None
        best = max(relevant, key=lambda i: i.timestep)
        slot = timedelta(minutes=self._active_plan.step_minutes)
        if now >= best.timestep + slot:
            return None  # slot has ended — sparse plans have gaps
        return best


