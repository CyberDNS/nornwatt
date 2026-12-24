"""Schemas of the config sections other than ``devices:``.

``devices:`` is described by ``core/device_model`` (category schemas) and the
device plugins.  This module describes the rest, with the same ``ParamSpec``
building blocks, so the loader can check the whole file and the configuration
UI can build a form for every part of it:

``SECTION_SCHEMAS``   sections that are one mapping of settings
                      (``backends``, ``optimizer``, ``controller``, ``server``,
                      ``logging``, ``energy_dashboard``, ``alerts``,
                      ``appearance``, ``regional``, ``household``).
``COLLECTIONS``       sections that hold entries keyed by id, each configured
                      through a plugin ``type`` (``tariffs``, ``forecasts``).
``LEARNING_SCHEMAS``  the options of a device's ``learning:`` per category.

Tariff and forecast plugins declare their own settings when they register
(``core/plugin_registry``); ``loader/config_validation`` applies all of it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from . import regional
from .appearance import GROUPS, PALETTE, SWATCH_NAMES
from .device_model import DeviceCategory, ParamSpec, specs_to_dict
from .ev import public_holidays
from .ev.calendar_source import DEFAULT_READ_INTERVAL_MIN, RULE_KIND_LABELS, RULE_KINDS
from .ev.day_types import DAY_TYPE_LABELS, DAY_TYPES
from .power_charge import POWER_CHARGES_SPEC


def colour_spec(label: str, description: str, default: str | None = None) -> ParamSpec:
    """A colour from the palette (``core/appearance``), picked from its swatches."""
    return ParamSpec(str, default=default, label=label, description=description,
                     choices=SWATCH_NAMES, choice_labels={s.name: s.label for s in PALETTE},
                     widget="swatch")


#: One person of ``household.people`` (``core/ev/day_types.parse_people``).
_PEOPLE = ParamSpec(
    list, item_label="person", label="People",
    description="Each person's working weekdays and the public holidays that apply to them",
    items=ParamSpec(dict, summary="{name}", fields={
        "id": ParamSpec(str, required=True, label="Id",
                        description="A short id that never changes, e.g. the first name in "
                                    "lower case. Day types entered in the calendar belong to it"),
        "name": ParamSpec(str, label="Name", description="How the person is shown"),
        "working_weekdays": ParamSpec(
            list, items=ParamSpec(str), widget="workdays", label="Working weekdays",
            description="The weekdays the person works. These are working days unless the "
                        "calendar says otherwise. Left empty: Monday to Friday"),
        "holiday_country": ParamSpec(
            str, label="Public holidays of", widget="holiday_place",
            choices=public_holidays.accepted_codes(), choice_labels=public_holidays.countries(),
            description="The country whose public holidays apply: where the person works, "
                        "which can differ from where the house is. Pick it by name; the next "
                        "holidays it gives are shown beside it. Left empty: no public holidays"),
        "holiday_region": ParamSpec(
            str, label="Region", widget="part_of:holiday_country", when={"holiday_country": "*"},
            description="The state, canton or province of the workplace, for its regional "
                        "holidays. Only offered for a country whose holidays differ by region. "
                        "Left empty: the national holidays only"),
        "cars": ParamSpec(list, items=ParamSpec(str, ref=("vehicle",)), item_label="car",
                          label="Cars",
                          description="The cars the person drives. A car shared by several "
                                      "people has a commuting day as soon as one of them has "
                                      "a working day away from home"),
    }),
)

#: ``calendars:`` (``core/ev/calendar_source``).
_CALENDAR_ENTITY: dict[str, Any] = {"entity": True, "domains": ("calendar",)}
_CALENDARS = {
    "sources": ParamSpec(
        list, item_label="calendar", label="Calendars",
        description="The Home Assistant calendars Nornwatt reads, and whose days each one "
                    "describes. Calendars are only read, never changed",
        items=ParamSpec(dict, summary="{entity}", fields={
            "entity": ParamSpec(str, required=True, label="Calendar", **_CALENDAR_ENTITY,
                                description="A calendar entity of Home Assistant, of any "
                                            "calendar integration"),
            "owner": ParamSpec(str, label="Owner",
                               description="The id of the person whose days this calendar "
                                           "describes, or household for a calendar shared by "
                                           "everyone. Left empty: the household"),
        }),
    ),
    "rules": ParamSpec(
        list, item_label="rule", label="Rules",
        description="Which events set which day type. Events no rule matches are ignored. "
                    "Where several rules match the same person and day, the rule higher in "
                    "the list wins",
        items=ParamSpec(dict, summary="{title} → {day_type}", fields={
            "match": ParamSpec(str, label="Match", choices=RULE_KINDS,
                               choice_labels=RULE_KIND_LABELS, default="equals",
                               description="How the event's title is compared, ignoring case "
                                           "and surrounding spaces; or every event of the "
                                           "calendar, whatever its title"),
            "title": ParamSpec(str, label="Title", when={"match": ("equals", "contains",
                                                                     "starts_with", "regex")},
                               description="The text the title is compared with, or the "
                                           "regular expression (at most 200 characters)"),
            "calendar": ParamSpec(str, label="Calendar", **_CALENDAR_ENTITY,
                                  description="The calendar the rule is for. Left empty: every "
                                              "selected calendar"),
            "day_type": ParamSpec(str, required=True, label="Day type", choices=DAY_TYPES,
                                  choice_labels=DAY_TYPE_LABELS,
                                  description="The day type a matching event sets for each "
                                              "day it covers"),
            "car": ParamSpec(str, ref=("vehicle",), label="Car",
                             description="The car the day type applies to. An event that names "
                                         "another car by its name applies to that one. Left "
                                         "empty: the person's cars"),
        }),
    ),
    "ignored_titles": ParamSpec(
        list, items=ParamSpec(str), item_label="title", label="Titles that mean nothing",
        description="Event titles hidden from the title suggestions"),
    "read_interval_min": ParamSpec(
        float, label="Read every (min)", minimum=5, default=DEFAULT_READ_INTERVAL_MIN, advanced=True,
        description="How often the calendars are read, in minutes. They are also read at "
                    "start and after every change of calendars or rules"),
}


def _regional_check(key: str):
    return lambda value: regional.configured_problem(key, value)


#: ``regional:`` (``core/regional``).  The defaults are the fallbacks without
#: Home Assistant; the config API shows the value a setting inherits instead.
_REGIONAL = {
    "time_zone": ParamSpec(
        str, label="Time zone", widget="search", choices=regional.time_zones(),
        open_choices=True, validator=_regional_check("time_zone"),
        default=regional.FALLBACK["time_zone"],
        description="The time zone of the house, as an IANA name such as Europe/Zurich. Days, "
                    "the cars' weekly plans and charging times, the learned habits, the "
                    "schedules of time-of-use tariffs and the calendars are in this zone. Left "
                    "empty: Home Assistant's time zone"),
    "currency": ParamSpec(
        str, label="Currency", widget="search", choices=tuple(regional.EUROPEAN_CURRENCIES),
        choice_labels=regional.EUROPEAN_CURRENCIES, open_choices=True,
        validator=_regional_check("currency"), default=regional.FALLBACK["currency"],
        description="The currency prices and costs are in, as an ISO 4217 code. Nothing is "
                    "converted: every price of this installation is in this currency. Left "
                    "empty: Home Assistant's currency"),
    "distance_unit": ParamSpec(
        str, label="Distances in", choices=tuple(regional.DISTANCE_UNITS),
        choice_labels=regional.DISTANCE_UNITS, default=regional.FALLBACK["distance_unit"],
        description="Kilometres or miles, e.g. for a car's range and trips. Left empty: the "
                    "unit of Home Assistant's unit system"),
    "temperature_unit": ParamSpec(
        str, label="Temperatures in", choices=tuple(regional.TEMPERATURE_UNITS),
        choice_labels=regional.TEMPERATURE_UNITS, default=regional.FALLBACK["temperature_unit"],
        description="Degrees Celsius or Fahrenheit. Left empty: the unit of Home Assistant's "
                    "unit system"),
    "language": ParamSpec(
        str, label="Language", choices=tuple(regional.UI_LANGUAGES),
        choice_labels=regional.UI_LANGUAGES, default=regional.FALLBACK["language"],
        description="The language of the web UI. Left empty: Home Assistant's language when "
                    "Nornwatt is available in it, else English"),
    "country": ParamSpec(
        str, label="Country", widget="search", choices=tuple(regional.countries()),
        choice_labels=regional.countries(), open_choices=True,
        validator=_regional_check("country"),
        description="The country the house is in, as an ISO 3166 code such as CH. Left empty: "
                    "Home Assistant's country"),
}


@dataclass(frozen=True)
class SectionSchema:
    """One settings section of the config file."""

    name: str
    title: str
    description: str
    fields: Mapping[str, ParamSpec]

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "fields": specs_to_dict(self.fields),
        }


@dataclass(frozen=True)
class CollectionSchema:
    """A section of entries keyed by id, each built by a plugin ``type``."""

    name: str
    title: str
    description: str
    plugin_kind: str
    """``"tariff"`` or ``"forecast"``."""
    common: Mapping[str, ParamSpec]
    """Keys every entry accepts besides its plugin's settings."""
    scope: str = ""
    """Forecasts: only plugins with this scope."""

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "plugin_kind": self.plugin_kind,
            "scope": self.scope,
            "common": specs_to_dict(self.common),
        }


_POSITIVE = {"minimum": 0, "exclusive_minimum": True}

#: ``direction`` of a tariff (``core/tariff_resolution``).
TARIFF_DIRECTION = ParamSpec(
    str, choices=("import", "export"), default="import", label="Kind",
    choice_labels={"import": "Purchase", "export": "Feed-in"},
    description="Purchase: the price of the energy drawn from the grid. Feed-in: what the "
                "energy fed into the grid pays")

_SEVERITY_LABELS = {"info": "Info and above", "warning": "Warning and above",
                    "critical": "Critical only"}


def _min_severity(default: str, description: str) -> ParamSpec:
    return ParamSpec(str, default=default, label="Notify for", description=description,
                     choices=("info", "warning", "critical"), choice_labels=_SEVERITY_LABELS)


SECTION_SCHEMAS: dict[str, SectionSchema] = {
    s.name: s
    for s in (
        SectionSchema(
            "backends", "Connections",
            "Home Assistant, the MQTT broker and the OCPP server, shared by all devices that use them.",
            {
                "homeassistant": ParamSpec(
                    dict, label="Home Assistant",
                    description="Needed for every device read through Home Assistant, for "
                                "learning and for the Energy dashboard import. The add-on is "
                                "connected already",
                    fields={
                        "url": ParamSpec(str, required=True, label="URL",
                                         description="Address of Home Assistant, e.g. "
                                                     "http://homeassistant.local:8123"),
                        "token": ParamSpec(str, required=True, secret=True, label="Access token",
                                           description="Long-lived access token, created at the "
                                                       "bottom of your Home Assistant profile "
                                                       "under Security"),
                        "timeout_s": ParamSpec(float, default=10.0, advanced=True, **_POSITIVE,
                                               description="Seconds to wait for an answer from "
                                                           "Home Assistant"),
                    }),
                "mqtt": ParamSpec(
                    dict, label="MQTT broker",
                    description="Needed for Nornwatt's own entities in Home Assistant, openWB "
                                "over MQTT and Zendure with the local connection",
                    fields={
                        "host": ParamSpec(str, required=True,
                                          description="Host name or IP address of the broker"),
                        "port": ParamSpec(int, minimum=1, maximum=65535, default=1883,
                                          description="Port of the broker"),
                        "username": ParamSpec(str, description="Only if the broker asks for a "
                                                               "login"),
                        "password": ParamSpec(str, secret=True,
                                              description="Only if the broker asks for a login"),
                    }),
                "ocpp": ParamSpec(
                    dict, label="OCPP server",
                    description="Needed for wallboxes controlled over OCPP 1.6J. Enter "
                                "ws://<Nornwatt host>:<port>/<charge point id> as the backend "
                                "URL (central system) in the wallbox",
                    fields={
                        "port": ParamSpec(int, minimum=1, maximum=65535, default=9000,
                                          label="Port",
                                          description="Port the wallboxes connect to"),
                        "host": ParamSpec(str, default="0.0.0.0", advanced=True,
                                          label="Listen address",
                                          description="Network address the server listens on. "
                                                      "0.0.0.0 = all"),
                        "allowed_tags": ParamSpec(
                            list, items=ParamSpec(str), label="RFID tags allowed (empty = all)",
                            item_label="tag",
                            description="RFID tags a wallbox may start charging with. Empty: "
                                        "every tag, and charging without a tag"),
                        "password": ParamSpec(str, secret=True, label="Password (optional)",
                                              description="When set, a wallbox must log in with "
                                                          "its charge point id as user name and "
                                                          "this password (OCPP Security "
                                                          "Profile 1). Empty: any wallbox on the "
                                                          "network may connect"),
                    }),
            },
        ),
        SectionSchema(
            "optimizer", "Planning", "How the plan is computed.",
            {
                "horizon_hours": ParamSpec(int, minimum=1, maximum=72, default=24,
                                           label="Planning horizon (h)",
                                           description="How far ahead the plan reaches"),
                "step_minutes": ParamSpec(int, minimum=5, maximum=60, default=60,
                                          label="Slot length (min)",
                                          description="Length of one step of the plan. Shorter "
                                                      "slots follow quarter-hourly prices but "
                                                      "take longer to compute"),
                "precision": ParamSpec(float, minimum=0, default=0.5, label="Precision (%)",
                                       description="How close to the best possible plan the "
                                                   "result must be (0 to 1). A larger value "
                                                   "takes longer to compute. Below 1, plans that "
                                                   "differ by less than a cent are taken as "
                                                   "equally good"),
                "outlook_hours": ParamSpec(
                    float, minimum=0, maximum=168, default=120, label="Outlook (h)",
                    description="How far past the planning horizon the plan looks, in "
                                "coarse steps on estimated prices: a car with a deadline in "
                                "three days charges on the cheapest of those days, and the "
                                "batteries are filled for an expensive day ahead. Needs a "
                                "spot price forecast; reaches as far as it and the PV "
                                "forecast do. 0 turns it off"),
                "outlook_step_minutes": ParamSpec(
                    int, minimum=15, maximum=240, default=60, advanced=True,
                    label="Outlook slot length (min)",
                    description="Length of one step of the outlook, a multiple of the slot "
                                "length"),
                "estimated_price_caution": ParamSpec(
                    float, minimum=0, maximum=1, default=0.0, advanced=True,
                    label="Caution with estimated prices",
                    description="How far a battery's purchase from the grid must still pay when "
                                "the prices it rests on are only estimated, as a share of the "
                                "estimate's range: charging at an estimated price counts that "
                                "share of the way up to the range's upper edge, using the "
                                "bought energy at an estimated price that share of the way "
                                "down to its lower edge. 1 plans a purchase only if it pays at "
                                "both edges; 0 trusts the estimate. Energy the battery already "
                                "holds or stores from PV is used at the estimate. Published "
                                "prices, cars and heating are not affected"),
                "outlook_price_margin": ParamSpec(
                    float, legacy=True,
                    description="No longer used: replaced by estimated_price_caution"),
                "algorithm": ParamSpec(str, legacy=True, description="Only 'milp' exists; not used"),
            },
        ),
        SectionSchema(
            "controller", "Control", "How often devices are read, planned and controlled.",
            {
                "poll_interval_s": ParamSpec(float, label="Read devices every (s)", **_POSITIVE,
                                             description="Seconds between two reads of the "
                                                         "devices. Left empty, they are read "
                                                         "as often as they are controlled"),
                "control_interval_s": ParamSpec(float, default=30, label="Control every (s)",
                                                **_POSITIVE,
                                                description="Seconds between two updates of the "
                                                            "power sent to the devices"),
                "plan_interval_s": ParamSpec(float, default=900, label="Plan every (s)", **_POSITIVE,
                                             description="Seconds between two new plans"),
                "plan_lead_s": ParamSpec(float, minimum=0, default=30, advanced=True,
                                         label="Planning lead (s)",
                                         description="Planning starts this long before a slot "
                                                     "begins, so the plan is ready in time"),
                "dry_run": ParamSpec(bool, default=False,
                                     description="Nornwatt plans and logs what it would send, "
                                                 "but sends nothing to any device"),
                "plan_stale_after_min": ParamSpec(float, advanced=True, **_POSITIVE,
                                                  label="Release after no plan for (min)",
                                                  description="Without a current plan for this "
                                                              "long, every device goes back to "
                                                              "its own operation. Left empty: "
                                                              "45 min, or 3 planning intervals "
                                                              "if that is longer"),
                "control_stuck_after_min": ParamSpec(float, advanced=True, **_POSITIVE,
                                                     label="Release after no control for (min)",
                                                     description="When the control loop has not "
                                                                 "run for this long, every "
                                                                 "device goes back to its own "
                                                                 "operation. Left empty: 10 "
                                                                 "min, or 10 control intervals "
                                                                 "if that is longer"),
                "ev_feasibility_margin": ParamSpec(float, minimum=1, default=1.2, advanced=True,
                                                   label="EV deadline reserve factor",
                                                   description="A car's target counts as "
                                                               "reachable when the time left is "
                                                               "at least this many times the "
                                                               "charging time needed"),
            },
        ),
        SectionSchema(
            "server", "Web access", "Web UI and API.",
            {
                "port": ParamSpec(int, minimum=1, maximum=65535, default=8088, restart=True,
                                  description="Port of the web UI and the API"),
                "api_token": ParamSpec(str, secret=True, restart=True, label="API token",
                                       description="With a token, requests from outside "
                                                   "Home Assistant must send it and can only "
                                                   "read. Left empty, the API is not protected"),
                "trusted_hosts": ParamSpec(list, items=ParamSpec(str), restart=True, advanced=True, item_label="address",
                                           description="Addresses that keep full access "
                                                       "without the token. Left empty: Home "
                                                       "Assistant (ingress) and this machine"),
                "support_recipient": ParamSpec(str, restart=True, advanced=True,
                                               label="Support bundle key",
                                               description="Public age key (age1…) that "
                                                           "encrypted support bundles are made "
                                                           "for. Left empty: the Nornwatt "
                                                           "maintainers' key"),
                "history_retention_days": ParamSpec(float, default=8, label="Diagnostics kept (days)",
                                                    **_POSITIVE,
                                                    description="Days that past plans, the "
                                                                "record of what was sent and the "
                                                                "battery cost history are kept. "
                                                                "The device history is kept "
                                                                "separately"),
            },
        ),
        SectionSchema(
            "logging", "Log", "How much Nornwatt writes to its log.",
            {"level": ParamSpec(str, default="INFO",
                                description="Messages of this level and above are logged. "
                                            "Debug is for finding problems",
                                choices=("DEBUG", "INFO", "WARNING", "ERROR"),
                                choice_labels={"DEBUG": "Debug", "INFO": "Info",
                                               "WARNING": "Warning", "ERROR": "Error"})},
        ),
        SectionSchema(
            "energy_dashboard", "Devices from the Energy dashboard",
            "Take the consumers of the Home Assistant Energy dashboard over as devices.",
            {
                "import_consumers": ParamSpec(bool, default=False, label="Import consumers",
                                              description="Every individual device of the "
                                                          "Energy dashboard becomes a consumer "
                                                          "in Nornwatt"),
                "exclude": ParamSpec(list, items=ParamSpec(str), when={"import_consumers": True}, item_label="entry",
                                     description="Devices of the dashboard to leave out: the "
                                                 "energy or power sensor, the name shown in "
                                                 "Home Assistant, or the ID in Nornwatt"),
                "heating_cooling": ParamSpec(list, items=ParamSpec(str), when={"import_consumers": True},
                                             item_label="entry", label="Heating and cooling",
                                             description="Devices of the dashboard that heat or cool (an air "
                                                         "conditioner, a heat pump), named like the entries "
                                                         "to leave out. They are listed with heating and "
                                                         "cooling instead of the appliances"),
                "tariff": ParamSpec(str, tariff="import", when={"import_consumers": True},
                                    label="Purchase tariff",
                                    description="Purchase tariff the imported consumers are "
                                                "billed on. Left empty: that of the default "
                                                "meter"),
                "learning": ParamSpec(object, widget="learning:consumer", when={"import_consumers": True},
                                      description="Whether and how the forecasts of the "
                                                  "imported consumers are learned"),
            },
        ),
        SectionSchema(
            "alerts", "Alerts",
            "Nornwatt watches itself and its devices and raises an alert when something "
            "needs your attention: a device that does not answer, a battery that does not "
            "do what it is told, a plan that cannot be made. Alerts are always shown here "
            "in Nornwatt, and as entities in Home Assistant when an MQTT broker is connected.",
            {
                "homeassistant": ParamSpec(
                    dict, label="Home Assistant notifications",
                    description="Alerts as notifications in Home Assistant, under the bell in "
                                "its sidebar. A notification disappears by itself once the "
                                "problem is gone",
                    fields={
                        "enabled": ParamSpec(bool, default=True, label="Show notifications",
                                             description="Switch off to keep alerts out of "
                                                         "Home Assistant's notifications"),
                        "min_severity": _min_severity(
                            "warning", "How serious an alert must be to get a notification"),
                    }),
                "push": ParamSpec(
                    dict, label="Push to a phone",
                    description="Serious alerts as a message on a phone, sent through a "
                                "notification service of Home Assistant",
                    fields={
                        "target": ParamSpec(str, widget="notify_target", label="Send to",
                                            description="The notification service of Home "
                                                        "Assistant to send through, for the "
                                                        "companion app e.g. "
                                                        "notify.mobile_app_my_phone. Left "
                                                        "empty, nothing is pushed"),
                        "min_severity": _min_severity(
                            "critical", "How serious an alert must be to be pushed. Critical "
                                        "are for example a battery that has not followed for "
                                        "half an hour, or devices released because no plan "
                                        "could be made"),
                    }),
                "unavailable_after_min": ParamSpec(
                    float, default=5, **_POSITIVE, label="Device not responding after (min)",
                    description="A device or connection that has not answered for this long "
                                "raises an alert"),
                "not_following_after_min": ParamSpec(
                    float, default=10, **_POSITIVE, label="Device not following after (min)",
                    description="A battery, charger or switch that has not done what Nornwatt "
                                "sent for this long raises an alert"),
                "deviation_w": ParamSpec(
                    float, default=300, **_POSITIVE, advanced=True,
                    label="Tolerated power deviation (W)",
                    description="A battery counts as not following when its measured power is "
                                "further than this from the power sent, and further than 30 % "
                                "of it"),
                "ignore_devices": ParamSpec(
                    list, items=ParamSpec(str, ref=("*",)), item_label="device",
                    label="Devices without alerts",
                    description="Devices that never raise an alert, e.g. a plug that is often "
                                "switched off"),
            },
        ),
        SectionSchema(
            "regional", "Region & language",
            "Where this installation is: its time zone, currency, units, language and "
            "country. A setting left empty takes what Home Assistant says for the home, "
            "without Home Assistant Europe/Berlin, euro, kilometres, °C and English.",
            _REGIONAL,
        ),
        SectionSchema(
            "household", "People",
            "The people of the household, so Nornwatt knows what kind of day it is for each of "
            "them: a working day, home office, a day off, a public holiday, away or a journey. "
            "A car then plans and learns its trips per kind of day. Without people, every car "
            "plans by weekday.",
            {"people": _PEOPLE},
        ),
        SectionSchema(
            "calendars", "Calendars",
            "Home Assistant calendars Nornwatt reads to know each person's day types: a home "
            "office entry, leave, a trip. Your own rules map the events to day types; Nornwatt "
            "suggests them from the titles that occur often. Without calendars, day types come "
            "from the working weekdays, public holidays and the entries in the calendar page.",
            _CALENDARS,
        ),
        SectionSchema(
            "appearance", "Colours",
            "The colour of each group in the charts, tiles and the energy flow, the same on "
            "every display. A device without a colour of its own takes its group's colour when "
            "it is the only one, else a colour of its own that does not change.",
            {g.key: colour_spec(g.label, g.description, default=g.default) for g in GROUPS},
        ),
    )
}

COLLECTIONS: dict[str, CollectionSchema] = {
    c.name: c
    for c in (
        CollectionSchema(
            "tariffs", "Tariffs",
            "What a kWh costs or pays. Purchase tariffs price what you draw from the grid, "
            "feed-in tariffs what you feed in; the meters name the tariffs of the devices "
            "behind them.",
            plugin_kind="tariff",
            common={"direction": TARIFF_DIRECTION,
                    "power_charges": replace(POWER_CHARGES_SPEC, when={"direction": "import"})},
        ),
        CollectionSchema(
            "forecasts", "Forecasts", "System-wide forecasts such as PV generation.",
            plugin_kind="forecast", common={}, scope="system",
        ),
    )
}

#: Options of a thermal load's ``learning:`` (``plugins/learned/thermal``).
THERMAL_LEARNING = {
    "value_entity": ParamSpec(str, entity=True, label="Temperature sensor",
                              description="Sensor whose history shows the value. Left empty: "
                                          "the entity chosen under Temperature"),
    "switch_entity": ParamSpec(str, entity=True, label="Switch entity",
                               description="Entity whose history shows when the device ran. "
                                           "Left empty: the switch under Controlled by"),
    "modes": ParamSpec(dict, values=ParamSpec(str, entity=True), advanced=True,
                       description="For a device with two modes, instead of the switch "
                                   "entity: the name of each mode and the entity that is on "
                                   "in that mode"),
    "ambient_entity": ParamSpec(str, entity=True, label="Ambient temperature sensor",
                                description="Temperature around the device, e.g. of the room "
                                            "or outdoors. The drift depends on it"),
    "ambient_weather_entity": ParamSpec(str, entity=True, label="Weather forecast entity",
                                        description="Weather entity whose forecast gives the "
                                                    "ambient temperature of the coming hours"),
    "history_days": ParamSpec(float, default=10, **_POSITIVE,
                              description="Days of history the model is learned from"),
    "refit_interval_h": ParamSpec(float, default=6, **_POSITIVE,
                                  description="Hours between two refits, when the model is "
                                              "learned again from the history"),
}

#: Category → name of the ``learning:`` option set (``learning_options``).
LEARNING_KINDS: dict[DeviceCategory, str] = {
    DeviceCategory.CONSUMER: "consumer",
    DeviceCategory.THERMAL_LOAD: "thermal_load",
}


def setting(section: str, values: Mapping[str, Any] | None, key: str) -> Any:
    """The value of setting *key* of *section*: what the configuration says
    (*values*, the section as loaded), else the default its schema declares.

    The schema is the only place a section setting's default is written."""
    value = (values or {}).get(key)
    if value is not None:
        return value
    return SECTION_SCHEMAS[section].fields[key].default
