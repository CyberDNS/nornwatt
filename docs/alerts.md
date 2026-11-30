# Alerts

Nornwatt watches itself and its devices.  When something needs attention it
raises an **alert**; when the problem is gone the alert clears by itself.

## What raises an alert

| Alert | Raised when | Severity |
|---|---|---|
| Configuration needed | config.yaml has problems: nothing is planned or controlled | critical |
| Devices released | The fail-safe released every device: no current plan, or the control loop is stuck (see [Control and safety](control.md)) | critical |
| *Device* is not responding | A device does not answer for 5 min, or delivers no new values | warning; critical after 30 min for meters, PV, batteries, thermal loads and their switches; info for cars |
| *Device* does not follow | A battery, charger or switch does not do what was sent for 10 min: an entity written through Home Assistant shows another value, a battery's power is far from the power sent, a charger charges against a stop | warning; critical after 30 min |
| Home Assistant / MQTT broker not connected | The connection is down for 5 min | warning; Home Assistant critical after 30 min when devices are read or controlled through it |
| Planning | Two planning runs in a row failed, or the plan is older than two planning intervals | warning |
| Planning hits its time limit | Four plans in a row stopped at the time limit | info |
| Prices for tomorrow missing | After 15:00 the price curve has no published price for tomorrow, for 30 min | warning |
| PV forecast missing | The PV forecast delivers no values for 30 min | warning |
| State of charge jumped | A battery's SoC changed by 10 points or more between two readings (shown for an hour) | info |
| Negative consumption | A calculated consumer (differential, baseline) is below −100 W for 15 min | info |

Not reported: a charger without a car (it answers nothing by design), and a
device calculated from another one that is itself not responding.

A battery counts as not following only for a power it must reach itself
(charge, discharge, hold).  While it follows surplus or load on its own, when
it is full or empty, or while a device is in observe mode, nothing is
compared.  A car may always take less than offered.

Nothing flaps: a problem must last before it is an alert, and stay away
before the alert is cleared.

## Where alerts go

| Channel | What |
|---|---|
| **Nornwatt** | The *Alerts* page (active alerts, every watched device, past alerts), a notice on every page for warnings and critical alerts, the count in the status bar and the sidebar |
| **Home Assistant notifications** | A notification under the bell in Home Assistant's sidebar for warnings and critical alerts; dismissed by Nornwatt once the alert is cleared |
| **Push** (optional) | Critical alerts through a notification service of Home Assistant, e.g. the companion app (`notify.mobile_app_<phone>`); sent once, again when an alert becomes critical, and removed from the companion app when the alert is cleared |
| **MQTT** | With an MQTT broker: `binary_sensor` *Alert: …* (device class problem) per possible alert with severity, text and start as attributes, `sensor.nornwatt_active_alerts` (count, the list as attribute) and `sensor.nornwatt_highest_alert_severity` (`none`, `info`, `warning`, `critical`), all on the *Nornwatt* device |
| **API / MCP** | `GET /api/alerts` and the `get_alerts` tool; the active alerts are also in `/api/status` |

A dry run shows its alerts only in its own UI and API.

## Settings

Settings → Alerts, or `alerts:` in config.yaml (everything is optional):

```yaml
alerts:
  homeassistant:
    enabled: true              # notifications under the bell
    min_severity: warning      # info | warning | critical
  push:
    target: notify.mobile_app_my_phone   # empty: no push
    min_severity: critical
  unavailable_after_min: 5     # device or connection not responding
  not_following_after_min: 10  # battery, charger or switch not following
  deviation_w: 300             # tolerated distance from the power sent (and 30 % of it)
  ignore_devices: [garden_plug]   # never raise an alert for these
```

Past alerts are kept as long as the other diagnostics
(`server.history_retention_days`).
