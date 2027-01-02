"""Browser test: the simple view of Home — its two parts, Savings and the
next 24 hours, without an answer line above them or a "Details" fold below.

Needs the built frontend, Playwright 1.65.3 and its Chromium; see
tests/conftest.py (one error when asked for, one skip under --slow).  See ``test_savings_ranges.py`` for how to run it locally.
"""

from __future__ import annotations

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
    type: tasmota
    host: 127.0.0.1:9
    profile: iskra_mt175
"""

@pytest.fixture
def app(tmp_path: Path, monkeypatch) -> Iterator[str]:
    (tmp_path / "config.yaml").write_text(CONFIG)
    with _app_in_thread(tmp_path, monkeypatch) as base:
        yield base


def test_home_has_no_answer_line_and_no_details(app, page) -> None:  # noqa: F811
    """Home is two parts, Savings and the next 24 hours: no answer line above
    them and no Details fold below."""
    expect = sync_api.expect
    page.goto(app + "/")
    expect(page.get_by_test_id("day-picture")).to_be_visible(timeout=15_000)
    expect(page.get_by_test_id("home-savings")).to_be_visible()
    expect(page.get_by_test_id("answer-line")).to_have_count(0)
    expect(page.get_by_role("button", name="Details", exact=True)).to_have_count(0)
