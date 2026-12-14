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


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    on_demand = pytest.mark.skip(reason="slow test: runs with --slow")
    slow = config.getoption("--slow")
    e2e = slow or _asked_for_e2e(config)
    for item in items:
        browser = _E2E in item.path.parents
        if browser:
            item.add_marker(pytest.mark.slow)
        if item.get_closest_marker("slow") is not None and not (e2e if browser else slow):
            item.add_marker(on_demand)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):
    report = yield
    if (_BUDGET_S > 0 and report.when in ("setup", "call") and report.passed
            and report.duration > _BUDGET_S and item.get_closest_marker("slow") is None):
        report.outcome = "failed"
        report.longrepr = (
            f"{item.nodeid}: {report.when} took {report.duration:.1f} s, the budget is "
            f"{_BUDGET_S:g} s (NORNWATT_TEST_BUDGET_S). Make the test fast (limit values, a "
            "small horizon, no real waits) or mark it @pytest.mark.slow: it then runs only "
            "with --slow."
        )
    return report


@pytest.fixture
def tmp_db(tmp_path: Path) -> Path:
    return tmp_path / "test.db"


@pytest.fixture
def tmp_yaml(tmp_path: Path) -> Path:
    return tmp_path / "config.yaml"


@pytest.fixture(autouse=True)
def _no_poll_warm_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """A started application does not wait for devices to connect before
    its first poll: no test has a device that connects late."""
    from nornwatt import server

    monkeypatch.setattr(server, "_POLL_WARM_UP_S", 0.0)
