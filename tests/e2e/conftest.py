"""Shared setup of the browser tests.

* One Chromium for the whole run (``browser``); each test gets a context of
  its own (``open_page``, ``page``), so cookies, local storage and open pages
  never reach the next test.  Starting Chromium for every test was most of
  the suite's time.
* ``page``: a page of 1300 × 950 px with the errors it raised in
  ``page.errors``.  A module that needs other context options (a viewport,
  downloads) overrides ``context_options``; a phone or a second page comes
  from ``open_page``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

# Playwright's default of 5 s for an ``expect`` is too short on a busy machine
# (a review run next to other work): the page is right, only later.  A wrong
# page still fails, after 20 s.
_EXPECT_TIMEOUT_MS = 20_000


@pytest.fixture(autouse=True, scope="session")
def _expect_timeout() -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    sync_api.expect.set_options(timeout=_EXPECT_TIMEOUT_MS)


class _Chromium:
    """The one Chromium of the run, started by the first browser test.

    Playwright's sync API keeps an event loop running in the test's thread
    while it is open, which stops every ``asyncio.run`` and async test there.
    So it is closed as soon as the browser tests are over (see
    ``pytest_runtest_teardown``), not at the end of the session: a run with
    ``--slow`` goes on with the other tests after ``tests/e2e``.
    """

    playwright = None
    browser = None

    @classmethod
    def get(cls):
        if cls.browser is None:
            sync_api = pytest.importorskip("playwright.sync_api")
            cls.playwright = sync_api.sync_playwright().start()
            try:
                cls.browser = cls.playwright.chromium.launch()
            except Exception as exc:  # noqa: BLE001 — no browser installed
                cls.close()
                pytest.skip(f"Chromium not available: {exc}")
        return cls.browser

    @classmethod
    def close(cls) -> None:
        if cls.browser is not None:
            cls.browser.close()
            cls.browser = None
        if cls.playwright is not None:
            cls.playwright.stop()
            cls.playwright = None


_HERE = Path(__file__).parent


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None):
    """After the test's own teardown: close Chromium when no browser test follows."""
    try:
        return (yield)
    finally:
        if nextitem is None or _HERE not in nextitem.path.parents:
            _Chromium.close()


@pytest.fixture
def browser() -> object:
    """Chromium, started once for all the browser tests of the run."""
    return _Chromium.get()


@pytest.fixture
def open_page(browser) -> Iterator[Callable[..., object]]:
    """Opens a page in a new context with the given options (those of
    ``Browser.new_context``); every context is closed after the test."""
    contexts: list = []

    def open_(**options) -> object:
        context = browser.new_context(**options)
        contexts.append(context)
        pg = context.new_page()
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.errors = errors
        return pg

    yield open_
    for context in contexts:
        context.close()


@pytest.fixture
def context_options() -> dict:
    """The options of the ``page`` fixture's context; a module overrides it."""
    return {"viewport": {"width": 1300, "height": 950}}


@pytest.fixture
def page(open_page, context_options) -> object:
    return open_page(**context_options)
