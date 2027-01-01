"""MQTT Discovery publisher for EV charging entities.

Publishes one HA device per EV chargepoint (keyed by asset_id) containing:
  - sensor:        soc, range, charging_state, charging_mode, target_soc,
                   deadline (read-only)
  - binary_sensor: override_active, plugged                  (read-only)
  - number:        target_soc_set   (writable — stages SoC)
  - date:          deadline_date    (writable — stages date, asset local tz)
  - time:          deadline_time    (writable — stages time, asset local tz)
  - switch:        override_active  (ON = apply staged, OFF = revert to schedule)
  - weekly plan, per weekday (config entities, written straight to the plan):
      number  weekly_{day}_soc      target SoC
      time    weekly_{day}_time     departure time (asset local tz)
      switch  weekly_{day}_enabled  whether the day has a target at all

Setting the number/date/time pickers updates staged values only — the optimizer
is not affected until the switch is turned ON. Turning the switch OFF reverts
the optimizer to the schedule but keeps the staged values intact so the user
can re-enable with the same settings.

Availability is deliberately NOT tied to whether the car is plugged in:
  - ``nornwatt/status`` (LWT) — Nornwatt is running; gates
    every entity.
  - ``nornwatt/ev/{asset_id}/available`` — chargepoint data (SoC) is
    readable; additionally gates the SoC and plug sensors.
Plug state is exposed separately via the ``plugged`` binary_sensor.
  - ``nornwatt/ev/{asset_id}/range_available`` — the chargepoint
    reports a vehicle range (``DeviceState.extra["range_km"]``); gates the
    range sensor, so a car without range data shows "unavailable".

Live readings (``publish_readings``, every control tick, published only on
change and re-published on every reconnect): ``available``, ``soc``,
``range_available``, ``range``, ``plugged``.  Goal / override / staged values
are published after each planning cycle (``publish_states``).

Live charging status (``publish_live_states``, every control tick, published
only on change and re-published on every reconnect):
  - ``charging_state`` — the active plan slot's mode, exactly what the UI
    shows: ``charge_from_pv`` | ``charge_from_grid`` | ``charge_phase2`` |
    ``idle`` | ``force_charging`` | ``disabled``
    (see ``core.models.ev_current_mode``).
  - ``charging_mode`` — the openWB mode Nornwatt currently commands:
    ``instant_charging`` | ``pv_charging`` | ``stop``, or ``disconnected``
    (car not connected, nothing sent) / ``disabled`` (chargepoint disabled,
    hands off).  See the sentinel encoding in ``assets/ev.py``.

Price curve
-----------
Two sensors on the "Nornwatt" device, fed from one retained topic
after every planning cycle (``publish_price_curve``):

  - ``sensor.nornwatt_electricity_price`` — current import price; its
    attributes hold the whole curve (``columns`` + ``data`` rows of
    ``[epoch_ms, price, effective, feed_in, estimated]``) for ApexCharts.
  - ``sensor.nornwatt_effective_electricity_price`` — current
    effective price (see ``core/price_curve.py``).

Device sub-devices
------------------
Every configured device whose readings do not already come from Home
Assistant (Modbus, Zendure, openWB MQTT, Tibber, differential, ioBroker …)
gets its own HA device, linked to the "Nornwatt" device via
``via_device`` so it shows up as one of its sub-devices.  See
``select_discovery_devices`` for which devices qualify.  Entities are created
lazily: a sensor's discovery config is published the first time the device
reports a value for it (``power_w``, ``energy_kwh``, ``soc_pct`` and the
known ``extra`` keys in ``_DEVICE_FIELDS``), so a device only gets the
sensors it can actually fill.  Values are published per control tick, only
on change, under ``nornwatt/device/{device_id}/…``; each device has
its own availability topic.

Alerts
------
With ``alerts`` (the catalog of possible alerts, ``core/health.catalog``) every
alert is a ``binary_sensor`` (device class ``problem``) on the "Nornwatt"
device: on while the alert is active, with its severity, text and start as
attributes.  Two sensors summarise them: the number of active alerts (with
the list as attributes) and the highest severity (``none``, ``info``,
``warning``, ``critical``).  The entities exist from the start, so an
automation can be built on an alert before it is raised for the first time;
those of alerts that can no longer occur (a removed device) are removed.

Savings KPIs
------------
With ``savings_kpis=True`` one more HA device, "Nornwatt", carries
a cumulative monetary total (``state_class: total``) per comparison profile
(``core/savings/profiles``): the real savings against that profile's
simulated uncontrolled house, and what the active plan expects of today and
tomorrow.  Each profile has its own state topic and entities, named after
its entity id (``savings_entity_ids``); user profile 1 (entity id
``savings``) has those of before profiles.  Home Assistant's long-term
statistics turn the totals into any period (utility meter, statistics
cards).  See ``core/savings/`` for how the numbers are computed.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import aiomqtt

from ..assets.ev import EvChargingAsset, EvChargingGoal, EvWeeklyTarget
from ..core import regional
from ..core.alerts import AlertDef
from ..core.config import MqttConfig
from ..core.models import DeviceState
from ..core.price_curve import PriceSlot, current_slot, price_curve_payload
from .alert_entities import (
    _ALERT_OBJECT_PREFIX,
    _alert_discovery_configs,
    _alert_payload,
    _alert_topic,
)
from .device_entities import (
    DiscoveryDevice,
    _device_fields_present,
    _device_reading_messages,
    _device_sensor_config,
    _reading_messages,
    device_config_topics,
)
from .ev_entities import (
    _GUEST_BASE,
    GUEST_MODE_OPTIONS,
    NO_CHARGER,
    _build_state_messages,
    _charger_of_option,
    _charger_select_state,
    _discovery_configs,
    _guest_mode_select_config,
    _guest_select_config,
    _parse_weekly_command,
    _weekly_state_messages,
)
from .legacy import (
    _REMOVED_SAVINGS_UIDS,
    _VEHICLE_OBJECT_PREFIX,
    _legacy_topics,
    _stale_vehicle_topics,
)
from .price_entities import _price_discovery_configs
from .savings_entities import (
    _PLANNED_SENSORS,
    _SAVINGS_SENSORS,
    _savings_discovery_configs,
    _savings_topic,
)
from .topics import (
    _ALERT_SUMMARY_TOPIC,
    _BASE,
    _DISC,
    _FIRST_ENTITY,
    _PRICE_ATTR_TOPIC,
    _PRICE_TOPIC,
    _STATUS_TOPIC,
)

_log = logging.getLogger(__name__)

_RECONNECT_DELAY_S = 30
# What Home Assistant gets to drop removed discovery entities before the new ones come.
_STALE_REMOVAL_PAUSE_S = 1.0


class EvMqttPublisher:
    """Manages MQTT Discovery registration and state publishing for EV assets."""

    def __init__(
        self,
        cfg: MqttConfig,
        assets: list[EvChargingAsset],
        on_stage: Callable[[str, float, datetime], Awaitable[None]],
        on_enable_override: Callable[[str], Awaitable[None]],
        on_disable_override: Callable[[str], Awaitable[None]],
        on_set_weekly: Callable[[str, int, dict[str, Any]], Awaitable[None]] | None = None,
        savings_kpis: bool = False,
        devices: list[DiscoveryDevice] | None = None,
        remove_stale_vehicles: bool = False,
        chargers: list[tuple[str, str]] | None = None,
        on_select_charger: Callable[[str | None, str | None], Awaitable[None]] | None = None,
        on_set_guest_mode: Callable[[str], Awaitable[None]] | None = None,
        alerts: list[AlertDef] | None = None,
        identities: dict[str, str] | None = None,
        kept_identities: set[str] | None = None,
        retired_identities: list[str] | None = None,
    ) -> None:
        # The id each device's entities have in Home Assistant where it is not
        # the device id (core/device_ids): kept when an id changed.
        self._identities = dict(identities or {})
        # Identities of vanished devices whose entities stay, and those whose
        # entities are removed (a device's own before its data moved to it).
        self._kept_identities = set(kept_identities or ())
        self._retired_identities = list(retired_identities or ())
        # The alerts that can be raised (None: alerts are not published).
        self._alert_defs = alerts
        self.connected = False
        """Connected to the broker (health check)."""
        # Remove vehicle entities from Home Assistant that this configuration
        # no longer has (see _stale_vehicle_topics).
        self._remove_stale_vehicles = remove_stale_vehicles
        # (charger id, label) of every charger, for the charger selects.
        self._chargers = list(chargers or [])
        self._on_select_charger = on_select_charger
        self._on_set_guest_mode = on_set_guest_mode
        self._savings_kpis = savings_kpis
        self._devices = list(devices or [])
        # Discovery configs of device sensors seen so far (topic → payload)
        # — created lazily as readings appear, re-published on reconnect.
        self._device_configs: dict[str, str] = {}
        # Last published KPI payload per profile entity id — re-published on
        # every (re)connect.
        self._savings_payloads: dict[str, str] = {}
        # (entity id, name) of every comparison profile.
        self._savings_profiles: list[tuple[str, str]] = [(_FIRST_ENTITY, "")]
        # Last price curve — attributes re-published on reconnect; the state
        # topic goes through _live_states like the other live values.
        self._price_slots: list[PriceSlot] = []
        self._price_attrs: str | None = None
        self._cfg = cfg
        self._assets = assets
        self._on_stage = on_stage
        self._on_enable_override = on_enable_override
        self._on_disable_override = on_disable_override
        self._on_set_weekly = on_set_weekly
        # Latest weekly plans per asset — re-published on every (re)connect.
        self._weekly_plans: dict[str, dict[int, EvWeeklyTarget]] = {}
        self._queue: asyncio.Queue[tuple[str, str, bool]] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        # Cached staged values per asset — updated on each publish_states call.
        # Used to fill the other half when only date or only time changes.
        self._cached_staged: dict[str, tuple[float, datetime]] = {}
        # Last live-state payload per topic — dedups the per-tick publishes
        # and is re-published on every (re)connect.
        self._live_states: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="mqtt_publisher")

    async def stop(self) -> None:
        # A clean disconnect does not fire the LWT — mark offline explicitly.
        # Best effort: drained by the publish loop if still connected.
        await self._queue.put((_STATUS_TOPIC, "offline", True))
        try:
            await asyncio.wait_for(self._queue.join(), timeout=2)
        except asyncio.TimeoutError:
            pass
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    # ------------------------------------------------------------------
    # Called by the planning loop after each optimizer cycle
    # ------------------------------------------------------------------

    async def publish_states(
        self,
        goals: list[EvChargingGoal],
        device_states: dict[str, DeviceState],
        overrides: dict[str, tuple[float, datetime]],
        staged: dict[str, tuple[float, datetime]],
    ) -> None:
        self._cached_staged = dict(staged)
        goals_by_asset = {g.asset_id: g for g in goals}
        for asset in self._assets:
            goal = goals_by_asset.get(asset.asset_id)
            state = device_states.get(asset.asset_id)
            staged_for_asset = staged.get(asset.asset_id)
            override_active = asset.asset_id in overrides
            for topic, payload, retain in _build_state_messages(
                asset, goal, state, staged_for_asset, override_active
            ):
                await self._queue.put((topic, payload, retain))

    async def publish_live_states(
        self, states: dict[str, tuple[str | None, str | None]]
    ) -> None:
        """Publish ``(charging_state, charging_mode)`` per asset_id.

        Called on every control tick; only changed values are queued.  A
        ``None`` entry leaves that topic untouched.
        """
        for asset_id, (charging_state, charging_mode) in states.items():
            base = f"{_BASE}/{asset_id}"
            await self._queue_if_changed([
                (f"{base}/charging_state", charging_state),
                (f"{base}/charging_mode", charging_mode),
            ])

    async def publish_readings(self, device_states: dict[str, DeviceState]) -> None:
        """Publish each EV's live readings (SoC, range, plug state).

        Called on every control tick with the latest polled states; only
        changed values are queued.
        """
        for asset in self._assets:
            label = next((lbl for cid, lbl in self._chargers if cid == asset.device_id), None)
            vehicle = device_states.get(asset.asset_id)
            await self._queue_if_changed(_reading_messages(
                asset, vehicle,
                device_states.get(asset.device_id) if asset.device_id else None,
                label,
            ))
            if self._chargers:
                status = vehicle.extra.get("charger_status") if vehicle is not None else None
                await self._queue_if_changed([(
                    f"{_BASE}/{asset.asset_id}/charger_select",
                    _charger_select_state(status, self._chargers),
                )])
        if self._chargers:
            here = next(((lbl, st) for cid, lbl in self._chargers
                         if (st := device_states.get(cid)) is not None and st.extra.get("guest_here")),
                        None)
            mode = here[1].extra.get("guest_mode") if here else None
            mode_option = next((o for o, m in GUEST_MODE_OPTIONS.items() if m == mode), "PV")
            await self._queue_if_changed([
                (f"{_GUEST_BASE}/charger_select", here[0] if here else NO_CHARGER),
                (f"{_GUEST_BASE}/mode", mode_option),
            ])
        for device in self._devices:
            state = device_states.get(device.device_id)
            for field in _device_fields_present(device, state):
                topic, config = _device_sensor_config(device, field)
                if topic not in self._device_configs:
                    payload = json.dumps(config)
                    self._device_configs[topic] = payload
                    await self._queue.put((topic, payload, True))
            await self._queue_if_changed(_device_reading_messages(device, state))

    async def publish_alerts(self, summary: dict[str, Any]) -> None:
        """Publish the state of every alert and the summary (``AlertRegistry.summary``).

        Called after every evaluation of the health checks; only changed
        values are queued."""
        if self._alert_defs is None:
            return
        active = {a["key"]: a for a in summary.get("active", [])}
        msgs: list[tuple[str, str | None]] = [
            (_alert_topic(d.key), _alert_payload(active.get(d.key))) for d in self._alert_defs
        ]
        msgs.append((_ALERT_SUMMARY_TOPIC, json.dumps({
            "count": summary.get("count", 0),
            "severity": summary.get("severity") or "none",
            "alerts": [
                {k: a.get(k) for k in ("key", "severity", "title", "device_id", "since")}
                for a in summary.get("active", [])
            ],
        })))
        await self._queue_if_changed(msgs)

    async def _queue_if_changed(self, msgs: list[tuple[str, str | None]]) -> None:
        """Queue retained messages whose payload differs from the last one
        sent (``None`` leaves the topic untouched)."""
        for topic, payload in msgs:
            if payload is None or self._live_states.get(topic) == payload:
                continue
            self._live_states[topic] = payload
            await self._queue.put((topic, payload, True))

    async def publish_weekly_plans(
        self, plans: dict[str, dict[int, EvWeeklyTarget]]
    ) -> None:
        """Publish every asset's weekly plan (call at startup and on change)."""
        self._weekly_plans = {aid: dict(rows) for aid, rows in plans.items()}
        for asset in self._assets:
            for msg in _weekly_state_messages(asset, self._weekly_plans.get(asset.asset_id, {})):
                await self._queue.put(msg)

    async def set_savings_profiles(self, profiles: list[tuple[str, str]]) -> None:
        """The comparison profiles to publish: ``(entity id, name)`` each.
        New ones, and ones whose name changed, get their entities now (and on
        every reconnect)."""
        known = set(self._savings_profiles)
        new = [p for p in profiles if p not in known]
        self._savings_profiles = list(profiles)
        if not self._savings_kpis:
            return
        for entity_id, name in new:
            for topic, payload in _savings_discovery_configs(entity_id, name):
                await self._queue.put((topic, json.dumps(payload), True))

    async def remove_savings_profile(self, entity_id: str) -> None:
        """Remove a deleted profile's entities from Home Assistant."""
        self._savings_profiles = [p for p in self._savings_profiles if p[0] != entity_id]
        self._savings_payloads.pop(entity_id, None)
        if not self._savings_kpis:
            return
        for topic, _payload in _savings_discovery_configs(entity_id, ""):
            await self._queue.put((topic, "", True))
        await self._queue.put((_savings_topic(entity_id), "", True))

    async def publish_savings(
        self, totals: dict[str, float | None], planned: dict[str, float | None] | None = None,
        entity_id: str = _FIRST_ENTITY,
    ) -> None:
        """Publish a profile's cumulative savings totals (in the currency,
        ``_SAVINGS_SENSORS``; None: nothing measured yet, the sensor is
        unknown) and what the active plan expects of today and tomorrow
        (``_PLANNED_SENSORS``; None: not known)."""
        if not self._savings_kpis:
            return
        payload: dict[str, float | None] = {}
        for key, _, _ in _SAVINGS_SENSORS:
            total = totals.get(key, 0.0)
            payload[key] = None if total is None else round(float(total), 4)
        for key, _, _ in _PLANNED_SENSORS:
            value = (planned or {}).get(key)
            payload[key] = None if value is None else round(float(value), 4)
        self._savings_payloads[entity_id] = json.dumps(payload)
        await self._queue.put((_savings_topic(entity_id), self._savings_payloads[entity_id], True))

    async def publish_price_curve(self, slots: list[PriceSlot], step_minutes: int) -> None:
        """Publish the price curve — current prices as state, the curve as attributes."""
        self._price_slots = list(slots)
        attrs = json.dumps(price_curve_payload(slots, step_minutes), separators=(",", ":"))
        self._price_attrs = attrs
        # Attributes first, so the state update renders with the new curve.
        await self._queue.put((_PRICE_ATTR_TOPIC, attrs, True))
        await self.publish_current_price()

    async def publish_current_price(self) -> None:
        """Publish the current slot's prices (call on every control tick).

        Only queued when the slot's values change, so this is cheap.
        """
        if not self._price_slots:
            return
        cur = current_slot(self._price_slots, datetime.now(timezone.utc))
        state = json.dumps({
            "price": round(cur.import_price, 4) if cur else None,
            "effective": (
                round(cur.effective_price, 4)
                if cur and cur.effective_price is not None else None
            ),
        })
        await self._queue_if_changed([(_PRICE_TOPIC, state)])

    # ------------------------------------------------------------------
    # Internal loop
    # ------------------------------------------------------------------

    async def _run(self) -> None:
        while True:
            try:
                await self._connect_and_run()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _log.warning("MQTT disconnected: %s — reconnecting in %ds", exc, _RECONNECT_DELAY_S)
                await asyncio.sleep(_RECONNECT_DELAY_S)

    async def _connect_and_run(self) -> None:
        kwargs: dict[str, Any] = {
            "hostname": self._cfg.host,
            "port": self._cfg.port,
            "will": aiomqtt.Will(_STATUS_TOPIC, "offline", qos=1, retain=True),
        }
        if self._cfg.username:
            kwargs["username"] = self._cfg.username
        if self._cfg.password:
            kwargs["password"] = self._cfg.password

        async with aiomqtt.Client(**kwargs) as client:
            _log.info("MQTT connected to %s:%d", self._cfg.host, self._cfg.port)
            self.connected = True
            if self._remove_stale_vehicles:   # not in a dry run: that is someone else's broker
                await self._remove_legacy_entities(client)
            await self._publish_discovery(client)
            await client.publish(_STATUS_TOPIC, "online", qos=1, retain=True)
            for entity_id, savings_payload in list(self._savings_payloads.items()):
                await client.publish(_savings_topic(entity_id), savings_payload, retain=True)
            if self._price_attrs is not None:
                await client.publish(_PRICE_ATTR_TOPIC, self._price_attrs, retain=True)
            # Live states change rarely and are deduped, so the broker may
            # have lost them (restart without persistence) — re-send.
            for topic, payload in list(self._live_states.items()):
                await client.publish(topic, payload, retain=True)
            for asset in self._assets:
                slug = asset.asset_id
                await client.subscribe(f"{_BASE}/{slug}/target_soc/set")
                await client.subscribe(f"{_BASE}/{slug}/deadline_date/set")
                await client.subscribe(f"{_BASE}/{slug}/deadline_time/set")
                await client.subscribe(f"{_BASE}/{slug}/override/set")
                await client.subscribe(f"{_BASE}/{slug}/weekly/+/+/set")
                await client.subscribe(f"{_BASE}/{slug}/charger_select/set")
            if self._chargers:
                await client.subscribe(f"{_GUEST_BASE}/charger_select/set")
                await client.subscribe(f"{_GUEST_BASE}/mode/set")
                for topic, payload, retain in _weekly_state_messages(
                    asset, self._weekly_plans.get(slug, {})
                ):
                    await client.publish(topic, payload, retain=retain)

            try:
                async with asyncio.TaskGroup() as tg:
                    tg.create_task(self._drain_queue(client))
                    tg.create_task(self._handle_messages(client))
            finally:
                self.connected = False

    async def _drain_queue(self, client: aiomqtt.Client) -> None:
        while True:
            topic, payload, retain = await self._queue.get()
            try:
                await client.publish(topic, payload, retain=retain)
            except Exception as exc:
                _log.warning("MQTT publish error topic=%r: %s", topic, exc)
            finally:
                self._queue.task_done()

    async def _handle_messages(self, client: aiomqtt.Client) -> None:
        async for message in client.messages:
            topic = str(message.topic)
            payload = (
                message.payload.decode()
                if isinstance(message.payload, bytes)
                else str(message.payload)
            )
            try:
                await self._dispatch(topic, payload)
            except Exception as exc:
                _log.warning("MQTT command error topic=%r: %s", topic, exc)

    async def _dispatch(self, topic: str, payload: str) -> None:
        # nornwatt/guest/charger_select/set
        if topic == f"{_GUEST_BASE}/charger_select/set":
            await self._select_charger(None, payload)
            return
        if topic == f"{_GUEST_BASE}/mode/set":
            mode = GUEST_MODE_OPTIONS.get(payload)
            if mode is None or self._on_set_guest_mode is None:
                _log.info("MQTT guest mode: %r is not an option", payload)
                return
            try:
                await self._on_set_guest_mode(mode)
            except ValueError as exc:
                _log.warning("MQTT guest mode: %s", exc)
            self._live_states.pop(f"{_GUEST_BASE}/mode", None)
            return
        # nornwatt/vehicle/{vehicle_id}/{cmd}/set
        parts = topic.split("/")
        if len(parts) < 5:
            return
        asset_id = parts[2]
        cmd = parts[3]
        asset = next((a for a in self._assets if a.asset_id == asset_id), None)
        if asset is None:
            _log.warning("MQTT command for unknown asset: %r", asset_id)
            return

        if cmd == "charger_select":
            await self._select_charger(asset_id, payload)
            return

        if cmd == "weekly":
            # nornwatt/ev/{asset_id}/weekly/{day}/{field}/set
            if len(parts) != 7 or self._on_set_weekly is None:
                return
            change = _parse_weekly_command(parts[4], parts[5], payload)
            if change is None:
                _log.warning("MQTT weekly command invalid: topic=%r payload=%r", topic, payload)
                return
            weekday, changes = change
            _log.info("MQTT weekly plan: %r weekday=%d %s", asset_id, weekday, changes)
            await self._on_set_weekly(asset_id, weekday, changes)
            return

        tz = regional.site_zone()

        if cmd == "override":
            if payload.upper() in ("ON", "TRUE", "1"):
                _log.info("MQTT override ON: %r", asset_id)
                await self._on_enable_override(asset_id)
            else:
                _log.info("MQTT override OFF: %r", asset_id)
                await self._on_disable_override(asset_id)

        elif cmd == "target_soc":
            try:
                soc = float(payload)
            except ValueError:
                _log.warning("MQTT target_soc invalid payload: %r", payload)
                return
            _, deadline = self._resolve_staged(asset_id, asset, tz)
            _log.info("MQTT stage target_soc: %r → %.0f%% by %s", asset_id, soc, deadline)
            await self._on_stage(asset_id, soc, deadline)

        elif cmd == "deadline_date":
            # HA date entity sends YYYY-MM-DD
            try:
                new_date = date.fromisoformat(payload)
            except ValueError:
                _log.warning("MQTT deadline_date invalid payload: %r", payload)
                return
            soc, current_deadline = self._resolve_staged(asset_id, asset, tz)
            local_deadline = current_deadline.astimezone(tz)
            new_local = datetime(
                new_date.year, new_date.month, new_date.day,
                local_deadline.hour, local_deadline.minute, 0,
                tzinfo=tz,
            )
            dt_utc = new_local.astimezone(timezone.utc)
            _log.info("MQTT stage deadline_date: %r → %s (soc=%.0f%%)", asset_id, dt_utc, soc)
            await self._on_stage(asset_id, soc, dt_utc)

        elif cmd == "deadline_time":
            # HA time entity sends HH:MM:SS in local time
            try:
                new_time = time.fromisoformat(payload)
            except ValueError:
                _log.warning("MQTT deadline_time invalid payload: %r", payload)
                return
            soc, current_deadline = self._resolve_staged(asset_id, asset, tz)
            local_deadline = current_deadline.astimezone(tz)
            new_local = datetime(
                local_deadline.year, local_deadline.month, local_deadline.day,
                new_time.hour, new_time.minute, 0,
                tzinfo=tz,
            )
            # If new time has already passed today, advance to tomorrow
            if new_local <= datetime.now(tz):
                new_local += timedelta(days=1)
            dt_utc = new_local.astimezone(timezone.utc)
            _log.info("MQTT stage deadline_time: %r → %s (soc=%.0f%%)", asset_id, dt_utc, soc)
            await self._on_stage(asset_id, soc, dt_utc)

    async def _select_charger(self, vehicle_id: str | None, option: str) -> None:
        """A car's (``None``: the guest's) charger select was set."""
        if self._on_select_charger is None:
            return
        charger_id = _charger_of_option(option, self._chargers)
        who = vehicle_id or "guest"
        if charger_id is False:
            _log.info("MQTT charger select %s: %r is not a charger", who, option)
            return
        _log.info("MQTT charger select: %s → %s", who, charger_id or "none")
        try:
            await self._on_select_charger(vehicle_id, charger_id)
        except ValueError as exc:
            _log.warning("MQTT charger select %s: %s", who, exc)
        # Re-publish what it really is on the next tick.
        topic = f"{_BASE}/{vehicle_id}/charger_select" if vehicle_id else f"{_GUEST_BASE}/charger_select"
        self._live_states.pop(topic, None)

    def _resolve_staged(
        self, asset_id: str, asset: EvChargingAsset, tz: ZoneInfo
    ) -> tuple[float, datetime]:
        """Return (soc, deadline) from cached staged values, or sensible defaults."""
        if asset_id in self._cached_staged:
            return self._cached_staged[asset_id]
        # Default: charge_limit SoC, next 06:00 local
        tomorrow = datetime.now(tz) + timedelta(days=1)
        default_deadline = tomorrow.replace(hour=6, minute=0, second=0, microsecond=0)
        return asset.charge_limit_soc_pct, default_deadline.astimezone(timezone.utc)

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    async def _remove_legacy_entities(self, client: aiomqtt.Client) -> None:
        """Clear what Energy Assistant (the former name) left on the broker."""
        legacy = await _legacy_topics(client)
        for topic in sorted(legacy):
            await client.publish(topic, "", retain=True)
        if legacy:
            _log.info("MQTT: removed %d retained topics of Energy Assistant (now Nornwatt)",
                      len(legacy))

    async def _publish_discovery(self, client: aiomqtt.Client) -> None:
        vehicle_configs: list[tuple[str, dict]] = []
        for asset in self._assets:
            identity = self._identities.get(asset.asset_id, asset.asset_id)
            device = {
                "identifiers": [f"nornwatt_ev_{identity}"],
                "name": asset.label,
                "manufacturer": "Nornwatt",
                "model": "Vehicle",
            }
            vehicle_configs.extend(_discovery_configs(asset, device, uid=identity, chargers=self._chargers))
        if self._remove_stale_vehicles:
            # First remove what is no longer configured, so that a vehicle that
            # comes back under another id finds its entity ids free.
            current = {topic for topic, _ in vehicle_configs}
            prefixes = [_VEHICLE_OBJECT_PREFIX]
            if self._alert_defs is not None:
                current |= {topic for topic, _ in _alert_discovery_configs(self._alert_defs)}
                prefixes.append(_ALERT_OBJECT_PREFIX)
            keep = tuple(f"{_VEHICLE_OBJECT_PREFIX}{k}_" for k in sorted(self._kept_identities))
            stale = await _stale_vehicle_topics(client, current, prefixes=tuple(prefixes), keep=keep)
            current_ids = {d.identity for d in self._devices}
            for identity in self._retired_identities:
                if identity not in current_ids:
                    for topic in device_config_topics(identity):
                        stale.add(topic)
            for topic in sorted(stale):
                await client.publish(topic, "", retain=True)
            if stale:
                _log.info("MQTT discovery: removed %d entities of vehicles and alerts that are "
                          "no longer configured", len(stale))
                await asyncio.sleep(_STALE_REMOVAL_PAUSE_S)
        for config_topic, config_payload in vehicle_configs:
            await client.publish(config_topic, json.dumps(config_payload), retain=True)
        if self._chargers:
            for config_topic, config_payload in (_guest_select_config(self._chargers),
                                                 _guest_mode_select_config()):
                await client.publish(config_topic, json.dumps(config_payload), retain=True)
        for config_topic, config_payload in _price_discovery_configs():
            await client.publish(config_topic, json.dumps(config_payload), retain=True)
        if self._savings_kpis:
            for entity_id, name in self._savings_profiles:
                for config_topic, config_payload in _savings_discovery_configs(entity_id, name):
                    await client.publish(config_topic, json.dumps(config_payload), retain=True)
            for uid in _REMOVED_SAVINGS_UIDS:
                await client.publish(f"{_DISC}/sensor/nw_{uid}/config", "", retain=True)
        for config_topic, payload in list(self._device_configs.items()):
            await client.publish(config_topic, payload, retain=True)
        for config_topic, config_payload in _alert_discovery_configs(self._alert_defs or []):
            await client.publish(config_topic, json.dumps(config_payload), retain=True)
        _log.info(
            "MQTT Discovery published for %d EV asset(s), %d device(s)",
            len(self._assets), len(self._devices),
        )
