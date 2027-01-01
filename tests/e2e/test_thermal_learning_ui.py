"""Browser test: a thermal device whose drift depends on its value (the
"equilibrium" form of core/learning/thermal_model) shows what it drifts towards and
how fast on its Learning panel.  Status and learned data are mocked; the
rest is the real app.

Needs the built frontend, Playwright 1.65.3 and its Chromium; see
tests/conftest.py (one error when asked for, one skip under --slow).  ``NORNWATT_SHOTS=<dir>`` also saves screenshots there.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_first_start import _app_in_thread, context_options  # noqa: F401
from test_on_power_ui import CONFIG, _dev

T0 = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
A, EQ, GAIN = 0.044, 23.35, -0.54


def _series() -> list[dict]:
    """Two days of a thermostat between 18 and 20.5 °C on the model."""
    out, v, on = [], 19.0, False
    for k in range(192):
        on = v >= 20.5 or (on and v > 18.0)
        v += 0.25 * (A * (EQ - v) + (GAIN if on else 0.0))
        t = T0 + timedelta(minutes=15 * (k + 1))
        out.append({"t": t.isoformat(), "value": round(v / 0.0625) * 0.0625, "model": round(v, 4),
                    "on": {"cool": 1.0 if on else 0.0}, "ambient": None})
    return out


def _drift(v: float) -> float:
    return A * (EQ - v)


LEARNED = {
    "id": "thermal:cooler", "kind": "thermal", "category": "thermal", "device_id": "cooler",
    "label": "Cooler", "unit": "°C", "direction": "reduces",
    "bottom_threshold": 18.0, "top_threshold": 20.5, "status": "learned", "last_error": None,
    "entities": {"value": "sensor.cooler_temperature", "modes": {"cool": "switch.cooler_plug"},
                 "ambient": None, "ambient_forecast": None},
    "model": {
        "offset": 0.0, "gains": {"cool": GAIN}, "a": A, "form": "equilibrium", "equilibrium": EQ,
        "source": "learned", "fitted_at": "2026-12-19T12:00:00+00:00", "windows": 941,
        "off_windows": 553, "on_windows": {"cool": 388}, "rmse": 0.11, "horizon_error": 0.12,
        "horizon_h": 2.0, "ambient_mean": None, "outliers": 22,
        "dead_time_h": {"cool": 11 / 60}, "coast_h": {"cool": 7 / 60}, "starts": {"cool": 71},
        "start_loss_reason": None,
    },
    "rates": {
        "drift_per_h": _drift(19.25), "running_per_h": {"cool": _drift(19.25) + GAIN},
        "reference_value": 19.25, "reference_ambient": None,
        "equilibrium": EQ, "relax_per_h": A,
        "drift_at": [{"value": v, "drift_per_h": _drift(v)} for v in (18.0, 19.25, 20.5)],
    },
    "start_loss": {"learned": True, "reason": None, "modes": {"cool": {
        "minutes": 4.0, "kwh": 0.0125, "dead_time_min": 11.0, "coast_min": 7.0, "starts": 71}}},
    "configured": {"drift_per_h": 0.185, "running_per_h": {"cool": -0.417}},
    "series": _series(),
}


def _mock(pg) -> None:
    def status(route) -> None:
        resp = route.fetch()
        data = resp.json()
        mine = ("cooler", "cooler_plug")
        data["devices"] = [d for d in data.get("devices", []) if d["device_id"] not in mine] + [
            _dev("cooler", "thermal_load", "Cooler", controlled_by="cooler_plug",
                 control_targets=["cooler"]),
            _dev("cooler_plug", "switch", "Cooler plug", controls=["cooler"]),
        ]
        route.fulfill(response=resp, json=data)

    def learned(route) -> None:
        url = route.request.url
        route.fulfill(json=[LEARNED] if "cooler" in url or "summary" in url else [])

    pg.route("**/api/stream*", lambda r: r.abort())
    pg.route("**/api/status", status)
    pg.route("**/api/learned*", learned)


SHOTS = Path(os.environ["NORNWATT_SHOTS"]) if os.environ.get("NORNWATT_SHOTS") else None


def test_the_drift_towards_an_equilibrium_is_shown(tmp_path: Path, monkeypatch, page) -> None:  # noqa: F811
    expect = sync_api.expect
    (tmp_path / "config.yaml").write_text(CONFIG)
    with _app_in_thread(tmp_path, monkeypatch) as base:
        _mock(page)
        page.set_viewport_size({"width": 1280, "height": 1400})
        page.goto(base + "/#/devices/cooler")
        panel = page.locator("#learned")
        panel.get_by_test_id("details-toggle").click(timeout=20_000)   # what was learned is behind Details
        expect(panel).to_contain_text("Idle (drift) at 19.25 °C", timeout=20_000)
        equilibrium = panel.get_by_test_id("thermal-equilibrium")
        expect(equilibrium).to_contain_text("23.4 °C")
        expect(equilibrium).to_contain_text("+0.235 °C/h at 18.00 °C")
        expect(panel.get_by_test_id("thermal-relax-rate")).to_contain_text("4.4 %/h")
        expect(panel.get_by_test_id("thermal-relax-rate")).to_contain_text("time constant 23 h")
        page.wait_for_timeout(500)
        if SHOTS is not None:
            panel.screenshot(path=str(SHOTS / "thermal-learning.png"))
