"""Device self-test: the runner and its API (``core/self_test.py``, #218).

Routes::

    GET    /api/devices/{id}/self-test   the running test and the last results
    POST   /api/devices/{id}/self-test   start one ({"switch_ok": bool})
    DELETE /api/devices/{id}/self-test   stop the running test
    GET    /api/self-tests               the running test and the last result per device

One test at a time.  The runner is an asyncio task: every ``LOOP_S`` it reads
the device afresh, advances the ``SelfTest`` and puts its command into the
control loop as an override (``ControlLoop.set_override``), so the grid limit,
the power charges and the fail-safe still apply.  The device is released
after the last step, on stop, on any error and when the fail-safe releases;
the test is stored on every step, and a test a restart interrupted is closed
and its device released at the start (``recover``).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ..core.device_model import DeviceCategory
from ..core.self_test import (
    SelfTest,
    StepContext,
    battery_steps,
    charger_steps,
    thermal_steps,
)

if TYPE_CHECKING:
    from . import Application

_log = logging.getLogger(__name__)

LOOP_S = 5.0
"""How often the runner reads the device."""
_READ_TIMEOUT_S = 10.0
_KINDS = {
    DeviceCategory.BATTERY: "battery",
    DeviceCategory.CHARGER: "charger",
    DeviceCategory.THERMAL_LOAD: "thermal_load",
}


class SelfTestRefused(Exception):
    """A test cannot start (the message says why, for the user)."""


class SelfTestRunner:
    """Runs one device self-test at a time (see the module docstring)."""

    def __init__(self, app: Application) -> None:
        self._app = app
        self.test: SelfTest | None = None
        self._test_id: int | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop_reason: str | None = None
        self._replan_after = True
        self._replan: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    @property
    def running_device(self) -> str | None:
        """The device under test (None: no test runs)."""
        test = self.test
        return test.device_id if test is not None and not test.finished else None

    def kind_of(self, device_id: str) -> str | None:
        """``battery`` / ``charger`` / ``thermal_load``, or None when the
        device cannot be tested."""
        spec = self._app._cfg.devices.get(device_id)
        if spec is None or not spec.controlled:
            return None
        return _KINDS.get(spec.category)

    # ------------------------------------------------------------------
    # Start / stop
    # ------------------------------------------------------------------

    async def start(self, device_id: str, *, switch_ok: bool = False) -> SelfTest:
        app = self._app
        kind = self.kind_of(device_id)
        if kind is None:
            raise SelfTestRefused("This device has no self-test: Nornwatt does not control it.")
        if app._dry_run:
            raise SelfTestRefused("Nornwatt runs in dry-run mode: it sends nothing to any device.")
        if self.running_device is not None:
            raise SelfTestRefused(
                f"A self-test of {app._label(self.running_device)} is running; "
                "stop it or wait until it is done.")
        if app._config_problems or not app._first_poll_done.is_set():
            raise SelfTestRefused("Nornwatt is not ready yet: try again in a minute.")
        now = datetime.now(UTC)
        problem = app._failsafe.plan_problem(app._control_loop._active_plan, now)
        if problem is not None or app._failsafe.released:
            raise SelfTestRefused(
                f"Nornwatt has no current plan ({problem or app._failsafe.reason}); "
                "the self-test needs one.")
        device = app._registry.get(device_id)
        contributor = next(
            (c for c in app._control_loop._contributors if c.device_id == device_id), None)
        if device is None or contributor is None:
            raise SelfTestRefused("The device is not running.")
        deviation_w = app._alerts._checks.settings.deviation_w
        if kind == "battery":
            sc = contributor._constraints  # type: ignore[attr-defined]
            test = SelfTest(device_id, kind, battery_steps(sc.max_charge_kw, sc.max_discharge_kw),
                            started_at=now, deviation_w=deviation_w,
                            min_soc_pct=sc.min_soc_pct, max_soc_pct=sc.max_soc_pct)
        elif kind == "charger":
            asset = contributor.asset  # type: ignore[attr-defined]
            test = SelfTest(device_id, kind, charger_steps(asset.min_charge_kw, asset.max_charge_kw),
                            started_at=now, deviation_w=deviation_w)
        else:
            if not switch_ok:
                raise SelfTestRefused(
                    "Tick that the device may be switched on and off for the test.")
            tc = contributor._constraints  # type: ignore[attr-defined]
            test = SelfTest(device_id, kind, thermal_steps(tc.rated_power_kw),
                            started_at=now, deviation_w=deviation_w)
        self.test = test
        self._stop_reason = None
        self._replan_after = True
        self._test_id = await app._storage.save_self_test(
            None, device_id, now, None, test.to_dict())
        _log.info("Self-test of %s started", device_id)
        # Not one of the app's loops (a loop that ends stops the app): a
        # reload or the end stops it through ``cancel``.
        self._task = asyncio.create_task(self._run(test, device), name="self_test")
        return test

    async def stop(self, device_id: str, reason: str = "Stopped by the user.") -> bool:
        """Stop the running test of *device_id* (False: none runs)."""
        if self.running_device != device_id or self._task is None:
            return False
        self._stop_reason = reason
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        return True

    async def cancel(self) -> None:
        """Stop a running test because Nornwatt reloads or stops (no re-plan)."""
        if self.running_device is None or self._task is None or self._task.done():
            return
        self._stop_reason = "Stopped: Nornwatt stopped or reloaded its configuration."
        self._replan_after = False
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)

    # ------------------------------------------------------------------
    # The run
    # ------------------------------------------------------------------

    async def _run(self, test: SelfTest, device: Any) -> None:
        app = self._app
        loop = app._control_loop
        did = test.device_id
        try:
            while True:
                now = datetime.now(UTC)
                if app._failsafe.released:
                    test.stop(now, "Stopped: the fail-safe released the devices "
                                   f"({app._failsafe.reason}).")
                    break
                try:
                    state = await asyncio.wait_for(device.get_state(), _READ_TIMEOUT_S)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 — a missed reading is judged as none
                    _log.debug("Self-test of %s: no reading: %s", did, exc)
                    state = None
                read_at = datetime.now(UTC)
                measured = state.power_w if state is not None and state.available else None
                sent = loop.override_sent.get(did)
                command = test.tick(
                    now, self._context(test, state),
                    measured_w=measured, measured_at=read_at,
                    sent=(sent.token, sent.setpoint_w, sent.at) if sent is not None else None,
                )
                await self._save(test)
                if command is None:
                    break
                loop.set_override(did, command.setpoint_w, command.behaviour, command.token)
                await asyncio.sleep(LOOP_S)
        except asyncio.CancelledError:
            test.stop(datetime.now(UTC), self._stop_reason or "Stopped.")
        except Exception as exc:  # noqa: BLE001 — the device must be released whatever happens
            _log.exception("Self-test of %s failed", did)
            test.stop(datetime.now(UTC), f"Stopped by an error: {exc}")
        finally:
            loop.clear_override(did)
            if not app._dry_run:
                await self._release(did)
            await self._save(test)
            _log.info("Self-test of %s ended: %s — %s", did, test.result, test.message)
            if self._replan_after:
                # Plan again from the battery's new state of charge.
                self._replan = asyncio.create_task(app._run_plan(), name="self_test_replan")

    def _context(self, test: SelfTest, state: Any) -> StepContext:
        app = self._app
        ctx = StepContext()
        if state is None:
            return ctx
        ctx.soc_pct = state.soc_pct
        if test.kind == "battery":
            states = {d.device_id: s for d in app._registry.all()
                      if (s := app._registry.latest_state(d.device_id)) is not None}
            grid = app._default_zone_grid_power_w(states)
            if grid is None and app._grid_meter_id and app._grid_meter_id in states:
                grid = states[app._grid_meter_id].power_w
            if grid is not None:
                # What the house draws: the meter plus what the batteries
                # discharge into it (the others step back for the test, as
                # the control loop plans them without this one), less what
                # this battery charges.  The same headroom the control loop
                # gives a discharge.
                own = state.power_w or 0.0
                discharging = sum(
                    -(st.power_w or 0.0) for sc in app._storage_constraints
                    if sc.device_id != test.device_id
                    and (st := states.get(sc.device_id)) is not None and (st.power_w or 0.0) < 0
                )
                ctx.house_load_w = grid + discharging - own
        elif test.kind == "charger":
            plugged = state.extra.get("plugged")
            if isinstance(plugged, bool):
                ctx.plugged = plugged
            else:
                contributor = next((c for c in app._control_loop._contributors
                                    if c.device_id == test.device_id), None)
                ctx.plugged = bool(getattr(contributor, "car_present", False))
        return ctx

    async def _release(self, device_id: str) -> None:
        """Release the device and the switch it acts through."""
        app = self._app
        ids = [device_id]
        spec = app._cfg.devices.get(device_id)
        if spec is not None and spec.controlled_by:
            ids.append(spec.controlled_by)
        for did in ids:
            device = app._registry.get(did)
            if device is not None:
                await app._release_device(device)

    async def _save(self, test: SelfTest) -> None:
        try:
            self._test_id = await self._app._storage.save_self_test(
                self._test_id, test.device_id, test.started_at, test.finished_at, test.to_dict())
        except Exception as exc:  # noqa: BLE001 — storing must never keep the device
            _log.warning("Could not store the self-test of %s: %s", test.device_id, exc)

    # ------------------------------------------------------------------
    # Restart
    # ------------------------------------------------------------------

    async def recover(self) -> None:
        """Close the tests a restart interrupted and release their devices."""
        app = self._app
        try:
            rows = await app._storage.load_self_tests(running=True)
        except Exception as exc:  # noqa: BLE001
            _log.warning("Could not read interrupted self-tests: %s", exc)
            return
        now = datetime.now(UTC)
        for row in rows:
            try:
                test = SelfTest.from_dict(row["state"])
            except Exception:  # noqa: BLE001 — a row we cannot read is closed as it is
                state = dict(row["state"], result="stopped",
                             message="Interrupted by a restart.", finished_at=now.isoformat())
                await app._storage.save_self_test(row["id"], row["device_id"],
                                                  row["started_at"], now, state)
                continue
            test.stop(now, "Interrupted by a restart.")
            await app._storage.save_self_test(row["id"], test.device_id, test.started_at,
                                              now, test.to_dict())
            if not app._dry_run:
                await self._release(test.device_id)
            _log.info("Self-test of %s was interrupted by a restart: device released",
                      test.device_id)

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    async def results(self, device_id: str) -> dict[str, Any]:
        rows = await self._app._storage.load_self_tests(device_id)
        tests = [SelfTest.from_dict(r["state"]).public() for r in rows]
        running = self.test.public() if self.running_device == device_id and self.test else None
        tests = [t for t in tests if t["finished_at"] is not None]
        return {
            "device_id": device_id,
            "kind": self.kind_of(device_id),
            "available": self.kind_of(device_id) is not None,
            "running": running,
            "last": tests[0] if tests else None,
            "history": tests,
        }

    async def overview(self) -> dict[str, Any]:
        rows = await self._app._storage.load_self_tests(running=False)
        last: dict[str, Any] = {}
        for r in rows:
            if r["device_id"] not in last:
                last[r["device_id"]] = SelfTest.from_dict(r["state"]).public()
        return {
            "running": self.test.public() if self.running_device and self.test else None,
            "last": last,
        }


class StartBody(BaseModel):
    switch_ok: bool = False


def mount_self_test_api(api: FastAPI, app: Application) -> None:
    runner = app.self_tests

    def known(device_id: str) -> None:
        if device_id not in app._cfg.devices:
            raise HTTPException(status_code=404, detail=f"no device {device_id!r}")

    @api.get("/api/devices/{device_id}/self-test")
    async def get_self_test(device_id: str) -> dict:
        known(device_id)
        return await runner.results(device_id)

    @api.post("/api/devices/{device_id}/self-test")
    async def start_self_test(device_id: str, body: StartBody | None = None) -> dict:
        known(device_id)
        try:
            await runner.start(device_id, switch_ok=bool(body and body.switch_ok))
        except SelfTestRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await runner.results(device_id)

    @api.delete("/api/devices/{device_id}/self-test")
    async def stop_self_test(device_id: str) -> dict:
        known(device_id)
        if not await runner.stop(device_id):
            raise HTTPException(status_code=409, detail="No self-test of this device is running.")
        return await runner.results(device_id)

    @api.get("/api/self-tests")
    async def get_self_tests() -> dict:
        return await runner.overview()
