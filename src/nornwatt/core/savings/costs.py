"""The cost of one house over one interval."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from ..models import StorageConstraints
from .ledger import Ledger, settle


@dataclass
class _HouseResult:
    bill: float
    cost: float
    ev_cost: dict[str, float]
    """Cost of each car's charged energy, moved into its session queue."""
    net_kwh: float = 0.0
    """Net energy of the default-tariff zone (+ import, − surplus)."""
    wear: float = 0.0
    """Battery wear of the stored energy used (part of ``cost``)."""


def _house_costs(
    household_kwh: float,
    secondary: Sequence[tuple[float, float]],
    import_price: float,
    export_price: float,
    batteries: Mapping[str, StorageConstraints],
    ledgers: Mapping[str, Ledger],
    charge_kwh: Mapping[str, float],
    discharge_kwh: Mapping[str, float],
    ev_kwh: Mapping[str, float],
    hours: float = 0.0,
    churn_kwh: float = 0.0,
    topup_kwh: Mapping[str, float] | None = None,
    spent_kwh: Mapping[str, float] | None = None,
) -> _HouseResult:
    """Bill and ledger-based cost of one house for one interval of *hours*
    (the time a battery's fixed conversion loss runs).

    household_kwh:
        Default-tariff zone energy without batteries and cars (+ deficit,
        − PV surplus).
    charge_kwh / discharge_kwh:
        AC energy per battery (both ≥ 0).  The ledgers are updated: a stored
        kWh goes in at its share of the bill plus its wear
        (``degradation_cost_per_kwh``), which is not a cost of this interval
        but of the one that uses it.
    ev_kwh:
        Energy per car (≥ 0); its cost is returned, not booked.  Battery
        energy a car gets carries only its energy cost: its wear stays a cost
        of the house (the batteries' saving is net of wear).

    churn_kwh:
        Energy bought and fed in at the same time on top of the net flows (a
        regulating battery's meter swinging around zero): bought at the import
        price, the fed-in part worth what surplus is worth at this moment.

    topup_kwh:
        AC energy per battery that tops it up at its minimum: a charge priced
        like any other, without the fixed conversion loss (a steady draw
        stands for recharges the device makes now and then).
    spent_kwh:
        Stored kWh per battery of what it charged this interval that its
        self-consumption uses up at once: their share of the charge's cost
        and wear is a cost of this interval instead of going into the ledger.

    Battery energy covers the household first, then the cars.  Charging
    (batteries, and cars beyond what batteries cover) is priced at its
    marginal effect on the bill.
    """
    topup_kwh = topup_kwh or {}
    spent_kwh = spent_kwh or {}
    charged = sum(charge_kwh.values()) + sum(topup_kwh.values())
    discharged = sum(discharge_kwh.values())
    ev_total = sum(ev_kwh.values())
    net = household_kwh + charged - discharged + ev_total
    bill = settle(net, secondary, import_price, export_price)
    churn_cost = 0.0
    if churn_kwh > 1e-12:
        surplus = min(net, 0.0)
        fed_in_value = (
            settle(surplus, secondary, import_price, export_price)
            - settle(surplus - churn_kwh, secondary, import_price, export_price)
        )
        churn_cost = max(0.0, churn_kwh * import_price - fed_in_value)

    used_cost = used_wear = 0.0
    for device_id, kwh in discharge_kwh.items():
        if kwh > 0:
            sc = batteries[device_id]
            cost, wear = ledgers[device_id].take_split(sc.stored_for_ac_kwh(kwh, hours))
            used_cost += cost
            used_wear += wear

    to_house = min(discharged, max(0.0, household_kwh))
    to_ev = min(discharged - to_house, ev_total)
    ev_battery_cost = (used_cost - used_wear) * to_ev / discharged if discharged > 0 else 0.0
    ev_grid = ev_total - to_ev

    flex = charged + ev_grid
    marginal = (
        bill - settle(net - flex, secondary, import_price, export_price) if flex > 1e-12 else 0.0
    )
    spent_cost = spent_wear = 0.0
    for device_id in {*charge_kwh, *topup_kwh}:
        kwh = charge_kwh.get(device_id, 0.0) + topup_kwh.get(device_id, 0.0)
        if kwh > 0:
            sc = batteries[device_id]
            stored = (
                sc.stored_from_ac_kwh(charge_kwh.get(device_id, 0.0), hours)
                + max(0.0, topup_kwh.get(device_id, 0.0)) * sc.charge_efficiency
            )
            cost = marginal * kwh / flex
            wear = stored * sc.degradation_cost_per_kwh
            used = min(stored, spent_kwh.get(device_id, 0.0))
            if used > 0:
                part = used / stored
                spent_cost += (cost + wear) * part
                spent_wear += wear * part
                cost, wear, stored = cost * (1 - part), wear * (1 - part), stored - used
            ledgers[device_id].add(stored, cost, wear)
    ev_cost = {
        device_id: (
            (marginal * ev_grid / flex if flex > 1e-12 else 0.0) + ev_battery_cost
        ) * kwh / ev_total
        for device_id, kwh in ev_kwh.items()
        if ev_total > 0
    }
    cost = bill - marginal + (used_cost - ev_battery_cost) + churn_cost + spent_cost
    return _HouseResult(
        bill=bill + churn_cost, cost=cost, ev_cost=ev_cost, net_kwh=net,
        wear=used_wear + spent_wear,
    )
