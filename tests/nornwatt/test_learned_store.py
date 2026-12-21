"""plugins/learned: the model files (``ModelStore``) and the refit timing
(``RefitSchedule``) every learner shares."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nornwatt.plugins.learned.refit import PeriodicRefit, RefitSchedule
from nornwatt.plugins.learned.store import ModelStore, models_dir, path_for

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)


# ── files ────────────────────────────────────────────────────────────────────


def test_path_for_keeps_the_file_names_of_existing_installations(tmp_path: Path) -> None:
    models = tmp_path / "learned_models"
    assert path_for(tmp_path, "thermal", "boiler") == models / "thermal_boiler.json"
    assert path_for(tmp_path, "power_curve", "ev1") == models / "power_curve_ev1.json"
    assert path_for(tmp_path, "", "hp_forecast") == models / "hp_forecast.json"   # a forecast
    assert path_for(None, "thermal", "boiler") is None and models_dir(None) is None
    assert models_dir(tmp_path) == models


def test_save_replaces_the_file_and_leaves_no_temporary_one(tmp_path: Path) -> None:
    store = ModelStore(path_for(tmp_path, "thermal", "boiler"), "thermal:boiler")
    assert store.load() is None and not store.exists()   # nothing saved yet, no warning
    assert store.save({"a": 1}) and store.save({"a": 2})
    assert store.load() == {"a": 2}
    assert [p.name for p in (tmp_path / "learned_models").iterdir()] == ["thermal_boiler.json"]
    store.delete()
    assert not store.exists()
    store.delete()   # already gone


def test_a_failed_save_keeps_the_previous_model(tmp_path: Path, monkeypatch, caplog) -> None:
    store = ModelStore(tmp_path / "m.json", "thermal:boiler")
    store.save({"a": 1})

    def full_disk(src, dst) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr("nornwatt.plugins.learned.store.os.replace", full_disk)
    assert store.save({"a": 2}) is False
    assert json.loads((tmp_path / "m.json").read_text()) == {"a": 1}
    assert not (tmp_path / "m.json.tmp").exists()
    assert "thermal:boiler: could not save" in caplog.text


def test_an_unreadable_file_counts_as_nothing_learned(tmp_path: Path, caplog) -> None:
    path = tmp_path / "m.json"
    log = logging.getLogger("nornwatt.plugins.learned.thermal")
    store = ModelStore(path, "thermal:boiler", log=log, load_error="could not load persisted model")
    path.write_text("{ not json")
    assert store.load() is None
    path.write_text('{"a": 1}')
    assert store.load(lambda data: data["missing"]) is None   # the parser fails
    assert store.load(lambda data: data["a"]) == 1
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2 and {r.name for r in warnings} == {log.name}
    assert warnings[0].getMessage().startswith("thermal:boiler: could not load persisted model: ")


def test_without_a_path_nothing_is_kept() -> None:
    store = ModelStore(None, "thermal:boiler")
    assert store.save({"a": 1}) is False and store.load() is None and not store.exists()
    store.delete()


def test_gzip_and_layout_options(tmp_path: Path) -> None:
    packed = ModelStore(tmp_path / "w.json.gz", "pv", gz=True, compact=True)
    packed.save({"hours": [1, 2]})
    assert (tmp_path / "w.json.gz").read_bytes()[:2] == b"\x1f\x8b" and packed.load() == {"hours": [1, 2]}
    pretty = ModelStore(tmp_path / "p.json", "pv", indent=2)
    pretty.save({"a": 1})
    assert (tmp_path / "p.json").read_text() == '{\n  "a": 1\n}'


# ── timing ───────────────────────────────────────────────────────────────────


def test_due_at_the_interval_not_before() -> None:
    schedule = RefitSchedule(6 * HOUR)
    assert schedule.due(NOW)   # never tried
    schedule.attempted(NOW)
    assert not schedule.due(NOW + 6 * HOUR - timedelta(seconds=1))
    assert schedule.due(NOW + 6 * HOUR)
    schedule.reset()
    assert schedule.due(NOW)


def test_stale_by_the_age_of_the_model() -> None:
    schedule = RefitSchedule(24 * HOUR)
    assert schedule.stale(NOW, None)   # no fit time known
    assert not schedule.stale(NOW, NOW - 24 * HOUR + timedelta(seconds=1))
    assert schedule.stale(NOW, NOW - 24 * HOUR)


def test_a_failure_waits_for_the_retry_time() -> None:
    schedule = RefitSchedule(6 * HOUR, retry_after=timedelta(minutes=10))
    assert not schedule.waiting(NOW)
    schedule.failed(NOW)
    assert schedule.waiting(NOW + timedelta(minutes=10) - timedelta(seconds=1))
    assert not schedule.waiting(NOW + timedelta(minutes=10))
    schedule.failed(NOW)
    schedule.succeeded()
    assert not schedule.waiting(NOW)
    schedule.wait(NOW + HOUR)
    assert schedule.waiting(NOW) and schedule.not_before == NOW + HOUR

    no_retry = RefitSchedule(6 * HOUR)
    no_retry.failed(NOW)
    assert not no_retry.waiting(NOW)


async def test_only_one_refit_runs_at_a_time() -> None:
    schedule = RefitSchedule(HOUR)
    gate, started = asyncio.Event(), []

    async def job() -> None:
        started.append(1)
        await gate.wait()

    assert schedule.start(job, name="refit-x") and not schedule.start(job)
    await asyncio.sleep(0)
    assert schedule.running and started == [1] and schedule.task.get_name() == "refit-x"
    gate.set()
    await schedule.task
    assert not schedule.running
    assert schedule.start(job)   # the first one is done
    await schedule.task
    assert started == [1, 1]


async def test_periodic_refit_refits_when_due() -> None:
    class Learner(PeriodicRefit):
        def __init__(self) -> None:
            self._schedule = RefitSchedule(6 * HOUR)
            self.fits: list[datetime] = []

        async def refit(self, now: datetime) -> None:
            self._schedule.attempted(now)
            self.fits.append(now)

    learner = Learner()
    await learner.maybe_refit(NOW)
    await learner.maybe_refit(NOW + 6 * HOUR - timedelta(seconds=1))   # not yet
    await learner.maybe_refit(NOW + 6 * HOUR)
    assert learner.fits == [NOW, NOW + 6 * HOUR]
    learner.schedule_refit()   # in the background, with the time of now
    await learner._schedule.task
    assert len(learner.fits) == 3


def test_parse_exclude_strict_and_lenient() -> None:
    from zoneinfo import ZoneInfo

    from nornwatt.plugins.learned.exclude import ExcludeRange, parse_exclude

    tz = ZoneInfo("Europe/Berlin")
    raw = [{"from": "2026-08-01 00:00", "to": "2026-08-15 00:00"}]
    (r,) = parse_exclude(raw, tz)
    assert r == ExcludeRange(datetime(2026, 8, 1, tzinfo=tz), datetime(2026, 8, 15, tzinfo=tz))
    assert r.contains(r.start) and not r.contains(r.end)   # half-open
    bad = [*raw, {"from": "x"}, "text", {"from": "2026-08-02", "to": "2026-08-02"}]
    assert parse_exclude(bad, tz, strict=False) == [r]
    with pytest.raises(KeyError):
        parse_exclude([{"from": "2026-08-01"}])
    with pytest.raises(ValueError, match="ends before it starts"):
        parse_exclude([{"from": "2026-08-02", "to": "2026-08-02"}])
