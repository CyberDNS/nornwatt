"""plugins/_homeassistant/modes: the mode table shared by the Home Assistant
battery and charger (``control: modes``)."""

from __future__ import annotations

import pytest

from nornwatt.core.device_model import DeviceConfigError
from nornwatt.core.models import Behaviour
from nornwatt.plugins._homeassistant import modes as modes_module
from nornwatt.plugins._homeassistant.modes import (
    ActuatorCache,
    Mode,
    ModeTable,
    control_when,
    parse_control_kind,
    unique_actuators,
)

B = Behaviour


class _Actuator:
    def __init__(self, log: list, entity_id: str, **options) -> None:
        self.entity_id, self.options, self._log = entity_id, options, log

    async def apply(self, value) -> None:
        self._log.append((self.entity_id, value))


@pytest.fixture
def writes(monkeypatch) -> list:
    """Actuators that record what is written instead of calling Home Assistant."""
    log: list = []

    def make(where, client, entity, **options) -> _Actuator:
        return _Actuator(log, entity, **options)

    monkeypatch.setattr(modes_module, "NumberActuator", make)
    monkeypatch.setattr(modes_module, "SelectActuator", make)
    return log


def _numbers(entry, cache):
    current = cache.number(entry["current"]) if entry.get("current") else None
    power = cache.number(entry["power"], tolerance=50.0) if entry.get("power") else None
    return current, power


def _parse(raw: dict, **kwargs) -> ModeTable:
    cache = ActuatorCache("device 'x'", None, tolerance=0.5)
    options = {"behaviours": ("charge", "hold", "self_consumption", "stop"),
               "unknown": "not a behaviour", "numbers": _numbers,
               "default_release": B.SELF_CONSUMPTION, **kwargs}
    return ModeTable.parse("device 'x'", raw, cache.select("select.mode"), cache, **options)


def test_control_when_one_and_several() -> None:
    assert control_when("modes") == {"control": "modes"}
    assert control_when("current", "power") == {"control": ("current", "power")}


def test_control_kind_errors_in_order() -> None:
    with pytest.raises(DeviceConfigError, match="must be a mapping with 'control: …'"):
        parse_control_kind("device 'x'", "number.x", ("number",))
    with pytest.raises(DeviceConfigError, match="control must be one of number, modes, got 'x'"):
        parse_control_kind("device 'x'", {"control": "x"}, ("number", "modes"))
    control, need = parse_control_kind("device 'x'", {"control": "modes", "mode": "select.m",
                                                      "empty": ""}, ("number", "modes"))
    assert control == "modes" and need("mode") == "select.m"
    for key in ("empty", "missing"):
        with pytest.raises(DeviceConfigError, match=f"control modes needs '{key}'"):
            need(key)


def test_cache_makes_one_actuator_per_entity(writes) -> None:
    cache = ActuatorCache("w", None, power=True, tolerance=25.0)
    first = cache.number("number.p")
    assert cache.number("number.p", tolerance=1.0) is first   # keeps the first one
    assert first.options == {"power": True, "tolerance": 25.0}
    assert cache.number("number.q", tolerance=1.0).options == {"power": True, "tolerance": 1.0}
    assert cache.select("select.m") is cache.select("select.m")
    assert unique_actuators([first, cache.select("select.m"), first]) == [first, cache.select("select.m")]


async def test_values_are_written_before_the_option(writes) -> None:
    table = _parse({"modes": {
        "charge": {"option": "Force", "power": "number.p",
                   "set": {"number.limit": 0, "select.source": "grid"}},
        "self_consumption": {"option": "Auto"},
    }})
    assert table.behaviours == {B.CHARGE, B.SELF_CONSUMPTION} and B.HOLD not in table
    await table.set(table.get(B.CHARGE), 1500.0)
    assert writes == [("number.p", 1500.0), ("number.limit", 0.0), ("select.source", "grid"),
                      ("select.mode", "Force")]
    writes.clear()
    await table.set(table.get(B.CHARGE), 0.0)   # 0 W is written (a hold in a charge mode)
    assert writes[0] == ("number.p", 0.0)
    assert [a.entity_id for a in table.actuators] == [
        "select.mode", "number.p", "number.limit", "select.source"]


async def test_release_sets_the_mode_without_a_power(writes) -> None:
    raw = {"modes": {"charge": {"option": "Force", "power": "number.p"},
                     "self_consumption": {"option": "Auto", "power": "number.p"}}}
    table = _parse(raw)   # the default release has a mode
    assert table.release_behaviour is B.SELF_CONSUMPTION
    await table.release()
    assert writes == [("select.mode", "Auto")]
    writes.clear()

    chosen = _parse({**raw, "release": "charge"})
    await chosen.release()
    assert writes == [("select.mode", "Force")]
    writes.clear()

    none = _parse({"modes": {"charge": {"option": "Force"}}})   # no mode for the default
    assert none.release_behaviour is None
    await none.release()
    assert writes == []


async def test_write_values_hook_replaces_the_default(writes) -> None:
    async def only_when_charging(mode: Mode, power_w: float) -> None:
        if power_w > 0 and mode.current is not None:
            await mode.current.apply(round(power_w / 690))

    table = _parse({"modes": {"charge": {"option": "Instant", "current": "number.a",
                                         "power": "number.p"}}},
                   write_values=only_when_charging)
    await table.set(table.get(B.CHARGE), 0.0)
    assert writes == [("select.mode", "Instant")]
    writes.clear()
    await table.set(table.get(B.CHARGE), 6900.0)
    assert writes == [("number.a", 10), ("select.mode", "Instant")]


def test_every_problem_is_reported_at_once(writes) -> None:
    with pytest.raises(DeviceConfigError) as exc:
        _parse({"release": "hold", "modes": {
            "turbo": {"option": "x"},                       # not a behaviour
            "stop": {"option": "x"},                        # has no mode
            "charge": {"power": "number.p"},                # no option
            "self_consumption": {"option": "Auto", "set": {"switch.x": 1, "number.n": "high"}},
        }}, without_mode=(B.STOP,))
    assert exc.value.errors == [
        "device 'x': modes.turbo: not a behaviour",
        "device 'x': modes.stop: needs 'option: <select option>'",
        "device 'x': modes.charge: needs 'option: <select option>'",
        "device 'x': modes.self_consumption.set: switch.x: needs a number or select entity "
        "with a number / option",
        "device 'x': modes.self_consumption.set: number.n: needs a number or select entity "
        "with a number / option",
        "device 'x': release 'hold' has no mode in 'modes'",
    ]
    for empty in ({}, {"modes": {}}, {"modes": ["charge"]}):
        with pytest.raises(DeviceConfigError, match="control modes needs 'modes:"):
            _parse(empty)
