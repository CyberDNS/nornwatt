"""Shared setup of the browser tests."""

from __future__ import annotations

import pytest

# Playwright's default of 5 s for an ``expect`` is too short on a busy machine
# (a review run next to other work): the page is right, only later.  A wrong
# page still fails, after 20 s.
_EXPECT_TIMEOUT_MS = 20_000


@pytest.fixture(autouse=True, scope="session")
def _expect_timeout() -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    sync_api.expect.set_options(timeout=_EXPECT_TIMEOUT_MS)
