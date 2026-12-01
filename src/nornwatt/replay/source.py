"""Where a replay reads the past from: a copy of the database, or a support bundle.

Both give the same three things:

* the plans made in a window, each with the optimizer inputs it was made from
  (plans from before #68 have none and are skipped);
* the measured power and state of charge per device, per 5 minutes;
* what the plan needs besides (``site`` in the recorded inputs: the grid
  connection's meter, the optimizer settings).
"""

from __future__ import annotations

import gzip
import io
import json
import sqlite3
import zipfile
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from ..core.models import EnergyPlan
from .inputs import decompress

__all__ = ["BundleSource", "DatabaseSource", "Measured", "ReplaySource", "Snapshot", "open_source"]

STEP = timedelta(minutes=5)


@dataclass(frozen=True)
class Snapshot:
    created_at: datetime
    day_ahead: bool
    plan: EnergyPlan
    inputs: dict[str, Any] | None


@dataclass(frozen=True)
class Measured:
    """One device over one 5-minute bucket."""

    power_w: float | None
    soc_pct: float | None


class ReplaySource(Protocol):
    name: str

    def snapshot_times(self, start: datetime, end: datetime) -> list[datetime]:
        """Plans made in ``[start, end)`` that have recorded inputs, oldest first."""
        ...

    def snapshot(self, created_at: datetime) -> Snapshot: ...

    def history(self, device_id: str, start: datetime, end: datetime) -> dict[datetime, Measured]:
        """5-minute buckets that begin in ``[start, end)``."""
        ...


def _utc(ts: str | datetime) -> datetime:
    t = datetime.fromisoformat(ts) if isinstance(ts, str) else ts
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat()


class DatabaseSource:
    """A copy of Nornwatt's database (``/data/nornwatt.db`` of the add-on),
    opened read-only: it is never changed."""

    def __init__(self, path: Path | str) -> None:
        self.name = str(path)
        self._db = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)

    def snapshot_times(self, start: datetime, end: datetime) -> list[datetime]:
        rows = self._db.execute(
            "SELECT created_at FROM plan_snapshots WHERE created_at >= ? AND created_at < ?"
            " AND inputs IS NOT NULL ORDER BY created_at",
            (_iso(start), _iso(end)),
        ).fetchall()
        return [_utc(r[0]) for r in rows]

    def snapshot(self, created_at: datetime) -> Snapshot:
        row = self._db.execute(
            "SELECT day_ahead, plan, inputs FROM plan_snapshots WHERE created_at = ?",
            (_iso(created_at),),
        ).fetchone()
        if row is None:
            raise KeyError(f"no plan made at {created_at.isoformat()}")
        plan = EnergyPlan.model_validate_json(zlib.decompress(row[1]))
        return Snapshot(created_at, bool(row[0]), plan, decompress(row[2]) if row[2] else None)

    def history(self, device_id: str, start: datetime, end: datetime) -> dict[datetime, Measured]:
        rows = self._db.execute(
            "SELECT timestamp, pos_w, neg_w, soc_pct FROM history_5m"
            " WHERE device_id = ? AND timestamp >= ? AND timestamp < ? ORDER BY timestamp",
            (device_id, _iso(start), _iso(end)),
        ).fetchall()
        return {
            _utc(ts): Measured(
                None if pos is None and neg is None else (pos or 0.0) - (neg or 0.0), soc)
            for ts, pos, neg, soc in rows
        }


class BundleSource:
    """A support bundle (plain zip, or the encrypted one with *identity*)."""

    def __init__(self, path: Path | str, identity: str | None = None) -> None:
        from ..support.bundle import decrypt_bundle

        self.name = str(path)
        data = Path(path).read_bytes()
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            encrypted = "bundle.zip.age" in zf.namelist()
        if encrypted:
            if identity is None:
                raise ValueError("the bundle is encrypted: give the identity file")
            data = decrypt_bundle(data, identity)
        self.files: dict[str, bytes] = {}
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for name in zf.namelist():
                if name.startswith("nornwatt-support/") and not name.endswith("/"):
                    self.files[name.removeprefix("nornwatt-support/")] = zf.read(name)
        self.manifest = json.loads(self.files.get("manifest.json", b"{}"))
        self._snapshots: dict[datetime, Snapshot] = {}
        plans = json.loads(self.files.get("plans.json", b"{}")).get("plans", [])
        by_time = {_utc(p["created_at"]): p for p in plans}
        for name, blob in self.files.items():
            if not (name.startswith("plan_inputs/") and name.endswith(".json.gz")):
                continue
            inputs = json.loads(gzip.decompress(blob))
            created = _utc(inputs["created_at"])
            payload = by_time.get(created)
            plan = EnergyPlan(created_at=created, **_plan_fields(payload)) if payload else EnergyPlan(
                created_at=created)
            self._snapshots[created] = Snapshot(created, False, plan, inputs["inputs"])
        self._series: dict[str, list[float | None]] = {}
        self._series_start: datetime | None = None
        if "scenario/series.json.gz" in self.files:
            meta = json.loads(self.files.get("scenario/meta.json", b"{}"))
            self._series = json.loads(gzip.decompress(self.files["scenario/series.json.gz"]))
            self._series_start = _utc(meta["start"])

    def snapshot_times(self, start: datetime, end: datetime) -> list[datetime]:
        return sorted(t for t in self._snapshots if start <= t < end)

    def snapshot(self, created_at: datetime) -> Snapshot:
        return self._snapshots[_utc(created_at)]

    def history(self, device_id: str, start: datetime, end: datetime) -> dict[datetime, Measured]:
        if self._series_start is None:
            return {}
        power = self._series.get(f"{device_id}.power_w") or []
        soc = self._series.get(f"{device_id}.soc_pct") or []
        out: dict[datetime, Measured] = {}
        for k in range(max(len(power), len(soc))):
            t = self._series_start + k * STEP
            if start <= t < end:
                p = power[k] if k < len(power) else None
                s = soc[k] if k < len(soc) else None
                if p is not None or s is not None:
                    out[t] = Measured(p, s)
        return out


def _plan_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """What ``EnergyPlan`` can take back from a plan in the API format: the
    flows (the API's intents are a display format; the comparison only needs
    the flows and the planned power per device, rebuilt from the intents)."""
    from ..core.models import ControlIntent, PlanFlow

    intents = [
        ControlIntent(
            device_id=i["device_id"], timestep=_utc(i["timestep"]), power_kw=i.get("planned_kw") or 0.0,
            grid_allowed=i.get("grid_allowed", True), export_allowed=i.get("export_allowed", False),
            reason=i.get("reason"),
        )
        for i in payload.get("intents", [])
    ]
    flows = [PlanFlow.model_validate(f) for f in payload.get("flows", []) if "grid_import_kw" in f]
    return {"step_minutes": payload.get("step_minutes", 15), "intents": intents, "flows": flows}


def open_source(path: Path | str, identity_file: Path | str | None = None) -> ReplaySource:
    """A database (``.db``) or a support bundle (``.zip``)."""
    p = Path(path)
    with p.open("rb") as f:
        head = f.read(16)
    if head.startswith(b"SQLite format 3"):
        return DatabaseSource(p)
    if head.startswith(b"PK"):
        identity = None
        if identity_file is not None:
            identity = next(
                (line.strip() for line in Path(identity_file).read_text().splitlines()
                 if line.strip().startswith("AGE-SECRET-KEY-")), None)
        return BundleSource(p, identity)
    raise ValueError(f"{p}: neither a Nornwatt database nor a support bundle")
