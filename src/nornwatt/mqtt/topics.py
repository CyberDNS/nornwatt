"""Topic roots and the Home Assistant device all entities of the site hang on."""

from __future__ import annotations

_BASE = "nornwatt/vehicle"
_DISC = "homeassistant"
_STATUS_TOPIC = "nornwatt/status"
_FIRST_ENTITY = "savings"
"""Entity id of user profile 1: topic and unique ids of before profiles."""
_PRICE_TOPIC = "nornwatt/prices/state"
_PRICE_ATTR_TOPIC = "nornwatt/prices/curve"
# The site-wide "Nornwatt" device shared by KPI and price sensors.
_SITE_DEVICE = {
    "identifiers": ["nornwatt_kpis"],
    "name": "Nornwatt",
    "manufacturer": "Nornwatt",
    "model": "KPIs",
}
_ALERT_BASE = "nornwatt/alerts"
_ALERT_SUMMARY_TOPIC = f"{_ALERT_BASE}/summary"
