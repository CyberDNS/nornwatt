"""Savings accounting: samples for the trackers, projected savings, the battery ledger, MQTT figures.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from ...core.device_model import DeviceCategory
from ...core.models import ForecastQuantity
from ...core.power_charge import POWER_COMPONENT
from ...core.price_curve import build_price_slots
from ...core.regional import site_zone
from ...core.savings import (
    BASELINE_VERSION,
    NOT_MEASURED,
    SAVED_WINDOWS,
    DeviceLive,
    EvLive,
    LiveSample,
    SavingsState,
    measurement,
    saved_figures,
)
from ...core.savings import PV as PV_COMPONENT
from ...core.savings.profiles import FIRST_PROFILE
from ...core.savings.rebuild import is_checkpoint
from ..savings_figures import (
    _BATTERY_BASELINE_TEXT,
    _float_or_none,
    _regulation_text,
    _savings_totals,
    _with_battery_wear,
)

_log = logging.getLogger(__name__)

# A persisted shadow-site state older than this is discarded on startup: the
# unplanned site then restarts level with the real one instead of carrying a
# battery level from before the downtime.
_SAVINGS_STATE_MAX_AGE = timedelta(hours=1)


class SavingsMixin:
    """Savings accounting: samples for the trackers, projected savings, the battery ledger, MQTT figures."""

    # ------------------------------------------------------------------
    # Savings accounting
    # ------------------------------------------------------------------

    async def _load_savings_state(self, pid: int = FIRST_PROFILE) -> SavingsState | None:
        """Restore the savings state of profile *pid*, unless it is stale or
        of an older format."""
        saved = await self._storage.load_savings_state(profile=pid)
        if saved is None:
            return None
        saved_at, data = saved
        if datetime.now(timezone.utc) - saved_at > _SAVINGS_STATE_MAX_AGE:
            _log.info("Savings: state from %s is stale — starting fresh", saved_at)
            return None
        state = SavingsState.from_dict(data)
        if state is None:
            _log.info("Savings: saved state has an older format — starting fresh")
        return state

    def _pv_device_for(self, entity: str | None) -> str | None:
        """The PV device a learned PV forecast belongs to: the one whose
        configuration reads *entity*, else the only PV device."""
        pv_ids = [d.device_id for d in self._registry.by_category(DeviceCategory.PV)]
        if entity:
            for device_id in pv_ids:
                spec = self._cfg.devices.get(device_id)
                if spec is not None and entity in repr(spec):
                    return device_id
        return pv_ids[0] if len(pv_ids) == 1 else None

    def _secondary_consumers(self) -> dict[str, list[str]]:
        """Measured consumers billed on a tariff other than the default one,
        keyed by tariff id (e.g. the heat pump on its own tariff)."""
        primary_id = self._cfg.default_tariff_id
        resolution = self._cfg.tariff_resolution()
        out: dict[str, list[str]] = defaultdict(list)
        for device_id in self._cfg.devices:
            device = self._registry.get(device_id)
            if device is None or device.category is not DeviceCategory.CONSUMER:
                continue
            tariff_id = resolution.import_tariff_of(device_id)
            if tariff_id != primary_id and tariff_id in self._tariffs:
                out[tariff_id].append(device_id)
        return out

    def _secondary_import_price(
        self, tariff_prices: dict[str, float], device_states: dict[str, Any]
    ) -> float | None:
        """Current import price (€/kWh) of the separately billed loads.

        Weighted by their measured power; the plain mean of their tariffs
        when none is drawing.  ``None`` when the site has no such loads.
        """
        weighted = 0.0
        total_w = 0.0
        prices: list[float] = []
        for tariff_id, device_ids in self._secondary_consumers().items():
            price = tariff_prices.get(tariff_id)
            if price is None:
                continue
            prices.append(price)
            for did in device_ids:
                st = device_states.get(did)
                w = max(0.0, st.power_w) if st is not None and st.power_w is not None else 0.0
                weighted += w * price
                total_w += w
        if not prices:
            return None
        return weighted / total_w if total_w > 0.0 else sum(prices) / len(prices)

    async def _savings_sample(
        self, now: datetime, import_price: float, device_states: dict[str, Any]
    ) -> LiveSample | None:
        """Snapshot of the real site, or ``None`` if a reading is missing."""
        max_age = timedelta(seconds=max(60.0, 10 * self._poll_interval_s))

        def power_kw(device_id: str) -> float | None:
            st = device_states.get(device_id)
            if st is None or st.power_w is None or now - st.timestamp > max_age:
                return None
            return st.power_w / 1000.0

        if not self._grid_meter_id or import_price <= 0.0:
            return None
        site_kw = power_kw(self._grid_meter_id)
        if site_kw is None or not device_states[self._grid_meter_id].available:
            return None

        storage_kw: dict[str, float] = {}
        stored_kwh: dict[str, float] = {}
        for sc in self._storage_constraints:
            kw = power_kw(sc.device_id)
            stored = self._ledger.stored_energy(sc.device_id)
            if kw is None or stored is None:
                return None
            storage_kw[sc.device_id] = kw
            stored_kwh[sc.device_id] = stored

        # Per charger: whichever car (or guest) is plugged in there.
        ev: dict[str, EvLive] = {}
        for cid, contrib in self._fleet.contributors.items():
            st = device_states.get(cid)
            plugged = st.extra.get("plugged") if st is not None else None
            ev[cid] = EvLive(
                plugged=plugged if isinstance(plugged, bool) else None,
                power_kw=max(0.0, (st.power_w or 0.0) / 1000.0) if st is not None else 0.0,
                max_kw=contrib.asset.max_charge_kw,
            )

        tariff_prices = await self._fetch_tariff_prices(now)
        secondary: list[tuple[float, float]] = []
        for tariff_id, device_ids in self._secondary_consumers().items():
            price = tariff_prices.get(tariff_id)
            if price is None:
                continue  # no price → billed with the rest at the default price
            kws = [power_kw(did) for did in device_ids]
            if any(kw is None for kw in kws):
                return None
            secondary.append((sum(max(0.0, kw) for kw in kws), price))

        return LiveSample(
            timestamp=now,
            site_net_kw=site_kw,
            storage_kw=storage_kw,
            stored_kwh=stored_kwh,
            ev=ev,
            secondary=secondary,
            import_price=import_price,
            export_price=self._pv_opportunity_price,
            cost_basis=self._ledger.all_cost_bases(),
            pv_kw=abs(pv) if self._pv_device_id and (pv := power_kw(self._pv_device_id)) is not None
            else None,
            forced_charge=frozenset(
                sc.device_id for sc in self._storage_constraints
                if (st := device_states.get(sc.device_id)) is not None
                and st.forced_charge_w is not None
            ),
            # A battery under a self-test: the uncontrolled one does the same.
            mirrored=frozenset(
                sc.device_id for sc in self._storage_constraints
                if sc.device_id in self._under_test()
            ),
            devices={
                tc.device_id: DeviceLive(
                    power_kw=power_kw(tc.device_id),
                    value=_float_or_none(
                        (device_states.get(tc.device_id).extra or {}).get("measured_value")
                        if device_states.get(tc.device_id) is not None else None
                    ),
                )
                for tc in self._threshold_constraints
            },
        )

    async def _track_savings(
        self, now: datetime, import_price: float, device_states: dict[str, Any]
    ) -> None:
        """Book this control tick into the savings accounting."""
        sample = await self._savings_sample(now, import_price, device_states)
        if sample is None:
            return
        # A profile recorded with an older baseline, or new: recomputed (or
        # filled) from the history first, one profile per tick.
        pending = [pid for pid, t in self._trackers().items()
                   if t.state.baseline < BASELINE_VERSION]
        if pending:
            await self._rebuild_savings(now, pending[0])
        await self._track_projected_savings(sample)
        primary = self._primary_profile()
        started = time.perf_counter()
        booked = False
        async with self._storage.batch():
            for pid, tracker in list(self._trackers().items()):
                if tracker.state.baseline < BASELINE_VERSION:
                    continue   # waits for its recompute
                finished = tracker.tick(sample)
                for slot in finished:
                    booked = True
                    await self._storage.save_savings_slot(slot, profile=pid)
                    # A recompute goes on from the state the accounting had
                    # then (the state is that of the last slot finished).
                    end = slot.start + timedelta(minutes=tracker.step_minutes)
                    if slot is finished[-1] and is_checkpoint(end):
                        await self._storage.save_savings_checkpoint(
                            end, tracker.state.to_dict(), profile=pid)
                    if pid == primary:
                        _log.info(
                            "Savings %s: %+.3f € (uncontrolled %.3f €, real %.3f €, of which cars "
                            "%+.3f €)", slot.start.astimezone(site_zone()).strftime("%H:%M"), slot.saving,
                            slot.uncontrolled_cost, slot.real_cost, slot.ev_saving,
                        )
                if finished:
                    await self._storage.save_savings_state(tracker.state.to_dict(), profile=pid)
                corrections = tracker.pop_corrections()
                for corr in corrections:
                    if not await self._storage.apply_savings_correction(corr, profile=pid):
                        _log.info("Savings: no stored slot %s for a car correction",
                                  corr.start.isoformat())
                if corrections:
                    booked = True
                    if pid == primary:
                        _log.info(
                            "Savings: car unplugged before its deadline — uncontrolled car "
                            "recalculated back from unplug: %.2f kWh in %d earlier slot(s), %+.3f €",
                            sum(c.uncontrolled_ev_kwh for c in corrections), len(corrections),
                            sum(c.ev_saving for c in corrections),
                        )
        if booked:
            _log.info("Savings: %d comparison profiles booked in %.0f ms",
                      len(self._trackers()), (time.perf_counter() - started) * 1000.0)
            await self._publish_savings()

    async def _track_projected_savings(self, sample: LiveSample) -> None:
        """Book *sample* into the projected savings: the house in which the
        observed devices follow the control loop (core/savings/projection.py).  Runs
        only while a device is observed (not in a dry run).

        Called before this tick's control step, so the control loop's last
        setpoints are those in force since the previous sample."""
        if (not getattr(self, "_observed", None) or self._dry_run
                or self._projection is None or self._projected_savings is None):
            return
        projected = self._projection.project(
            sample, self._observed, self._control_loop.last_setpoints
        )
        tracker = self._projected_savings
        finished = tracker.tick(projected)
        for slot in finished:
            await self._storage.save_savings_slot(slot, projected=True)
        for corr in tracker.pop_corrections():
            await self._storage.apply_savings_correction(corr, projected=True)
        if finished:
            await self._save_projected_state()
            _log.info(
                "Projected savings %s (observed devices controlled): %+.3f €",
                finished[-1].start.astimezone(site_zone()).strftime("%H:%M"),
                sum(slot.saving for slot in finished),
            )

    async def _save_projected_state(self) -> None:
        if self._projection is None or self._projected_savings is None:
            return
        await self._storage.save_savings_state(
            {"tracker": self._projected_savings.state.to_dict(),
             "projection": self._projection.to_dict()},
            projected=True,
        )

    async def _load_projected_state(self) -> dict[str, Any]:
        """The saved projected-savings state ({} when stale or missing)."""
        saved = await self._storage.load_savings_state(projected=True)
        if saved is None:
            return {}
        saved_at, data = saved
        if datetime.now(UTC) - saved_at > _SAVINGS_STATE_MAX_AGE:
            return {}
        return data if isinstance(data, dict) else {}

    async def _projected_savings_summary(self, start: datetime) -> dict[str, Any] | None:
        """Projected savings (observe mode): what control of the observed
        devices would have saved — in the window from *start* and since the
        first projected slot, totalled and per component (``batteries``, a
        charger id, a thermal-load id).  ``None`` before any projected slot."""
        rows = await self._storage.query_savings_slots(
            datetime.min.replace(tzinfo=UTC), datetime.now(UTC), projected=True
        )
        if not rows:
            return None
        rows = _with_battery_wear(rows, self._savings.batteries)
        window = [r for r in rows if r["slot_start"] >= start]
        return {
            "observed": sorted(self._observed),
            "since": rows[0]["slot_start"].isoformat(),
            "totals": _savings_totals(window),
            "all_time": _savings_totals(rows),
        }

    def _car_group(self, vehicle_id: str | None, charger_id: str | None) -> str | None:
        """The savings group (a charger id) of a car's held energy: the
        charger it is plugged in at, else the one it is the default car of."""
        chargers = getattr(getattr(self, "_fleet", None), "chargers", {}) or {}
        if charger_id is not None:
            return charger_id
        for cid, spec in chargers.items():
            if vehicle_id is not None and spec.params.get("default_vehicle") == vehicle_id:
                return cid
        return next(iter(chargers), None)

    def _with_held_groups(self, rows: list[dict]) -> list[dict]:
        """*rows* with each ``held`` entry named after its savings group
        (``group``): batteries and devices by their key, a car by charger."""
        cache: dict[tuple[str | None, str | None], str | None] = {}
        out = []
        for row in rows:
            held = row.get("held")
            if held:
                new: dict[str, dict] = {}
                for key, e in held.items():
                    if e.get("kind") == "car":
                        ck = (e.get("vehicle_id"), e.get("charger_id"))
                        if ck not in cache:
                            cache[ck] = self._car_group(*ck)
                        e = {**e, "group": cache[ck] or key}
                    new[key] = e
                row = {**row, "held": new}
            out.append(row)
        return out

    async def _saved_rows(
        self, end: datetime, pid: int | None = None, start: datetime | None = None,
    ) -> list[dict]:
        """The savings slots of profile *pid* (None: the default one) before
        *end* (from *start* on; None: all), with battery wear and the groups
        of their held energy: what ``saved_series`` runs on."""
        pid = self._primary_profile() if pid is None else pid
        rows = await self._storage.query_savings_slots(
            start or datetime.min.replace(tzinfo=UTC), end, profile=pid)
        return self._with_held_groups(_with_battery_wear(rows, self._savings.batteries))

    def _saved_figures(
        self, rows: list[dict], now: datetime, groups: set[str] | None = None,
        pid: int | None = None, windows: Sequence[int] = SAVED_WINDOWS,
    ) -> list[dict[str, Any]]:
        """The saved figures of the windows (``core/savings.saved_figures``),
        with ``by_group`` for every savings group shown."""
        ids = [g["id"] for g in self._savings_groups(pid)] if groups is None else sorted(groups)
        return saved_figures(rows, now, ids, self._savings.step_minutes, groups, windows)

    async def _publish_price_curve(self) -> None:
        """Push import, feed-in and effective price per slot to Home Assistant.

        Uses the same aligned series as ``/api/forecast``; already-passed
        slots of the day are kept by ``PriceCurveHistory`` so a dashboard can
        show the whole day (see ``core/price_curve.py``).
        """
        if self._mqtt_publisher is None:
            return
        fc = await self._aligned_forecast()
        timestamps = [datetime.fromisoformat(t) for t in fc["timestamps"]]
        if not timestamps:
            return
        prices = fc.get("variable_prices") or fc["prices"]
        estimated = fc.get("variable_price_is_estimated") or fc.get("price_is_estimated") or []
        slots = build_price_slots(
            timestamps,
            prices,
            fc["export_prices"],
            fc["pv_kw"],
            fc["consumption_kw"],
            [bool(e) for e in estimated] or [False] * len(timestamps),
        )
        past = [
            (p.timestamp, float(p.value))
            for p in (self._last_variable_price_pts or self._last_forecast_pts.get(ForecastQuantity.PRICE, []))
        ]
        curve = self._price_history.update(slots, datetime.now(timezone.utc), past)
        await self._mqtt_publisher.publish_price_curve(curve, int(fc["step_minutes"]))

    async def _publish_savings_profiles(self) -> None:
        """Tell Home Assistant which profiles there are (their entities)."""
        if self._mqtt_publisher is None:
            return
        await self._mqtt_publisher.set_savings_profiles(
            [(p.entity_id, p.name) for p in self._profiles.values()])
        await self._publish_savings()

    async def _publish_savings(self) -> None:
        """Push each profile's all-time savings totals and planned saving to
        Home Assistant, whatever the UI shows."""
        if self._mqtt_publisher is None:
            return
        today = datetime.now(UTC).astimezone(site_zone()).date()
        profiles = self.__dict__.get("_profiles") or {FIRST_PROFILE: self._profile(FIRST_PROFILE)}
        now = datetime.now(UTC)
        for pid, profile in profiles.items():
            if pid == FIRST_PROFILE:
                # Slots from before wear was booked with them get it here.
                rows = await self._storage.query_savings_slots(
                    datetime.min.replace(tzinfo=timezone.utc),
                    datetime.max.replace(tzinfo=timezone.utc))
                totals: dict[str, Any] = _savings_totals(
                    _with_battery_wear(rows, self._savings.batteries))
            else:
                rows = await self._storage.query_savings_slots(
                    datetime.min.replace(tzinfo=UTC), now, profile=pid, limit=1)
                totals = {"real": await self._storage.savings_total(pid)}
            if measurement(rows, datetime.min.replace(tzinfo=UTC), now)["state"] == NOT_MEASURED:
                # Nothing measured yet: the sensor is unknown, not 0.
                totals = {**totals, "real": None}
            planned = self._planned_of(pid)
            by_day = {d["date"]: d["planned"] for d in (planned or {}).get("days", [])}
            await self._mqtt_publisher.publish_savings(totals, {
                "planned_today": by_day.get(today.isoformat()),
                "planned_tomorrow": by_day.get((today + timedelta(days=1)).isoformat()),
            }, entity_id=profile.entity_id)

    def _ledger_rows(self) -> list[dict[str, Any]]:
        """Per battery: stored energy, the planner's value of a stored kWh and
        what the energy in it cost to store, its wear included (see
        ``/api/ledger``)."""
        paid = self._savings.state.real
        loop = getattr(self, "_control_loop", None)
        scale = loop.money_scale if loop is not None else 1.0
        return [
            {
                "device_id": sc.device_id,
                "cost_basis_eur_per_kwh": self._ledger.cost_basis(sc.device_id),
                "paid_eur_per_kwh": (
                    paid[sc.device_id].cost_per_kwh
                    if sc.device_id in paid and paid[sc.device_id].stored_kwh > 1e-9 else None
                ),
                "stored_energy_kwh": self._ledger.stored_energy(sc.device_id),
                "capacity_kwh": sc.capacity_kwh,
                "wear_eur_per_kwh": sc.degradation_cost_per_kwh,
                # A setting of the plan, not a cost: booked nowhere.  The
                # default (none set) follows the price level as in the plan.
                "trade_margin_eur_per_kwh": sc.planning_margin_per_kwh * (
                    1.0 if sc.trade_margin_eur_per_kwh is not None else scale),
            }
            for sc in self._storage_constraints
        ]

    def _savings_groups(self, pid: int | None = None) -> list[dict[str, Any]]:
        """Controlled device groups the Savings tab shows one panel each for,
        in comparison profile *pid* (None: the default one): PV where the
        profile has none, the batteries together, each car, each threshold
        device.  ``id`` is the key in a slot's ``components`` / ``detail``;
        ``baseline`` says what the device does in the profile's uncontrolled
        house (one line per device)."""
        pid = self._primary_profile() if pid is None else pid
        devices = ({d["device_id"]: d for d in self._resolved(pid).devices}
                   if self._profile(pid) is not None else {})
        specs = self._cfg.devices

        def line(device_id: str, label: str, fallback: str) -> dict[str, Any]:
            entry = devices.get(device_id)
            return {"device_id": device_id, "label": label,
                    "setting": entry["setting"] if entry else None,
                    "text": self._device_profile_text(entry) if entry else fallback}

        groups: list[dict[str, Any]] = []
        pv = devices.get(getattr(self, "_pv_device_id", None) or "")
        if pv is not None and pv["setting"] == "absent":
            groups.append({
                "id": PV_COMPONENT, "kind": "pv", "label": "PV",
                "baseline": [line(pv["device_id"], pv["label"], "")],
            })
        if self._storage_constraints:
            groups.append({
                "id": "batteries", "kind": "batteries", "label": "Batteries",
                # Their saving is net of wear; the totals say how much that is.
                "wear": any(sc.degradation_cost_per_kwh > 0 for sc in self._storage_constraints),
                "baseline": [
                    line(sc.device_id,
                         specs[sc.device_id].display_name if sc.device_id in specs else sc.device_id,
                         _BATTERY_BASELINE_TEXT.get(sc.own_meter, _BATTERY_BASELINE_TEXT["zone"])
                         + _regulation_text(self._regulation_of(sc)))
                    for sc in self._storage_constraints
                ],
            })
        if self._power_charges:
            groups.append({"id": POWER_COMPONENT, "kind": "power", "label": "Power charges"})
        # Savings are kept per charger (whichever car charged there), named
        # after the charger's default vehicle.
        for cid, spec in self._fleet.chargers.items():
            default = spec.params.get("default_vehicle")
            label = (self._fleet.vehicles[default].display_name if default else spec.display_name)
            # ``vehicle_id``: the car whose page shows this group (none for a
            # charger without a default car: the charger's own page).
            groups.append({"id": cid, "kind": "car", "label": label, "vehicle_id": default,
                           "charger_id": cid,
                           "baseline": [line(cid, spec.display_name, "")]})
        for tc in self._threshold_constraints:
            groups.append({
                "id": tc.device_id, "kind": "device", "label": tc.label or tc.device_id,
                "unit": tc.unit, "bottom_threshold": tc.bottom_threshold,
                "top_threshold": tc.top_threshold,
                "baseline": [line(tc.device_id, tc.label or tc.device_id,
                                  "a plain thermostat: on at one threshold, off at the other")],
            })
        return groups

    async def _init_ledger(self, states: dict[str, Any]) -> None:
        """Initialise the ledger from persisted state or live SoC readings.

        Lookup order per device
        -----------------------
        1. ``ledger_state`` table in SQLite — the saved basis and stored energy
           from the previous run.  This is the normal case after the first start.
        2. First start (no persisted row): use live SoC for ``stored_energy_kwh``
           and the current spot price for ``cost_basis``.  Using the current
           spot price is the most conservative sensible assumption — we don't
           know what the stored energy actually cost, so we assume it cost what
           it costs to buy right now.  The ledger will converge to real prices
           as soon as the battery cycles through its first charge event.

        If the current price cannot be fetched, a new ledger starts at 0 and
        the device is remembered in ``_ledger_basis_pending``: the first
        planning run with a current import price sets it then
        (``_apply_pending_ledger_basis``).
        """
        # Fetch current spot price once for first-start basis initialisation.
        now = datetime.now(timezone.utc)
        spot_price = 0.0
        price_known = False
        if self._default_tariff is not None:
            try:
                spot_price = await self._default_tariff.price_at(now)
                price_known = True
            except Exception as exc:  # noqa: BLE001
                _log.warning("_init_ledger: could not fetch spot price: %s", exc)

        for sc in self._storage_constraints:
            persisted = await self._storage.load_ledger_state(sc.device_id)

            if persisted is not None:
                cost_basis, stored_kwh = persisted
                if cost_basis < 0.001:
                    # Basis below 0.1 ct/kWh is effectively zero — leftover
                    # from a run before the first-start fix.  Reinitialise.
                    _log.info(
                        "Ledger persisted basis=0 for %r — reinitialising from spot price",
                        sc.device_id,
                    )
                    state = states.get(sc.device_id)
                    soc_pct = (state.soc_pct if state and state.soc_pct is not None else 0.0)
                    stored_kwh = sc.capacity_kwh * soc_pct / 100.0
                    cost_basis = spot_price
                    _log.info(
                        "Ledger init (zero-basis reset)  %r  soc=%.1f%%  stored=%.2f kWh  basis=%.4f \u20ac/kWh  (spot price)",
                        sc.device_id, soc_pct, stored_kwh, cost_basis,
                    )
                else:
                    _log.info(
                        "Ledger restored  %r  stored=%.2f kWh  basis=%.4f \u20ac/kWh",
                        sc.device_id, stored_kwh, cost_basis,
                    )
            else:
                # First start — no history.  Use live SoC and current spot price.
                state = states.get(sc.device_id)
                soc_pct = (state.soc_pct if state and state.soc_pct is not None else 0.0)
                stored_kwh = sc.capacity_kwh * soc_pct / 100.0
                cost_basis = spot_price
                _log.info(
                    "Ledger init (first start)  %r  soc=%.1f%%  stored=%.2f kWh  basis=%.4f \u20ac/kWh  (spot price)",
                    sc.device_id, soc_pct, stored_kwh, cost_basis,
                )

            self._ledger.initialise(
                sc.device_id,
                stored_energy_kwh=stored_kwh,
                cost_basis_eur_per_kwh=cost_basis,
            )
            if not price_known and cost_basis < 0.001:
                self._ledger_basis_pending.add(sc.device_id)

    async def _apply_pending_ledger_basis(self) -> None:
        """Start the ledgers ``_init_ledger`` left at 0 (no price then) at
        the current import price, once one is available.  A ledger that has
        taken in a charge since keeps its basis."""
        if not self._ledger_basis_pending or self._default_tariff is None:
            return
        try:
            price = await self._default_tariff.price_at(datetime.now(UTC))
        except Exception as exc:  # noqa: BLE001
            _log.debug("Ledger basis still pending, no current price: %s", exc)
            return
        for device_id in sorted(self._ledger_basis_pending):
            if (self._ledger.cost_basis(device_id) or 0.0) < 0.001:
                stored = float(self._ledger.stored_energy(device_id) or 0.0)
                self._ledger.initialise(
                    device_id,
                    stored_energy_kwh=stored,
                    cost_basis_eur_per_kwh=price,
                )
                _log.info(
                    "Ledger init (price now known)  %r  stored=%.2f kWh  basis=%.4f \u20ac/kWh",
                    device_id, stored, price,
                )
        self._ledger_basis_pending.clear()

    def _sync_ledger_stored_energy_from_soc(self) -> None:
        """Keep ledger stored energy anchored to live SoC readings."""
        for sc in self._storage_constraints:
            state = self._registry.latest_state(sc.device_id)
            if state is None or state.soc_pct is None:
                continue
            stored_kwh = sc.capacity_kwh * float(state.soc_pct) / 100.0
            self._ledger.set_stored_energy(sc.device_id, stored_kwh)
