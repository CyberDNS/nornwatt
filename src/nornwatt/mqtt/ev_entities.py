"""Entities of the cars and chargers: discovery, weekly plan, guest mode, charger choice, states."""

from __future__ import annotations

from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from ..assets.ev import (
    EvChargingAsset,
    EvChargingGoal,
    EvWeeklyTarget,
    default_weekly_target,
)
from ..core.models import EV_DISPLAY_MODES, Behaviour, DeviceState
from .topics import _BASE, _DISC, _SITE_DEVICE, _STATUS_TOPIC

CHARGING_MODES = ("instant_charging", "pv_charging", "stop", "disconnected", "disabled")
# Sentinel boundary between PV and Instant mode — see assets/ev.py.
# ISO weekday (1=Mon … 7=Sun) → topic / unique_id key
_WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _discovery_configs(
    asset: EvChargingAsset, device: dict, uid: str | None = None,
    chargers: list[tuple[str, str]] | None = None,
) -> list[tuple[str, dict]]:
    """Discovery configs of one vehicle.  *uid* is the id used in unique ids
    and config topics (default: the vehicle id)."""
    slug = uid or asset.asset_id
    base = f"{_BASE}/{asset.asset_id}"
    # Bridge-only availability for entities that don't depend on live data
    # (goal, mode, setters); data-gated availability for the live readings.
    bridge_avail = {"availability_topic": _STATUS_TOPIC}
    data_avail = {
        "availability": [
            {"topic": _STATUS_TOPIC},
            {"topic": f"{base}/available"},
        ],
        "availability_mode": "all",
    }
    configs: list[tuple[str, dict]] = []

    configs.append((
        f"{_DISC}/sensor/nw_ev_{slug}_soc/config",
        {
            "unique_id": f"nw_ev_{slug}_soc",
            "name": "State of Charge",
            "device": device,
            "state_topic": f"{base}/soc",
            **data_avail,
            "unit_of_measurement": "%",
            "device_class": "battery",
            "state_class": "measurement",
        },
    ))

    configs.append((
        f"{_DISC}/sensor/nw_ev_{slug}_range/config",
        {
            "unique_id": f"nw_ev_{slug}_range",
            "name": "Range",
            "device": device,
            "state_topic": f"{base}/range",
            # Gated on its own topic: a car whose SoC source provides no
            # range shows "unavailable" instead of a stale or fake value.
            "availability": [
                {"topic": _STATUS_TOPIC},
                {"topic": f"{base}/range_available"},
            ],
            "availability_mode": "all",
            "unit_of_measurement": "km",
            "device_class": "distance",
            "state_class": "measurement",
            "icon": "mdi:map-marker-distance",
        },
    ))

    configs.append((
        f"{_DISC}/sensor/nw_ev_{slug}_charging_state/config",
        {
            "unique_id": f"nw_ev_{slug}_charging_state",
            "name": "Charging State",
            "device": device,
            "state_topic": f"{base}/charging_state",
            **bridge_avail,
            "device_class": "enum",
            "options": list(EV_DISPLAY_MODES),
            "icon": "mdi:ev-station",
        },
    ))

    configs.append((
        f"{_DISC}/sensor/nw_ev_{slug}_charging_mode/config",
        {
            "unique_id": f"nw_ev_{slug}_charging_mode",
            "name": "Charging Mode",
            "device": device,
            "state_topic": f"{base}/charging_mode",
            **bridge_avail,
            "device_class": "enum",
            "options": list(CHARGING_MODES),
            "icon": "mdi:ev-plug-type2",
        },
    ))

    configs.append((
        f"{_DISC}/sensor/nw_ev_{slug}_target_soc/config",
        {
            "unique_id": f"nw_ev_{slug}_target_soc",
            "name": "Target SoC",
            "device": device,
            "state_topic": f"{base}/target_soc",
            **bridge_avail,
            "unit_of_measurement": "%",
            "icon": "mdi:battery-arrow-up",
        },
    ))

    configs.append((
        f"{_DISC}/sensor/nw_ev_{slug}_deadline/config",
        {
            "unique_id": f"nw_ev_{slug}_deadline",
            "name": "Charging Deadline",
            "device": device,
            "state_topic": f"{base}/deadline",
            **bridge_avail,
            "device_class": "timestamp",
        },
    ))

    configs.append((
        f"{_DISC}/binary_sensor/nw_ev_{slug}_override_active/config",
        {
            "unique_id": f"nw_ev_{slug}_override_active",
            "name": "Override Active",
            "device": device,
            "state_topic": f"{base}/override_active",
            **bridge_avail,
            "payload_on": "ON",
            "payload_off": "OFF",
            "icon": "mdi:pencil-circle",
        },
    ))

    configs.append((
        f"{_DISC}/binary_sensor/nw_ev_{slug}_plugged/config",
        {
            "unique_id": f"nw_ev_{slug}_plugged",
            "name": "Plugged In",
            "device": device,
            "state_topic": f"{base}/plugged",
            **data_avail,
            "payload_on": "ON",
            "payload_off": "OFF",
            "device_class": "plug",
        },
    ))

    configs.append((
        f"{_DISC}/number/nw_ev_{slug}_target_soc_set/config",
        {
            "unique_id": f"nw_ev_{slug}_target_soc_set",
            "name": "Set Target SoC",
            "device": device,
            "state_topic": f"{base}/staged_soc/state",
            "command_topic": f"{base}/target_soc/set",
            **bridge_avail,
            "unit_of_measurement": "%",
            "min": 0,
            "max": 100,
            "step": 5,
            "mode": "slider",
            "icon": "mdi:battery-arrow-up-outline",
        },
    ))

    configs.append((
        f"{_DISC}/date/nw_ev_{slug}_deadline_date/config",
        {
            "unique_id": f"nw_ev_{slug}_deadline_date",
            "name": "Deadline Date",
            "device": device,
            "state_topic": f"{base}/staged_date/state",
            "command_topic": f"{base}/deadline_date/set",
            **bridge_avail,
            "icon": "mdi:calendar-clock",
        },
    ))

    configs.append((
        f"{_DISC}/time/nw_ev_{slug}_deadline_time/config",
        {
            "unique_id": f"nw_ev_{slug}_deadline_time",
            "name": "Deadline Time",
            "device": device,
            "state_topic": f"{base}/staged_time/state",
            "command_topic": f"{base}/deadline_time/set",
            **bridge_avail,
            "icon": "mdi:clock-end",
        },
    ))

    configs.append((
        f"{_DISC}/switch/nw_ev_{slug}_override/config",
        {
            "unique_id": f"nw_ev_{slug}_override",
            "name": "Override Active",
            "device": device,
            "state_topic": f"{base}/override_active",
            "command_topic": f"{base}/override/set",
            **bridge_avail,
            "payload_on": "ON",
            "payload_off": "OFF",
            "icon": "mdi:flash",
        },
    ))

    configs.append((
        f"{_DISC}/sensor/nw_ev_{slug}_charging_power/config",
        {
            "unique_id": f"nw_ev_{slug}_charging_power",
            "name": "Charging Power",
            "device": device,
            "state_topic": f"{base}/charging_power",
            **bridge_avail,
            "unit_of_measurement": "kW",
            "device_class": "power",
            "state_class": "measurement",
            "suggested_display_precision": 1,
        },
    ))
    configs.append((
        f"{_DISC}/binary_sensor/nw_ev_{slug}_charging_now/config",
        {
            "unique_id": f"nw_ev_{slug}_charging_now",
            "name": "Charging Now",
            "device": device,
            "state_topic": f"{base}/charging_now",
            **bridge_avail,
            "payload_on": "ON",
            "payload_off": "OFF",
            "device_class": "battery_charging",
        },
    ))
    configs.append((
        f"{_DISC}/sensor/nw_ev_{slug}_location/config",
        {
            "unique_id": f"nw_ev_{slug}_location",
            "name": "Location",
            "device": device,
            "state_topic": f"{base}/location",
            **bridge_avail,
            "icon": "mdi:map-marker-radius",
        },
    ))
    if chargers:
        configs.append((
            f"{_DISC}/select/nw_ev_{slug}_charger/config",
            {
                "unique_id": f"nw_ev_{slug}_charger",
                "name": "Charger",
                "device": device,
                "state_topic": f"{base}/charger_select",
                "command_topic": f"{base}/charger_select/set",
                "options": _charger_options(chargers),
                **bridge_avail,
                "icon": "mdi:ev-station",
            },
        ))

    configs.extend(_weekly_discovery_configs(asset, device, slug))
    return configs


#: Option of a charger select: no charger.
NO_CHARGER = "No charger"   # not "None": HA treats that select payload as unknown
_GUEST_BASE = "nornwatt/guest"


def _charger_options(chargers: list[tuple[str, str]]) -> list[str]:
    return [label for _cid, label in chargers] + [NO_CHARGER]


def _charger_select_state(status: dict | None, chargers: list[tuple[str, str]]) -> str:
    """The select's option for a car's charger status (``SessionManager.status``):
    the charger it is at, selected for or defaults to; ``None`` when it has none
    or its default charger is taken by another car."""
    if not status or status.get("state") not in ("plugged", "selected", "default"):
        return NO_CHARGER
    return next((label for cid, label in chargers if cid == status.get("charger_id")), NO_CHARGER)


def _charger_of_option(option: str, chargers: list[tuple[str, str]]) -> str | None | bool:
    """Charger id of *option*, ``None`` for no charger, ``False`` if unknown."""
    if option == NO_CHARGER:
        return None
    return next((cid for cid, label in chargers if label == option), False)


#: Options of the guest car's mode select → the app's guest mode.
GUEST_MODE_OPTIONS = {"PV": "pv_only", "Charge now": "instant"}


def _guest_mode_select_config() -> tuple[str, dict]:
    """Select on the site device: how the guest car charges."""
    return (f"{_DISC}/select/nw_guest_mode/config", {
        "unique_id": "nw_guest_mode",
        "name": "Guest car mode",
        "device": _SITE_DEVICE,
        "state_topic": f"{_GUEST_BASE}/mode",
        "command_topic": f"{_GUEST_BASE}/mode/set",
        "options": list(GUEST_MODE_OPTIONS),
        "availability_topic": _STATUS_TOPIC,
        "icon": "mdi:solar-power-variant",
    })


def _guest_select_config(chargers: list[tuple[str, str]]) -> tuple[str, dict]:
    """Select on the site device: the charger a guest car charges at (or will)."""
    return (f"{_DISC}/select/nw_guest_charger/config", {
        "unique_id": "nw_guest_charger",
        "name": "Guest car charger",
        "device": _SITE_DEVICE,
        "state_topic": f"{_GUEST_BASE}/charger_select",
        "command_topic": f"{_GUEST_BASE}/charger_select/set",
        "options": [NO_CHARGER] + [label for _cid, label in chargers],
        "availability_topic": _STATUS_TOPIC,
        "icon": "mdi:account-clock",
    })


def _weekly_discovery_configs(
    asset: EvChargingAsset, device: dict, uid: str | None = None
) -> list[tuple[str, dict]]:
    """Number + time + switch per weekday, editing the weekly plan directly."""
    slug = uid or asset.asset_id
    configs: list[tuple[str, dict]] = []
    for key, day in zip(_WEEKDAY_KEYS, _WEEKDAY_NAMES):
        topic = f"{_BASE}/{asset.asset_id}/weekly/{key}"
        uid = f"nw_ev_{slug}_weekly_{key}"

        def common(field: str, name: str) -> dict:
            return {
                "unique_id": f"{uid}_{field}",
                "name": f"Weekly {day} {name}",
                "device": device,
                "state_topic": f"{topic}/{field}/state",
                "command_topic": f"{topic}/{field}/set",
                "availability_topic": _STATUS_TOPIC,
                "entity_category": "config",
            }

        configs.append((
            f"{_DISC}/number/{uid}_soc/config",
            {
                **common("soc", "Target SoC"),
                "unit_of_measurement": "%",
                "min": 0,
                "max": 100,
                "step": 5,
                "mode": "box",
                "icon": "mdi:battery-arrow-up-outline",
            },
        ))
        configs.append((
            f"{_DISC}/time/{uid}_time/config",
            {**common("time", "Departure"), "icon": "mdi:clock-end"},
        ))
        configs.append((
            f"{_DISC}/switch/{uid}_enabled/config",
            {
                **common("enabled", "Enabled"),
                "payload_on": "ON",
                "payload_off": "OFF",
                "icon": "mdi:calendar-check",
            },
        ))
    return configs


def _weekly_state_messages(
    asset: EvChargingAsset, weekly: dict[int, EvWeeklyTarget]
) -> list[tuple[str, str, bool]]:
    """(topic, payload, retain) for all 7 weekdays; unset days show defaults."""
    msgs: list[tuple[str, str, bool]] = []
    for weekday, key in enumerate(_WEEKDAY_KEYS, start=1):
        row = default_weekly_target(asset, weekly, weekday)
        topic = f"{_BASE}/{asset.asset_id}/weekly/{key}"
        msgs.append((f"{topic}/soc/state", f"{row.target_soc_pct:.0f}", True))
        msgs.append((f"{topic}/time/state", f"{row.target_by}:00", True))
        msgs.append((f"{topic}/enabled/state", "ON" if row.enabled else "OFF", True))
    return msgs


def _parse_weekly_command(
    day_key: str, field: str, payload: str
) -> tuple[int, dict[str, Any]] | None:
    """Map a weekly ``…/{day}/{field}/set`` command to (ISO weekday, changes).

    Returns None for an unknown day/field or an out-of-range payload.
    """
    if day_key not in _WEEKDAY_KEYS:
        return None
    weekday = _WEEKDAY_KEYS.index(day_key) + 1
    try:
        if field == "soc":
            soc = float(payload)
            if not 0 <= soc <= 100:
                return None
            return weekday, {"target_soc_pct": soc}
        if field == "time":
            # HA time entity sends HH:MM:SS in local time
            t = time.fromisoformat(payload)
            return weekday, {"target_by": f"{t.hour:02d}:{t.minute:02d}"}
        if field == "enabled":
            return weekday, {"enabled": payload.strip().upper() in ("ON", "TRUE", "1")}
    except ValueError:
        return None
    return None


# ------------------------------------------------------------------
# Pure helpers — State message generation
# ------------------------------------------------------------------

def _build_state_messages(
    asset: EvChargingAsset,
    goal: EvChargingGoal | None,
    state: DeviceState | None,
    staged: tuple[float, datetime] | None,
    override_active: bool,
) -> list[tuple[str, str, bool]]:
    """Return the plan-related (topic, payload, retain) messages for one asset.

    Live readings (SoC, range, plug state) are not part of this — they are
    published per control tick by ``publish_readings`` (see
    ``_reading_messages``).
    """
    slug = asset.asset_id
    base = f"{_BASE}/{slug}"
    msgs: list[tuple[str, str, bool]] = []

    msgs.append((f"{base}/override_active", "ON" if override_active else "OFF", True))

    if goal is not None:
        msgs.append((f"{base}/target_soc", f"{goal.target_soc_pct:.0f}", True))
        msgs.append((f"{base}/deadline", goal.target_by.isoformat(), True))

    # Staged values drive the setter entity states (date/time/soc pickers)
    if staged is not None:
        soc, deadline_utc = staged
        msgs.append((f"{base}/staged_soc/state", f"{soc:.0f}", True))
        try:
            tz = ZoneInfo(asset.timezone)
            local_dt = deadline_utc.astimezone(tz)
        except Exception:
            local_dt = deadline_utc
        msgs.append((f"{base}/staged_date/state", local_dt.strftime("%Y-%m-%d"), True))
        msgs.append((f"{base}/staged_time/state", local_dt.strftime("%H:%M:%S"), True))

    return msgs


def charging_mode_from_behaviour(behaviour: Behaviour | None, *, disabled: bool) -> str:
    """Map the EV contributor's commanded behaviour to a ``CHARGING_MODES`` value.

    No behaviour means no command: the chargepoint is disabled or the car is
    not connected (see ``EvChargerContributor.desired_setpoint_w``).
    """
    if disabled:
        return "disabled"
    if behaviour is None:
        return "disconnected"
    if behaviour is Behaviour.CHARGE:
        return "instant_charging"
    if behaviour is Behaviour.ABSORB_SURPLUS:
        return "pv_charging"
    return "stop"
