"""Read-only MCP server over the REST API, for debugging the live installation.

Every tool is a thin wrapper around a ``GET`` endpoint, served in-process
through the FastAPI app itself, so the MCP view can never drift from what the
API and the web UI show — and can never change anything.  Access control is
the one of the REST API (see ``remote_access``).

Times are ISO 8601; without an offset they are read as UTC.  All money is in
the installation's currency (``currency`` of get_status / get_config, an ISO
4217 code), energy kWh, power W unless a field name says otherwise.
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
All money (prices per kWh, costs, savings, ledger values) is in the
installation's currency: 'currency' of get_status and get_config (ISO 4217
code, e.g. EUR or SEK); nothing is converted.

Good starting points:
- get_status: live grid power, prices, device states, current setpoints.
- get_plan: the active optimizer plan (per-slot flows, SoC, prices, intents),
  with a reason per device and slot (why it charges, discharges or holds).
- get_savings / get_savings_slots: savings against a simulated uncontrolled
  house, per rolling window or per accounting slot with all cost components.
  Each comparison profile (get_savings_profiles) is an uncontrolled house of
  its own with its own slots; default: the profile the UI starts with.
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
device in the comparison profile; get_savings 'groups' names it; a profile
can leave out the PV, whose value is then its 'pv' component, or a battery):
batteries store PV surplus and cover
the load at the meter they regulate on (one at the grid connection also feeds
a heat pump on its own tariff), a car charges as its charger would (by default
at once when plugged in) and reaches its charge plan's target by its time at
the latest. Battery energy is costed when used, at
its own house's ledger cost (charging moves the cost into the ledger), so
charging slots save nothing. Neutral holding: a saving is booked only when
it is realized. While one house has used (battery) or bought (car,
heating/cooling device) energy whose counterpart the other house still has
ahead of it, the cost difference of those kWh is not booked but set aside as
open money of the group; it is booked in the slot where the other house uses
or buys the counterpart, or when the held energy loses its use (shrinks
without a counterpart: self-consumption, calibration, PV filling the other
battery, a resync; a car's charge-ahead cut back to what its battery holds;
a car that leaves for good), as a loss if it is one. Over the life of held
energy the booked total is the same; only when it is booked changes. No plan
value or forecast is in 'saved' or 'real' (the same settled figure). Every
slot records ('held', per group: batteries, each car by vehicle, each
heating/cooling device) at its end: 'kwh' (energy the real house holds
beyond the uncontrolled one, negative = behind; for a device the energy its
thermostat needs to catch up, 'delta' the value difference in the device's
unit), 'cost' (what that energy cost, real minus uncontrolled; batteries:
at the ledgers' average cost, wear included), 'open' (the cost difference
set aside and not booked yet; for a device only what belongs to the head
start, energy beyond it has no counterpart and is booked as it occurs),
'held' (held for later, the figure every view shows: what one house has
already paid for energy it still holds beyond the other house, real minus
uncontrolled: > 0 the real house paid first, < 0 the uncontrolled one did;
for a car or device its 'open', for the batteries what their usable energy
held beyond the other house cost to store, wear aside, plus their 'open', so
a night charge shows what it cost and falls as the energy is used) and
'since' (since when it holds in that direction). Held money is shown next
to the saved figure, never added to it; saved plus its change is what the
two houses paid differently, wear aside. What the plan expects
is the planned saving: get_savings 'planned' is what the active plan expects
per local day ('stored_at_end': energy the real house still holds beyond the
uncontrolled one when the plan ends, at the plan's value of stored energy),
and 'days' sets saved next to planned per day ('day_ahead': what the plan
made as the day began expected of it; 'components': the same per group, ids
as in 'groups'). A planned saving is a forecast of hours the next plan
forecasts again: never add it to a total.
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
        the value of one more kWh stored ('energy_value_per_kwh').
        'device_forced': the battery does this on its own whatever it is
        sent (it calibrates its state of charge); the plan only counts on it.
        'outlook': the flows of the days after the plan in coarse steps
        (each with its 'hours'), on estimated prices; the plan counts on
        them (a deadline or an expensive day after its horizon) but only the
        plan itself is carried out. 'solve': how the plan was solved (build,
        solve and polish seconds, variables / binaries / constraints, the gap
        reached, whether it stopped at the time limit, whether the previous
        plan's decisions were used as a start, repair rounds, whether the
        first solve found no plan by its time limit and whether the retry
        with every car's goal found one, the cars whose charging goal was
        left out and why: 'infeasible' or 'time_limit')."""
        return await get("/api/plan", detail="true")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_forecast() -> dict[str, Any]:
        """The aligned forecast series the optimizer plans on: import/export
        prices, PV and consumption per slot."""
        return await get("/api/forecast")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_savings(
        hours: float = 720.0, bucket: str | None = None, days: int | None = None,
        profile: int | None = None,
    ) -> dict[str, Any]:
        """Savings over the last *days* local calendar days (today included;
        what the UI shows) or else the rolling window of the last *hours*:
        totals, one row per *bucket* ('hour', 'day' or 'week', local time;
        default by window length) and all-time totals. 'real' and 'saved' are
        the settled saving (uncontrolled cost - real cost, completed
        comparisons only); 'open' / 'open_by_kind': held for later at the
        end: what one house has already paid for energy it still holds
        beyond the other house (> 0 the real house), not booked yet.
        'figures': saved for today, the last 3 and 7 days, per group in
        'by_group', with what is held now ('open', 'open_by_kind',
        'held_by_group': open (held for later), kwh, cost, set_aside (its
        part not booked yet), delta, since); 'window': the same figure for *days*, per group (null for a rolling
        *hours* window). Each figure has a 'state' ('group_states' per
        group): 'not_measured' (no slot of the profile or of that group in
        the window: the figure is null, not 0), 'measuring' (the profile's
        first slot, 'since', is less than a day old) or 'measured'. 'days': saved and open (at the day's end) per local day for
        the last week, and 'planned' for today and the days the plan reaches.
        'planned': the active plan's expected saving in detail (a forecast,
        never part of a total). *profile*: id of the comparison profile
        (get_savings_profiles; default: the default one); 'since': its first
        recorded slot, nothing before."""
        return await get("/api/savings", hours=hours, bucket=bucket, days=days, profile=profile)

    @mcp.tool(annotations=_READ_ONLY)
    async def get_savings_slots(
        start: str, end: str | None = None, profile: int | None = None,
    ) -> dict[str, Any]:
        """Per accounting slot in [start, end) (max 31 days): ledger-based
        cost of the real and the uncontrolled house, both plain grid bills,
        the settled saving and the part booked for cars, and 'held': what the
        real house held beyond the uncontrolled one at the slot's end, the
        money set aside for it ('open') and held for later ('held', what one
        house has already paid for it). Use it to find *when* savings were made or
        lost. *profile*: as for get_savings."""
        return await get("/api/savings/slots", start=start, end=end, profile=profile)

    @mcp.tool(annotations=_READ_ONLY)
    async def get_savings_profiles() -> dict[str, Any]:
        """The comparison profiles: each an uncontrolled house the real one is
        compared with ('kind': 'builtin' levels from no PV and no battery up,
        or 'user'), what every device does in it ('devices'; 'added': the
        device came after the profile and runs with its default), its Home
        Assistant entities and since when it has data ('since'; 'pending':
        being filled from the history). A built-in that is the same house as
        a user profile is not listed (still recorded). 'default': the profile
        used when none is given."""
        return await get("/api/savings/profiles")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_savings_levels(days: int = 7) -> dict[str, Any]:
        """What each built-in level brought over the last *days* local days
        (today included, max 366): per step between neighbouring built-in
        levels ('steps': PV, Battery, Night timer, Smart wallbox, Nornwatt;
        'from' / 'to' the levels it spans, 'folded' levels left out on this
        installation whose effect is in it) the settled saving of the level
        below minus that of the level above, cumulated per point of 't'
        ('step_minutes': per slot up to 7 days, per hour beyond). The steps
        add up to 'total' (the saving against the first level, "No PV/battery"); a step can be
        negative. 'open': held for later at the end per step (what one house
        has already paid for energy it still holds beyond the other), never
        in a step. It starts at 'start', the later of the window's start and the
        newest level's first slot; 'pending': levels being recomputed from the
        history (no figures until done). 'state': 'not_measured' (no slot
        in the window: no 'final'), 'measuring' (the levels have less than a
        day of data) or 'measured'. User profiles are not part of it."""
        return await get("/api/savings/levels", days=days)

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
        ('cost_basis_per_kwh': starts from what was paid and follows the
        cheapest price the battery could be refilled at; the plan discharges
        only above it) and what the energy in it really cost to store
        ('paid_per_kwh': what get_savings charges a used kWh with,
        battery wear included).  The
        two differ; compare savings with 'paid', plans with 'cost_basis'.
        'wear_per_kwh': the battery's wear per stored kWh (share of
        capacity lost over the rated cycles); 'trade_margin_per_kwh':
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
        charging goal and its status.  ``next_days``: the target of each
        upcoming day with its ``day_type`` (``type``, ``label``, ``source``:
        manual, holiday, default, household or people; ``detail``), null
        without people or calendar entries."""
        return await get("/api/vehicles")

    @mcp.tool(annotations=_READ_ONLY)
    async def get_vehicle_plan(vehicle_id: str) -> dict[str, Any]:
        """One vehicle's weekly charging plan, day overrides, its charge target
        per day type (``day_type_targets``: ``weekly``, ``none`` or ``target``)
        and the resulting 7-day targets, each with its day type and where that
        came from (``day_type``: ``type``, ``label``, ``source``, ``detail``)."""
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
        (daily-energy forecasts, e.g. heat pump, household baseline; ``cycle``:
        the on/off cycle of a device that runs and pauses — power while on,
        typical run and pause length by daily energy, cycles seen and needed,
        spikes left out — and whether the short-term forecast from its current
        state is in use, else ``reason``; in use: ``on``, ``since``, ``until``
        (the end of the corrected window), ``end`` (when the current run or
        pause likely ends: ``p50`` the median, ``p25``/``p75`` the middle
        half; null when not within the window), ``next_start`` (a running
        device: the likely start of its next run) and ``run_min`` (a paused
        device: how long the run it starts likely lasts)), ``pv``
        (the PV forecast learned from the measured production: orientation,
        tilt, power, inverter limit, shading, snow, the correction by the last
        hour, measured vs. model per day), ``thermal`` (min/max devices such
        as the aquarium cooler) and
        ``storage`` (battery round-trip efficiency: configured vs. learned,
        the closed cycles it is based on, and whether the plan uses it) and
        ``switched`` (the power a switched load draws while on, learned from
        its plug's power sensor: learned vs. configured, the on-time and runs
        it rests on, and which value the plan uses)."""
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
