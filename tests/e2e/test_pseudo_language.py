"""Browser test: every text the frontend writes comes from its catalogue.

The real app (a meter, an observed battery, unreachable on purpose) runs the
built UI with the pseudo-language switched on (``?pseudo=1``), in which every
text of the catalogue is accented and bracketed (``⟦Šàvíñĝš~~⟧``).  On each
main page, no visible text may be plain English: what is left without the
pseudo marks must be data or text from the backend (anything an API answer
of the page contains), numbers or unit symbols.

Needs the built frontend, Playwright 1.65.3 and its Chromium; see
tests/conftest.py (one error when asked for, one skip under --slow).  See ``test_savings_ranges.py`` for how to run it locally.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

# The app-in-a-thread and browser fixtures of the first-start test.
from test_first_start import _app_in_thread, context_options  # noqa: F401

CONFIG = """\
tariffs:
  grid:
    type: flat_rate
    import_price_eur_per_kwh: 0.30
    default: true

devices:
  - id: grid_meter
    category: meter
    label: Grid meter
    type: tasmota
    host: 127.0.0.1:9
    profile: iskra_mt175
  - id: home_battery
    category: battery
    label: Home battery
    type: modbus
    profile: sma_sunny_boy_storage
    host: 127.0.0.1:9
    metered_by: grid_meter
    params:
      capacity_kwh: 7.4
      max_charge_kw: 3.0
      max_discharge_kw: 3.0
    control: observe

alerts:
  unavailable_after_min: 0.001
"""

PAGES = [
    "/", "/devices", "/devices/home_battery", "/batteries", "/heating", "/appliances", "/cars", "/calendar",
    "/savings", "/plan", "/learning", "/alerts", "/support",
    "/settings", "/settings/devices", "/settings/tariffs", "/settings/forecasts", "/settings/people",
    "/settings/calendars", "/settings/region", "/settings/connections", "/settings/alerts", "/settings/planning",
    "/settings/control", "/settings/server", "/settings/energy-dashboard",
    "/settings/comparison-profiles", "/settings/secrets", "/settings/file", "/settings/colours",
    "/settings/interface", "/settings/backup",
]

# Letters the pseudo-language accents: one of them plain means English text.
PLAIN = re.compile(r"[abcdeghiklnorstuwyzABCDEGHIKLNORSTUWYZ]")
# Unit symbols and names that are the same in every language.
SYMBOLS = re.compile(
    r"kWh/100\s?(km|mi)|MWh|kWh|kW|Wh|°C|°F|\bct\b|\bkm\b|\bmi\b|\bAM\b|\bPM\b|\bW\b|\bV\b|\bA\b|\bK\b|"
    r"Nornwatt|Home Assistant|GitHub|MQTT|config\.yaml",
)
# An entity id or a key of the configuration ("sensor.grid_power") is data.
ENTITY = re.compile(r"\b[a-z_]+\.[a-z0-9_]+\b")
# Plotly's own controls (the mode bar) are not the UI's text, nor is what the
# UI shows as code (keys and values of config.yaml, folder names).
SKIP = ".modebar, script, style, noscript, code, pre"

VISIBLE_TEXTS = """(skip) => {
  const out = []
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const el = n.parentElement
    const text = n.textContent.trim()
    if (!el || !text || el.closest(skip)) continue
    if (el.closest('svg') ? !el.getBoundingClientRect().width : !el.checkVisibility()) continue
    out.push(text)
  }
  for (const el of document.querySelectorAll('input[placeholder], textarea[placeholder]')) {
    if (el.checkVisibility() && el.placeholder.trim()) out.push(el.placeholder.trim())
  }
  return out
}"""


def _strings(value: object, out: set[str]) -> None:
    if isinstance(value, str):
        if value.strip():
            out.add(value.strip())
    elif isinstance(value, dict):
        for k, v in value.items():
            _strings(k, out)
            _strings(v, out)
    elif isinstance(value, list):
        for v in value:
            _strings(v, out)


def _untranslated(text: str, backend: list[str]) -> str | None:
    """What of *text* is plain English, or None when nothing is.  A part
    (between separators) passes when it is data or backend text: a string of
    an API answer, or a phrase taken out of one ("not responding" of "Grid
    meter not responding")."""
    if text in backend:
        return None
    rest = re.sub(r"⟦[^⟦⟧]*⟧", " , ", text)
    rest = re.sub(r"^[^⟦]*⟧|⟦.*$", " , ", rest)   # a message split by markup
    plain = []
    for part in re.split(r"[,;·|()\n]", rest):
        part = re.sub(r"^[^\w]+|[^\w]+$", "", part)   # "⚠ ", a closing "."
        bare = SYMBOLS.sub(" ", ENTITY.sub(" ", part))
        if not PLAIN.search(bare) or part in backend:
            continue
        if (" " in part or len(part) >= 8) and any(part in s for s in backend):
            continue
        plain.append(part)
    return " | ".join(plain) or None


@pytest.fixture
def pseudo_app(tmp_path: Path, monkeypatch) -> Iterator[str]:
    (tmp_path / "config.yaml").write_text(CONFIG)
    with _app_in_thread(tmp_path, monkeypatch) as base:
        yield base


def test_the_main_pages_show_no_text_outside_the_catalogue(pseudo_app, page) -> None:  # noqa: F811
    base = pseudo_app
    backend: set[str] = set()

    def collect(response) -> None:
        if "/api/" in response.url and "json" in (response.headers.get("content-type") or ""):
            try:
                _strings(response.json(), backend)
            except Exception:
                pass

    page.on("response", collect)
    page.goto(base + "/?pseudo=1#/")
    sync_api.expect(page.get_by_test_id("page-title")).to_contain_text("⟦", timeout=20_000)

    found: dict[str, list[str]] = {}
    for path in PAGES:
        page.goto(f"{base}/#{path}")
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(500)
        sync_api.expect(page.get_by_test_id("page-title")).not_to_have_text("", timeout=10_000)
        known = list(backend)
        texts = page.evaluate(VISIBLE_TEXTS, SKIP)
        plain = sorted({p for p in (_untranslated(t, known) for t in texts) if p})
        if plain:
            found[path] = plain
        assert "⟬" not in " ".join(texts), f"{path}: a text id is missing from the catalogue"

    assert found == {}, "\n".join(f"{p}: {v}" for p, v in found.items())
