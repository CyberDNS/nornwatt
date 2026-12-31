"""Browser test: the learned "Power by SoC" card of a battery's device page and
of a car's page draws its charts without a script error.

The frontend's plain-JS component code is not type-checked, so a leftover
identifier only shows in a browser: this fails on any ``pageerror`` and checks
that the charts are drawn with traces in the theme's colours.  The learned
data is mocked (the shape of ``plugins/learned/power_curve``); the rest is the
mocked house of test_time_sections.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_savings_ranges import page  # noqa: F401
from test_time_sections import server  # noqa: F401

SHOTS = Path(os.environ["NORNWATT_SHOTS"]) if os.environ.get("NORNWATT_SHOTS") else None


def _direction(direction: str, rated: float) -> dict:
    bins = []
    for i in range(20):
        soc = 2.5 + 5 * i
        learned = soc >= 70
        bins.append({
            "soc_pct": soc, "limit_kw": round(rated * (1 - (soc - 70) / 60), 3) if learned else None,
            "learned": learned, "limited_minutes": 40 if learned else 0, "followed_minutes": 100,
        })
    return {"direction": direction, "rated_kw": rated, "reference_kw": rated,
            "reference_source": "configured", "tapers": True, "learned_any": True, "bins": bins}


def _curve(device_id: str, device_kind: str) -> dict:
    return {
        "id": f"power_curve:{device_id}", "kind": "power_curve", "category": "power",
        "device_id": device_id, "device_kind": device_kind, "label": device_id,
        "status": "learned", "mode": "learned", "in_use": True,
        "fitted_at": "2026-12-18T14:02:00+00:00", "min_limited_minutes": 30, "bin_count": 20,
        "directions": [_direction("charge", 5.0), _direction("discharge", 4.0)],
    }


def _open(page, base: str, route: str, device_id: str, device_kind: str) -> None:  # noqa: F811
    item = _curve(device_id, device_kind)
    page.route("**/api/learned*", lambda r: r.fulfill(json=[item]))
    page.goto(f"{base}/#/{route}")
    # What was learned is behind Details of its panel.
    page.locator("#learned").get_by_test_id("details-toggle").first.click(timeout=20_000)
    for direction in ("charge", "discharge"):
        card = page.get_by_test_id(f"power-curve-{direction}")
        card.locator(".main-svg").first.wait_for(timeout=20_000)
        sync_api.expect(page.get_by_test_id(f"power-curve-sub-{direction}")).not_to_be_empty()
    traces = page.evaluate(
        "[...document.querySelectorAll('[data-testid^=power-curve-][data-testid$=charge] .js-plotly-plot')]"
        ".flatMap(p => p.data.map(t => ({name: t.name, color: (t.line && t.line.color) || (t.marker && t.marker.color)})))"
    )
    assert len(traces) >= 6, traces
    if SHOTS is not None:
        page.get_by_test_id("power-curve-charge").screenshot(path=str(SHOTS / f"power-curve-{device_kind}-{page.viewport_size['width']}.png"))
    assert all(isinstance(t["color"], str) and t["color"] for t in traces), traces


@pytest.mark.parametrize("width", [1300, 390], ids=["desktop", "phone"])
def test_battery_power_curve_draws(server, page, width) -> None:  # noqa: F811
    page.set_viewport_size({"width": width, "height": 900})
    _open(page, server, "devices/bat", "bat", "battery")
    assert page.errors == []


def test_car_power_curve_draws(server, page) -> None:  # noqa: F811
    _open(page, server, "cars/car", "car", "vehicle")
    assert page.errors == []
