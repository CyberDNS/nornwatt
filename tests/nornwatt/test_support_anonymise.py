"""Anonymisation of support bundles, on a corpus of real-looking configs and logs.

Every value below is made up, but shaped like what real installations have.
"""

from __future__ import annotations

import re

import pytest
import yaml

from nornwatt.support.anonymise import REDACTED, Anonymiser

SECRETS = {
    "ha_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJhYmMxMjMifQ.c2lnbmF0dXJlLXZhbHVl",
    "mqtt_password": "Sup3r-Geheim!",
    "tibber_token": "5K4MVS-OjfWhK_4yrjOlFe1F6kJXPVf7eQYggo8ebAE",
    "tibber_pulse_password": "ABCD-1234",
    "zendure_cloud_key": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
}

CONFIG = """\
backends:
  homeassistant:
    url: https://ha.mueller-family.de:8123
    token: !secret ha_token
  mqtt:
    host: 192.168.2.17
    port: 1883
    username: mqttuser
    password: !secret mqtt_password
forecasts:
  pv:
    type: forecast_solar
    latitude: 49.61162
    longitude: 6.13193
    declination: 20
    azimuth: 50
    kwp: 7.4
tariffs:
  household:
    type: tibber
    token: !secret tibber_token
    home_id: 96a14971-525a-4420-aae9-e5aedaa129ff
devices:
  - id: main_grid_meter
    category: meter
    label: Zähler Keller
    type: tasmota
    host: 192.168.3.46
    profile: iskra_mt175
  - id: household_meter
    category: meter
    type: tibber_local
    host: tibber-bridge.fritz.box
    password: !secret tibber_pulse_password
  - id: zendure
    category: battery
    label: Zendure Hyper
    type: zendure
    product_key: 8bM93H
    device_key: Kq7Fp2Xz
    serial_number: HOA1NAN9N280123
    settings:
      cloud_key: !secret zendure_cloud_key
  - id: banzert
    category: vehicle
    label: Banzert
    type: homeassistant_vehicle
    capabilities:
      soc_pct:
        entity: sensor.banzert_state_of_charge_car
      range_km: sensor.car_baer_range
  - id: heatpump_meter
    category: consumer
    label: Wärmepumpe
    type: generic_homeassistant
    capabilities:
      power_w:
        entity: sensor.power_consumption_heatpump
server:
  api_token: zW9xT4kPq8LmN2vB7cR5yH1jF6dS3aG0
"""

LOGS = [
    "INFO  nornwatt.plugins.tasmota  Connected to http://192.168.3.46/cm?cmnd=Status%208",
    ("WARNING  nornwatt.plugins._homeassistant.websocket  Lost connection to "
    "wss://ha.mueller-family.de:8123/api/websocket, retrying"),
    ("ERROR  nornwatt.plugins.tibber  Tibber API error for home 96a14971-525a-4420-aae9-e5aedaa129ff:"
    " 401 (token=5K4MVS-OjfWhK_4yrjOlFe1F6kJXPVf7eQYggo8ebAE)"),
    "DEBUG  httpx  HTTP Request: GET https://api.forecast.solar/estimate/49.61162/6.13193/20/50/7.4",
    "INFO  nornwatt.assets.fleet  Banzert plugged in at chargepoint 5 (sensor.banzert_state_of_charge_car = 63 %)",
    "INFO  nornwatt.plugins.zendure  Device HOA1NAN9N280123 (mac 7c:df:a1:0b:22:3f) online, serial: HOA1NAN9N280123",
    ("INFO  nornwatt.server  Request from 2a02:8070:a1c0:4e00:5c2f:1bff:fe8e:22a1 with Authorization: "
    "Bearer zW9xT4kPq8LmN2vB7cR5yH1jF6dS3aG0"),
    "INFO  aiomqtt  Connecting to mqtt://mqttuser:Sup3r-Geheim!@192.168.2.17:1883",
    "INFO  nornwatt.server  Plan 2026-11-30T17:15:00+00:00: battery 2.4 kW at 0.2831 €/kWh, SoC 54.5 %",
    "INFO  nornwatt.notify  Mail to david.mueller@example.org failed",
    "INFO  nornwatt.plugins.openwb  openWB at openwb.local: chargepoint 5 → 11.0 kW",
    "INFO  nornwatt.core.learned_model  location lat=49.61, lon=6.13 for the sun position",
]

# What must never be in the output, whatever happens.
FORBIDDEN = [
    *SECRETS.values(),
    "192.168", "mueller", "Mueller", "fritz.box", "tibber-bridge", "openwb.local",
    "49.61", "6.13", "96a14971", "HOA1NAN9N280123", "7c:df:a1", "2a02:8070",
    "zW9xT4kPq8LmN2vB7cR5yH1jF6dS3aG0", "mqttuser", "8bM93H", "Kq7Fp2Xz",
    "banzert", "Banzert", "baer", "power_consumption_heatpump", "Zähler Keller", "Zendure Hyper",
    "example.org",
]


class _Secret(yaml.SafeLoader):
    pass


_Secret.add_constructor("!secret", lambda loader, node: f"!secret {loader.construct_scalar(node)}")


def _anonymiser(tmp_path, placeholders: bool = True) -> Anonymiser:
    secrets = tmp_path / "secrets.yaml"
    secrets.write_text(yaml.safe_dump(SECRETS))
    a = Anonymiser(placeholders=placeholders)
    a.add_secrets_file(secrets)
    a.learn_config(yaml.load(CONFIG, Loader=_Secret))
    return a


def _assert_clean(text: str, forbidden: list[str] = FORBIDDEN) -> None:
    leaks = [f for f in forbidden if f in text]
    assert not leaks, f"leaked {leaks} in:\n{text}"


def test_config_is_anonymised(tmp_path) -> None:
    a = _anonymiser(tmp_path)
    out = a.data(yaml.load(CONFIG, Loader=_Secret))
    _assert_clean(yaml.safe_dump(out, allow_unicode=True))
    pv = out["forecasts"]["pv"]
    assert pv["latitude"] == REDACTED and pv["longitude"] == REDACTED
    assert (pv["declination"], pv["azimuth"], pv["kwp"]) == (20, 50, 7.4)  # kept
    assert out["backends"]["mqtt"]["port"] == 1883
    assert out["tariffs"]["household"]["home_id"] == REDACTED
    devices = {d["id"]: d for d in out["devices"]}
    assert set(devices) == {"main_grid_meter", "household_meter", "zendure", "vehicle_1",
                            "heatpump_meter"}
    assert devices["vehicle_1"]["label"] == "Vehicle 1"
    soc = devices["vehicle_1"]["capabilities"]["soc_pct"]["entity"]
    assert re.fullmatch(r"sensor\.entity_\d+", soc)
    assert devices["zendure"]["category"] == "battery"
    assert devices["zendure"]["type"] == "zendure"
    assert devices["main_grid_meter"]["profile"] == "iskra_mt175"


@pytest.mark.parametrize("line", LOGS)
def test_log_lines_are_anonymised(tmp_path, line: str) -> None:
    _assert_clean(_anonymiser(tmp_path).text(line))


def test_log_lines_keep_what_matters(tmp_path) -> None:
    a = _anonymiser(tmp_path)
    plan = a.text(LOGS[8])
    assert plan == LOGS[8]  # timestamps, prices, power and SoC untouched
    assert a.text(LOGS[3]).endswith("https://api.forecast.solar/<path>")
    assert "chargepoint 5 → 11.0 kW" in a.text(LOGS[10])
    assert "nornwatt.plugins._homeassistant.websocket" in a.text(LOGS[1])


def test_placeholders_are_stable_across_config_logs_and_data(tmp_path) -> None:
    a = _anonymiser(tmp_path)
    cfg = a.data(yaml.load(CONFIG, Loader=_Secret))
    entity = next(d for d in cfg["devices"] if d["id"] == "vehicle_1")[
        "capabilities"]["soc_pct"]["entity"]
    log = a.text(LOGS[4])
    assert entity in log and "Vehicle 1" in log
    data = a.data({"banzert": {"soc_pct": 63.0}, "devices": ["banzert", "zendure"]})
    assert data == {"vehicle_1": {"soc_pct": 63.0}, "devices": ["vehicle_1", "zendure"]}
    # Uuids keep their identity too (the same home in two lines).
    first = a.text("entry 0c3f9a7e-1b2d-4e5f-8a9b-0c1d2e3f4a5b")
    assert first == a.text("entry 0C3F9A7E-1B2D-4E5F-8A9B-0C1D2E3F4A5B") == "entry <id-1>"


def test_without_placeholders_names_stay_but_secrets_go(tmp_path) -> None:
    a = _anonymiser(tmp_path, placeholders=False)
    out = a.text(LOGS[4])
    assert "Banzert" in out and "sensor.banzert_state_of_charge_car" in out
    for line in LOGS:
        _assert_clean(a.text(line), [*SECRETS.values(), "192.168", "mueller", "96a14971",
                                     "HOA1NAN9N280123", "49.61", "zW9xT4kPq8LmN2vB7cR5yH1jF6dS3aG0"])


def test_unknown_entities_and_tracebacks(tmp_path) -> None:
    a = _anonymiser(tmp_path)
    tb = (
        'Traceback (most recent call last):\n'
        '  File "/app/src/nornwatt/server/__init__.py", line 2100, in _run_plan_inner\n'
        '    now = time.monotonic(); self.app.start()\n'
        "KeyError: 'sensor.garage_door_of_the_neighbours'"
    )
    out = a.text(tb)
    assert "garage_door" not in out
    assert "time.monotonic()" in out and "self.app.start()" in out
    assert "/app/src/nornwatt/server/__init__.py" in out


def test_sensitive_keys_in_data(tmp_path) -> None:
    a = Anonymiser()
    out = a.data({"password": "x", "lat": 49.6, "token": None, "power_w": 1200.5,
                  "settings": {"api_key": 12345678, "host": "10.0.0.2"}})
    assert out == {"password": REDACTED, "lat": REDACTED, "token": None, "power_w": 1200.5,
                   "settings": {"api_key": REDACTED, "host": REDACTED}}


def test_secrets_are_replaced_as_whole_values_only() -> None:
    a = Anonymiser()
    a.add_secret("house")
    a.add_secret("mqtt")
    assert a.text("household_meter at house") == "household_meter at <redacted>"
    assert a.text("openwb_mqtt via mqtt:1883") == "openwb_mqtt via <redacted>:1883"
    assert a.data({"household": 1}) == {"household": 1}
