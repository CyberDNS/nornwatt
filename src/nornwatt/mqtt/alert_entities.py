"""A problem sensor per alert of the catalog and the summary sensors."""

from __future__ import annotations

import json
from typing import Any

from ..core.alerts import AlertDef, key_slug
from .topics import (
    _ALERT_BASE,
    _ALERT_SUMMARY_TOPIC,
    _DISC,
    _SITE_DEVICE,
    _STATUS_TOPIC,
)

#: Prefix of the discovery object ids of the alert binary sensors.
_ALERT_OBJECT_PREFIX = "nw_alert_"


def _alert_topic(key: str) -> str:
    return f"{_ALERT_BASE}/{key_slug(key)}"


def _alert_payload(alert: dict[str, Any] | None) -> str:
    """State of one alert: ``ON`` with its details, or ``OFF``."""
    if alert is None:
        return json.dumps({"state": "OFF", "attributes": {"severity": None, "title": None,
                                                          "message": None, "since": None}})
    return json.dumps({"state": "ON", "attributes": {
        k: alert.get(k) for k in ("severity", "title", "message", "since")
    }})


def _alert_discovery_configs(defs: list[AlertDef]) -> list[tuple[str, dict]]:
    """A ``problem`` binary sensor per possible alert, and the two summary
    sensors (none without alerts)."""
    if not defs:
        return []
    common = {"device": _SITE_DEVICE, "availability_topic": _STATUS_TOPIC,
              "entity_category": "diagnostic"}
    configs: list[tuple[str, dict]] = [
        (
            f"{_DISC}/binary_sensor/{_ALERT_OBJECT_PREFIX}{key_slug(d.key)}/config",
            {
                **common,
                "unique_id": f"{_ALERT_OBJECT_PREFIX}{key_slug(d.key)}",
                "name": f"Alert: {d.name}",
                "device_class": "problem",
                "state_topic": _alert_topic(d.key),
                "value_template": "{{ value_json.state }}",
                "json_attributes_topic": _alert_topic(d.key),
                "json_attributes_template": "{{ value_json.attributes | tojson }}",
            },
        )
        for d in defs
    ]
    configs.append((
        f"{_DISC}/sensor/nw_alerts_active/config",
        {
            **common,
            "unique_id": "nw_alerts_active",
            "name": "Active alerts",
            "icon": "mdi:alert-circle-outline",
            "state_class": "measurement",
            "state_topic": _ALERT_SUMMARY_TOPIC,
            "value_template": "{{ value_json.count }}",
            "json_attributes_topic": _ALERT_SUMMARY_TOPIC,
            "json_attributes_template": "{{ {'alerts': value_json.alerts} | tojson }}",
        },
    ))
    configs.append((
        f"{_DISC}/sensor/nw_alerts_severity/config",
        {
            **common,
            "unique_id": "nw_alerts_severity",
            "name": "Highest alert severity",
            "icon": "mdi:alert-outline",
            "device_class": "enum",
            "options": ["none", "info", "warning", "critical"],
            "state_topic": _ALERT_SUMMARY_TOPIC,
            "value_template": "{{ value_json.severity }}",
        },
    ))
    return configs
