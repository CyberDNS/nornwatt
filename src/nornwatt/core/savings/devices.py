"""Heating and cooling devices of the uncontrolled house: their thermostat, drift and resyncs.

Part of ``SavingsTracker`` (``tracker.py``); ``self`` is that object.
"""

from __future__ import annotations

from datetime import datetime

from ..learning.thermal_model import ThermalModel, device_mode
from ..models import ThresholdConstraints
from .samples import DeviceLive, LiveSample
from .state import DeviceSim, _release


class DevicesMixin:
    """Heating and cooling devices of the uncontrolled house: their thermostat, drift and resyncs."""

    def set_thermal_model(
        self, device_id: str, model: ThermalModel, ambient: float | None = None
    ) -> None:
        """Model (and current ambient) the uncontrolled thermostat runs on."""
        if device_id in self._devices:
            self._thermal[device_id] = (model, ambient)

    def _step_devices(
        self, sample: LiveSample, previous: datetime, hours: float
    ) -> dict[str, float]:
        """Advance each uncontrolled thermostat by one interval; return the
        energy each device used (kWh)."""
        used: dict[str, float] = {}
        simulate = self._devices
        if sample.uncontrolled_devices is not None:
            # A replay: what each uncontrolled thermostat did is recorded.  A
            # thermostat in allowed hours without a record of its own (the
            # record is of another profile's thermostat) is simulated.
            for device_id, rec in sample.uncontrolled_devices.items():
                if device_id not in self._devices:
                    continue
                sim = self.state.devices.setdefault(device_id, DeviceSim())
                if rec.value is not None:
                    sim.value = rec.value
                used[device_id] = max(0.0, rec.power_kw or 0.0) * hours
            simulate = {d: tc for d, tc in self._devices.items()
                        if d in self.house.device_hours and d not in sample.uncontrolled_devices}
        for device_id, tc in simulate.items():
            sim = self.state.devices.setdefault(device_id, DeviceSim())
            live = sample.devices.get(device_id)
            if sim.value is None:
                if live is None or live.value is None:
                    continue
                self._resync_device(device_id, sim, live, sample)
            model, ambient = self._thermal[device_id]
            mode = device_mode(tc)
            lo, hi = tc.bottom_threshold, tc.top_threshold
            if mode == "cool":
                want = sim.value >= hi or (sim.running and sim.value > lo)
            else:
                want = sim.value <= lo or (sim.running and sim.value < hi)
            if want != sim.running:
                since = datetime.fromisoformat(sim.since) if sim.since else None
                held_h = (previous - since).total_seconds() / 3600.0 if since else float("inf")
                if (sim.running and held_h < tc.min_runtime_h) or (
                    not sim.running and held_h < tc.min_offtime_h
                ):
                    want = sim.running
            hours_of = self.house.device_hours.get(device_id)
            if hours_of is not None and not hours_of.during(sample.timestamp, hours):
                want = False   # outside its allowed hours the timer cuts it off
            if want != sim.running:
                sim.running = want
                sim.since = previous.isoformat()
                # A start pays the device's start-up loss, as the real one does.
                sim.lose_h = model.start_loss_h(mode) if want else 0.0
            acting = 0.0
            if sim.running and hours > 0:
                lost = min(sim.lose_h, hours)
                sim.lose_h -= lost
                acting = (hours - lost) / hours
            sim.value += hours * model.rate(sim.value, ambient, {mode: acting})
            used[device_id] = tc.rated_power_kw * hours if sim.running else 0.0
        return used

    def _resync_device(
        self, device_id: str, sim: DeviceSim, live: DeviceLive, sample: LiveSample
    ) -> None:
        """Set the simulated value to the measured one.  The thermostat
        restarts as a thermostat would be at that value — off inside the
        band, whatever the planner is doing.

        Nothing is dropped: the difference between the two values is energy
        the house that is behind (warmer for a cooler, colder for a heater)
        still has to use, see ``_book_gap``."""
        old, sim.value = sim.value, live.value
        tc = self._devices.get(device_id)
        running = False
        if tc is not None and sim.value is not None:
            running = (
                sim.value >= tc.top_threshold if device_mode(tc) == "cool"
                else sim.value <= tc.bottom_threshold
            )
            if old is not None:
                self._book_gap(device_id, tc, sim, sim.value - old, sample.import_price)
        if running != sim.running:
            sim.running, sim.since = running, sample.timestamp.isoformat()
            sim.lose_h = 0.0
            if running and tc is not None:
                sim.lose_h = self._thermal[device_id][0].start_loss_h(device_mode(tc))
        sim.resynced = True
        sim.last_resync = sample.timestamp.isoformat()

    def _book_gap(
        self, device_id: str, tc: ThresholdConstraints, sim: DeviceSim,
        delta: float, price: float,
    ) -> None:
        """Book the energy a value difference *delta* (measured − simulated)
        stands for: the running time that moves the value by *delta*
        (``delta / gain``) at rated power, added to the house that is behind
        at *price* and matched against the other house's energy.  The matched
        part is booked with the next slot (``pending_eur``)."""
        model, _ambient = self._thermal[device_id]
        gain = model.gains.get(device_mode(tc), 0.0)
        if abs(gain) < 1e-9 or abs(delta) < 1e-9:
            return
        # > 0: the real house is ahead (cooler for a cooler), the
        # uncontrolled one still has to run that long; < 0 the other way.
        run_h = delta / gain
        kwh = abs(run_h) * tc.rated_power_kw
        before = sim.matched_kwh
        if run_h > 0:
            sim.unc_kwh += kwh
            sim.unc_queue.append([kwh, kwh * price])
        else:
            sim.real_kwh += kwh
            sim.real_queue.append([kwh, kwh * price])
        matched = sim.matched_kwh - before
        if matched > 0:
            sim.pending_eur[0] += _release(sim.real_queue, matched)
            sim.pending_eur[1] += _release(sim.unc_queue, matched)

    def _resync_devices(self, sample: LiveSample) -> None:
        """Set every simulated value back to the measured one (after a gap).
        Not in a replay: the recorded values already are what happened."""
        if sample.uncontrolled_devices is not None:
            return
        for device_id, sim in self.state.devices.items():
            live = sample.devices.get(device_id)
            if live is None or live.value is None:
                continue
            self._resync_device(device_id, sim, live, sample)
