"""Application — main orchestrator for the Nornwatt platform.

Wires all platform components together and runs three concurrent async loops
(plus the fail-safe watchdog):

Polling loop (``poll_interval_s``, default 30 s)
    Reads current state from every registered device, persists it to the
    SQLite history store.
    After the very first tick it initialises the ``BatteryCostLedger`` from
    live SoC readings.

Planning loop (``plan_interval_s``, default 900 s)
    Runs on the slot grid, ``plan_lead_s`` (default 30 s) before a slot
    boundary, so each slot starts with a fresh plan (core/plan_schedule.py).
    Assembles an ``OptimizationContext`` from current device states, all
    forecast providers, and the tariff schedule, then runs the MILP
    optimizer and hands the plan to the ``ControlLoop``, which follows it
    from its next tick.

Control loop (``control_interval_s``, default 30 s)
    Builds a ``LiveSituation`` snapshot (grid power, current spot price,
    PV opportunity price, device states, elapsed dt) and calls
    ``ControlLoop.tick()``.  Each registered ``ControlContributor`` decides
    its desired setpoint; the loop sends commands and updates the ledger.

Fail-safe (core/control/failsafe.py)
    Every device is released to its own operation (``release()``) at start,
    reload and stop, while the plan is stale, and when a watchdog task sees
    no control tick for a while.

Usage (CLI)::

    python -m nornwatt               # uses ./config.yaml
    python -m nornwatt path/to/config.yaml

Usage (programmatic)::

    app = Application("config.yaml")
    await app.run_forever()          # blocks until SIGINT / SIGTERM
"""

from .application import Application

__all__ = ["Application"]
