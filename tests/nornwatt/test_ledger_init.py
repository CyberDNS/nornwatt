"""A new battery's planner ledger starts at the current import price, also
when that price was not available at start (server ``_init_ledger``)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from nornwatt.core.control.ledger import BatteryCostLedger
from nornwatt.server import Application


class _Tariff:
    def __init__(self) -> None:
        self.price: float | None = None  # None: fetching fails

    async def price_at(self, ts):
        if self.price is None:
            raise RuntimeError("no price yet")
        return self.price


class _Storage:
    def __init__(self, persisted: dict[str, tuple[float, float]] | None = None) -> None:
        self._persisted = persisted or {}

    async def load_ledger_state(self, device_id: str):
        return self._persisted.get(device_id)


def _app(tariff: _Tariff, storage: _Storage) -> Application:
    app = Application.__new__(Application)
    app._ledger = BatteryCostLedger()
    app._ledger_basis_pending = set()
    app._default_tariff = tariff
    app._storage = storage
    app._storage_constraints = [SimpleNamespace(device_id="bat", capacity_kwh=10.0)]
    return app


def _states(soc: float) -> dict:
    return {"bat": SimpleNamespace(soc_pct=soc)}


@pytest.mark.asyncio
async def test_new_ledger_waits_for_a_price_and_takes_it_at_the_next_plan() -> None:
    tariff = _Tariff()
    app = _app(tariff, _Storage())

    await app._init_ledger(_states(50.0))
    assert app._ledger.cost_basis("bat") == 0.0
    assert app._ledger_basis_pending == {"bat"}

    # Still no price at the next planning run: stays pending.
    await app._apply_pending_ledger_basis()
    assert app._ledger_basis_pending == {"bat"}
    assert app._ledger.all_cost_bases()["bat"] == 0.0

    # The planning run with a price sets it; the context takes all_cost_bases().
    tariff.price = 0.27
    await app._apply_pending_ledger_basis()
    assert app._ledger.all_cost_bases()["bat"] == pytest.approx(0.27)
    assert app._ledger.stored_energy("bat") == pytest.approx(5.0)
    assert app._ledger_basis_pending == set()

    # Only once: a later price does not move it.
    tariff.price = 0.40
    await app._apply_pending_ledger_basis()
    assert app._ledger.cost_basis("bat") == pytest.approx(0.27)


@pytest.mark.asyncio
async def test_new_ledger_with_a_price_at_start_is_not_pending() -> None:
    tariff = _Tariff()
    tariff.price = 0.22
    app = _app(tariff, _Storage())

    await app._init_ledger(_states(40.0))
    assert app._ledger.cost_basis("bat") == pytest.approx(0.22)
    assert app._ledger_basis_pending == set()


@pytest.mark.asyncio
async def test_persisted_ledger_is_not_touched() -> None:
    tariff = _Tariff()
    app = _app(tariff, _Storage({"bat": (0.18, 6.0)}))

    await app._init_ledger(_states(50.0))
    tariff.price = 0.30
    await app._apply_pending_ledger_basis()
    assert app._ledger.cost_basis("bat") == pytest.approx(0.18)
    assert app._ledger.stored_energy("bat") == pytest.approx(6.0)
    assert app._ledger_basis_pending == set()


@pytest.mark.asyncio
async def test_pending_ledger_that_charged_meanwhile_keeps_its_basis() -> None:
    tariff = _Tariff()
    app = _app(tariff, _Storage())

    await app._init_ledger(_states(0.0))
    app._ledger.initialise("bat", stored_energy_kwh=2.0, cost_basis_eur_per_kwh=0.12)
    tariff.price = 0.30
    await app._apply_pending_ledger_basis()
    assert app._ledger.cost_basis("bat") == pytest.approx(0.12)
    assert app._ledger_basis_pending == set()
