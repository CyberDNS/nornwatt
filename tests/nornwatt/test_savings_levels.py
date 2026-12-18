"""What each built-in level brought: the steps between neighbouring levels,
their cumulative settled saving and the money open per step
(core/savings_profiles.level_figures, /api/savings/levels, MCP)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.core.savings_profiles import Site, level_figures, level_steps

T0 = datetime(2026, 11, 16, 0, 0, tzinfo=UTC)
STEP = timedelta(minutes=15)
FULL = Site(pv="pv", batteries=["bat"], chargers={"wb": 1.4})
KEYS = ["without_pv_and_battery", "pv_only", "pv_battery",
        "pv_battery_cars_night", "pv_battery_cars_pv_surplus"]


def _row(i: int, saving: float, open_eur: float = 0.0) -> dict:
    held = {"bat": {"kind": "batteries", "open_eur": open_eur}} if open_eur else None
    return {"slot_start": T0 + i * STEP, "saving": saving, "uncontrolled_cost": 1.0 + saving,
            "real_cost": 1.0, "components": {}, "held": held}


def _since(keys=KEYS, at: datetime = T0) -> dict:
    return dict.fromkeys(keys, at)


def _sums_up(out: dict) -> None:
    """At every point the steps add up to the total (to the cent)."""
    for k, total in enumerate(out["total"]["saved"]):
        assert sum(s["saved"][k] for s in out["steps"]) == pytest.approx(total, abs=0.005)


def test_the_steps_add_up_to_the_saving_against_no_pv_and_battery() -> None:
    # Per slot the saving against each level, from No PV/battery up; the
    # night timer did worse than plug-in in the second slot.
    per_slot = {
        "without_pv_and_battery": [1.00, 1.20],
        "pv_only": [0.60, 0.70],
        "pv_battery": [0.30, 0.30],
        "pv_battery_cars_night": [0.20, 0.50],
        "pv_battery_cars_pv_surplus": [0.05, 0.10],
    }
    rows = {k: [_row(i, v) for i, v in enumerate(vs)] for k, vs in per_slot.items()}
    out = level_figures(FULL, rows, _since(), T0)
    assert [s["id"] for s in out["steps"]] == ["pv", "battery", "night_timer", "smart_wallbox", "nornwatt"]
    assert out["t"] == [T0.isoformat(), (T0 + STEP).isoformat(), (T0 + 2 * STEP).isoformat()]
    steps = {s["id"]: s["saved"] for s in out["steps"]}
    assert steps["pv"] == pytest.approx([0.0, 0.40, 0.90])
    assert steps["battery"] == pytest.approx([0.0, 0.30, 0.70])
    # A step that turns negative stays negative: never hidden or netted.
    assert steps["night_timer"] == pytest.approx([0.0, 0.10, -0.10])
    assert steps["smart_wallbox"] == pytest.approx([0.0, 0.15, 0.55])
    assert steps["nornwatt"] == pytest.approx([0.0, 0.05, 0.15])
    assert out["total"]["saved"] == pytest.approx([0.0, 1.00, 2.20])
    assert out["total"]["final"] == pytest.approx(2.20)
    assert out["total"]["against"] == "No PV/battery, cars charge at plug-in"
    _sums_up(out)
    night = next(s for s in out["steps"] if s["id"] == "night_timer")
    assert (night["from"], night["to"]) == ("PV + battery, cars charge at plug-in",
                                            "PV + battery, cars on a night timer")
    assert out["steps"][-1]["to"] == "the real house with Nornwatt"


def test_open_money_per_step_is_the_difference_and_adds_up_to_the_total_open() -> None:
    opened = {"without_pv_and_battery": 0.0, "pv_only": 0.0, "pv_battery": 0.40,
              "pv_battery_cars_night": 0.25, "pv_battery_cars_pv_surplus": -0.10}
    rows = {k: [_row(0, 0.1, 0.0), _row(1, 0.1, o)] for k, o in opened.items()}
    out = level_figures(FULL, rows, _since(), T0)
    steps = {s["id"]: s for s in out["steps"]}
    assert steps["battery"]["open"] == pytest.approx(-0.40)
    assert steps["night_timer"]["open"] == pytest.approx(0.15)
    assert steps["smart_wallbox"]["open"] == pytest.approx(0.35)
    assert steps["nornwatt"]["open"] == pytest.approx(-0.10)
    assert sum(s["open"] for s in out["steps"]) == pytest.approx(out["total"]["open"])
    # Open money is never part of a step: every level booked the same.
    assert all(s["final"] == pytest.approx(0.0) for s in out["steps"][:-1])


def test_the_figures_start_where_every_level_has_data() -> None:
    rows = {k: [_row(i, 0.1) for i in range(4)] for k in KEYS}
    since = _since() | {"pv_battery_cars_night": T0 + 2 * STEP}
    out = level_figures(FULL, rows, since, T0)
    assert out["start"] == (T0 + 2 * STEP).isoformat() == out["since"]
    assert out["window_start"] == T0.isoformat()
    assert out["t"][0] == out["start"] and len(out["t"]) == 3
    # The window starting after every level's first slot: the window's start.
    assert level_figures(FULL, rows, since, T0 + 3 * STEP)["start"] == (T0 + 3 * STEP).isoformat()
    # Just before: still the newest level's first slot.
    assert level_figures(FULL, rows, since, T0 + STEP)["start"] == (T0 + 2 * STEP).isoformat()


def test_no_figures_without_data_or_while_a_level_is_recomputed() -> None:
    rows = {k: [_row(0, 0.1)] for k in KEYS}
    empty = level_figures(FULL, rows, _since() | {"pv_only": None}, T0)
    assert empty["since"] is None and empty["t"] == [] and empty["total"]["final"] is None
    pending = level_figures(FULL, rows, _since(), T0, pending=["pv_battery"])
    assert pending["pending"] == ["PV + battery, cars charge at plug-in"]
    assert pending["t"] == [] and all(s["saved"] == [] and s["open"] is None for s in pending["steps"])


def test_hourly_keeps_the_last_slot_of_each_hour() -> None:
    rows = {k: [_row(i, 0.1) for i in range(6)] for k in KEYS}
    out = level_figures(FULL, rows, _since(), T0, hourly=True)
    assert out["step_minutes"] == 60
    assert out["t"] == [T0.isoformat(), (T0 + 4 * STEP).isoformat(), (T0 + 6 * STEP).isoformat()]
    assert out["total"]["saved"] == pytest.approx([0.0, 0.4, 0.6])


def test_a_slot_one_level_lacks_carries_its_figure() -> None:
    rows = {k: [_row(i, 0.1) for i in range(3)] for k in KEYS}
    rows["pv_only"] = [_row(0, 0.1), _row(2, 0.1)]
    out = level_figures(FULL, rows, _since(), T0)
    pv = next(s for s in out["steps"] if s["id"] == "pv")
    assert pv["saved"] == pytest.approx([0.0, 0.0, 0.1, 0.1])
    _sums_up(out)


def test_levels_a_site_lacks_merge_into_the_next_step() -> None:
    def ids(site: Site) -> list[tuple[str, str, str]]:
        return [(s.id, s.label, s.lower.key) for s in level_steps(site)]

    # No battery: "PV + battery" is "PV only"; the night timer step starts there.
    no_bat = level_steps(Site(pv="pv", chargers={"wb": 1.4}))
    assert [s.id for s in no_bat] == ["pv", "night_timer", "smart_wallbox", "nornwatt"]
    assert [x.key for x in no_bat[1].same] == ["pv_battery"] and not no_bat[1].folded
    # No charger: no charger steps; Nornwatt from "PV + battery" on.
    assert ids(Site(pv="pv", batteries=["bat"])) == [
        ("pv", "PV", "without_pv_and_battery"), ("battery", "Battery", "pv_only"),
        ("nornwatt", "Nornwatt", "pv_battery")]
    # No PV: no PV step; the charger levels are other houses, left out all
    # the same, so what they would bring is in the Nornwatt step, which says so.
    no_pv = level_steps(Site(batteries=["bat"], chargers={"wb": 1.4}))
    assert [(s.id, s.label) for s in no_pv] == [
        ("battery", "Battery"), ("nornwatt", "Nornwatt (incl. night timer, smart wallbox)")]
    assert [x.key for x in no_pv[0].same] == ["pv_only"]
    # Nothing at all: one step, the real house against No PV/battery.
    assert [s.id for s in level_steps(Site())] == ["nornwatt"]
    # The figures follow the same steps, and still add up.
    site = Site(batteries=["bat"], chargers={"wb": 1.4})
    keys = ["without_pv_and_battery", "pv_battery"]
    rows = {"without_pv_and_battery": [_row(0, 0.5)], "pv_battery": [_row(0, 0.2)]}
    out = level_figures(site, rows, _since(keys), T0)
    assert [s["final"] for s in out["steps"]] == pytest.approx([0.3, 0.2])
    assert out["steps"][-1]["folded"] == ["PV + battery, cars on a night timer",
                                          "PV + battery, cars on a smart wallbox"]
    assert out["steps"][-1]["from"] == "PV + battery, cars charge at plug-in"
    _sums_up(out)


# ── Server: the endpoint and the MCP tool ────────────────────────────────────


async def test_api_and_mcp_give_the_same_steps(tmp_path) -> None:
    import httpx
    from test_savings_profiles import _app
    from test_savings_profiles import _row as _slot

    from nornwatt.core.savings import BASELINE_VERSION

    app = await _app(tmp_path)
    try:
        await app._setup_profiles()
        for tracker in app._profile_trackers.values():
            tracker.state.baseline = BASELINE_VERSION
        ids = {p.key: pid for pid, p in app._profiles.items() if p.key}
        now = datetime.now(UTC)
        start = now - timedelta(minutes=now.minute % 15, seconds=now.second,
                                microseconds=now.microsecond)
        for key, saving in (("without_pv_and_battery", 0.9), ("pv_only", 0.5), ("pv_battery", 0.2)):
            await app._storage.save_savings_slot(_slot(start, saving), profile=ids[key])
        api = app._build_api()
        transport = httpx.ASGITransport(app=api, client=("127.0.0.1", 1))
        async with api.router.lifespan_context(api), httpx.AsyncClient(
                transport=transport, base_url="http://ea") as c:
            listed = (await c.get("/api/savings/profiles")).json()["profiles"]
            # "PV + battery" is the same house as user profile 1 here: not
            # listed, but still a level of its own.
            assert "pv_battery" not in [p["key"] for p in listed]
            body = (await c.get("/api/savings/levels", params={"days": 1})).json()
            assert [s["id"] for s in body["steps"]] == ["pv", "battery", "nornwatt"]
            assert [s["final"] for s in body["steps"]] == pytest.approx([0.4, 0.3, 0.2])
            assert body["total"]["final"] == pytest.approx(0.9)
            assert body["start"] == start.isoformat() and body["pending"] == []

            headers = {"Accept": "application/json, text/event-stream"}

            async def rpc(method: str, params: dict) -> dict:
                r = await c.post("/mcp", headers=headers, json={
                    "jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                assert r.status_code == 200, r.text
                return r.json()["result"]

            await rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "test", "version": "0"}})
            result = await rpc("tools/call", {"name": "get_savings_levels", "arguments": {"days": 1}})
            data = result.get("structuredContent") or json.loads(result["content"][0]["text"])
            assert {k: v for k, v in data.items() if k != "now"} == {
                k: v for k, v in body.items() if k != "now"}
    finally:
        await app._storage.stop()
