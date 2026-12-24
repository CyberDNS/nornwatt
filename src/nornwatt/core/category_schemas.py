"""What a device can be: categories, capabilities, connections, and the model parameters of each category."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .param_spec import ParamSpec, humanize, specs_to_dict


class DeviceCategory(str, Enum):
    """What a device *is* in the energy system."""

    METER = "meter"
    PV = "pv"
    BATTERY = "battery"
    VEHICLE = "vehicle"
    CHARGER = "charger"
    THERMAL_LOAD = "thermal_load"
    SWITCH = "switch"
    CONSUMER = "consumer"
    SENSOR = "sensor"

    @property
    def is_meter(self) -> bool:
        """True for meters (the grid connection meter and sub-meters)."""
        return self is DeviceCategory.METER


class Capability(str, Enum):
    """A typed thing a device can measure or execute."""

    POWER_W = "power_w"
    ENERGY_IN_KWH = "energy_in_kwh"
    ENERGY_OUT_KWH = "energy_out_kwh"
    PHASE_POWER_W = "phase_power_w"
    SOC_PCT = "soc_pct"
    RANGE_KM = "range_km"
    ODOMETER_KM = "odometer_km"
    PLUGGED = "plugged"
    LOCATION_HOME = "location_home"
    TEMPERATURE_C = "temperature_c"
    SWITCH = "switch"
    POWER_SETPOINT = "power_setpoint"
    BATTERY_POWER_W = "battery_power_w"
    PHASES = "phases"


class ConnectionType(str, Enum):
    """A typed link from one device to another."""

    METERED_BY = "metered_by"
    CONTROLLED_BY = "controlled_by"
    INCLUDED_IN = "included_in"


#: Label of every ``poll_interval_s`` and ``stale_after_s`` of a device type.
READ_EVERY_LABEL = "Read every (s)"
UNAVAILABLE_AFTER_LABEL = "Unavailable after (s)"

#: Display names of the capabilities.
CAPABILITY_TITLES = {
    "power_w": "Power", "energy_in_kwh": "Energy counter: used", "energy_out_kwh": "Energy counter: produced or fed in",
    "phase_power_w": "Power per phase", "soc_pct": "Charge level", "range_km": "Range",
    "odometer_km": "Odometer",
    "plugged": "Plugged in", "location_home": "At home", "temperature_c": "Temperature",
    "switch": "On/off switch", "power_setpoint": "Power control", "phases": "Phase switching",
    "battery_power_w": "Power at the battery",
}


@dataclass(frozen=True)
class CategorySchema:
    """Rules for one device category."""

    category: DeviceCategory
    description: str
    title: str = ""
    """Display name (default: the category name, humanized)."""
    required_capabilities: frozenset[Capability] = frozenset()
    optional_capabilities: frozenset[Capability] = frozenset()
    params: Mapping[str, ParamSpec] = field(default_factory=dict)
    connections: Mapping[ConnectionType, frozenset[DeviceCategory]] = field(default_factory=dict)
    """Allowed connections and the categories each may point to."""
    two_way: frozenset[Capability] = frozenset()
    """The power values that go both ways (import and export, charge and
    discharge): only these can come from one entity per direction.  Everything
    else has one direction, so the config UI asks for one entity."""

    @property
    def capabilities(self) -> frozenset[Capability]:
        return self.required_capabilities | self.optional_capabilities

    def to_dict(self) -> dict[str, Any]:
        """JSON form for the config UI (``GET /api/config/schema``)."""
        return {
            "category": self.category.value,
            "title": self.title or humanize(self.category.value),
            "description": self.description,
            "required_capabilities": [c.value for c in Capability if c in self.required_capabilities],
            "optional_capabilities": [c.value for c in Capability if c in self.optional_capabilities],
            "two_way": sorted(c.value for c in self.two_way),
            "params": specs_to_dict(self.params),
            "connections": {
                conn.value: sorted(c.value for c in targets)
                for conn, targets in self.connections.items()
            },
        }


def _caps(*names: Capability) -> frozenset[Capability]:
    return frozenset(names)


_C = Capability
_K = DeviceCategory
_METERS = frozenset({_K.METER})
_METERED = {ConnectionType.METERED_BY: _METERS}

_FRACTION = "as a fraction (0.95 = 95 %)"

_BATTERY_PARAMS = {
    "capacity_kwh": ParamSpec(
        float, label="Usable capacity (kWh)", required=True, minimum=0, exclusive_minimum=True,
        description="Energy the battery can store and give back, from its data sheet. Enter "
                    "the usable capacity, not the nominal one"),
    "max_charge_kw": ParamSpec(
        float, label="Max charge power (kW)", required=True, minimum=0,
        description="The most the battery can charge with, from the data sheet of the "
                    "battery or its inverter"),
    "max_discharge_kw": ParamSpec(
        float, label="Max discharge power (kW)", required=True, minimum=0,
        description="The most the battery can deliver, from the data sheet of the battery "
                    "or its inverter"),
    "min_soc_pct": ParamSpec(
        float, default=0, label="Lowest charge level (%)", minimum=0, maximum=100,
        description="The plan never discharges the battery below this"),
    "max_soc_pct": ParamSpec(
        float, default=100, label="Highest charge level (%)", minimum=0, maximum=100,
        description="The plan never charges the battery above this"),
    "charge_efficiency": ParamSpec(
        float, advanced=True, group="learning", default=0.95, minimum=0, exclusive_minimum=True, maximum=1,
        description=f"Share of the energy charged that ends up stored, {_FRACTION}"),
    "discharge_efficiency": ParamSpec(
        float, advanced=True, group="learning", default=0.95, minimum=0, exclusive_minimum=True, maximum=1,
        description=f"Share of the stored energy that comes out again, {_FRACTION}"),
    "efficiency": ParamSpec(
        str, group="learning", initial="learned", default="configured", label="Efficiency used for planning",
        choices=("configured", "learned"),
        choice_labels={"configured": "Entered values", "learned": "Learned values"},
        description="Whether the plan uses the efficiency, conversion loss and "
                    "self-consumption entered here or the ones Nornwatt measured on your "
                    "battery"),
    "efficiency_learning": ParamSpec(
        dict, group="learning", when={"efficiency": "learned"}, advanced=True, label="Efficiency learning",
        description="How the efficiency, conversion loss and self-consumption are "
                    "measured from the battery's history",
        fields={
            "history_days": ParamSpec(float, minimum=1, default=90,
                                      description="Days of the battery's history the "
                                                  "measurement uses"),
            "refit_interval_h": ParamSpec(float, minimum=0, exclusive_minimum=True, default=6,
                                          description="Hours between two refits, when the values are "
                                                      "measured again from the history"),
        }),
    "power_curve": ParamSpec(
        str, group="learning", initial="learned", default="configured", label="Power used for planning",
        choices=("configured", "learned"),
        choice_labels={"configured": "Max power at every charge level", "learned": "Learned power curve"},
        description="Whether the plan expects the battery to charge and discharge at its "
                    "max power at every charge level, or at the power Nornwatt measured at each charge level: "
                    "most batteries charge slower when nearly full, and many discharge "
                    "slower when nearly empty"),
    "purchase_price": ParamSpec(
        float, group="costs", label="Purchase price ({currency})", minimum=0,
        description="What the battery cost, without installation. With the cycle life it "
                    "gives the wear cost of every kWh stored"),
    "cycle_life": ParamSpec(
        int, group="costs", label="Cycle life (full cycles)", minimum=1,
        description="Full charge cycles the manufacturer rates the battery for, from its "
                    "data sheet. With the purchase price it gives the wear cost"),
    "capacity_left_pct": ParamSpec(
        float, advanced=True, group="costs", default=70, label="Capacity left after the rated cycles (%)",
        minimum=0, maximum=100,
        description="How much of its capacity the data sheet says the battery still has "
                    "after the rated cycles, e.g. 70 % for \"6,000 cycles to 70 %\". Only "
                    "the capacity lost counts as wear: the battery keeps working and keeps "
                    "its value afterwards"),
    "trade_margin_per_kwh": ParamSpec(
        float, group="costs", widget="trade_margin", default=0.05, label="When is buying cheap grid power worth it?",
        minimum=0,
        description="What a stored kWh must earn, after losses and wear, before the battery "
                    "charges from the grid to use the energy later. Storing solar surplus does "
                    "not need it, and it is not counted in the savings. Left empty: 0.05 {currency} "
                    "(in another currency than the euro the same at the level of its prices) "
                    "for a battery with a purchase price and cycle life, else no minimum"),
    "no_grid_charge": ParamSpec(
        bool, group="control", default=False, label="Charge from PV only",
        description="The battery is only charged from PV surplus, never from the grid"),
    "own_meter": ParamSpec(
        str, advanced=True, default="zone", label="Without Nornwatt it regulates at",
        choices=("zone", "grid_connection"),
        choice_labels={"zone": "The meter it sits behind",
                       "grid_connection": "The grid connection"},
        description="What the battery does on its own, for the savings: it stores the "
                    "surplus and covers the load at this meter. Choose the grid connection "
                    "for a battery with its own meter there, e.g. an SMA with an Energy "
                    "Meter: it then also discharges for loads on another tariff, such as a "
                    "heat pump"),
    "standby_w": ParamSpec(
        float, default=50, advanced=True, label="Standby threshold (W)", minimum=0,
        description="Battery power up to this counts as the battery's own standby draw or "
                    "as measurement noise, not as charging or discharging"),
    "self_consumption_w": ParamSpec(
        float, advanced=True, group="learning", default=0, label="Self-consumption (W)", minimum=0,
        description="Constant draw of the battery's electronics from the stored energy, at "
                    "all times. Nornwatt measures it when the plan uses the learned values"),
    "charge_loss_w": ParamSpec(
        float, advanced=True, group="learning", default=0, label="Conversion loss while charging (W)", minimum=0,
        description="Fixed loss of the inverter while the battery charges, on top of the "
                    "efficiency. It makes low power less efficient than high power. Nornwatt "
                    "measures it when the plan uses the learned values"),
    "discharge_loss_w": ParamSpec(
        float, advanced=True, group="learning", default=0, label="Conversion loss while discharging (W)", minimum=0,
        description="Fixed loss of the inverter while the battery discharges, on top of the "
                    "efficiency. With it the plan avoids long discharges at low power. "
                    "Nornwatt measures it when the plan uses the learned values"),
}

def _check_charge_curve(value: Any) -> str | None:
    for point in value:
        if not isinstance(point, Mapping) or set(point) != {"soc_pct", "efficiency"}:
            return "must be a list of {soc_pct: …, efficiency: …}"
        soc, eff = point["soc_pct"], point["efficiency"]
        if not isinstance(soc, (int, float)) or not 0 < soc <= 100:
            return f"soc_pct must be in (0, 100], got {soc!r}"
        if not isinstance(eff, (int, float)) or not 0 < eff <= 1:
            return f"efficiency must be in (0, 1], got {eff!r}"
    socs = [p["soc_pct"] for p in value]
    if socs != sorted(socs):
        return "points must be sorted by soc_pct"
    return None


def _check_charger_ids(value: Any) -> str | None:
    for key, vid in value.items():
        if not isinstance(key, str) or isinstance(vid, bool) or not isinstance(vid, (int, str)):
            return "must map a charger plugin type to that system's vehicle id, e.g. {openwb_mqtt: 1}"
    return None


#: ``guest_mode`` values of a charger: what it does with a car that is not a
#: configured vehicle.
GUEST_MODES = ("pv_only", "instant", "off")

#: ``baseline`` values of a charger: what it does with a planned car without
#: Nornwatt (``core/savings.CHARGER_BASELINES``).
CHARGER_BASELINES = ("plug_in", "pv_surplus", "pv_car_first", "min_pv", "start_at", "last_moment")


def _check_time_of_day(value: Any) -> str | None:
    return None if parse_time_of_day(value) is not None else "must be a time of day, e.g. 22:00"


def parse_time_of_day(value: Any) -> int | None:
    """Minute of the day of ``HH:MM`` (YAML may have read it as a number of
    minutes or seconds: ``22:00`` unquoted is 1320), or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and 0 <= value < 24 * 60:
        return value
    if isinstance(value, str):
        hours, sep, minutes = value.strip().partition(":")
        if sep and hours.isdigit() and minutes.isdigit() and int(hours) < 24 and int(minutes) < 60:
            return int(hours) * 60 + int(minutes)
    return None

_VEHICLE_PARAMS = {
    "capacity_kwh": ParamSpec(
        float, required=True, minimum=0, exclusive_minimum=True,
        description="Usable capacity of the car's battery, from its data sheet"),
    "charge_limit_soc_pct": ParamSpec(
        float, default=100, label="Charge limit (%)", minimum=0, maximum=100,
        description="Nornwatt charges the car up to this charge level. A target set higher (for one day, in the "
                    "weekly plan or for a journey) is reached by charging the rest just before "
                    "it is due"),
    "max_charge_kw": ParamSpec(
        float, label="Max charge power (kW)", ui_required=True, minimum=0, exclusive_minimum=True,
        description="The on-board charger's AC power, from the car's data sheet (e.g. 11). "
                    "The car's power curve is learned against it; a charger with a lower "
                    "limit caps it there"),
    "charge_curve": ParamSpec(
        list, advanced=True, group="learning", label="Charge curve", validator=_check_charge_curve, item_label="point",
        description="How charging slows down as the battery fills: the share of the energy "
                    "drawn that is stored, up to each charge level, lowest charge level first. Left empty: "
                    "all of it up to 80 %, then 55 %",
        items=ParamSpec(dict, fields={
            "soc_pct": ParamSpec(float, required=True, minimum=0, exclusive_minimum=True,
                                 maximum=100, label="Up to charge level (%)",
                                 description="The efficiency applies from the point before "
                                             "up to this charge level"),
            "efficiency": ParamSpec(float, required=True, minimum=0, exclusive_minimum=True,
                                    maximum=1, label="Efficiency (0–1)",
                                    description="Share of the energy drawn that is stored, "
                                                "as a fraction (0.55 = 55 %)"),
        }),
    ),
    "power_curve": ParamSpec(
        str, group="learning", default="configured", label="Charge power used for planning",
        choices=("configured", "learned"),
        choice_labels={"configured": "Charge curve as entered", "learned": "Learned power curve"},
        description="Whether the plan uses the charge curve above for how charging slows "
                    "down as the battery fills, or the charging power Nornwatt measured at "
                    "each charge level. With the learned curve, only the efficiency up to the first "
                    "point of the charge curve is used"),
    "charger_ids": ParamSpec(
        dict, group="connection", label="ID in the charger system", item_label="charger system",
        validator=_check_charger_ids, values=ParamSpec(object),
        description="Only for chargers that keep their own list of cars, such as openWB: "
                    "the type of the charger and the number this car has there, e.g. "
                    "openwb_mqtt and 1"),
    "push_soc_to_charger": ParamSpec(
        bool, group="connection", default=False, label="Send the charge level to the charger",
        description="Nornwatt sends the car's charge level, measured or estimated, to the charger. "
                    "Needs the ID in the charger system"),
    "use_learned_habits": ParamSpec(
        bool, group="trips", default=True, label="Plan with the learned driving habits",
        description="Nornwatt learns how much energy the car uses per day and when it leaves "
                    "and comes back. With this on, and once enough days are learned, the plan "
                    "follows the car over the next days: every target of the week, the trips "
                    "expected in between and the energy they use. It charges where that is "
                    "cheapest over all of them, also ahead of a target or for a day without "
                    "one. The targets themselves stay as you set them"),
    "habits_learning": ParamSpec(
        dict, group="trips", label="What the plan assumes for a trip",
        description="Used for expected trips and planned journeys",
        fields={
            "history_days": ParamSpec(float, advanced=True, minimum=7, default=56, label="Days of history",
                                      description="Days of the car's history the habits are "
                                                  "learned from"),
            "min_days": ParamSpec(int, advanced=True, minimum=1, default=14, label="Days needed",
                                  description="Days with a known energy use needed before the "
                                              "plan uses the habits"),
            "lookahead_days": ParamSpec(int, advanced=True, minimum=0, maximum=7, default=7,
                                        label="Days to look ahead",
                                        description="Days after the next target's day whose "
                                                    "targets and expected trips the plan looks "
                                                    "at, as far as the plan and its outlook "
                                                    "reach"),
            "reserve_soc_pct": ParamSpec(float, minimum=0, maximum=100, default=20,
                                         label="Reserve (%)",
                                         description="Charge level the car should still have when it "
                                                     "comes home from an expected trip. The "
                                                     "plan charges for it before the trip, "
                                                     "also beyond the target"),
            "journey_kwh_per_100km": ParamSpec(
                float, minimum=1, maximum=100, default=20, unit="kWh/100 km",
                label="Consumption for journeys (kWh/100 km)",
                description="What the car uses per 100 km on a planned journey, as long as "
                            "Nornwatt has not learned it. Nornwatt learns it from the car's "
                            "recent days when the car reports its odometer. A journey's charge "
                            "target is the reserve plus the distance times the consumption"),
            "journey_departure": ParamSpec(
                str, default="08:00", label="Departure of a journey",
                validator=_check_time_of_day,
                description="When the car leaves on a journey that is an all-day event in "
                            "the calendar, if the day has no weekly target and no learned "
                            "departure. You can change it for each journey on the car page"),
            "need_quantile": ParamSpec(int, choices=(50, 80, 95), default=80,
                                       label="Expected use",
                                       choice_labels={"50": "Typical day (P50)",
                                                      "80": "A busier day (P80)",
                                                      "95": "Almost every day (P95)"},
                                       description="Which day's use the plan takes for an "
                                                   "expected trip: higher is safer and charges "
                                                   "more"),
            "plug_in_threshold_pct": ParamSpec(
                float, advanced=True, minimum=0, maximum=100, default=70, label="Expect a plug-in from (%)",
                description="While the car is away, the plan counts on it being plugged in at "
                            "its usual arrival time when the learned chance of that is at least "
                            "this, and plans its charging until the next departure"),
            "refit_interval_h": ParamSpec(float, advanced=True, minimum=0, exclusive_minimum=True, default=6,
                                          description="Hours between two refits, when the habits "
                                                      "are learned again from the history"),
        }),
    "refresh_after_min": ParamSpec(
        float, group="sensors", label="Refresh when the charge level is older than (min)", minimum=1,
        description="While the car charges, Nornwatt presses the car's Refresh button when "
                    "its charge level is older than this. Left empty, it never does"),
}

_CHARGER_PARAMS = {
    "min_power_kw": ParamSpec(
        float, default=1.38, label="Lowest charging power (kW)", minimum=0,
        description="The charger cannot charge with less than this. 1.38 kW is 6 A on one "
                    "phase"),
    "max_power_kw": ParamSpec(
        float, default=11, label="Highest charging power (kW)", minimum=0,
        exclusive_minimum=True,
        description="The most the charger delivers. 11 kW is 16 A on three phases"),
    "default_vehicle": ParamSpec(
        str, label="Car that usually charges here", ref=("vehicle",),
        description="The car a charging session starts with when one is plugged in. Left "
                    "empty, a plugged-in car is a guest until you choose it"),
    "baseline": ParamSpec(
        str, default="plug_in", label="Without Nornwatt it charges", choices=CHARGER_BASELINES,
        choice_labels={
            "plug_in": "At once, when the car is plugged in",
            "pv_surplus": "From PV surplus the house battery leaves",
            "pv_car_first": "From PV surplus, before the house battery",
            "min_pv": "With its lowest power, more with PV surplus",
            "start_at": "From a set time of day",
            "last_moment": "At the last moment only",
        },
        description="What your charger would do with the car on its own, for the savings. "
                    "Whatever you choose, the car reaches the planned charge level by the "
                    "planned time: what is missing is charged at the last moment. Read once "
                    "into the first comparison profile; set in the comparison profiles now",
        hidden=True),
    "baseline_start": ParamSpec(
        str, default="22:00", label="It starts at", validator=_check_time_of_day,
        when={"baseline": "start_at"},
        description="Time of day the charger starts on its own. A car plugged in up to "
                    "8 hours later starts at once. Read once into the first comparison profile",
        hidden=True),
    "guest_mode": ParamSpec(
        str, default="pv_only", label="Guest car charging", choices=GUEST_MODES,
        choice_labels={"pv_only": "PV surplus only", "instant": "Full power at once",
                       "off": "Do not charge"},
        description="What the charger does with a car that is not one of your vehicles"),
}

_THERMAL_PARAMS = {
    "bottom_threshold": ParamSpec(
        float, label="Lower threshold", required=True, unit="°C", unit_key="unit",
        description="Lower end of the range the value is kept in, e.g. 18 for an aquarium "
                    "kept at 18 to 20.5 °C"),
    "top_threshold": ParamSpec(
        float, label="Upper threshold", required=True, unit="°C", unit_key="unit",
        description="Upper end of the range the value is kept in"),
    "direction": ParamSpec(
        str, default="reduces", label="Running the device", choices=("reduces", "increases"),
        choice_labels={"reduces": "Lowers the value (cooler, fridge)",
                       "increases": "Raises the value (heater)"},
        description="Whether the value falls or rises while the device runs"),
    "unit": ParamSpec(
        str, default="°C", advanced=True, label="Display unit",
        description="Unit shown with the value and the thresholds"),
    "active_rate_per_h": ParamSpec(
        float, label="Change per hour while running", required=True, minimum=0,
        exclusive_minimum=True, unit="°C/h", unit_key="unit",
        description="How fast the value changes while the device runs, e.g. 0.4 for 0.4 °C "
                    "per hour. A first estimate: Nornwatt learns the real rate"),
    "drift_rate_per_h": ParamSpec(
        float, label="Drift per hour while off", required=True, minimum=0,
        unit="°C/h", unit_key="unit",
        description="How fast the value drifts back while the device is off. A first "
                    "estimate: Nornwatt learns the real rate"),
    "min_runtime_h": ParamSpec(
        float, default=0, label="Minimum run time (h)", minimum=0,
        description="Once started, the device runs at least this long, e.g. to protect a "
                    "compressor"),
    "min_offtime_h": ParamSpec(
        float, default=0, label="Minimum off time (h)", minimum=0,
        description="Once stopped, the device stays off at least this long"),
    "rated_power_w": ParamSpec(
        float, label="Power while running (W)", minimum=0, exclusive_minimum=True,
        description="What the device draws while it runs. Only for a device that switches "
                    "itself, such as a thermostat: with a switch under Controlled by, the "
                    "power of the switch counts"),
    "plan_model": ParamSpec(
        str, default="simple", advanced=True, label="Model the plan uses",
        choices=("simple", "detailed"),
        choice_labels={
            "simple": "Simple: steady drift, no start-up loss (default)",
            "detailed": "Detailed: the learned model with its start-up loss",
        },
        description="How the plan predicts the value. Simple keeps planning quick: the "
                    "drift learned at the threshold the value drifts towards and no loss when the device "
                    "starts. "
                    "Detailed plans with everything Nornwatt has learned, which can make each "
                    "plan take much longer to work out; worth it only for a large device. "
                    "The savings and the forecast shown use the learned model either way"),
}

#: Params of the grid connection meter (the meter without ``metered_by``).
_GRID_ONLY = {"metered_by": None}
_GRID_PARAMS = {
    "max_import_kw": ParamSpec(
        float, minimum=0, exclusive_minimum=True, when=_GRID_ONLY,
        label="Grid connection limit (kW)",
        description="The most the house may draw from the grid, e.g. what the main fuse "
                    "allows. The plan and the control loop keep the import below it"),
    "curtail_order": ParamSpec(
        list, items=ParamSpec(str, ref=("*",)), when=_GRID_ONLY,
        item_label="device to curtail", label="Curtail order",
        description="Devices that are reduced when the limit is reached, the first in the "
                    "list first. Left empty: batteries, then chargers"),
    "limit_hysteresis_kw": ParamSpec(
        float, minimum=0, when=_GRID_ONLY, advanced=True, label="Limit hysteresis (kW)",
        description="The devices get their full power back once the import would stay "
                    "this far below the limit. Left empty: 5 % of the limit"),
}

_CONSUMER_PARAMS = {
    "purpose": ParamSpec(
        str, default="appliance", label="What it is for",
        choices=("appliance", "heating_cooling"),
        choice_labels={"appliance": "Appliance or other load",
                       "heating_cooling": "Heating or cooling"},
        description="Where the device is listed. A heat pump or an air conditioner that "
                    "is only measured belongs to heating and cooling, next to the loads "
                    "Nornwatt runs itself"),
}

CATEGORY_SCHEMAS: dict[DeviceCategory, CategorySchema] = {
    s.category: s
    for s in (
        CategorySchema(
            _K.METER,
            "Counts what the house, or a part of it, draws from the grid and feeds in. Start "
            "with the one at the grid connection.",
            title="Electricity meter",
            required_capabilities=_caps(_C.POWER_W),
            optional_capabilities=_caps(_C.ENERGY_IN_KWH, _C.ENERGY_OUT_KWH, _C.PHASE_POWER_W),
            two_way=_caps(_C.POWER_W),
            params=_GRID_PARAMS,
            connections=_METERED,
        ),
        CategorySchema(
            _K.PV,
            "Solar panels on the roof, a balcony or elsewhere.",
            title="Solar system",
            required_capabilities=_caps(_C.POWER_W),
            optional_capabilities=_caps(_C.ENERGY_OUT_KWH),
            connections=_METERED,
        ),
        CategorySchema(
            _K.BATTERY,
            "A home battery that stores electricity.",
            title="Battery",
            required_capabilities=_caps(_C.POWER_W, _C.SOC_PCT),
            optional_capabilities=_caps(_C.POWER_SETPOINT, _C.BATTERY_POWER_W),
            two_way=_caps(_C.POWER_W, _C.BATTERY_POWER_W),
            params=_BATTERY_PARAMS,
            connections=_METERED,
        ),
        CategorySchema(
            _K.VEHICLE,
            "An electric car: its battery and what it needs for the next trips.",
            title="Car",
            required_capabilities=_caps(_C.SOC_PCT),
            optional_capabilities=_caps(_C.RANGE_KM, _C.ODOMETER_KM, _C.PLUGGED, _C.LOCATION_HOME),
            params=_VEHICLE_PARAMS,
        ),
        CategorySchema(
            _K.CHARGER,
            "The wallbox or socket that charges a car.",
            title="Charger",
            required_capabilities=_caps(_C.POWER_W, _C.PLUGGED),
            optional_capabilities=_caps(_C.POWER_SETPOINT, _C.PHASES),
            params=_CHARGER_PARAMS,
            connections=_METERED,
        ),
        CategorySchema(
            _K.THERMAL_LOAD,
            "A device Nornwatt runs to keep a temperature between two limits: a cooler, a "
            "fridge, a heater. It is switched by a plug or by its own thermostat.",
            title="Heating or cooling device",
            required_capabilities=_caps(_C.TEMPERATURE_C),
            optional_capabilities=_caps(_C.POWER_W, _C.POWER_SETPOINT),
            params=_THERMAL_PARAMS,
            connections={**_METERED, ConnectionType.CONTROLLED_BY: frozenset({_K.SWITCH})},
        ),
        CategorySchema(
            _K.SWITCH,
            "A plug or relay Nornwatt switches on and off for another device.",
            title="Switchable plug",
            required_capabilities=_caps(_C.SWITCH),
            optional_capabilities=_caps(_C.POWER_W, _C.ENERGY_IN_KWH),
            params={"rated_power_w": ParamSpec(
                float, label="Power while on (W)", minimum=0, exclusive_minimum=True,
                description="What the load behind the switch draws while it is on, from its rating "
                            "plate. Optional with a power sensor: Nornwatt learns the power while on "
                            "from it and uses this value only until enough on-time is measured")},
            connections=_METERED,
        ),
        CategorySchema(
            _K.CONSUMER,
            "Anything that uses electricity and is only measured, such as a washing machine.",
            title="Appliance",
            optional_capabilities=_caps(_C.POWER_W, _C.ENERGY_IN_KWH, _C.PHASE_POWER_W),
            params=_CONSUMER_PARAMS,
            connections={
                **_METERED,
                ConnectionType.CONTROLLED_BY: frozenset({_K.SWITCH}),
                ConnectionType.INCLUDED_IN: frozenset({_K.CONSUMER}),
            },
        ),
        CategorySchema(
            _K.SENSOR,
            "Only gives a value to other devices, such as a temperature.",
            title="Sensor",
            optional_capabilities=_caps(_C.TEMPERATURE_C),
        ),
    )
}


# ---------------------------------------------------------------------------
# Control mode (observe / active)
# ---------------------------------------------------------------------------

#: ``control:`` of a device: Nornwatt plans it but only *observes*
#: (logs what it would send, sends nothing), or controls it (*active*).
OBSERVE = "observe"
ACTIVE = "active"
CONTROL_MODES = (OBSERVE, ACTIVE)

#: The options of the learners that are part of a category's model parameters
#: (the learners read their defaults from here, ``param_spec.spec_value``).
EFFICIENCY_LEARNING = _BATTERY_PARAMS["efficiency_learning"].fields
HABITS_LEARNING = _VEHICLE_PARAMS["habits_learning"].fields
BATTERY_PARAMS = _BATTERY_PARAMS
