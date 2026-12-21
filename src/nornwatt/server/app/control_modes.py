"""Releasing devices (fail-safe, restart hold) and the observe / active control modes.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ...core.control import restart_hold
from ...core.device_model import ACTIVE, OBSERVE, DeviceCategory
from ...core.learning.thermal_model import ThermalModel

_log = logging.getLogger(__name__)
# Time one device gets to go back to its own operation (fail-safe release).
_RELEASE_TIMEOUT_S = 20.0


class ControlModesMixin:
    """Releasing devices (fail-safe, restart hold) and the observe / active control modes."""

    async def _release_devices(self, keep: set[str] | frozenset[str] = frozenset()) -> None:
        """Hand every controlled device back to its own operation (each
        device's ``release()``) — at start, reload and stop, and when the
        fail-safe sees a stale plan or a stuck control loop, so a forced
        charge, a stopped wallbox or a switched-off cooler never outlives the
        control that commanded it.  Each device gets ``_RELEASE_TIMEOUT_S``;
        one that hangs or fails does not keep the others from being
        released.  Not in dry-run.  Devices in observe mode are left alone:
        they run on their own logic, which a release could change (e.g. a
        charge mode the user set) — they are released once, when switched
        to observe (``set_device_control``).  *keep*: the switches of
        threshold devices a planned restart leaves as they are
        (``core/control/restart_hold``)."""
        if getattr(self, "_dry_run", True) or not hasattr(self, "_registry"):
            return
        hands_off = self._hands_off_devices() | set(keep)
        await asyncio.gather(*(
            self._release_device(d) for d in self._registry.all() if d.device_id not in hands_off
        ))

    def _restart_hold_path(self) -> Path | None:
        data_dir = getattr(getattr(self, "_build_ctx", None), "data_dir", None)
        return Path(data_dir) / restart_hold.FILE if data_dir else None

    async def _hold_for_restart(self) -> set[str]:
        """At a planned stop (stop, reload): the switches of threshold devices
        to leave as they are, because the value stays within the thresholds
        for ``restart_hold.GRACE`` in the state the device is in.  They are
        stored with the stop time for the next start (``_take_restart_hold``).
        Not in dry-run."""
        if getattr(self, "_dry_run", True) or not hasattr(self, "_registry"):
            return set()
        held: dict[str, dict[str, Any]] = {}
        learners = getattr(self, "_thermal_learners", {}) or {}
        for contrib in getattr(self, "_threshold_contributors", []) or []:
            tc = contrib.constraints
            device = self._registry.get(tc.device_id)
            switch_id = getattr(device, "switch_id", None)
            switch = self._registry.get(switch_id) if switch_id else None
            if switch is None or getattr(switch, "category", None) != DeviceCategory.SWITCH:
                continue
            try:
                state = await asyncio.wait_for(device.get_state(), _RELEASE_TIMEOUT_S)
            except Exception as exc:  # noqa: BLE001 — then it is released as before
                _log.info("%s: no state at the stop (%s) — released", tc.device_id, exc)
                continue
            value = state.extra.get("measured_value") if state.available else None
            if value is None or state.power_w is None:
                continue
            running = state.power_w > tc.rated_power_kw * 500.0
            learner = learners.get(tc.device_id)
            model = learner.model() if learner is not None else ThermalModel.from_constraints(tc)
            if not restart_hold.stays_in_band(tc, model, float(value), running):
                continue
            since = contrib.state_since()
            held[str(switch_id)] = {
                "device_id": tc.device_id,
                "running": running,
                "since": since[1].isoformat() if since is not None and since[0] == running else None,
            }
        now = datetime.now(UTC)
        self._restart_hold = (now, held)
        if (path := self._restart_hold_path()) is not None:
            restart_hold.save(path, now, held)
        if held:
            _log.info("Planned restart: %s left as %s for up to %s", ", ".join(held),
                      "/".join("on" if h["running"] else "off" for h in held.values()),
                      restart_hold.GRACE)
        return set(held)

    def _take_restart_hold(self) -> set[str]:
        """At the start of control: the switches a planned stop less than
        ``restart_hold.GRACE`` ago left as they were — not released, taken
        over by the first plan.  Their minimum run and off time counts on
        from the stopped process's switch."""
        now = datetime.now(UTC)
        path = self._restart_hold_path()
        if path is not None:
            held = restart_hold.take(path, now)
        else:
            stopped_at, held = getattr(self, "_restart_hold", (None, {}))
            if stopped_at is None or not timedelta(0) <= now - stopped_at <= restart_hold.GRACE:
                held = {}
        self._restart_hold = (None, {})
        contributors = {c.device_id: c for c in getattr(self, "_threshold_contributors", []) or []}
        for entry in held.values():
            contrib = contributors.get(entry.get("device_id"))
            if contrib is not None and entry.get("since"):
                contrib.seed(bool(entry.get("running")), datetime.fromisoformat(entry["since"]))
        if held:
            _log.info("Planned restart: taking over %s without releasing", ", ".join(held))
        return set(held)

    @staticmethod
    async def _release_device(device: Any) -> None:
        """``release()`` one device (if it has one), within ``_RELEASE_TIMEOUT_S``;
        a failure is logged."""
        release = getattr(device, "release", None)
        if release is None:
            return
        try:
            await asyncio.wait_for(release(), _RELEASE_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            _log.warning("Could not release device %r: no answer within %.0f s",
                         device.device_id, _RELEASE_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001
            _log.warning("Could not release device %r: %s", device.device_id, exc)

    # ------------------------------------------------------------------
    # Observe mode (control: observe, issue #134)
    # ------------------------------------------------------------------

    def _observed_devices(self) -> frozenset[str]:
        """Ids of the devices in observe mode (``DeviceSpec.observed``)."""
        return frozenset(d for d, spec in self._cfg.devices.items() if spec.observed)

    def _hands_off_devices(self) -> set[str]:
        """The observed devices and the devices they act through (the switch
        of an observed thermal load): nothing is sent to these."""
        observed = getattr(self, "_observed", frozenset())
        cfg = getattr(self, "_cfg", None)
        if not observed or cfg is None:
            return set()
        out = set(observed)
        for device_id in observed:
            spec = cfg.devices.get(device_id)
            if spec is not None and spec.controlled_by:
                out.add(spec.controlled_by)
        # A switch shared with a device that is controlled stays controlled.
        for device_id, spec in cfg.devices.items():
            if device_id not in observed and spec.controlled and spec.controlled_by:
                out.discard(spec.controlled_by)
        return out

    def control_modes(self) -> dict[str, str]:
        """``observe`` / ``active`` per device the control loop commands."""
        return {
            d: (OBSERVE if spec.observed else ACTIVE)
            for d, spec in self._cfg.devices.items() if spec.controlled
        }

    def control_targets(self, device_id: str) -> list[str]:
        """The controlled devices whose control acts on *device_id*, so its
        page can show their observe/active switch: the device itself when the
        control loop commands it; for a switch, the thermal loads it switches
        (``controlled_by``); for a car, the charger it is at, else the
        chargers it is the default vehicle of, else every charger."""
        spec = self._cfg.devices.get(device_id)
        if spec is None:
            return []
        if spec.controlled:
            return [device_id]
        out = [d for d, s in self._cfg.devices.items()
               if s.controlled and s.controlled_by == device_id]
        fleet = getattr(self, "_fleet", None)
        if spec.category is DeviceCategory.VEHICLE and fleet is not None:
            at = fleet.sessions.charger_of(device_id)
            chargers = [at] if at else [
                cid for cid, c in fleet.chargers.items()
                if c.params.get("default_vehicle") == device_id
            ] or list(fleet.chargers)
            out += [c for c in chargers if c not in out]
        return out

    def effective_control(self, device_id: str) -> str | None:
        """``observe`` when every control target of *device_id* is observed,
        ``active`` when one is controlled, ``None`` without targets."""
        modes = self.control_modes()
        targets = [modes[t] for t in self.control_targets(device_id) if t in modes]
        if not targets:
            return None
        return OBSERVE if all(m == OBSERVE for m in targets) else ACTIVE

    async def set_device_control(self, device_id: str, mode: str, config_text: str) -> None:
        """Switch one device between observe and active without a reload.

        *config_text* is config.yaml as just written with the new ``control:``
        (``config_api``); it becomes the running configuration's text.
        Active takes effect at the next control tick.  Observe releases the
        device (and the switch it acts through) at once, so it goes back to
        its own logic."""
        spec = self._cfg.devices.get(device_id)
        if spec is None or not spec.controlled:
            raise ValueError(f"{device_id!r} is not a device Nornwatt controls")
        before = self._hands_off_devices()
        self._cfg.devices[device_id] = dataclasses.replace(spec, control=mode)
        self._observed = self._observed_devices()
        self._config_text = config_text
        _log.info("Device %s: control %s", device_id,
                  "switched to observe — released to its own logic" if mode == OBSERVE
                  else "switched on — Nornwatt controls it from the next tick")
        if mode == OBSERVE and not self._dry_run:
            for did in sorted(self._hands_off_devices() - before):
                device = self._registry.get(did)
                if device is not None:
                    await self._release_device(device)
