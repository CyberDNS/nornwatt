"""Write ``v0_10_0.sql``: a database as Nornwatt 0.10.0 (the release before
device ids could change) leaves it, dumped as SQL text.

It runs 0.10.0's own storage code, so the tables, columns and rows are the
ones that version writes.  Run it from the repository root (not part of the
tests; the dump it writes is)::

    mkdir -p "$TMPDIR/v0_10_0" && git archive v0.10.0 src | tar -x -C "$TMPDIR/v0_10_0"
    PYTHONPATH="$TMPDIR/v0_10_0/src" uv run python tests/nornwatt/fixtures/device_ids/make_v0_10_0.py

Devices with data in it: ``heater`` (a consumer: history), ``home_battery``
(history, cost ledger, savings), the car ``family_car`` at the charger
``garage_charger`` (weekly plan, day override, day types, an open session,
the next car chosen for the charger).
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import nornwatt
from nornwatt.core.ev.models import EvDayOverride, EvWeeklyTarget
from nornwatt.core.models import Measurement
from nornwatt.storage.sqlite import SqliteStorageBackend

OUT = Path(__file__).with_name("v0_10_0.sql")
T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


async def _write(db: Path) -> None:
    s = SqliteStorageBackend(db)
    await s.start()
    try:
        for i in range(3):  # three 5-minute buckets of each
            t = T0 + timedelta(minutes=5 * i)
            await s.write(Measurement(device_id="heater", timestamp=t, power_w=500.0))
            await s.write(Measurement(device_id="home_battery", timestamp=t, power_w=-1200.0, soc_pct=60.0 - i))
        await s.flush()
        await s.save_ledger_state("home_battery", 0.21, 4.5)
        await s.append_ledger_history("home_battery", 0.21, 4.5, T0)
        await s.set_ev_weekly_plan("family_car", [EvWeeklyTarget(1, True, 80.0, "07:00")])
        await s.set_ev_day_override("family_car", EvDayOverride(date(2026, 12, 2), skip=True))
        await s.set_day_types("car:family_car", {date(2026, 12, 3): "holiday"})
        await s.open_vehicle_session("garage_charger", "family_car", T0, T0, "default")
        await s.save_next_vehicles({"garage_charger": "family_car"})
        await s.save_savings_state({"batteries": {"home_battery": {"stored": 4.5}}, "evs": {"family_car": {}}})
        await s.flush()
    finally:
        await s.stop()
    # A savings slot with the battery in its JSON (0.10.0's columns; the
    # slot itself comes from the savings tracker, not worth building here).
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO savings_slots (slot_start, hours, real_cost, uncontrolled_cost, real_bill,"
        " uncontrolled_bill, ev_saving, real_battery_kwh, uncontrolled_battery_kwh, real_ev_kwh,"
        " uncontrolled_ev_kwh, real_stored_kwh, uncontrolled_stored_kwh, import_price, stored_detail,"
        " components, detail, held) VALUES (?, 0.25, 0.1, 0.2, 0.1, 0.2, 0, 0, 0, 0, 0, 4.5, 4.0, 0.3,"
        " ?, ?, ?, ?)",
        (T0.isoformat(), json.dumps({"real": {"home_battery": 4.5}, "uncontrolled": {"home_battery": 4.0}}),
         json.dumps({"batteries": {"home_battery": 0.1}}), json.dumps({"home_battery": {"mode": "discharge"}}),
         json.dumps({"batteries": {"kwh": 0.5}})))
    conn.commit()
    conn.close()


def main() -> None:
    if "v0_10_0" not in nornwatt.__file__:
        sys.exit(f"this is not 0.10.0's code ({nornwatt.__file__}); see the docstring")
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "history.db"
        asyncio.run(_write(db))
        conn = sqlite3.connect(db)
        user_version = conn.execute("PRAGMA user_version").fetchone()[0]
        lines = ["-- Nornwatt 0.10.0, written by make_v0_10_0.py",
                 f"PRAGMA user_version = {user_version};"]
        lines += [line for line in conn.iterdump() if line not in ("BEGIN TRANSACTION;", "COMMIT;")]
        conn.close()
    OUT.write_text("\n".join(lines) + "\n")
    print(f"wrote {OUT} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
