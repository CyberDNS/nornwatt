"""Support bundles: contents, sections, anonymisation, encryption, log buffer."""

from __future__ import annotations

import gzip
import io
import json
import logging
import zipfile
from datetime import UTC, datetime, timedelta

from nornwatt.support import age
from nornwatt.support.anonymise import Anonymiser
from nornwatt.support.bundle import (
    SECTION_IDS,
    BundleRequest,
    DeviceInfo,
    SystemInfo,
    build_zip,
    collect,
    decrypt_bundle,
    encrypt_bundle,
)
from nornwatt.support.logbuffer import LogBuffer

START = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
END = START + timedelta(hours=2)

SYSTEM = SystemInfo(
    version={"version": "0.2.1-dev.20261130", "release": "0.2.0", "channel": "dev", "commit": "abc1234"},
    install_type="addon", python="3.14.0", platform="linux x86_64", ha_version="2026.11.3",
    configuration={"state": "running", "problems": [],
                   "homeassistant": {"source": "config", "label": "http://192.168.2.5:8123"}},
)
DEVICES = [
    DeviceInfo(id="bat", category="battery", type="sma", capabilities=["power_w", "soc_pct"],
               control="active"),
    DeviceInfo(id="banzert", category="vehicle", type="homeassistant_vehicle",
               capabilities=["soc_pct"]),
]
CONFIG = {
    "devices": [
        {"id": "bat", "category": "battery", "type": "sma", "host": "192.168.3.10"},
        {"id": "banzert", "category": "vehicle", "label": "Banzert",
         "capabilities": {"soc_pct": {"entity": "sensor.banzert_soc"}}},
    ],
    "tariffs": {"t": {"type": "tibber", "token": "!secret tibber_token"}},
}


class FakeApi:
    """The app's REST API as the bundle reads it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict | None]] = []

    async def __call__(self, path: str, params: dict | None):
        self.calls.append((path, params))
        if path == "/api/status":
            return {"devices": [{"device_id": "banzert", "soc_pct": 63.0}],
                    "ha": "http://192.168.2.5:8123"}
        if path == "/api/debug/plan_inputs":
            return {"horizon_hours": 24}
        if path == "/api/plan/snapshots":
            return {"snapshots": [
                {"created_at": (START + timedelta(minutes=15 * i)).isoformat(), "day_ahead": False}
                for i in range(1, 8)
            ]}
        if path == "/api/plan/snapshot":
            if "day_ahead_date" in params:
                return {"created_at": "2026-11-29T22:50:00+00:00", "flows": [
                    {"timestep": START.isoformat(), "import_price": 0.28, "export_price": 0.08,
                     "pv_kw": 1.5},
                ]}
            return {"created_at": params["at"], "intents": [
                {"device_id": "banzert", "reason": "charge for the 07:00 target"}]}
        if path == "/api/plan/snapshot/inputs":
            return {"format_version": 1, "site": {"grid_meter_id": "grid"},
                    "context": {"device_states": {"banzert": {"device_id": "banzert", "soc_pct": 63.0}},
                                "now": params["at"]}}
        if path == "/api/execution":
            return {"slots": [{"device_id": "bat", "setpoint_w": 1200}]}
        if path == "/api/savings/slots":
            return {"slots": [{"slot_start": START.isoformat(), "saving": 0.12,
                               "held": {"banzert": {"kind": "car", "kwh": 2.0}}}]}
        if path == "/api/savings/timeline":
            assert 1 <= int(params["days"]) <= 366
            return {"t": [START.isoformat()], "saved": [0.0], "lanes": []}
        if path == "/api/savings/bridge":
            assert params["start"] == START.isoformat()
            return {"all_time": {"saving": 1.0, "bill_difference": -0.5, "held_change": 0.25,
                                 "wear_difference": -0.1, "residual": 1.35}}
        if path == "/api/history":
            assert params["device_ids"] == "bat,banzert"
            return {"measurements": {
                "bat": [{"t": (START + timedelta(minutes=5)).isoformat(), "power_w": 800.0,
                         "soc_pct": 50.0}],
                "banzert": [{"t": START.isoformat(), "power_w": None, "soc_pct": 63.0}],
            }, "derived": [], "ledger": {"bat": [
                {"t": (START + timedelta(seconds=s)).isoformat(), "cost_basis": s}
                for s in (0, 5, 299, 300, 310)]}}
        return None


def _logs() -> LogBuffer:
    buf = LogBuffer()
    logger = logging.getLogger("nornwatt.test_support_bundle")
    logger.propagate = False
    logger.addHandler(buf)
    logger.setLevel(logging.DEBUG)
    try:
        logger.info("Banzert plugged in, token=abc123def456")
        logger.debug("detail")
    finally:
        logger.removeHandler(buf)
    return buf


async def _collect(request: BundleRequest, api: FakeApi | None = None) -> dict[str, bytes]:
    a = Anonymiser()
    a.add_secret("tibber-token-value")
    a.learn_config(CONFIG)
    lines = [ln for ln in _logs().lines(START - timedelta(days=9999), END + timedelta(days=9999),
                                        request.log_level)]
    return await collect(request, api or FakeApi(), a, system=SYSTEM, devices=DEVICES,
                         config=CONFIG, log_lines=lines)


async def test_full_bundle_has_every_section_anonymised() -> None:
    files = await _collect(BundleRequest(START, END, report={"what_happened": "Banzert did not charge"}))
    assert set(files) == {
        "manifest.json", "system.json", "devices.json", "config.yaml", "status.json",
        "plan_inputs.json", "plans.json", "execution.json", "savings.json", "savings_timeline.json",
        "savings_bridge.json", "log.txt",
        "scenario/meta.json", "scenario/plans.json", "scenario/series.json.gz",
        "scenario/ledger.json",
    } | {n for n in files if n.startswith("plan_inputs/")}
    inputs = [n for n in files if n.startswith("plan_inputs/")]
    assert len(inputs) == 8  # every plan in the bundle
    recorded = json.loads(gzip.decompress(files[min(inputs)]))
    assert recorded["created_at"] == START.isoformat()
    assert recorded["inputs"]["context"]["device_states"] == {
        "vehicle_1": {"device_id": "vehicle_1", "soc_pct": 63.0}}
    # One entry per 5 minutes (the last of each).
    assert json.loads(files["scenario/ledger.json"]) == {"bat": [
        {"t": (START + timedelta(seconds=299)).isoformat(), "cost_basis": 299},
        {"t": (START + timedelta(seconds=310)).isoformat(), "cost_basis": 310}]}
    everything = b"".join(
        gzip.decompress(c) if n.endswith(".gz") else c for n, c in files.items()).decode()
    for leak in ("192.168", "Banzert", "banzert", "abc123def456"):
        assert leak not in everything, leak

    manifest = json.loads(files["manifest.json"])
    assert manifest["format_version"] == 1
    assert manifest["sections"] == list(SECTION_IDS)
    assert manifest["report"] == {"what_happened": "Vehicle 1 did not charge"}
    assert manifest["currency"] == "EUR"
    devices = json.loads(files["devices.json"])
    assert [d["id"] for d in devices] == ["bat", "vehicle_1"]
    assert devices[0] == {"id": "bat", "category": "battery", "type": "sma",
                          "capabilities": ["power_w", "soc_pct"], "control": "active"}
    plans = json.loads(files["plans.json"])
    assert plans["made_in_window"] == 7
    assert plans["plans"][0]["intents"][0]["device_id"] == "vehicle_1"
    assert "Vehicle 1 plugged in, token=<redacted>" in files["log.txt"].decode()
    assert "detail" not in files["log.txt"].decode()  # INFO and above


async def test_scenario_has_the_dev_stack_format() -> None:
    files = await _collect(BundleRequest(START, END))
    series = json.loads(gzip.decompress(files["scenario/series.json.gz"]))
    assert set(series) == {"bat.power_w", "bat.soc_pct", "vehicle_1.soc_pct"}
    assert len(series["bat.power_w"]) == 24  # 2 h in 5-minute steps
    assert series["bat.power_w"][:2] == [None, 800.0]
    meta = json.loads(files["scenario/meta.json"])
    assert meta["step_s"] == 300 and meta["series"] == sorted(series)
    plans = json.loads(files["scenario/plans.json"])
    day = next(iter(plans.values()))
    assert day["slots"] == [{"t": START.isoformat(), "import_price": 0.28, "export_price": 0.08,
                             "pv_kw": 1.5}]


async def test_deselected_sections_are_not_read() -> None:
    api = FakeApi()
    files = await _collect(BundleRequest(START, END, sections=frozenset({"system", "logs"})), api)
    assert set(files) == {"manifest.json", "system.json", "log.txt"}
    assert api.calls == []
    assert json.loads(files["manifest.json"])["sections"] == ["system", "logs"]


async def test_plans_are_limited_and_spread_over_the_window() -> None:
    from nornwatt.support import bundle

    api = FakeApi()
    original = bundle.MAX_PLANS
    bundle.MAX_PLANS = 4
    try:
        files = await _collect(BundleRequest(START, END, sections=frozenset({"plans"})), api)
    finally:
        bundle.MAX_PLANS = original
    snaps = [p for path, p in api.calls if path == "/api/plan/snapshot"]
    assert not any("start" in p for p in snaps)  # whole plans
    ats = [p["at"] for p in snaps]
    assert ats[0] == START.isoformat()  # the plan running when the window starts
    assert len(ats) == 4
    assert ats[-1] == (START + timedelta(minutes=105)).isoformat()  # the last one made
    assert len(json.loads(files["plans.json"])["plans"]) == 4


async def test_zip_and_encryption_round_trip() -> None:
    files = await _collect(BundleRequest(START, END))
    plain = build_zip(files)
    with zipfile.ZipFile(io.BytesIO(plain)) as zf:
        assert "nornwatt-support/manifest.json" in zf.namelist()

    identity = age.generate_identity()
    encrypted = encrypt_bundle(plain, age.recipient_of(identity))
    with zipfile.ZipFile(io.BytesIO(encrypted)) as zf:
        assert sorted(zf.namelist()) == ["README.txt", "bundle.zip.age"]
        assert age.recipient_of(identity) in zf.read("README.txt").decode()
        assert b"manifest" not in zf.read("bundle.zip.age")
    assert decrypt_bundle(encrypted, identity) == plain


def test_log_buffer_window_level_and_age() -> None:
    buf = LogBuffer(max_records=3, max_age=timedelta(hours=1))
    t0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC).timestamp()

    def emit(offset_s: float, level: int, msg: str) -> None:
        record = logging.LogRecord("x", level, __file__, 1, msg, None, None)
        record.created = t0 + offset_s
        buf.emit(record)

    emit(0, logging.INFO, "a")
    emit(60, logging.DEBUG, "b")
    emit(120, logging.WARNING, "c")
    start = datetime.fromtimestamp(t0, UTC)
    assert [ln.text.split()[-1] for ln in buf.lines(start, start + timedelta(hours=1))] == ["a", "c"]
    assert len(buf.lines(start, start + timedelta(hours=1), logging.DEBUG)) == 3
    assert buf.lines(start, start + timedelta(seconds=90), logging.WARNING) == []
    emit(4000, logging.ERROR, "d")  # more than an hour later: the old lines go
    assert [ln.text.split()[-1] for ln in buf.lines(start, start + timedelta(hours=2), 0)] == ["d"]
    assert buf.lines(start, start + timedelta(hours=2), 0)[0].render().startswith(
        "2026-11-30T13:06:40.000+00:00  ERROR")
