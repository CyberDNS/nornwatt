"""Fixed loss while converting in the battery model (#169): the model itself,
the plan, the savings accounting, the SMA commands and the learner."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.core.battery_efficiency import (
    BalanceWindow,
    find_balance_windows,
    fit_balance,
)
from nornwatt.core.composition import storage_constraints
from nornwatt.core.device_model import parse_devices
from nornwatt.core.models import (
    DeviceCommand,
    DeviceState,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.core.savings import Ledger, _house_costs, stored_position
from nornwatt.plugins import registry as plugin_registry
from nornwatt.plugins.learned.efficiency import EfficiencyLearner, _merge_windows
from nornwatt.plugins.milp_highs import MilpHigsOptimizer
from nornwatt.plugins.modbus.control import BmsOperatingMode
from nornwatt.plugins.modbus.profile import load_profile, parse_profile

# Step test on an SMA Sunny Boy Storage 3.7 (2026-11-28/29):
# (AC power W, loss W) per step; battery side = AC + loss when discharging,
# AC − loss when charging.
SMA_DISCHARGE = [(166, 33), (448, 51), (924, 75), (1869, 130), (2814, 186)]
SMA_CHARGE = [(246, 47), (564, 64), (1091, 92), (2167, 171), (3247, 252)]


def _sma(**kw) -> StorageConstraints:
    return StorageConstraints(
        device_id="bat", capacity_kwh=10.0, max_charge_kw=3.7, max_discharge_kw=3.7,
        **{**load_profile("sma_sunny_boy_storage").battery, **kw},
    )


# -- the model -----------------------------------------------------------------


def test_sma_profile_reproduces_the_step_test() -> None:
    sc = _sma()
    assert sc.charge_loss_w > 0 and sc.discharge_loss_w > 0
    for ac, loss in SMA_DISCHARGE:
        # One hour at this power: kWh are kW.
        modelled = sc.ac_from_stored_kwh((ac + loss) / 1000.0, 1.0) * 1000.0
        assert modelled == pytest.approx(ac, abs=15.0)
    for ac, loss in SMA_CHARGE:
        modelled = sc.ac_for_stored_kwh((ac - loss) / 1000.0, 1.0) * 1000.0
        assert modelled == pytest.approx(ac, abs=15.0)


def test_low_power_is_less_efficient_than_high_power() -> None:
    sc = _sma()
    # 2 kWh delivered at 2 kW for one hour, or at 200 W for ten.
    fast = sc.stored_for_ac_kwh(2.0, 1.0)
    slow = sc.stored_for_ac_kwh(2.0, 10.0)
    assert slow - fast == pytest.approx(sc.discharge_loss_w / 1000 * 9 / sc.discharge_efficiency, abs=1e-6)
    assert slow - fast > 0.2


def test_conversions_are_inverse_and_unchanged_without_a_fixed_loss() -> None:
    sc = _sma()
    assert sc.ac_from_stored_kwh(sc.stored_for_ac_kwh(1.3, 2.0), 2.0) == pytest.approx(1.3)
    assert sc.ac_for_stored_kwh(sc.stored_from_ac_kwh(1.3, 2.0), 2.0) == pytest.approx(1.3)
    # Charging less than the loss stores nothing.
    assert sc.stored_from_ac_kwh(0.01, 1.0) == 0.0
    plain = StorageConstraints(device_id="b", capacity_kwh=10, max_charge_kw=3, max_discharge_kw=3)
    assert plain.charge_loss_w == plain.discharge_loss_w == 0.0
    assert plain.stored_from_ac_kwh(2.0, 5.0) == pytest.approx(2.0 * 0.95)
    assert plain.stored_for_ac_kwh(2.0, 5.0) == pytest.approx(2.0 / 0.95)


# -- configuration and profile defaults ----------------------------------------


def _devices(**params):
    return parse_devices({"sma": {
        "category": "battery", "type": "modbus",
        "profile": "sma_sunny_boy_storage", "host": "192.0.2.1",
        "params": {"capacity_kwh": 10, "max_charge_kw": 3.7, "max_discharge_kw": 3.7, **params},
    }})


def test_sma_profile_values_apply_when_none_is_configured() -> None:
    measured = load_profile("sma_sunny_boy_storage").battery
    sc = storage_constraints(_devices(), plugin_registry.param_defaults)[0]
    assert sc.charge_loss_w == measured["charge_loss_w"] == 26
    assert sc.discharge_loss_w == measured["discharge_loss_w"] == 22
    assert sc.charge_efficiency == measured["charge_efficiency"]
    assert sc.discharge_efficiency == measured["discharge_efficiency"]
    assert sc.self_consumption_w == measured["self_consumption_w"]


def test_configured_values_replace_the_profile_values_as_a_set() -> None:
    def conversion(**params):
        sc = storage_constraints(_devices(**params), plugin_registry.param_defaults)[0]
        return sc.charge_efficiency, sc.discharge_efficiency, sc.charge_loss_w, sc.discharge_loss_w

    # An efficiency entered by the user was not measured next to the
    # profile's fixed loss: the two must not be combined.
    assert conversion(discharge_efficiency=0.9) == (0.95, 0.9, 0.0, 0.0)
    assert conversion(discharge_loss_w=30) == (0.95, 0.95, 0.0, 30.0)
    # The self-consumption stands on its own.
    sc = storage_constraints(_devices(charge_efficiency=0.9), plugin_registry.param_defaults)[0]
    assert sc.self_consumption_w == 6
    sc = storage_constraints(_devices(self_consumption_w=25), plugin_registry.param_defaults)[0]
    assert (sc.self_consumption_w, sc.discharge_loss_w) == (25, 22)
    # Without the plugin's defaults nothing changes.
    assert storage_constraints(_devices())[0].discharge_loss_w == 0.0


def test_profile_battery_section_is_validated() -> None:
    base = {"registers": {"p": {"table": "input", "address": 1, "type": "s16"}}}
    with pytest.raises(ValueError, match="battery"):
        parse_profile({**base, "battery": {"efficiency": 0.9}})
    with pytest.raises(ValueError, match="charge_loss_w"):
        parse_profile({**base, "battery": {"charge_loss_w": -1}})
    assert parse_profile(base).battery == {}


# -- SMA commands --------------------------------------------------------------


def _bms(**cfg) -> BmsOperatingMode:
    registers = {role: role for role in (
        "mode", "charge_min", "charge_max", "discharge_min", "discharge_max",
        "grid_setpoint", "power_limit")}
    return BmsOperatingMode(registers, {"max_charge_kw": 3.7, "max_discharge_kw": 3.7, **cfg})


def test_sma_commands_include_the_fixed_loss() -> None:
    sc = _sma()
    bms = _bms(charge_efficiency=sc.charge_efficiency, discharge_efficiency=sc.discharge_efficiency,
               charge_loss_w=sc.charge_loss_w, discharge_loss_w=sc.discharge_loss_w)
    # 448 W out was measured with about 500 W from the battery.
    writes = dict(bms.plan(DeviceCommand(device_id="bat", command="set_power_w", value=-448)))
    assert writes["discharge_max"] == 500
    # 2167 W in was measured with a window of 2000 W; rounded down to the step.
    writes = dict(bms.plan(DeviceCommand(device_id="bat", command="set_power_w", value=2167)))
    assert writes["charge_max"] == writes["charge_min"] == 1950
    # Without a fixed loss the translation is the one of #167.
    plain = _bms(charge_efficiency=0.92, discharge_efficiency=0.925)
    writes = dict(plain.plan(DeviceCommand(device_id="bat", command="set_power_w", value=-448)))
    assert writes["discharge_max"] == 500  # 484.3 → next step
    assert plain._charge_window_w(2167) == 1950


def test_sma_commands_take_the_measured_model_and_give_it_back() -> None:
    bms = _bms(charge_efficiency=0.95, discharge_efficiency=0.95)
    assert bms._discharge_cap_w(1000) == 1100  # 1052.6 → next step
    assert bms.set_battery_model({"discharge_efficiency": 0.9, "discharge_loss_w": 40.0})
    assert bms._discharge_cap_w(1000) == 1200  # 1155.6 → next step
    assert not bms.set_battery_model({"discharge_efficiency": 0.9, "discharge_loss_w": 40.0})
    assert not bms.set_battery_model({"discharge_efficiency": 1.4})  # nonsense is refused
    assert bms.set_battery_model(None)
    assert bms._discharge_cap_w(1000) == 1100


# -- the plan ------------------------------------------------------------------


def _hours(now: datetime, values: list[float]) -> list[ForecastPoint]:
    return [ForecastPoint(timestamp=now + timedelta(hours=h), value=v) for h, v in enumerate(values)]


def _night_ctx(now: datetime, bat: StorageConstraints) -> OptimizationContext:
    # An evening hour at 2 kW, 8 h of night at 300 W and two morning hours
    # at 2 kW, all at the same price; the cheap day after keeps the value of
    # energy left at the end low.  The battery holds 4 kWh above its minimum.
    return OptimizationContext(
        device_states={"bat": DeviceState(device_id="bat", soc_pct=50.0)},
        storage_constraints=[bat],
        forecasts={
            ForecastQuantity.PRICE: _hours(now, [0.35] * 11 + [0.15] * 29),
            ForecastQuantity.CONSUMPTION: _hours(now, [2.0] + [0.3] * 8 + [2.0] * 2 + [0.3] * 29),
        },
        horizon=timedelta(hours=40),
    )


def _freeze(monkeypatch, at: datetime) -> None:
    from nornwatt.plugins.milp_highs import optimizer as module

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at if tz is None else at.astimezone(tz)

    monkeypatch.setattr(module, "datetime", _Clock)


async def test_plan_prefers_high_power_over_a_long_trickle(monkeypatch) -> None:
    now = datetime(2026, 11, 29, 17, 0, tzinfo=UTC)
    _freeze(monkeypatch, now)
    bat = StorageConstraints(
        device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
        min_soc_pct=10.0, no_grid_charge=True, discharge_loss_w=60.0,
    )
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(_night_ctx(now, bat))
    intents = sorted((i for i in plan.intents if i.device_id == "bat"), key=lambda i: i.timestep)
    peaks = sum(-i.power_kw for i in (intents[0], intents[9], intents[10]))
    night = sum(-i.power_kw for i in intents[1:9])
    # All of it goes to the 2 kW hours: 4 kWh stored give about 3.7 kWh in
    # two hours of converting, not the 3.8 − 8 × 0.06 a night of trickle would.
    assert peaks == pytest.approx(4.0 * 0.95 - 0.06 * 2, abs=0.01)
    assert night == pytest.approx(0.0, abs=1e-6)
    held = [i for i in intents[1:9] if "inverter" in i.reason]
    assert len(held) == 8, [i.reason for i in intents[1:9]]
    assert ("covering the 300 W bought here would lose 60 W in the inverter "
            "(20% on top of the efficiency), more than it saves.") in held[0].reason
    assert "conversion_loss" in held[0].binding_constraints
    # The stored energy follows the model: discharged + fixed loss, over η.
    full = next(k for k in (0, 9, 10) if intents[k].power_kw == pytest.approx(-2.0))
    before = intents[full - 1].stored_energy_kwh if full else 5.0
    assert before - intents[full].stored_energy_kwh == pytest.approx((2.0 + 0.06) / 0.95, abs=1e-3)


async def test_plan_without_a_fixed_loss_covers_the_night(monkeypatch) -> None:
    now = datetime(2026, 11, 29, 17, 0, tzinfo=UTC)
    _freeze(monkeypatch, now)
    bat = StorageConstraints(
        device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
        min_soc_pct=10.0, no_grid_charge=True,
    )
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(_night_ctx(now, bat))
    total = sum(-i.power_kw for i in plan.intents[:11] if i.device_id == "bat")
    assert total == pytest.approx(4.0 * 0.95, abs=0.01)
    assert not any("inverter" in (i.reason or "") for i in plan.intents)


async def test_charging_pays_the_fixed_loss_too(monkeypatch) -> None:
    now = datetime(2026, 11, 29, 0, 0, tzinfo=UTC)
    _freeze(monkeypatch, now)
    bat = StorageConstraints(
        device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
        charge_loss_w=60.0,
    )
    ctx = OptimizationContext(
        device_states={"bat": DeviceState(device_id="bat", soc_pct=20.0)},
        storage_constraints=[bat],
        forecasts={
            ForecastQuantity.PRICE: _hours(now, [0.05] * 2 + [0.45] * 6),
            ForecastQuantity.CONSUMPTION: _hours(now, [0.5] * 2 + [2.5] * 6),
        },
        horizon=timedelta(hours=8),
    )
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
    first = min((i for i in plan.intents if i.device_id == "bat"), key=lambda i: i.timestep)
    assert first.power_kw == pytest.approx(3.0)
    assert first.stored_energy_kwh - 2.0 == pytest.approx((3.0 - 0.06) * 0.95, abs=1e-3)


# -- savings -------------------------------------------------------------------


def test_house_costs_take_the_fixed_loss_from_the_ledger() -> None:
    bat = StorageConstraints(
        device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
        charge_efficiency=0.9, discharge_efficiency=0.9, charge_loss_w=50.0, discharge_loss_w=50.0,
    )
    # 0.2 kWh delivered in one hour (200 W): (0.2 + 0.05) / 0.9 leave the battery.
    ledgers = {"bat": Ledger(5.0, 1.0)}
    _house_costs(0.2, [], 0.30, 0.08, {"bat": bat}, ledgers, {}, {"bat": 0.2}, {}, 1.0)
    assert ledgers["bat"].stored_kwh == pytest.approx(5.0 - 0.25 / 0.9)
    # The same energy in six minutes (2 kW) loses a tenth of the fixed loss.
    ledgers = {"bat": Ledger(5.0, 1.0)}
    _house_costs(0.2, [], 0.30, 0.08, {"bat": bat}, ledgers, {}, {"bat": 0.2}, {}, 0.1)
    assert ledgers["bat"].stored_kwh == pytest.approx(5.0 - 0.205 / 0.9)
    # Charging 1 kWh in one hour stores (1 − 0.05) × 0.9.
    ledgers = {"bat": Ledger(5.0, 1.0)}
    _house_costs(-1.0, [], 0.30, 0.08, {"bat": bat}, ledgers, {"bat": 1.0}, {}, {}, 1.0)
    assert ledgers["bat"].stored_kwh == pytest.approx(5.0 + 0.95 * 0.9)


def test_stored_position_counts_the_fixed_loss_at_full_power() -> None:
    plain = StorageConstraints(device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0,
                               max_discharge_kw=3.0)
    lossy = plain.model_copy(update={"discharge_loss_w": 60.0})
    detail = {"real": {"bat": 6.0}, "uncontrolled": {"bat": 0.0},
              "real_value": {"bat": 0.6}, "uncontrolled_value": {"bat": 0.0}}
    without = stored_position(detail, {"bat": plain}, 0.30)["real"]
    with_loss = stored_position(detail, {"bat": lossy}, 0.30)["real"]
    # 6 kWh at 3 kW run for 2 h: 0.12 kWh less to use, at €0.30.
    assert without - with_loss == pytest.approx(0.12 * 0.30)


# -- the learner ---------------------------------------------------------------

T0 = datetime(2026, 9, 1, tzinfo=UTC)
CAP = 10.0
STEP = timedelta(minutes=5)


def _history(n_days: int, *, eta: float, loss_w: float, self_w: float = 0.0,
             vary_power: bool = True, bucket: timedelta = STEP):
    """*n_days* of a battery with a fixed loss while converting.  With
    *vary_power* the days alternate between high and low power for the same
    energy; without, every day runs at the same power."""
    out = []
    stored = CAP * 0.5
    t = T0
    dt_h = bucket.total_seconds() / 3600
    for day in range(n_days):
        slow = vary_power and day % 2 == 1
        kwh = 2.5 + 0.17 * (day * 7 % 11)  # no short period: the SoC rounding averages out
        charge_w = 500.0 if slow else 3000.0
        discharge_w = 300.0 if slow else 2000.0
        charge_h = kwh / (charge_w / 1000)
        # Discharge what the charge stored, so the SoC stays in range.
        gain = (charge_w - loss_w) / 1000 * eta * charge_h - self_w / 1000 * 24
        discharge_h = gain / ((discharge_w + loss_w) / 1000 / eta)
        phases = [(1.0, 0.0), (charge_h, charge_w), (1.0, 0.0), (discharge_h, -discharge_w)]
        phases.append((max(0.5, 24 - sum(h for h, _ in phases)), 0.0))
        for hours, power in phases:
            for _ in range(max(1, round(hours / dt_h))):
                out.append((t, power, float(round(stored / CAP * 100)), bucket.total_seconds(),
                            max(power, 0.0), max(-power, 0.0)))
                if power > 0:
                    stored += (power - loss_w) / 1000 * eta * dt_h
                elif power < 0:
                    stored -= (-power + loss_w) / 1000 / eta * dt_h
                stored = max(0.0, stored - self_w / 1000 * dt_h)
                t += bucket
    return out


def test_fixed_loss_is_learned_when_the_power_varies() -> None:
    windows = find_balance_windows(_history(30, eta=0.95, loss_w=40.0), CAP)
    assert all(w.active_known for w in windows)
    est = fit_balance(windows, CAP)
    assert est is not None and est.confident and est.conversion_loss_learned
    # The balance cannot tell the directions apart: one value for both.
    assert est.charge_loss_w == est.discharge_loss_w == pytest.approx(40.0, abs=8.0)
    assert est.efficiency == pytest.approx(0.95, abs=0.012)
    assert est.conversion_loss_se_w is not None and est.conversion_loss_se_w <= 10.0


def test_fixed_loss_stays_configured_when_every_day_runs_alike() -> None:
    windows = find_balance_windows(_history(30, eta=0.95, loss_w=40.0, vary_power=False), CAP)
    est = fit_balance(windows, CAP, charge_loss_w=40.0, discharge_loss_w=40.0)
    assert est is not None and not est.conversion_loss_learned
    assert est.charge_loss_w == est.discharge_loss_w == 40.0
    # With the right fixed loss given, η is the converter's own.
    assert est.efficiency == pytest.approx(0.95, abs=0.012)
    # Without it the loss ends up in η, as before.
    plain = fit_balance(windows, CAP)
    assert plain is not None and not plain.conversion_loss_learned and plain.discharge_loss_w == 0.0
    assert plain.efficiency < 0.945


def test_hourly_rows_do_not_tell_the_hours_of_converting() -> None:
    hourly = _history(30, eta=0.95, loss_w=40.0, bucket=timedelta(hours=1))
    windows = find_balance_windows(hourly, CAP)
    assert windows and not any(w.active_known for w in windows)
    est = fit_balance(windows, CAP, charge_loss_w=30.0, discharge_loss_w=20.0)
    assert est is not None and not est.conversion_loss_learned
    assert (est.charge_loss_w, est.discharge_loss_w) == (30.0, 20.0)


def test_window_roundtrip_keeps_the_hours() -> None:
    w = find_balance_windows(_history(4, eta=0.95, loss_w=40.0), CAP)[0]
    again = BalanceWindow.from_dict(w.to_dict())
    assert again.charge_hours == pytest.approx(w.charge_hours, abs=1e-3)
    assert again.discharge_hours == pytest.approx(w.discharge_hours, abs=1e-3)
    old = {k: v for k, v in w.to_dict().items() if not k.endswith("_hours")}
    assert not BalanceWindow.from_dict(old).active_known


def test_kept_windows_with_hours_replace_those_found_without() -> None:
    def win(day: float, hours: float | None) -> BalanceWindow:
        start = T0 + timedelta(days=day)
        return BalanceWindow(start, start + timedelta(hours=20), 3.0, 2.5, 0.1,
                             charge_hours=hours, discharge_hours=hours)

    kept = [win(0, 2.0), win(1, 2.0)]
    found = [win(0.1, None), win(2, None), win(3, 1.5)]
    merged = _merge_windows(kept, found, first=T0, soc_cutoff=T0 - timedelta(days=1),
                            energy_cutoff=T0 - timedelta(days=1))
    assert [w.start for w in merged] == [T0 + timedelta(days=d) for d in (0, 1, 2, 3)]
    assert [w.active_known for w in merged] == [True, True, False, True]


class _Storage:
    def __init__(self, samples):
        self.samples = samples

    async def query_power_soc(self, device_id, start, end):
        return [s for s in self.samples if start <= s[0] <= end]

    async def query_learning_history(self, device_id, start, end):
        return [s for s in self.samples if start <= s[0] <= end]


def test_learner_plans_with_the_learned_fixed_loss() -> None:
    samples = _history(30, eta=0.95, loss_w=40.0)
    sc = StorageConstraints(device_id="bat", capacity_kwh=CAP, max_charge_kw=3, max_discharge_kw=3)
    learner = EfficiencyLearner(sc, _Storage(samples), mode="learned")
    asyncio.run(learner.refit(samples[-1][0] + timedelta(minutes=5)))
    planned = learner.apply(sc)
    assert planned.charge_loss_w == planned.discharge_loss_w == pytest.approx(40.0, abs=8.0)
    summary = learner.summary()
    assert summary["learned_conversion_loss_w"] == planned.discharge_loss_w
    assert summary["configured_discharge_loss_w"] == 0.0
    assert summary["measured"] is None and learner.command_model() is None
    diag = asyncio.run(learner.diagnostics())
    assert diag["planned"]["discharge_loss_w"] == planned.discharge_loss_w
    assert diag["windows"][0]["charge_hours"] is not None


def test_learner_keeps_the_configured_loss_when_it_is_not_learned() -> None:
    samples = _history(30, eta=0.95, loss_w=40.0, vary_power=False)
    sc = StorageConstraints(device_id="bat", capacity_kwh=CAP, max_charge_kw=3, max_discharge_kw=3,
                            charge_loss_w=45.0, discharge_loss_w=35.0)
    learner = EfficiencyLearner(sc, _Storage(samples), mode="learned")
    asyncio.run(learner.refit(samples[-1][0] + timedelta(minutes=5)))
    planned = learner.apply(sc)
    assert learner.in_use
    assert (planned.charge_loss_w, planned.discharge_loss_w) == (45.0, 35.0)


# -- the planner: several batteries share the load -------------------------------


async def test_two_batteries_share_the_expected_power(monkeypatch) -> None:
    """With two batteries on one load each is expected to run at its share
    of it, so its fixed loss weighs more than if it had the load alone."""
    now = datetime(2026, 11, 29, 17, 0, tzinfo=UTC)
    _freeze(monkeypatch, now)

    def bat(device_id: str) -> StorageConstraints:
        return StorageConstraints(
            device_id=device_id, capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
            min_soc_pct=10.0, no_grid_charge=True, discharge_loss_w=60.0,
        )

    ctx = OptimizationContext(
        device_states={"a": DeviceState(device_id="a", soc_pct=50.0),
                       "b": DeviceState(device_id="b", soc_pct=10.0)},
        storage_constraints=[bat("a"), bat("b")],
        forecasts={
            ForecastQuantity.PRICE: _hours(now, [0.35] * 2 + [0.15] * 30),
            ForecastQuantity.CONSUMPTION: _hours(now, [2.0] * 2 + [0.3] * 30),
        },
        horizon=timedelta(hours=32),
    )
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
    a = sorted((i for i in plan.intents if i.device_id == "a"), key=lambda i: i.timestep)
    assert a[0].power_kw == pytest.approx(-2.0)
    # Expected at 1 kW (half of the 2 kW load): 6 % on top, not 3 %.
    assert 5.0 - a[0].stored_energy_kwh == pytest.approx(2.0 * 1.06 / 0.95, abs=1e-3)


# -- measured at the battery ---------------------------------------------------


def _readings(conv, start: datetime, hours: float, power_w, *, eta_c=0.93, eta_d=0.945,
              loss_c=26.0, loss_d=22.0, idle_out_w=7.0, step_s: int = 10):
    """Feed *conv* readings every *step_s* seconds: *power_w(i)* is the AC
    power (+ charging, − discharging, 0 idle)."""
    t = start
    for i in range(int(hours * 3600 / step_s)):
        ac = power_w(i)
        if ac > 0:
            battery = (ac - loss_c) * eta_c
        elif ac < 0:
            battery = -(-ac + loss_d) / eta_d
        else:
            battery = -idle_out_w
        conv.observe(t, ac, battery)
        t += timedelta(seconds=step_s)
    return t


def test_conversion_is_measured_from_both_sides() -> None:
    from nornwatt.core.battery_conversion import ConversionMeasurement

    conv = ConversionMeasurement(3700.0, 3700.0)
    t = _readings(conv, T0, 3.0, lambda i: 300.0 + (i * 37) % 2700)
    t = _readings(conv, t, 3.0, lambda i: -(150.0 + (i * 53) % 2500))
    _readings(conv, t, 8.0, lambda i: 0.0)
    est = conv.estimate()
    assert est is not None and est.confident
    assert est.charge.efficiency == pytest.approx(0.93, abs=0.002)
    assert est.charge.loss_w == pytest.approx(26.0, abs=1.0)
    assert est.discharge.efficiency == pytest.approx(0.945, abs=0.002)
    assert est.discharge.loss_w == pytest.approx(22.0, abs=1.0)
    assert est.self_consumption_w == pytest.approx(7.0, abs=0.1)

    again = ConversionMeasurement(3700.0, 3700.0)
    again.load(conv.to_dict())
    assert again.estimate() == est
    again.prune(T0 + timedelta(days=40), timedelta(days=30))
    assert again.estimate() is None


def test_conversion_needs_a_range_of_power_and_both_directions() -> None:
    from nornwatt.core.battery_conversion import ConversionMeasurement

    conv = ConversionMeasurement(3700.0, 3700.0)
    # Always about the same power: slope and intercept cannot be told apart.
    t = _readings(conv, T0, 3.0, lambda i: 1000.0 + i % 50)
    est = conv.estimate()
    assert est is not None and not est.confident
    assert est.charge is not None and not est.charge.confident
    assert est.discharge is None and est.self_consumption_w is None
    # A reading taken while the power changed (the two sides disagree) is left out.
    conv.observe(t, 2000.0, 300.0)
    conv.observe(t + timedelta(seconds=10), -2000.0, 500.0)
    assert conv.estimate() == est


def test_learner_plans_and_commands_with_the_measured_values() -> None:
    samples = _history(30, eta=0.94, loss_w=24.0, self_w=30.0)
    sc = StorageConstraints(device_id="bat", capacity_kwh=CAP, max_charge_kw=3.7, max_discharge_kw=3.7,
                            self_consumption_w=5.0)
    now = samples[-1][0] + timedelta(minutes=5)

    def learner(mode: str) -> EfficiencyLearner:
        out = EfficiencyLearner(sc, _Storage(samples), mode=mode)
        t = _readings(out._conversion, now - timedelta(days=2), 3.0, lambda i: 300.0 + (i * 37) % 2700,
                      eta_c=0.94, eta_d=0.94, loss_c=24.0, loss_d=24.0)
        t = _readings(out._conversion, t, 3.0, lambda i: -(150.0 + (i * 53) % 2500),
                      eta_c=0.94, eta_d=0.94, loss_c=24.0, loss_d=24.0)
        _readings(out._conversion, t, 8.0, lambda i: 0.0)
        asyncio.run(out.refit(now))
        return out

    learned = learner("learned")
    planned = learned.apply(sc)
    assert planned.charge_efficiency == pytest.approx(0.94, abs=0.002)
    assert planned.discharge_loss_w == pytest.approx(24.0, abs=1.0)
    # The SoC shows 30 W lost at rest, the battery current only 7 W: the
    # uncontrolled house must not lose less than the real one shows.
    assert learned.balance.efficiency_given and learned.balance.confident
    assert learned.balance.self_consumption_w == pytest.approx(30.0, abs=6.0)
    assert learned.measured.self_consumption_w == pytest.approx(7.0, abs=0.1)
    assert planned.self_consumption_w == learned.balance.self_consumption_w
    diag = asyncio.run(learned.diagnostics())
    assert diag["measured"]["confident"] and diag["soc_check"] is not None

    # The commands use the measured values whatever the mode, with the
    # self-consumption seen at the battery.
    observing = learner("configured")
    assert observing.apply(sc) == sc
    model = observing.command_model()
    assert model["discharge_efficiency"] == pytest.approx(0.94, abs=0.002)
    assert model["self_consumption_w"] == pytest.approx(7.0, abs=0.1)


def test_measured_self_consumption_is_the_floor() -> None:
    # The SoC balance shows less than the battery current: the measured value stays.
    samples = _history(30, eta=0.94, loss_w=24.0, self_w=0.0)
    sc = StorageConstraints(device_id="bat", capacity_kwh=CAP, max_charge_kw=3.7, max_discharge_kw=3.7)
    now = samples[-1][0] + timedelta(minutes=5)
    learner = EfficiencyLearner(sc, _Storage(samples), mode="learned")
    t = _readings(learner._conversion, now - timedelta(days=2), 3.0, lambda i: 300.0 + (i * 37) % 2700,
                  eta_c=0.94, eta_d=0.94, loss_c=24.0, loss_d=24.0, idle_out_w=12.0)
    t = _readings(learner._conversion, t, 3.0, lambda i: -(150.0 + (i * 53) % 2500),
                  eta_c=0.94, eta_d=0.94, loss_c=24.0, loss_d=24.0, idle_out_w=12.0)
    _readings(learner._conversion, t, 8.0, lambda i: 0.0, idle_out_w=12.0)
    asyncio.run(learner.refit(now))
    assert learner.balance.self_consumption_w < 12.0
    assert learner.apply(sc).self_consumption_w == pytest.approx(12.0, abs=0.1)


# -- the capability ------------------------------------------------------------


def test_sma_profile_reads_battery_power_as_current_times_voltage() -> None:
    from nornwatt.plugins.modbus.device import ModbusDevice

    profile = load_profile("sma_sunny_boy_storage")
    assert {"battery_current", "battery_voltage"} <= {r.name for r in profile.polled_registers()}

    class _Client:
        async def read(self, table, address, count, unit_id):
            values = {30775: [0, 924], 30843: [0, 5000], 30845: [0, 60], 30851: [0, 20000]}
            words: list[int] = []
            for a in range(address, address + count, 2):
                words += values.get(a, [0, 0])
            return words

    device = ModbusDevice("sma", _Client(), profile)
    state = asyncio.run(device.get_state())
    # 5 A × 200 V out of the battery, 924 W out at the AC connection.
    assert state.battery_power_w == pytest.approx(-1000.0)
    assert state.power_w == pytest.approx(-924.0)


def test_battery_side_power_can_be_bound_from_home_assistant() -> None:
    devices = parse_devices({"bat": {
        "category": "battery", "type": "homeassistant_battery",
        "capabilities": {
            "power_w": {"entity": "sensor.battery_power"},
            "soc_pct": {"entity": "sensor.battery_soc"},
            "battery_power_w": {"import_entity": "sensor.battery_dc_charge",
                                "export_entity": "sensor.battery_dc_discharge"},
        },
        "params": {"capacity_kwh": 10, "max_charge_kw": 3, "max_discharge_kw": 3},
    }})
    from nornwatt.loader.device_loader import validate_plugins

    validate_plugins(devices)
