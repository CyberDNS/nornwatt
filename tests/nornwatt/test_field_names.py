"""The API and the MCP tools serve currency-neutral field names.

* the internal ``…_eur…`` names are renamed on the way out, data recorded
  before included; ids and names not listed stay as they are;
* the API states the installation's currency, and no answer carries a name
  with the ``eur`` token;
* recorded plan inputs read the same in both forms (the replay).
"""

from __future__ import annotations

import re
import socket
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from nornwatt.core.field_names import OUTWARD, internal, neutral, neutral_name
from nornwatt.core.models import EnergyPlan
from nornwatt.replay.inputs import compress


def test_the_token_is_dropped_and_clashes_are_named_apart() -> None:
    assert neutral_name("price_eur_per_kwh") == "price_per_kwh"
    assert neutral_name("cost_eur") == "cost"
    assert neutral_name("pv_opportunity_price_eur_per_kwh_effective") == (
        "pv_opportunity_price_per_kwh_effective")
    # Next to ``gap`` / ``time_limit_gap`` (relative) in the same object.
    assert neutral_name("gap_eur") == "gap_abs"
    assert neutral_name("time_limit_gap_eur") == "time_limit_gap_abs"
    assert neutral_name("eur_per_kw_month") == "price_per_kw_month"
    assert all("eur" not in re.split(r"_", out) for out in OUTWARD.values())


def test_nested_names_are_renamed_and_ids_are_not() -> None:
    data = {"held": {"eur_meter": {"cost_eur": 1.5, "open_eur": -0.2, "kwh": 2.0}},
            "slots": [{"price_eur_per_kwh": 0.3, "t": "x"}], "europe": 1}
    assert neutral(data) == {"held": {"eur_meter": {"cost": 1.5, "open": -0.2, "kwh": 2.0}},
                             "slots": [{"price_per_kwh": 0.3, "t": "x"}], "europe": 1}


def test_data_without_a_name_to_rename_is_not_copied() -> None:
    data = {"a": [{"kwh": 1.0}], "b": {"c": None}}
    assert neutral(data) is data


def test_both_names_in_one_object_keep_both_values() -> None:
    assert neutral({"cost": 1.0, "cost_eur": 2.0}) == {"cost": 1.0, "cost_eur": 2.0}


def test_recorded_inputs_read_the_same_in_both_forms() -> None:
    recorded = {"tariffs": {"grid": {"price": {"24:00": [
        {"timestamp": "2026-12-22T00:00:00Z", "price_eur_per_kwh": 0.3}]}}},
        "storage_constraints": [{"trade_margin_eur_per_kwh": 0.02, "purchase_price_eur": 5000,
                                 "value": 1.0}]}
    served = neutral(recorded)
    assert "price_per_kwh" in served["tariffs"]["grid"]["price"]["24:00"][0]
    assert internal(served) == recorded
    assert internal(recorded) == recorded


# ── The API of a Swedish installation ───────────────────────────────────────

CONFIG = """\
regional:
  currency: SEK
tariffs:
  grid:
    type: time_of_use
    periods:
      - name: night
        price_per_kwh: 0.9
        windows:
          - { from: "22:00", to: "06:00" }
      - name: day
        price_per_kwh: 1.6
        default: true

devices:
  - id: grid_meter
    category: meter
    type: tasmota
    host: 127.0.0.1:9
    profile: iskra_mt175
    import_tariff: grid
  - id: home_battery
    category: battery
    type: modbus
    profile: sma_sunny_boy_storage
    host: 127.0.0.1:9
    metered_by: grid_meter
    params:
      capacity_kwh: 7.4
      max_charge_kw: 3.0
      max_discharge_kw: 3.0
"""

_EUR = re.compile(r"(^|_)eur(_|$)")


def _eur_names(data: Any, path: str = "") -> list[str]:
    if isinstance(data, dict):
        out = [f"{path}.{k}" for k in data if isinstance(k, str) and _EUR.search(k)]
        for k, v in data.items():
            out += _eur_names(v, f"{path}.{k}")
        return out
    if isinstance(data, list):
        return [n for v in data for n in _eur_names(v, path + "[]")]
    return []


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
async def running(tmp_path: Path, monkeypatch) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    from nornwatt.server import Application

    config = tmp_path / "config.yaml"
    config.write_text(CONFIG)
    monkeypatch.setenv("NORNWATT_PORT", str(_free_port()))
    monkeypatch.setenv("NORNWATT_DRY_RUN", "1")
    app = Application(config_path=config, db_path=tmp_path / "data" / "history.db")
    await app.start()
    transport = httpx.ASGITransport(app=app._api, client=("127.0.0.1", 1))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield app, client
    finally:
        await app.stop()


async def test_the_api_names_the_currency_and_no_field_says_eur(running) -> None:
    _app, client = running
    for path in ("/api/status", "/api/config", "/api/config/schema"):
        body = (await client.get(path)).json()
        assert body["currency"] == "SEK", path
    for path in ("/api/status", "/api/config", "/api/ledger", "/api/savings", "/api/plan",
                 "/api/savings/profiles", "/api/alerts", "/api/regional"):
        response = await client.get(path)
        if response.status_code == 200:
            assert _eur_names(response.json()) == [], path


async def test_inputs_recorded_before_are_served_with_the_new_names(running) -> None:
    app, client = running
    # Within the snapshots' retention.
    at = (datetime.now(UTC) - timedelta(hours=1)).replace(microsecond=0)
    old = {"format_version": 1, "context": {"tariffs": {"grid": {"price": {"24:00": [
        {"timestamp": at.isoformat(), "price_eur_per_kwh": 0.3}]}}}}, "site": {}}
    await app._storage.save_plan_snapshot(EnergyPlan(created_at=at), inputs=compress(old))
    body = (await client.get("/api/plan/snapshot/inputs", params={"at": at.isoformat()})).json()
    point = body["context"]["tariffs"]["grid"]["price"]["24:00"][0]
    assert point == {"timestamp": at.isoformat(), "price_per_kwh": 0.3}
