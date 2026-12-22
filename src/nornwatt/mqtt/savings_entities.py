"""Entities of the savings figures, one set per comparison profile."""

from __future__ import annotations

from ..core import regional
from .topics import _DISC, _FIRST_ENTITY, _SITE_DEVICE, _STATUS_TOPIC

_KPI_BASE = "nornwatt/kpi"
# (key in the state payload, unique-id suffix, entity name).  "real" is the
# settled saving (neutral holding: completed comparisons only, what one house
# paid ahead of the other is open and not in it), so its total never moves
# with a plan.
_SAVINGS_SENSORS = (
    ("real", "savings_real", "Settled savings"),
)
# What the active plan expects (a forecast, replaced with every plan): no
# state class, so Home Assistant keeps no sum of them.
_PLANNED_SENSORS = (
    ("planned_today", "savings_planned_today", "Planned saving, rest of today"),
    ("planned_tomorrow", "savings_planned_tomorrow", "Planned saving tomorrow"),
)


def _savings_topic(entity_id: str) -> str:
    """State topic of a comparison profile's savings sensors."""
    return f"{_KPI_BASE}/{entity_id}"


def _savings_uid(entity_id: str, uid: str) -> str:
    """Unique-id suffix of one savings sensor of a profile: ``savings_real``
    … for user profile 1 (as before profiles), ``<entity id>_real`` … else."""
    return uid if entity_id == _FIRST_ENTITY else f"{entity_id}_{uid.removeprefix('savings_')}"


def savings_entities(entity_id: str) -> list[dict[str, str | None]]:
    """A profile's savings sensors: ``name``, ``unique_id`` and the
    ``entity_id`` Home Assistant creates it with (None for user profile 1,
    whose entities Home Assistant named from their names before profiles)."""
    return [
        {"name": name, "unique_id": f"nw_{_savings_uid(entity_id, uid)}",
         "entity_id": None if entity_id == _FIRST_ENTITY
         else f"sensor.nornwatt_{_savings_uid(entity_id, uid)}"}
        for _key, uid, name in (*_SAVINGS_SENSORS, *_PLANNED_SENSORS)
    ]


def _savings_discovery_configs(entity_id: str = _FIRST_ENTITY, profile: str = "") -> list[tuple[str, dict]]:
    """A comparison profile's cumulative savings totals as monetary
    ``total`` sensors, and its planned saving.  User profile 1 keeps the
    unique ids, names and topic of before profiles, so its entities and
    their statistics go on; every other profile's names carry the profile's
    name and its entity ids are set from its entity id.

    ``total`` rather than ``total_increasing``: a single slot can lose money,
    and a decreasing value must not be read as a meter reset.
    """
    device = _SITE_DEVICE
    first = entity_id == _FIRST_ENTITY

    currency = regional.current().currency

    def named(name: str, uid: str) -> dict[str, str]:
        if first:
            return {"name": name}
        return {"name": f"{name} ({profile})" if profile else name,
                "default_entity_id": f"sensor.nornwatt_{_savings_uid(entity_id, uid)}"}

    return [
        (
            f"{_DISC}/sensor/nw_{_savings_uid(entity_id, uid)}/config",
            {
                "unique_id": f"nw_{_savings_uid(entity_id, uid)}",
                **named(name, uid),
                "device": device,
                "state_topic": _savings_topic(entity_id),
                "value_template": f"{{{{ value_json.{key} }}}}",
                "availability_topic": _STATUS_TOPIC,
                "unit_of_measurement": currency,
                "device_class": "monetary",
                "state_class": "total",
                "suggested_display_precision": 2,
            },
        )
        for key, uid, name in _SAVINGS_SENSORS
    ] + [
        (
            f"{_DISC}/sensor/nw_{_savings_uid(entity_id, uid)}/config",
            {
                "unique_id": f"nw_{_savings_uid(entity_id, uid)}",
                **named(name, uid),
                "device": device,
                "state_topic": _savings_topic(entity_id),
                # A plan without economics: "None", which Home Assistant reads as unknown.
                "value_template": f"{{{{ value_json.{key} }}}}",
                "availability_topic": _STATUS_TOPIC,
                "unit_of_measurement": currency,
                "device_class": "monetary",
                "suggested_display_precision": 2,
            },
        )
        for key, uid, name in _PLANNED_SENSORS
    ]
