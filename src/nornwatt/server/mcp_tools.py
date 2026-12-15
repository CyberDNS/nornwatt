"""Read-only MCP server over the REST API, for debugging the live installation.

Every tool is a thin wrapper around a ``GET`` endpoint, served in-process
through the FastAPI app itself, so the MCP view can never drift from what the
API and the web UI show — and can never change anything.  Access control is
the one of the REST API (see ``remote_access``).

Times are ISO 8601; without an offset they are read as UTC.  All money is €,
energy kWh, power W unless a field name says otherwise.
"""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .remote_access import MCP_PATH

_READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)

_INSTRUCTIONS = """\
Read-only view of a running Nornwatt (home energy optimizer: batteries,
EV chargers, PV, dynamic tariffs). Nothing here changes the installation.

Good starting points:
- get_status: live grid power, prices, device states, current setpoints.
- get_plan: the active optimizer plan (per-slot flows, SoC, prices, intents),
  with a reason per device and slot (why it charges, discharges or holds).
- get_savings / get_savings_slots: savings against a simulated uncontrolled
  house, per rolling window or per accounting slot with all cost components.
- get_history: measured power/SoC per 5 minutes (kept ~2 weeks) or per hour
  (kept for good), and the battery-ledger history (kept ~8 days).
- get_alerts: what is wrong right now and was in the last days: devices
  that do not answer or do not follow, failed planning, missing prices or
  forecasts, devices released by the fail-safe.
- get_execution: per slot and device, the plan's intent vs. the setpoint sent
  vs. the measured power — did the control loop follow the plan?
- list_plan_snapshots / get_plan_snapshot: every past plan (kept ~8 days),
  including the day-ahead plan of each day (made shortly before midnight).
Savings: saving = uncontrolled cost - real cost. Both houses run on the same
measured load, PV and prices; the uncontrolled one is the same devices without
optimisation, each on its own logic (its baseline behaviour, a setting per
device; get_savings 'groups' names it): batteries store PV surplus and cover
the load at the meter they regulate on (one at the grid connection also feeds
a heat pump on its own tariff), a car charges as its charger would (by default
at once when plugged in) and reaches its charge plan's target by its time at
the latest. Battery energy is costed when used, at
its own house's ledger cost (charging moves the cost into the ledger), so
charging slots save nothing and the saving shows when stored energy is used.
So a house holding more stored energy looks worse until it uses it. What that
energy is expected to bring is the planned saving: get_savings 'planned' is
what the active plan expects per local day ('stored_at_end': energy the real
house still holds beyond the uncontrolled one when the plan ends, at the
plan's value of stored energy), and 'days' sets realized next to planned per
day ('day_ahead': what the plan made as the day began expected of it;
'components': the same per group, ids as in 'groups'). A
planned saving is a forecast of hours the next plan forecasts again: never
add it to a total. Held for later: every slot records ('held', per group:
batteries, each car by vehicle, each heating/cooling device) what the real
house holds beyond the uncontrolled one at its end: 'kwh' (negative = behind;
for a device the energy its thermostat needs to catch up, 'delta' the value
difference in the device's unit), 'cost_eur' (real minus uncontrolled; for a
device what the house that is ahead paid for the held kWh), 'value_eur_per_kwh' (what the plan active then expects of a
held kWh; a car's energy charged ahead is worth what the uncontrolled car pays
for it in the plan's forecast, at the prices of the hours it buys in, re-estimated
with every plan; what the forecast does not see bought keeps the value it was
charged ahead for, a car without one, also a guest, what charging later costs)
and 'expected_eur' = kwh x value - cost (in both directions: a
device that is behind can show a gain when its thermostat paid more than
catching up is expected to cost). 'saved' (the figure the UI shows) =
'real' (booked) + the change of expected_eur over the window: energy bought
for later does not read as a loss on the day it is bought. The expectation
is entered and released per group: energy held before it had a value enters
without a jump, and whatever was counted is released when the energy is used
or its value is lost, so over the life of held energy only the booked result
remains. Use 'saved' to
judge a window; 'real' alone dips on days the house charges for later.
Battery wear is a cost in both houses:
each kWh stored costs purchase price x (1 - capacity left after the rated
cycles) / (cycle life x capacity): only the capacity lost is wear. The plan's
minimum gain per stored kWh for a trade (a battery setting) is a planning
hurdle, not a cost: it is in no figure here. Wear is booked when
the stored energy is used (with its energy cost; wear on energy still stored
waits); it is part of component 'batteries' (their saving is net of wear),
and the totals carry 'real_wear' / 'uncontrolled_wear' (their difference is
the wear part). With power charges on the
default tariff (15-minute import above a threshold, the month's peak), both
houses pay them when an interval ends; component 'power_charges'.
get_status 'power_charges': running interval, month peak, allowed import.
"""


def build_mcp_server(api: FastAPI) -> MCPServer:
    """Create the MCP server; its tools query *api* in-process."""
    mcp = MCPServer(name="nornwatt", instructions=_INSTRUCTIONS)
    transport = httpx.ASGITransport(app=api)

    async def get(path: str, **params: Any) -> dict[str, Any]:
        query = {k: v for k, v in params.items() if v not in (None, "")}
        async with httpx.AsyncClient(transport=transport, base_url="http://mcp.internal") as client:
            response = await client.get(path, params=query, timeout=60.0)
        if response.status_code >= 400:
            raise ValueError(f"GET {path} failed ({response.status_code}): {response.text[:500]}")
        data = response.json()
        return data if isinstance(data, dict) else {"items": data}

    @mcp.tool(annotations=_READ_ONLY)
    async def get_status() -> dict[str, Any]:
        """Live snapshot: grid power, current prices, every device's state
        (power, SoC, availability), active setpoints and the battery ledger."""
        return await get("/api/status")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_alerts(hours: float = 168.0) -> dict[str, Any]:
        """Health checks: 'active' alerts (most severe first; severity info /
        warning / critical, 'since' = when the problem was first seen), the
        'history' of alerts cleared in the last *hours*, the 'catalog' of
        every alert that can be raised here and the 'channels' they are sent
        to (Home Assistant notifications, push, MQTT)."""
        return await get("/api/alerts", hours=hours)

    @mcp.tool(annotations=_READ_ONLY)
    async def get_version() -> dict[str, Any]:
        """Version of the running build: release, channel (``dev`` for builds
        of main) and git commit."""
        return await get("/api/version")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_plan() -> dict[str, Any]:
        """The active optimizer plan: per-slot flows (load, PV, storage, EV,
        stored energy, prices, marginal price), predicted economics and the
        control intents, each with the reason for it ('reason': a moment in
        it is named from now, the server's local time: '17:00' today,
        'tomorrow 17:00', else the weekday; a price it quotes that is not
        published yet says 'estimated'), the
        constraints limiting it ('binding_constraints') and, for batteries,
        the value of one more kWh stored ('energy_value_eur_per_kwh').
        'device_forced': the battery does this on its own whatever it is
        sent (it calibrates its state of charge); the plan only counts on it.
        'outlook': the flows of the days after the plan in coarse steps
        (each with its 'hours'), on estimated prices; the plan counts on
        them (a deadline or an expensive day after its horizon) but only the
        plan itself is carried out. 'solve': how the plan was solved (build,
        solve and polish seconds, variables / binaries / constraints, the gap
        reached, whether it stopped at the time limit, whether the previous
        plan's decisions were used as a start, repair rounds)."""
        return await get("/api/plan", detail="true")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_forecast() -> dict[str, Any]:
        """The aligned forecast series the optimizer plans on: import/export
        prices, PV and consumption per slot."""
        return await get("/api/forecast")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_savings(
        hours: float = 720.0, bucket: str | None = None, days: int | None = None,
    ) -> dict[str, Any]:
        """Savings over the last *days* local calendar days (today included;
        what the UI shows) or else the rolling window of the last *hours*:
        totals, one row per *bucket* ('hour', 'day' or 'week', local time;
        default by window length) and all-time totals. 'real' is the booked
        saving (uncontrolled cost - real cost); 'saved' adds the change of
        what the energy held for later is expected to bring ('expected', and
        'held_kwh' per kind, held at the end). 'figures': saved for today,
        the last 3 and 7 days, per group in 'by_group'. 'days': realized,
        saved, held and planned per local day for the last week and the days
        the plan reaches ('held_by_kind': held per kind, which do not net).
        For a day to come 'saved' is what the active plan adds to the saved
        figure that day (forecast saving + change of what is held then; the
        UI's forecast), today's rest is 'saved_rest'; 'planned' is the plan's
        booked saving alone and reads negative on a day that charges for
        later. 'planned': the active plan's expected saving in detail."""
        return await get("/api/savings", hours=hours, bucket=bucket, days=days)

    @mcp.tool(annotations=_READ_ONLY)
    async def get_savings_slots(start: str, end: str | None = None) -> dict[str, Any]:
        """Per accounting slot in [start, end) (max 31 days): ledger-based
        cost of the real and the uncontrolled house, both plain grid bills,
        the saving and the part booked for cars, and 'held': what the real
        house held beyond the uncontrolled one at the slot's end and what it
        was expected to bring. Use it to find *when* savings were made or
        lost."""
        return await get("/api/savings/slots", start=start, end=end)

    @mcp.tool(annotations=_READ_ONLY)
    async def get_history(
        start: str | None = None,
        end: str | None = None,
        hours: float = 24.0,
        device_ids: str = "",
        resolution: str = "auto",
    ) -> dict[str, Any]:
        """Mean power (W) and last SoC (%) per device and bucket, plus the
        battery ledger (cost basis, stored kWh). Window: [start, end] if start
        is given, otherwise the last *hours*. device_ids: comma-separated;
        default is storage, meters and PV. resolution: "5m" (kept ~2 weeks),
        "1h" (kept for good) or "auto" (5m up to 3 days, else 1h). pos_w /
        neg_w are the means of the positive and negative part of the power."""
        return await get("/api/history", start=start, end=end, hours=hours,
                         device_ids=device_ids, resolution=resolution)

    @mcp.tool(annotations=_READ_ONLY)
    async def get_execution(
        start: str, end: str | None = None, device_ids: str = ""
    ) -> dict[str, Any]:
        """Control execution log in [start, end) (max 8 days): per accounting
        slot and device the dominant intent mode, time-averaged planned power,
        setpoint sent and measured power (W, + = charge/consume).  observed =
        the device was in observe mode: setpoint_w is what would have been sent.
        device_ids: comma-separated; default all controlled devices."""
        return await get("/api/execution", start=start, end=end, device_ids=device_ids)

    @mcp.tool(annotations=_READ_ONLY)
    async def list_plan_snapshots(start: str, end: str | None = None) -> dict[str, Any]:
        """Stored plans made in [start, end): creation time and whether it is
        the day-ahead plan (made shortly before midnight for the coming day)."""
        return await get("/api/plan/snapshots", start=start, end=end)

    @mcp.tool(annotations=_READ_ONLY)
    async def get_plan_snapshot(
        at: str | None = None,
        day_ahead_date: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        """A stored plan in the get_plan format: the last plan made at or
        before *at*, or the day-ahead plan of local day *day_ahead_date*
        (YYYY-MM-DD). Give exactly one of them. start/end limit the flows and
        intents returned (a whole plan is large)."""
        return await get(
            "/api/plan/snapshot", at=at, day_ahead_date=day_ahead_date, start=start, end=end
        )

    @mcp.tool(annotations=_READ_ONLY)
    async def get_ledger() -> dict[str, Any]:
        """Per battery: stored energy, the planner's value of a stored kWh
        ('cost_basis_eur_per_kwh': starts from what was paid and follows the
        cheapest price the battery could be refilled at; the plan discharges
        only above it) and what the energy in it really cost to store
        ('paid_eur_per_kwh': what get_savings charges a used kWh with,
        battery wear included).  The
        two differ; compare savings with 'paid', plans with 'cost_basis'.
        'wear_eur_per_kwh': the battery's wear per stored kWh (share of
        capacity lost over the rated cycles); 'trade_margin_eur_per_kwh':
        what a grid trade must gain per stored kWh beyond losses and wear
        before the plan makes it (a planning hurdle, no cost)."""
        return await get("/api/ledger")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_config() -> dict[str, Any]:
        """Device ids, categories and connections, and the storage constraints (capacity, SoC
        limits, efficiencies, power limits). Contains no secrets."""
        return await get("/api/config")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_vehicles() -> dict[str, Any]:
        """Vehicles: where each one is (charger and since when, or away), its
        SoC (the car's last report, or estimated from the charger's energy
        since then), the power it charges with (``power_w``: its charger's
        measured power while it has its session there, null while away),
        charging goal and its status."""
        return await get("/api/vehicles")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_vehicle_plan(vehicle_id: str) -> dict[str, Any]:
        """One vehicle's weekly charging plan, day overrides and the resulting
        7-day targets."""
        return await get(f"/api/vehicles/{vehicle_id}/plan")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_chargers() -> dict[str, Any]:
        """EV chargers and the car at each one: a configured vehicle, a guest,
        or none; how it was assigned (default on plug-in or manual)."""
        return await get("/api/chargers")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_controllable() -> dict[str, Any]:
        """Controllable devices and what the control loop currently commands."""
        return await get("/api/controllable")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_learned_forecasts() -> dict[str, Any]:
        """Every learned model, each with a ``category``: ``consumption``
        (daily-energy forecasts, e.g. heat pump, household baseline), ``pv``
        (the PV forecast learned from the measured production: orientation,
        tilt, power, inverter limit, shading, snow, the correction by the last
        hour, measured vs. model per day), ``thermal`` (min/max devices such
        as the aquarium cooler) and
        ``storage`` (battery round-trip efficiency: configured vs. learned,
        the closed cycles it is based on, and whether the plan uses it)."""
        return await get("/api/learned")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_plan_inputs() -> dict[str, Any]:
        """What the optimizer would receive on its next run: device states,
        forecast series lengths, effective horizon and step count."""
        return await get("/api/debug/plan_inputs")

    return mcp


def mount_mcp_server(api: FastAPI) -> MCPServer:
    """Serve the MCP server at ``POST /mcp`` on *api*.

    Stateless JSON responses: every call stands alone, so no session state
    survives restarts or needs cleaning up.  The caller must run
    ``mcp.session_manager.run()`` for the app's lifetime (its lifespan).
    """
    mcp = build_mcp_server(api)
    app = mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",  # access is checked by ApiAccessMiddleware, not by Host header
    )
    api.router.routes.extend(app.routes)
    return mcp
