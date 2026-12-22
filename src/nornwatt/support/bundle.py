"""Support bundles: what a problem report needs to understand and replay it.

A bundle is a zip file with ``manifest.json`` and one or more files per
section (``SECTIONS``).  Everything goes through the ``Anonymiser`` before it
is written.  ``collect`` reads the data through the app's own REST API (the
same JSON the UI and the MCP tools see), so the bundle shows exactly what
Nornwatt showed.

Encrypted (default): the bundle zip is encrypted with age for the
maintainers' public key and packed, with a short README, into a plain zip, so
GitHub accepts it as an attachment (it refuses ``.age`` files).  Only the
holder of the private key can read it; ``scripts/support_bundle.py`` decrypts
it.
"""

from __future__ import annotations

import gzip
import io
import json
import logging
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import yaml

from ..core import regional
from ..core.regional import site_zone
from . import age
from .anonymise import Anonymiser
from .logbuffer import LogLine

_log = logging.getLogger(__name__)

FORMAT_VERSION = 1
# The maintainers' public key (age X25519).  Bundles encrypted for it can only
# be read with the matching private key, which never leaves the maintainers.
# ``server.support_recipient`` replaces it (e.g. for a fork).
DEFAULT_RECIPIENT = "age128cm7233u4xfp2dspglkxfh0jgrz3dprjpsmk4jnsdudjwa7n3xsdfnvct"
MAX_WINDOW = timedelta(days=3)
# Plans are made every few minutes: at most this many full plans per bundle
# (spread evenly over the window, always the first and the last).
MAX_PLANS = 24

Fetch = Callable[[str, dict[str, Any] | None], Awaitable[Any]]
"""``await fetch(path, params)``: JSON of ``GET path`` on the app's API, or
None when it fails (404, error)."""


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    description: str


SECTIONS: tuple[Section, ...] = (
    Section("system", "System", "Version, installation type, Python and Home Assistant versions, "
            "configuration state."),
    Section("devices", "Devices", "Each device's id, category, plugin type and capabilities "
            "(no hosts or credentials), and the last self-test of each device."),
    Section("config", "Configuration", "config.yaml without secrets, hosts, coordinates and keys."),
    Section("status", "Current state", "Live values, setpoints and the optimizer's inputs at the "
            "time the bundle is made."),
    Section("plans", "Plans", "The plans made in the time window, with the reason per device and "
                              "slot, and what each plan was made from (prices, forecasts, limits)."),
    Section("execution", "Execution", "Per slot and device: planned power, setpoint sent and "
                                      "measured power."),
    Section("savings", "Savings", "Savings slots of the time window with all cost components, the "
                                  "energy held for later and its open money, and the savings "
                                  "timeline."),
    Section("logs", "Log", "Log lines of the time window."),
    Section("scenario", "Replay scenario", "Measured power and state of charge per device and the "
                                           "day-ahead prices and PV forecast, to replay the window."),
)
SECTION_IDS = tuple(s.id for s in SECTIONS)


@dataclass
class BundleRequest:
    start: datetime
    end: datetime
    sections: frozenset[str] = frozenset(SECTION_IDS)
    log_level: int = logging.INFO
    placeholders: bool = True
    report: dict[str, str] = field(default_factory=dict)
    """What the user wrote (category, what happened, expected)."""


@dataclass
class SystemInfo:
    version: dict[str, Any]
    install_type: str
    python: str
    platform: str
    ha_version: str | None
    configuration: dict[str, Any]


@dataclass
class DeviceInfo:
    id: str
    category: str
    type: str
    capabilities: list[str]
    control: str | None = None
    metered_by: str | None = None
    controlled_by: str | None = None
    included_in: str | None = None
    tariff: str | None = None


def _json(data: Any) -> bytes:
    return json.dumps(data, indent=1, ensure_ascii=False, default=str).encode()


def _gzip(data: Any) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:
        gz.write(json.dumps(data, separators=(",", ":"), default=str).encode())
    return buf.getvalue()


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat()


def _pick_evenly(items: list[Any], limit: int) -> list[Any]:
    if len(items) <= limit:
        return items
    step = (len(items) - 1) / (limit - 1)
    return [items[round(i * step)] for i in range(limit)]


async def collect(
    request: BundleRequest,
    fetch: Fetch,
    anonymiser: Anonymiser,
    *,
    system: SystemInfo,
    devices: list[DeviceInfo],
    config: Any,
    log_lines: list[LogLine] | None,
) -> dict[str, bytes]:
    """The bundle's files (name → content), anonymised.  *config* is the
    parsed config.yaml (``!secret`` values as ``"!secret <name>"``) or None."""
    a = anonymiser
    start, end = request.start, request.end
    want = request.sections
    files: dict[str, bytes] = {}
    window = {"start": _iso(start), "end": _iso(end)}

    if "system" in want:
        files["system.json"] = _json(a.data({
            "version": system.version,
            "install_type": system.install_type,
            "python": system.python,
            "platform": system.platform,
            "home_assistant": system.ha_version,
            "configuration": system.configuration,
            # Every amount and price of the bundle is in it.
            "currency": regional.current().currency,
        }))

    if "devices" in want:
        files["devices.json"] = _json(a.data([
            {k: v for k, v in vars(d).items() if v not in (None, [], "")}
            | {"id": a.device_id(d.id)}
            for d in devices
        ]))
        # Device self-tests: the running one and the last result per device.
        self_tests = await fetch("/api/self-tests", None)
        if self_tests is not None:
            files["self_tests.json"] = _json(a.data(self_tests))

    if "config" in want and config is not None:
        files["config.yaml"] = yaml.safe_dump(
            a.data(config), sort_keys=False, allow_unicode=True
        ).encode()

    if "status" in want:
        files["status.json"] = _json(a.data(await fetch("/api/status", None)))
        files["plan_inputs.json"] = _json(a.data(await fetch("/api/debug/plan_inputs", None)))

    if "plans" in want:
        listing = await fetch("/api/plan/snapshots", window) or {}
        made = [s["created_at"] for s in listing.get("snapshots", [])]
        # The plan running at the start of the window, then those made in it.
        times = [_iso(start), *_pick_evenly(made, MAX_PLANS - 1)]
        plans = []
        picked = list(dict.fromkeys(times))
        for at in picked:
            # Whole plans: what was planned beyond the window explains a
            # decision in it, and a replay compares whole horizons.
            plan = await fetch("/api/plan/snapshot", {"at": at, "detail": "true"})
            if plan is not None and all(p["created_at"] != plan["created_at"] for p in plans):
                plans.append(plan)
        files["plans.json"] = _json(a.data({
            **window, "made_in_window": len(made), "plans": plans,
        }))
        # What each plan was made from, to make it again (replay, #68).
        for plan in plans:
            inputs = await fetch("/api/plan/snapshot/inputs", {"at": plan["created_at"]})
            if inputs is not None:
                stamp = plan["created_at"].replace(":", "").replace("+0000", "Z")
                files[f"plan_inputs/{stamp}.json.gz"] = _gzip({
                    "created_at": plan["created_at"], "inputs": a.data(inputs),
                })

    if "execution" in want:
        files["execution.json"] = _json(a.data(await fetch("/api/execution", window)))

    if "savings" in want:
        files["savings.json"] = _json(a.data(await fetch("/api/savings/slots", window)))
        # The savings timeline as the Savings page draws it, over the local
        # days from the window's start to today.
        days = (datetime.now(UTC).astimezone(site_zone()).date() - start.astimezone(site_zone()).date()).days + 1
        timeline = await fetch("/api/savings/timeline", {"days": str(max(1, min(days, 366)))})
        if timeline is not None:
            files["savings_timeline.json"] = _json(a.data(timeline))
        # How the saving and the two grid bills fit together, all time and
        # over the window (core/savings/bridge).
        bridge = await fetch("/api/savings/bridge", window)
        if bridge is not None:
            files["savings_bridge.json"] = _json(a.data(bridge))

    if "logs" in want:
        if log_lines is None:
            text = "(no log lines: the log buffer is not running)\n"
        else:
            text = "".join(a.text(line.render()) + "\n" for line in log_lines)
        files["log.txt"] = text.encode()

    if "scenario" in want:
        files.update(await _scenario(request, fetch, a, [d.id for d in devices]))

    manifest = {
        "format": "nornwatt-support-bundle",
        "format_version": FORMAT_VERSION,
        "created_at": _iso(datetime.now(UTC)),
        "nornwatt": system.version.get("version"),
        "window": window,
        "currency": regional.current().currency,
        "sections": [s for s in SECTION_IDS if s in want],
        "anonymised": {"placeholders": request.placeholders},
        "log_level": logging.getLevelName(request.log_level),
        "report": a.data(request.report),
        "files": sorted(files),
    }
    return {"manifest.json": _json(manifest), **files}


async def _scenario(
    request: BundleRequest, fetch: Fetch, a: Anonymiser, device_ids: list[str]
) -> dict[str, bytes]:
    """The window as a replay scenario, in the format of the dev-stack
    scenarios: ``series.json.gz`` (``<device>.power_w`` / ``<device>.soc_pct``
    per 5-minute step, None where nothing was measured), ``plans.json`` (the
    day-ahead plans' prices and PV forecast per local day) and ``meta.json``."""
    start, end = request.start, request.end
    step = timedelta(minutes=5)
    first = start.replace(second=0, microsecond=0, minute=start.minute - start.minute % 5)
    n = max(1, int((end - first) / step + 0.999))
    history = await fetch("/api/history", {
        "start": _iso(first), "end": _iso(end), "resolution": "5m",
        "device_ids": ",".join(device_ids),
    }) or {}

    series: dict[str, list[float | None]] = {}
    for device_id, rows in (history.get("measurements") or {}).items():
        power: list[float | None] = [None] * n
        soc: list[float | None] = [None] * n
        for row in rows:
            k = int((datetime.fromisoformat(row["t"]) - first) / step)
            if 0 <= k < n:
                power[k] = row.get("power_w")
                soc[k] = row.get("soc_pct")
        name = a.device_id(device_id)
        if any(v is not None for v in power):
            series[f"{name}.power_w"] = power
        if any(v is not None for v in soc):
            series[f"{name}.soc_pct"] = soc

    plans: dict[str, Any] = {}
    day = start.astimezone(site_zone()).date()
    while day <= (end.astimezone(site_zone()) + timedelta(days=1)).date():
        body = await fetch("/api/plan/snapshot", {"day_ahead_date": day.isoformat(), "detail": "true"})
        if body is not None:
            plans[day.isoformat()] = {
                "created_at": body.get("created_at"),
                "slots": [
                    {"t": f.get("timestep"), "import_price": f.get("import_price"),
                     "export_price": f.get("export_price"), "pv_kw": f.get("pv_kw")}
                    for f in body.get("flows", [])
                ],
            }
        day += timedelta(days=1)

    # The battery cost history (ledger) of the window: what each kWh stored
    # cost, for the savings of a simulated execution.
    # Recorded every control tick: the last entry of each 5-minute step is enough.
    ledger: dict[str, list[dict[str, Any]]] = {}
    for battery, rows in (history.get("ledger") or {}).items():
        last: dict[int, dict[str, Any]] = {}
        for row in rows:
            k = int((datetime.fromisoformat(row["t"]) - first) / step)
            last[k] = row
        ledger[a.device_id(battery)] = [last[k] for k in sorted(last)]
    meta = {
        "day": start.astimezone(site_zone()).date().isoformat(),
        "timezone": str(start.astimezone(site_zone()).tzinfo),
        "step_s": int(step.total_seconds()),
        "start": _iso(first),
        "end": _iso(first + n * step),
        "captured_at": _iso(datetime.now(UTC)),
        "series": sorted(series),
        "derived": [a.device_id(d) for d in history.get("derived", [])],
    }
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:
        gz.write(json.dumps(series, separators=(",", ":")).encode())
    return {
        "scenario/meta.json": _json(meta),
        "scenario/plans.json": _json(a.data(plans)),
        "scenario/ledger.json": _json(a.data(ledger)),
        "scenario/series.json.gz": buf.getvalue(),
    }


def build_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            info = zipfile.ZipInfo(f"nornwatt-support/{name}", date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED if name.endswith(".gz") else zipfile.ZIP_DEFLATED
            zf.writestr(info, content)
    return buf.getvalue()


ENCRYPTED_README = """\
Nornwatt support bundle (encrypted)

bundle.zip.age is the support bundle, encrypted with age
(https://age-encryption.org) for the Nornwatt maintainers' public key:

    {recipient}

Only the holder of the matching private key can read it.  The bundle was
anonymised before it was encrypted.

Maintainers: python scripts/support_bundle.py decrypt <this file> -i <identity file>
(or: unzip, then age -d -i <identity file> bundle.zip.age > bundle.zip)
"""


def encrypt_bundle(bundle_zip: bytes, recipient: str) -> bytes:
    """*bundle_zip* encrypted for *recipient*, packed into a zip GitHub accepts."""
    encrypted = age.encrypt(bundle_zip, [recipient])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("README.txt", ENCRYPTED_README.format(recipient=recipient))
        zf.writestr("bundle.zip.age", encrypted)
    return buf.getvalue()


def decrypt_bundle(data: bytes, identity: str) -> bytes:
    """The bundle zip inside an encrypted bundle (or a bare ``.age`` file)."""
    if data.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            data = zf.read("bundle.zip.age")
    return age.decrypt(data, identity)
