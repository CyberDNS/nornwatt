"""When a learner refits: an interval, a pause after a failure, one task.

``RefitSchedule`` holds the timing of one learner.  Two mixins use it for the
two ways learners refit:

* ``PeriodicRefit`` (models, e.g. thermal, efficiency): ``schedule_refit()``
  starts ``maybe_refit()`` in the background, which calls ``refit(now)`` when
  the last attempt is older than the interval.
* ``FittedModelRefit`` (forecast providers): the first use loads the saved
  model or fits at once; later a stale model is refitted in the background,
  and a failed refit is tried again after the retry pause.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any

_log = logging.getLogger(__name__)


class RefitSchedule:
    """The timing of one learner's refits.

    *interval*: a refit is due when the last attempt (``due``) or the model's
    fit (``stale``) is this old.  *retry_after*: after ``failed`` nothing is started
    until this much later (``waiting``).  ``start`` runs at most one task at a time.
    """

    def __init__(self, interval: timedelta, *, retry_after: timedelta | None = None) -> None:
        self.interval = interval
        self.retry_after = retry_after
        self.task: asyncio.Task[Any] | None = None
        self.last_attempt: datetime | None = None
        self.not_before: datetime | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def due(self, now: datetime) -> bool:
        """True when there was no attempt yet or the last one is an interval old."""
        return self.last_attempt is None or now - self.last_attempt >= self.interval

    def stale(self, now: datetime, fitted_at: datetime | None) -> bool:
        """True when a model fitted at *fitted_at* (None: not known) is an
        interval old."""
        return fitted_at is None or now - fitted_at >= self.interval

    def waiting(self, now: datetime) -> bool:
        """True while nothing is to be started (see ``wait`` / ``failed``)."""
        return self.not_before is not None and now < self.not_before

    def wait(self, until: datetime | None) -> None:
        """Start nothing before *until* (None: no wait)."""
        self.not_before = until

    def attempted(self, now: datetime) -> None:
        self.last_attempt = now

    def succeeded(self) -> None:
        self.not_before = None

    def failed(self, now: datetime) -> None:
        """Wait ``retry_after`` from *now* (no wait without one)."""
        self.not_before = now + self.retry_after if self.retry_after is not None else None

    def reset(self) -> None:
        """Refit at the next chance."""
        self.last_attempt = None
        self.not_before = None

    def start(self, job: Callable[[], Coroutine[Any, Any, Any]], name: str | None = None) -> bool:
        """Run *job* in the background unless one is running; True when started."""
        if self.running:
            return False
        self.task = asyncio.create_task(job(), name=name)
        return True


class PeriodicRefit:
    """``schedule_refit`` / ``maybe_refit`` for a learner with ``self._schedule``
    and ``refit(now)`` (which calls ``self._schedule.attempted(now)``)."""

    _schedule: RefitSchedule

    def schedule_refit(self) -> None:
        """Start a background refit when due — at most one at a time, so
        planning never waits for the history."""
        self._schedule.start(self.maybe_refit)

    async def maybe_refit(self, now: datetime | None = None) -> None:
        """Refit when the last attempt is older than the refit interval."""
        now = now or datetime.now(UTC)
        if not self._schedule.due(now):
            return
        await self.refit(now)  # type: ignore[attr-defined]


class FittedModelRefit:
    """``_ensure_model`` / ``_guarded_refit`` for a forecast provider.

    The provider has ``_id``, ``_clock``, ``_model`` (with ``fitted_at``),
    ``_schedule``, ``_last_error``, ``_load()`` and ``refit()`` (returns the
    model, None with too little history, raises on backend errors).
    """

    _schedule: RefitSchedule
    _loaded: bool = False
    _refit_due: bool = False
    _refit_log: logging.Logger = _log

    @property
    def _refit_task(self) -> asyncio.Task[Any] | None:
        return self._schedule.task

    def _model_loaded(self) -> None:
        """Called once after the saved model was read."""

    async def _ensure_model(self) -> None:
        me: Any = self
        now = me._clock()
        if not self._loaded:
            self._loaded = True
            me._model = me._load()
            self._model_loaded()
        if self._schedule.waiting(now):
            return
        if me._model is None:
            # Nothing to serve yet — fit now so the very first plan is useful.
            await self._guarded_refit()
            return
        fitted_at = datetime.fromisoformat(me._model.fitted_at) if me._model.fitted_at else None
        if self._schedule.stale(now, fitted_at) or self._refit_due:
            self._schedule.start(self._guarded_refit, name=f"refit-{me._id}")

    async def _guarded_refit(self) -> None:
        me: Any = self
        self._refit_due = False
        try:
            model = await me.refit()
            me._last_error = None if model is not None else "not enough usable history"
        except Exception as exc:  # noqa: BLE001 — forecasting must never break planning
            self._refit_log.warning("%s: refit failed (%s) — keeping previous model", me._id, exc)
            me._last_error = str(exc)
            model = None
        # On failure (or too little data) back off; on success the model's
        # ``fitted_at`` drives the next refit.
        if model is not None:
            self._schedule.succeeded()
        else:
            self._schedule.failed(me._clock())
