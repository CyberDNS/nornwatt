"""
Shared pytest fixtures, and the two rules that keep the suite fast.

* **Slow tests run on demand.**  A test marked ``@pytest.mark.slow`` (and every
  browser test in ``tests/e2e``) is skipped unless pytest is given ``--slow``;
  the browser tests also run when the command names ``tests/e2e``.
  CI gives ``--slow``; a run while working on a change does not.
* **A time budget.**  Any other test fails when its setup or its call takes
  longer than the budget (``NORNWATT_TEST_BUDGET_S``, default 3 s; 0 turns it
  off), so a slow test is noticed when it is written.  Make it fast (limit
  values, a small horizon, no real waits) or, when it has to be slow, mark it.
  The budget is wall time and leaves room for a busy machine: a test should
  take well under a second, and none more than about 1.5 s on a quiet one.
  A test that passes but goes over the budget is run once more and fails only
  when it is over it again: a machine that does other work slows a test down
  now and then, a slow test is slow every time.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

_E2E = Path(__file__).parent / "e2e"
_BUDGET_S = float(os.environ.get("NORNWATT_TEST_BUDGET_S", "3.0"))


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--slow", action="store_true", default=False,
                     help="also run the slow tests (marked 'slow', and tests/e2e)")


def _asked_for_e2e(config: pytest.Config) -> bool:
    """True when the command line names the browser tests themselves."""
    for arg in config.args:
        path = Path(arg.split("::")[0]).resolve()
        if path == _E2E or _E2E in path.parents:
            return True
    return False


PLAYWRIGHT_VERSION = "1.65.3"  # the pin in pyproject.toml (dev extra)
_INSTALL = f"uv run --with playwright=={PLAYWRIGHT_VERSION} playwright install chromium"


def _browser_problem() -> str | None:
    """What keeps the browser tests from running, or None when they can."""
    try:
        from importlib.metadata import version

        found = version("playwright")
    except Exception:  # noqa: BLE001
        return f"Playwright is not installed (the project pins playwright=={PLAYWRIGHT_VERSION})"
    if found != PLAYWRIGHT_VERSION:
        return f"Playwright {found} is installed, the project pins {PLAYWRIGHT_VERSION}"
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            exe = Path(p.chromium.executable_path)
    except Exception as exc:  # noqa: BLE001
        return f"Playwright could not report its Chromium: {exc}"
    if not exe.exists():
        build = next((part for part in exe.parts if part.startswith("chromium")), str(exe))
        return f"Chromium ({build}, for Playwright {PLAYWRIGHT_VERSION}) is not installed at {exe}"
    return None


def pytest_collection(session: pytest.Session) -> None:
    """The browser tests were asked for by name: stop with one clear error
    when the browser is not there, instead of skipping every test."""
    config = session.config
    if _asked_for_e2e(config):
        problem = _browser_problem()
        if problem:
            raise pytest.UsageError(
                f"The browser tests (tests/e2e) cannot run: {problem}.\n"
                f"Install it once with: {_INSTALL}\n"
                "Moving to a newer Playwright is a deliberate change of the pin in "
                "pyproject.toml plus one browser install, outside a review run."
            )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    on_demand = pytest.mark.skip(reason="slow test: runs with --slow")
    slow = config.getoption("--slow")
    e2e = slow or _asked_for_e2e(config)
    no_browser = None
    if e2e and not _asked_for_e2e(config) and any(_E2E in i.path.parents for i in items):
        problem = _browser_problem()
        if problem:
            no_browser = pytest.mark.skip(reason=f"browser tests need a browser: {problem}; install: {_INSTALL}")
    for item in items:
        browser = _E2E in item.path.parents
        if browser:
            item.add_marker(pytest.mark.slow)
            if no_browser is not None:
                item.add_marker(no_browser)
        if item.get_closest_marker("slow") is not None and not (e2e if browser else slow):
            item.add_marker(on_demand)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):
    report = yield
    if (_BUDGET_S > 0 and report.when in ("setup", "call") and report.passed
            and report.duration > _BUDGET_S and item.get_closest_marker("slow") is None):
        report.outcome = "failed"
        report.over_budget = True
        report.longrepr = (
            f"{item.nodeid}: {report.when} took {report.duration:.1f} s, the budget is "
            f"{_BUDGET_S:g} s (NORNWATT_TEST_BUDGET_S), also when it was run a second time. "
            "Make the test fast (limit values, a small horizon, no real waits) or mark it "
            "@pytest.mark.slow: it then runs only with --slow."
        )
    return report


def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> bool:
    """Run *item*; when it only failed the time budget, run it once more
    (with fresh fixtures) and report that second run."""
    from _pytest.runner import runtestprotocol

    item.ihook.pytest_runtest_logstart(nodeid=item.nodeid, location=item.location)
    reports = runtestprotocol(item, nextitem=nextitem, log=False)
    if any(getattr(r, "over_budget", False) for r in reports):
        reports = runtestprotocol(item, nextitem=nextitem, log=False)
    for report in reports:
        item.ihook.pytest_runtest_logreport(report=report)
    item.ihook.pytest_runtest_logfinish(nodeid=item.nodeid, location=item.location)
    return True


@pytest.fixture
def tmp_db(tmp_path: Path) -> Path:
    return tmp_path / "test.db"


@pytest.fixture
def tmp_yaml(tmp_path: Path) -> Path:
    return tmp_path / "config.yaml"


def pytest_sessionstart(session: pytest.Session) -> None:
    """Import the application before the first test: every test's setup needs
    it (``_no_poll_warm_up``), and the import takes a second or more, which
    would otherwise count against the time budget of whichever test runs
    first."""
    import nornwatt.server  # noqa: F401


@pytest.fixture(autouse=True)
def _no_poll_warm_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """A started application does not wait for devices to connect before
    its first poll: no test has a device that connects late."""
    from nornwatt.server.app import history as server

    monkeypatch.setattr(server, "_POLL_WARM_UP_S", 0.0)


@pytest.fixture(autouse=True)
def _site_settings_reset():
    """Every test starts with the fallback regional settings (``core/regional``):
    an application a test started may have made other ones current."""
    from nornwatt.core import regional

    yield
    regional.use(regional.resolve(None))
