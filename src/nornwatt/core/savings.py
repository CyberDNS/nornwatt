"""Savings accounting — Nornwatt vs. a simulated uncontrolled house.

Concept
-------
Two houses are compared slot by slot on identical measured household load,
PV and prices (see issue #82):

* the **real** house, where Nornwatt controls batteries and EVs, and
* an **uncontrolled** house, simulated on the same numbers: the same devices
  without optimisation, each on its own logic (its *baseline behaviour*,
  chosen per device, see below).

Baseline behaviour
------------------
**Battery** (``StorageConstraints.own_meter``): self-consumption on the meter
it regulates on by itself.

* ``zone`` — its tariff zone's meter: it charges from the zone's PV surplus
  and discharges for the zone's load (household and cars).
* ``grid_connection`` — the grid connection point (e.g. an SMA Sunny Boy
  Storage with its own Energy Meter there): it charges from the surplus left
  at that point, and discharges for everything behind it — separately billed
  loads such as a heat pump on its own tariff included, although the stored
  energy only replaces that load's cheaper price there.

**Car** (``ChargerBaseline``, per charger).  With a charge plan (target and
time) every profile reaches the target by its time: what is still missing is
charged from the grid **as late as possible**.  So both cars hold the same
energy at the deadline, and the profiles differ in what happens before:

* ``plug_in`` — full power from the plug-in until the target is reached.
* ``pv_surplus`` — the PV surplus left after the house and the batteries.
* ``pv_car_first`` — the PV surplus before the batteries get it.
* ``min_pv`` — at least the charger's lowest power, more with surplus.
* ``start_at`` — nothing until a time of day, then full power.
* ``last_moment`` — nothing.

A PV-only plan charges from PV only (before the batteries with
``pv_car_first``); without a plan the uncontrolled car charges like the real
one, and no saving is claimed.

Both houses keep a **ledger** per battery: energy that is charged moves its
cost into the ledger (grid energy at the import price, PV at the feed-in
price it would otherwise have earned); energy that is used is costed at the
ledger's average cost.  So a slot's cost is what its consumption cost:

    cost = grid bill − cost moved into ledgers + ledger cost of energy used

    saving = uncontrolled cost − real cost

Charging slots therefore save nothing; the saving appears when the energy is
used: (price at that moment − ledger cost) × kWh.  Energy still stored is not
counted in either house until it is used.

Battery wear (each stored kWh costs ``degradation_cost_per_kwh``: purchase
price × share of capacity lost over the rated cycles ÷ (cycle life ×
capacity); the plan's planning margin is no cost and is not booked) is part of what a stored kWh cost: charging
puts it into the ledger with the energy's own cost (``Ledger.wear_eur``) and
the energy that is used takes it out at the average, so it is a cost of the
slot that uses the energy, in both houses.  Wear on energy still stored waits
with it.  Energy that leaves the ledger as a loss (self-consumption) takes its
share of wear as a cost of that moment.  Battery energy a car or device gets
carries only its energy cost; its wear stays with the batteries, whose saving
is net of wear.  Each slot records the wear it expensed (``real_wear`` /
``uncontrolled_wear``).

Cars work the same way with a FIFO ledger per charging session: energy one
car got earlier than the other is held at its cost, and once both cars have
charged the same kWh the difference in what they paid for it is booked.

The uncontrolled car charges what *it* needs for the plan's target: its own
charge level is the real car's, less the energy the real car got beyond it.
Energy the real car charged beyond the uncontrolled car (charged ahead for
the next days, ``core/driving_habits``) outlives the session: at unplug it is
kept per car with its cost (``SavingsState.ev_carry``).  In the car's next
session with a plan the uncontrolled car, which never got it, has to charge
it too; both are matched as usual, so the saving of charging ahead is booked
when the uncontrolled car pays its later price.  Until then it is neutral.
A session without a plan (or a guest) leaves it where it is.

The energy the real car is ahead can never exceed what its battery holds
(``set_ev_goal``'s *held_kwh*): a larger figure is cut back, oldest first.

A car unplugged before its plan's deadline ends the session early.  The
uncontrolled car is then recalculated backwards from the unplug moment: it
charges the energy the real car got (up to the plan's target) as late as
possible before unplugging, at full power, in the slots it had not used yet.
Those slots are priced at their measured import price and corrected
afterwards (``SavingsTracker.pop_corrections``), so the saving shows where
the uncontrolled car would have charged.  This ignores that the uncontrolled
battery or PV might have covered part of that energy.  Once a deadline has
passed with the car still plugged in (the next target then takes over with a
later deadline), leaving is a normal departure: nothing is recalculated, and
what the real car holds beyond the target stays ahead.

Device behaviour both houses share
----------------------------------
* Battery power within ``StorageConstraints.standby_w`` is household load.
* A real battery recharging itself below its minimum SoC (inverter
  protection) is mirrored onto the uncontrolled battery, as far as that one
  needs it to stay at its minimum (see below).
* So is a battery charging on its own whatever it is sent, because its
  firmware calibrates the state of charge (``DeviceState.forced_charge_w``):
  it would do the same without Nornwatt, so the uncontrolled battery charges
  the same energy in the same intervals, and what that charge costs is no
  loss against the uncontrolled house.
* A battery under a device self-test (``core/self_test.py``) is *mirrored*:
  the uncontrolled battery charges and discharges exactly what the real one
  does (``LiveSample.mirrored``), so the test's energy is neither a saving
  nor a loss.
* Both houses run on the same battery efficiency: the learned one once it is
  in use (``efficiency: learned`` and a confident estimate), else the
  configured one.  The real house's losses are what the SoC readings show,
  so the uncontrolled house must not run on a better battery than it.
* A battery's fixed loss while converting (``charge_loss_w`` /
  ``discharge_loss_w``) counts in both
  houses for every interval the battery charges or discharges: the
  uncontrolled battery covering a small load all night loses more than the
  real one discharging the same energy at higher power.
* A battery's constant self-consumption (``self_consumption_w``, configured
  or learned) drains both houses, and both pay for it as it happens: the
  kWh leave the ledger at its average cost, booked as cost of that interval.
  (Kept in the ledger instead, the cost would pile up on a battery resting at
  its minimum, whose energy is never used, and fall on whichever house uses
  its battery next: €1.40/kWh on a battery that had bought at €0.40.)
* An uncontrolled battery never goes below its minimum SoC.  A real device
  rests there and tops itself up when its self-consumption pulls it below;
  the uncontrolled battery does the same as a steady draw equal to its
  self-consumption: what it charged this interval (PV surplus, the mirrored
  recharge of the real battery) pays first, the rest is bought from the
  grid at that moment's price (no other battery discharges for it).  That
  part of the self-consumption is booked at what the top-up cost, wear
  included, not at the ledger's average cost.  Near its minimum it
  discharges only what leaves its self-consumption above it, and one that
  starts below it (an old state, a restart level with reality) is topped
  up to it the same way.  The real battery pays its own top-up through the
  ledger: the take above, and its recharges below the minimum (or, within
  ``standby_w``, the draw counted as household load in both houses), so
  both houses resting at their minimum cost the same.
* What the real battery's SoC readings show beyond that model (``Ledger.
  drift_kwh``: losses above the modelled efficiency, a SoC the device
  corrects, the top of a calibration charge that stores nothing) is in
  neither house: once it exceeds ``DRIFT_BAND_PCT`` of the capacity, the
  real ledger is set back to its average cost before the drift.  The
  uncontrolled battery is simulated on the model and cannot drift, so
  keeping the cost in the real ledger charged the real house alone for how
  far the model is off, whatever Nornwatt did.  Within the band (a SoC
  reading has steps of 1 %) nothing is corrected.
* A charge the device does on its own costs the uncontrolled house the same
  grid energy even where its battery is full: what does not fit is paid for
  and stored nowhere, as in the real one.

* No battery holds its meter at exactly 0 W.  What the real control loop
  leaves there while a battery regulates is measured (``core/regulation``:
  mean import and mean export, per battery, while covering the load and
  while storing surplus), and the uncontrolled battery leaves the same
  whenever it regulates without being at a limit: it covers that much less
  load (or stores that much less surplus), and what is bought and fed in at
  the same time costs the difference between the two prices.  Not in a
  planned saving (a plan regulates perfectly in both houses), and without the
  simultaneous part when slots are recomputed from 5-minute means, which have
  netted it in the real house too.

Threshold devices
-----------------
A device that keeps a measured value between two thresholds (aquarium
cooler, fridge, …) runs in the uncontrolled house like a plain thermostat:
on at one threshold, off at the other (respecting its minimum run and off
times), on the device's thermal model (``core/thermal_model``, learned or
configured).  Its energy is ordinary load there, so PV covers it before the
batteries charge.  Like the cars, both houses' device energy is matched
FIFO and the price difference is booked once both have used the same kWh.
The simulated thermostat runs on its own from the first reading on: it
stays between the thresholds whatever the model's errors, so only where it
is in its cycle differs from reality, not its long-run energy.  Only after
a data gap is its value set back to the measured one.  The temperature
difference at that moment is energy one house still owes the other: the
running time it takes to close the gap (difference / the model's gain) at
rated power, booked to the house that is behind at the current import
price and matched like any other device energy.

Power charges
-------------
With power-dependent charges on the default tariff (``core/power_charge``)
each house has its own 15-minute meter at the grid connection.  When an
interval ends, its threshold charge and what it added to the house's month
peak (``eur_per_kw_month`` per kW above the previous peak and the minimum)
are booked into the slot it ends in, in both the bill and the cost.  The
difference is the ``power_charges`` component.  The fee on the minimum and
on a peak both houses reach is the same in both and so not part of it.

Every slot also records the saving per component — ``batteries``, each car
and each device — so the dashboard can explain the total.

Planned saving
--------------
Because stored energy only counts when it is used, a house holding more of
it looks worse until it uses it.  What that energy is expected to bring is
the **planned saving**: ``SavingsTracker.forecast`` runs both houses over a
plan's steps — the real house as planned, the uncontrolled one on its
baseline, from its present state — and ``planned_saving`` sums the result per
local day.  Energy the real house still holds beyond the uncontrolled one at
the end of the plan is valued at the plan's own value of stored energy.

A planned saving is a forecast of hours that the next plan forecasts again:
it is shown per day next to the realized saving and never added to a total.

Held for later
--------------
What the real house holds beyond the uncontrolled one at the end of each slot
(``SavingsTracker.held``, recorded with the slot): energy already paid for
that the uncontrolled house still has to buy, per group —

* batteries: usable energy (above the minimum SoC) at its ledger cost;
* cars: what the real car charged beyond the uncontrolled one (the open
  session's unmatched energy and what it carries from earlier sessions);
* threshold devices: how far the measured value is ahead of the simulated
  thermostat, as the energy the thermostat needs to catch up (value
  difference ÷ the model's gain × rated power), at what the house that is
  ahead paid for it: the next kWh of its unmatched energy (FIFO), which are
  the ones the other house's catching up is matched with.  The cost is
  that of the held kWh, not of all the two queues hold.

Negative where the real house is behind.  Each is valued at what the plan
active at that time expects of it (``set_held_values``, ``held_values_of``):
``expected = kWh × value − cost``, for a device as for a battery and in both
directions: a device that is behind is expected to bring a gain when the
thermostat paid more for running earlier than catching up is expected to
cost.  The **saved** figure of a window is the booked saving plus
the change of that expected value over the window (``saved_series``): energy
bought for later no longer reads as a loss on the day it is bought, and once
it is used its expected value gives way to the booked result.  Only energy
already held counts; actions the plan has not taken yet are a forecast.  The
expectation is entered and released per entry (``HeldExpectation``): energy
held without a value (slots recorded before it was, energy no plan had valued
yet) enters at its level, without a jump, and whatever was counted is
released again when the energy is used or its value is lost, so over the life
of any held energy only the booked result remains.

A car's kWh charged ahead are worth what the uncontrolled car is expected to
pay for them: every plan estimates it anew from its forecast run of the
uncontrolled house (``forecast_car_values``), at the prices of the hours in
which the uncontrolled car buys them there (published where they are, else
estimated), so a change of those prices shows when it becomes known, not when
the energy is bought.  Of what the forecast does not see bought (the car is
away, its deadline lies beyond the plan) a kWh keeps the value it was charged
ahead for: a plan's value replaces it, a plan without one leaves it
(``set_held_values``); a car no plan valued (no driving habits, a guest) is
worth what charging later costs (``CAR_DEFAULT``).

Housekeeping
------------
The uncontrolled batteries are set to the real battery's ledger — its stored
energy and what that cost — whenever both are idle at the same SoC limit, and
after data gaps longer than ``RESET_AFTER_GAP``.  At a shared limit the two
hold the same energy anyway, so the resync only removes what the simulation
drifted by and takes over the real cost (keeping the uncontrolled battery's
own average cost would price the next refill at whatever its remainder
happened to cost).  None of this is booked.

A resync never hands the uncontrolled battery energy it could still use: at
the empty limit it is set to the lower of the two batteries, but never below
its minimum (where it rests anyway); at the full limit it is not lowered below
its maximum (nor below the real battery).  A real battery resting a percent inside the band (a Zendure
that stops at 6 % with a 5 % minimum) would otherwise refill the uncontrolled
one for free each time it has run down to its minimum, and the uncontrolled
house would discharge all night from a battery that never empties.

There is no resync by the calendar.  When the two batteries are apart, the
difference is the optimisation itself: energy the real house bought cheaply
and still holds.  Handing it to the uncontrolled house at the real cost gives
that house the cheap energy without ever having bought it, and the saving the
real house was about to make is gone.  The simulation cannot run away without
it: it is held between the same SoC limits and meets the real battery at one
of them again.  Car sessions start and end with the real plug state.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Set as AbstractSet
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from .models import EnergyPlan, StorageConstraints, ThresholdConstraints
from .power_charge import POWER_COMPONENT, PowerChargeMeter, PowerCharges
from .thermal_model import ThermalModel, device_mode

STATE_VERSION = 2

BASELINE_VERSION = 13
"""Version of what the uncontrolled house does.  Slots recorded with an older
one are recomputed from the history where it reaches (``savings_rebuild``):
1 = every device on its own logic, baseline per device (#170);
2 = a battery resync takes over the real ledger's cost, not only its energy;
3 = batteries are resynced only at a shared SoC limit, never by the calendar;
4 = a resync at the empty limit no longer lifts the uncontrolled battery above
    its minimum (at the full limit: no longer lowers it below its maximum);
5 = a recompute also books the threshold devices again: their recorded energy
    is priced on the recomputed flows of each house instead of keeping the
    saving booked against the old baseline;
6 = self-consumption is paid as it happens in both houses, what the real SoC
    readings show beyond the model is in neither, and a charge the device
    does on its own is paid for in full by the uncontrolled house too;
7 = a car that leaves after its deadline keeps what it charged ahead (no
    early-unplug recalculation), and a recompute replays the cars' goals from
    the recorded plans where they reach;
8 = battery wear goes into the ledger with the stored energy and is booked
    when that energy is used, not in the slot that charged;
9 = a recompute records the expected value of held energy (from the plan
    active at the time, where the recorded plans reach), and a threshold
    device's held energy costs what was paid for those kWh, not all its
    unmatched energy;
10 = a car's kWh charged ahead keep their value until they are used, and a
    car no plan valued (no driving habits, a guest) is worth what charging
    later costs;
11 = battery wear counts only the share of capacity lost over the rated
    cycles (``capacity_left_pct``), not the whole purchase price;
12 = an uncontrolled battery rests at its minimum SoC and buys its
    self-consumption there (PV surplus first, else the grid at that moment's
    price) instead of draining below it to empty for free;
13 = a car's kWh charged ahead are valued with every plan at what the
    uncontrolled car pays for them in the plan's forecast (a recompute runs
    that forecast at each recorded plan)."""

# Live samples further apart than this are not bridged: the time in between
# is left out of both houses instead of being priced with a stale reading.
_MAX_GAP_S = 120.0

RESET_AFTER_GAP = timedelta(hours=1)
"""After a data gap this long the uncontrolled house restarts level with
reality (nothing is booked for the gap)."""

BATTERIES = "batteries"
"""Component key of the battery part of the saving."""

DRIFT_BAND_PCT = 2.0
"""Unexplained difference between the SoC readings and the modelled flows (%
of capacity) from which the real ledger is corrected (``Ledger.drift_kwh``).
Above the 1 % steps of a SoC reading, so those never trigger it."""

LIMIT_BAND_PCT = 2.0
"""Two batteries within this many % of capacity of the same SoC limit count
as "both empty" / "both full" (natural resync point)."""


# ---------------------------------------------------------------------------
# Tariff settlement
# ---------------------------------------------------------------------------


def settle(
    primary_net_kwh: float,
    secondary: Sequence[tuple[float, float]],
    import_price: float,
    export_price: float,
) -> float:
    """Cost (€) of one interval under the two-zone tariff rules.

    primary_net_kwh:
        Net energy of the primary metering zone: positive = import, negative
        = surplus.  Must not contain the separately billed loads.
    secondary:
        ``(energy_kwh, price_eur_per_kwh)`` per separately billed load (e.g.
        a heat pump on its own tariff).  Primary surplus feeds these loads
        first — most expensive first — and only the rest is exported.

    Mirrors the optimizer's formulation (see ``plugins/milp_highs``).
    """
    cost = max(0.0, primary_net_kwh) * import_price
    surplus = max(0.0, -primary_net_kwh)
    for load, price in sorted(secondary, key=lambda lp: -lp[1]):
        used = min(max(0.0, load), surplus)
        surplus -= used
        cost += (max(0.0, load) - used) * price
    return cost - surplus * export_price


def slot_start(ts: datetime, step_minutes: int) -> datetime:
    """Start (UTC) of the accounting slot *ts* falls into."""
    ts = ts.astimezone(timezone.utc)
    minutes = ts.hour * 60 + ts.minute
    floored = minutes - minutes % step_minutes
    return ts.replace(hour=floored // 60, minute=floored % 60, second=0, microsecond=0)


def _floor(sc: StorageConstraints) -> float:
    """Stored kWh of a battery at its minimum SoC."""
    return sc.capacity_kwh * sc.min_soc_pct / 100.0


def _self_loss(sc: StorageConstraints, hours: float) -> float:
    """Stored kWh a battery's constant self-consumption takes over *hours*."""
    return max(0.0, sc.self_consumption_w) / 1000.0 * hours


# ---------------------------------------------------------------------------
# Ledgers
# ---------------------------------------------------------------------------


@dataclass
class Ledger:
    """Stored energy of one battery and what it cost (average cost)."""

    stored_kwh: float = 0.0
    value_eur: float = 0.0
    drift_kwh: float = 0.0
    """Real ledgers: kWh by which the SoC readings moved the stored energy
    apart from the modelled flows since the last correction (+ = more than
    modelled).  They are in ``stored_kwh`` at no value of their own."""
    wear_eur: float = 0.0
    """The part of ``value_eur`` that is battery wear (each stored kWh costs
    ``degradation_cost_per_kwh``); it leaves with the energy, pro rata."""

    @property
    def cost_per_kwh(self) -> float:
        return self.value_eur / self.stored_kwh if self.stored_kwh > 1e-9 else 0.0

    def add(self, stored_kwh: float, cost_eur: float, wear_eur: float = 0.0) -> None:
        """Store *stored_kwh* at *cost_eur* plus their *wear_eur*."""
        self.stored_kwh += stored_kwh
        self.value_eur += cost_eur + wear_eur
        self.wear_eur += wear_eur

    def take(self, stored_kwh: float) -> float:
        """Remove *stored_kwh*; return their cost at the average cost."""
        return self.take_split(stored_kwh)[0]

    def take_split(self, stored_kwh: float) -> tuple[float, float]:
        """Remove *stored_kwh*; return their cost at the average cost and the
        part of it that is wear."""
        if stored_kwh <= 0.0:
            return 0.0, 0.0
        wear = self._wear_share(stored_kwh)
        cost = self.cost_per_kwh * stored_kwh
        if self.value_eur > 0:
            cost = min(cost, self.value_eur)  # SoC readings may lag the flows
        self.value_eur -= cost
        self.wear_eur -= wear
        self.stored_kwh = max(0.0, self.stored_kwh - stored_kwh)
        return cost, wear

    def _wear_share(self, stored_kwh: float) -> float:
        """Wear of *stored_kwh* of the stored energy (average, at most all)."""
        if self.wear_eur <= 0.0:
            return 0.0
        if self.stored_kwh <= 1e-9:
            return self.wear_eur
        return self.wear_eur * min(1.0, stored_kwh / self.stored_kwh)

    def follow(self, stored_kwh: float, band_kwh: float) -> float:
        """Set the stored energy to a reading; return the value (€) taken out
        of (−) or put into (+) the ledger for what the model does not explain.

        The value is kept while the unexplained kWh stay within *band_kwh*
        (reading steps); beyond it the ledger gets back the average cost it
        had before they came or went, so they cost nothing and are worth
        nothing.  The wear in it follows the same way.
        """
        stored_kwh = max(0.0, stored_kwh)
        self.drift_kwh += stored_kwh - self.stored_kwh
        self.stored_kwh = stored_kwh
        if abs(self.drift_kwh) <= band_kwh:
            return 0.0
        modelled = stored_kwh - self.drift_kwh
        self.drift_kwh = 0.0
        if modelled <= 1e-9 or self.value_eur <= 0.0:
            return 0.0   # nothing modelled to take the average cost from
        value = self.value_eur * stored_kwh / modelled
        self.wear_eur *= stored_kwh / modelled
        change, self.value_eur = value - self.value_eur, value
        return change

    def resize(self, stored_kwh: float) -> None:
        """Set the stored energy, keeping the average cost (and wear)."""
        avg = self.cost_per_kwh
        wear = self.wear_eur / self.stored_kwh if self.stored_kwh > 1e-9 else 0.0
        self.stored_kwh = max(0.0, stored_kwh)
        self.value_eur = avg * self.stored_kwh
        self.wear_eur = wear * self.stored_kwh

    def match(self, other: Ledger, stored_kwh: float | None = None) -> None:
        """Take over *other*'s stored energy and its cost (housekeeping).

        *stored_kwh*: hold this much instead of *other*'s energy, at
        *other*'s average cost.
        """
        self.drift_kwh = 0.0
        if stored_kwh is None:
            self.stored_kwh = max(0.0, other.stored_kwh)
            self.value_eur = max(0.0, other.value_eur) if self.stored_kwh > 0 else 0.0
            self.wear_eur = max(0.0, other.wear_eur) if self.stored_kwh > 0 else 0.0
            return
        self.stored_kwh = max(0.0, stored_kwh)
        self.value_eur = max(0.0, other.cost_per_kwh * self.stored_kwh)
        wear = other.wear_eur / other.stored_kwh if other.stored_kwh > 1e-9 else 0.0
        self.wear_eur = max(0.0, wear * self.stored_kwh)


@dataclass
class EvSession:
    """One charging session: the real car next to the uncontrolled one."""

    mode: str = "follow"
    """``deadline`` (charge plan: as late as possible), ``pv_only`` or
    ``follow`` (no plan: charge like the real car)."""
    need_kwh: float = 0.0
    """Total wall energy the uncontrolled car charges this session."""
    deadline: str | None = None
    """ISO time by which ``need_kwh`` must be in (``deadline`` mode)."""
    real_kwh: float = 0.0
    unc_kwh: float = 0.0
    real_queue: list[list[float]] = field(default_factory=list)
    """``[kWh, €]`` the real car charged that is not matched yet (FIFO)."""
    unc_queue: list[list[float]] = field(default_factory=list)
    plugged_at: str | None = None
    """ISO time the session started (plug-in)."""
    unc_by_slot: dict[str, float] = field(default_factory=dict)
    """Energy the uncontrolled car charged per slot (ISO start), so a
    recalculation at an early unplug knows which slots are still free."""
    vehicle_id: str | None = None
    """The car of the session (None: a guest, or not known yet)."""
    carry_kwh: float = 0.0
    """Energy the real car held beyond the uncontrolled one when the session
    got its plan, put in front of ``real_queue`` (see the module docstring)."""
    deadline_passed: bool = False
    """A deadline of this session has come with the car still plugged in:
    leaving is then a normal departure, not an early unplug."""

    @property
    def matched_kwh(self) -> float:
        return min(self.real_kwh, self.unc_kwh)

    def deadline_dt(self) -> datetime | None:
        return datetime.fromisoformat(self.deadline) if self.deadline else None


PLUG_IN = "plug_in"
PV_SURPLUS = "pv_surplus"
PV_CAR_FIRST = "pv_car_first"
MIN_PV = "min_pv"
START_AT = "start_at"
LAST_MOMENT = "last_moment"
CHARGER_BASELINES = (PLUG_IN, PV_SURPLUS, PV_CAR_FIRST, MIN_PV, START_AT, LAST_MOMENT)
"""Baseline behaviours of a charger (see the module docstring)."""

START_AT_WINDOW = timedelta(hours=8)
"""``start_at``: a car plugged in up to this long after the start time starts
at once (the timer's night is still running); later it waits for the next."""


@dataclass(frozen=True)
class ChargerBaseline:
    """What a charger does with a planned car without Nornwatt."""

    profile: str = PV_SURPLUS
    start_minute: int = 22 * 60
    """``start_at``: minute of the local day charging starts."""
    min_kw: float = 0.0
    """``min_pv``: the charger's lowest charging power."""

    def started(self, now: datetime, plugged_at: datetime | None) -> bool:
        """``start_at``: whether the start time has come for a car plugged in
        at *plugged_at* (local time of the machine, like the plan's days)."""
        local = now.astimezone()
        start = local.replace(hour=self.start_minute // 60, minute=self.start_minute % 60,
                              second=0, microsecond=0)
        if start > local:
            start -= timedelta(days=1)
        if plugged_at is None:
            return True
        return start >= plugged_at or plugged_at - start <= START_AT_WINDOW


@dataclass
class DeviceSim:
    """A threshold device: the uncontrolled thermostat next to the real one."""

    value: float | None = None
    """Simulated measured value of the uncontrolled device."""
    running: bool = False
    since: str | None = None
    """ISO time the uncontrolled device last switched (min run/off times)."""
    real_kwh: float = 0.0
    unc_kwh: float = 0.0
    real_queue: list[list[float]] = field(default_factory=list)
    unc_queue: list[list[float]] = field(default_factory=list)
    last_resync: str | None = None
    pending_eur: list[float] = field(default_factory=lambda: [0.0, 0.0])
    """``[real, uncontrolled]`` € matched at a resync, booked in the next slot."""
    resynced: bool = False
    """A resync happened since the last booking (marks the slot's detail)."""

    @property
    def matched_kwh(self) -> float:
        return min(self.real_kwh, self.unc_kwh)


def _dev(device_id: str) -> str:
    """Key of a threshold device among the consumers in ``_house_costs``."""
    return f"dev:{device_id}"


def _release(queue: list[list[float]], kwh: float) -> float:
    """Remove *kwh* from the front of a FIFO ``[kWh, €]`` queue; return €."""
    cost = 0.0
    while kwh > 1e-12 and queue:
        q_kwh, q_cost = queue[0]
        take = min(kwh, q_kwh)
        part = q_cost * take / q_kwh if q_kwh > 0 else 0.0
        cost += part
        kwh -= take
        if take >= q_kwh - 1e-12:
            queue.pop(0)
        else:
            queue[0] = [q_kwh - take, q_cost - part]
    return cost


def _peek(queue: Sequence[Sequence[float]], kwh: float) -> float:
    """€ of the first *kwh* of a FIFO ``[kWh, €]`` queue, left as it is."""
    cost = 0.0
    for q_kwh, q_cost in queue:
        if kwh <= 1e-12:
            break
        take = min(kwh, q_kwh)
        cost += q_cost * take / q_kwh if q_kwh > 0 else 0.0
        kwh -= take
    return cost


@dataclass
class SavingsState:
    """Everything the accounting carries from one tick to the next."""

    real: dict[str, Ledger] = field(default_factory=dict)
    """Accounting ledger of each real battery (plain average cost)."""
    unc: dict[str, Ledger] = field(default_factory=dict)
    """Simulated battery of the uncontrolled house (its state *is* its ledger)."""
    last_resync: dict[str, str] = field(default_factory=dict)
    evs: dict[str, EvSession] = field(default_factory=dict)
    devices: dict[str, DeviceSim] = field(default_factory=dict)
    power: dict[str, PowerChargeMeter] = field(default_factory=dict)
    """Power-charge meter per house (``real`` / ``unc``)."""
    baseline: int = 0
    """``BASELINE_VERSION`` the recorded slots were made with."""
    rebuilt: dict[str, Any] | None = None
    """The last recomputation of recorded slots: ``from`` / ``to`` (ISO) and
    ``at``, the totals ``before`` and ``after`` (€) and the slot count."""
    ev_carry: dict[str, list[list[float]]] = field(default_factory=dict)
    """Per car: ``[kWh, €]`` the real car charged beyond the uncontrolled one
    in past sessions and that is not matched yet (FIFO)."""
    held_values: dict[str, dict[str, float]] = field(default_factory=dict)
    """What the active plan expects a held kWh to bring (€/kWh), per kind
    (``batteries`` / ``cars`` / ``devices``) and id; see ``held``."""

    def to_dict(self) -> dict[str, Any]:
        return {"version": STATE_VERSION, **asdict(self)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SavingsState | None":
        """Restore a saved state; ``None`` for an older format."""
        if data.get("version") != STATE_VERSION:
            return None
        return cls(
            real={k: Ledger(**v) for k, v in (data.get("real") or {}).items()},
            unc={k: Ledger(**v) for k, v in (data.get("unc") or {}).items()},
            last_resync=dict(data.get("last_resync") or {}),
            evs={k: EvSession(**v) for k, v in (data.get("evs") or {}).items()},
            devices={k: DeviceSim(**v) for k, v in (data.get("devices") or {}).items()},
            power={k: PowerChargeMeter.from_dict(v) for k, v in (data.get("power") or {}).items()},
            baseline=int(data.get("baseline") or 0),
            rebuilt=data.get("rebuilt"),
            ev_carry={k: [list(q) for q in v] for k, v in (data.get("ev_carry") or {}).items()},
            held_values={k: dict(v) for k, v in (data.get("held_values") or {}).items()},
        )


# ---------------------------------------------------------------------------
# Live samples and slot results
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EvLive:
    plugged: bool | None
    """``None`` = unknown (e.g. connection lost): the session is left as is."""
    power_kw: float
    max_kw: float


@dataclass(frozen=True)
class DeviceLive:
    """A threshold device right now; ``None`` = no usable reading."""

    power_kw: float | None
    value: float | None


@dataclass(frozen=True)
class LiveSample:
    """One consistent snapshot of the real site."""

    timestamp: datetime
    site_net_kw: float
    """Grid connection point: positive = import, negative = export."""
    storage_kw: Mapping[str, float]
    """AC power per battery: positive = charging."""
    stored_kwh: Mapping[str, float]
    """Stored energy per battery (from its SoC)."""
    ev: Mapping[str, EvLive]
    secondary: Sequence[tuple[float, float]]
    """``(power_kw, price_eur_per_kwh)`` per separately billed load."""
    import_price: float
    export_price: float
    cost_basis: Mapping[str, float] = field(default_factory=dict)
    """Only used to start a battery's ledgers (value = stored × basis)."""
    pv_kw: float | None = None
    """Measured PV production (≥ 0), ``None`` if unknown.  Caps the surplus
    the uncontrolled house can store: a household reading below zero without
    PV (e.g. grid meter and wallbox sampled at different moments while a car
    draws 11 kW) is measurement skew, not free energy."""
    devices: Mapping[str, DeviceLive] = field(default_factory=dict)
    """Threshold devices (see ``SavingsTracker`` *devices*)."""
    forced_charge: AbstractSet[str] = frozenset()
    """Batteries charging on their own in this interval, whatever they are
    sent (``DeviceState.forced_charge_w``): the uncontrolled battery charges
    the same."""
    mirrored: AbstractSet[str] = frozenset()
    """Batteries under a device self-test in this interval: the uncontrolled
    battery charges and discharges the same AC energy as the real one, and
    nothing else (``SavingsSlot.mirrored_kwh``)."""
    uncontrolled_devices: Mapping[str, DeviceLive] | None = None
    """Replay only (``core/savings_rebuild``): what the uncontrolled
    thermostat of each threshold device did, as recorded.  Given, the
    thermostat is not simulated: its energy and value are taken from here."""


@dataclass
class SavingsSlot:
    """Result of one accounting slot."""

    start: datetime
    hours: float = 0.0
    """Time actually covered by valid measurements (≤ slot length)."""
    real_cost: float = 0.0
    """What the real house's consumption cost (ledger-based)."""
    uncontrolled_cost: float = 0.0
    real_bill: float = 0.0
    """Plain grid bill of the real house (charging included)."""
    uncontrolled_bill: float = 0.0
    ev_saving: float = 0.0
    """Part of the saving booked for cars."""
    # What the batteries and cars did (AC kWh; battery + = charge, − = discharge)
    real_battery_kwh: float = 0.0
    uncontrolled_battery_kwh: float = 0.0
    real_ev_kwh: float = 0.0
    uncontrolled_ev_kwh: float = 0.0
    real_stored: dict[str, float] = field(default_factory=dict)
    """Stored energy per battery at the end of the slot (kWh)."""
    uncontrolled_stored: dict[str, float] = field(default_factory=dict)
    real_stored_value: dict[str, float] = field(default_factory=dict)
    """Ledger value per battery at the end of the slot (€)."""
    uncontrolled_stored_value: dict[str, float] = field(default_factory=dict)
    real_stored_wear: dict[str, float] = field(default_factory=dict)
    """The part of the ledger value per battery that is wear (€)."""
    uncontrolled_stored_wear: dict[str, float] = field(default_factory=dict)
    price_hours: float = 0.0
    """Σ import price × hours; see ``import_price``."""
    components: dict[str, float] = field(default_factory=dict)
    """Saving per component: ``batteries``, each car and each threshold
    device (by device id).  Sums to ``saving``."""
    evs: dict[str, dict[str, float]] = field(default_factory=dict)
    """Per car: ``real_kwh`` / ``unc_kwh`` charged in the slot."""
    devices: dict[str, dict[str, float | None]] = field(default_factory=dict)
    """Per threshold device: ``real_kwh`` / ``unc_kwh`` used and the measured
    (``real_value``) and simulated (``unc_value``) value at slot end."""
    forced_kwh: dict[str, float] = field(default_factory=dict)
    """Per battery: energy it charged on its own in the slot (AC kWh, see
    ``LiveSample.forced_charge``), mirrored onto the uncontrolled battery."""
    mirrored_kwh: dict[str, float] = field(default_factory=dict)
    """Per battery: energy it moved under a device self-test in the slot (AC
    kWh charged plus discharged, see ``LiveSample.mirrored``), done the same
    by the uncontrolled battery."""
    held: dict[str, dict[str, Any]] = field(default_factory=dict)
    """What the real house holds beyond the uncontrolled one at the end of
    the slot, per group (``SavingsTracker.held``)."""
    real_wear: float = 0.0
    """Battery wear the real house expensed in the slot (part of
    ``real_cost``): the wear of the stored energy it used."""
    uncontrolled_wear: float = 0.0
    position: float | None = None
    """What the real house holds beyond the uncontrolled one at the end of
    the slot, at what it cost, as the accounting carries it
    (``SavingsTracker.position``): the term that links the saving to the two
    bills (``core/savings_bridge``)."""

    @property
    def saving(self) -> float:
        return self.uncontrolled_cost - self.real_cost

    def add_component(self, key: str, saving: float) -> None:
        self.components[key] = self.components.get(key, 0.0) + saving

    @property
    def import_price(self) -> float | None:
        """Time-weighted import price of the slot."""
        return self.price_hours / self.hours if self.hours > 0 else None


@dataclass(frozen=True)
class SlotCorrection:
    """Change to an already closed slot (car recalculated at early unplug)."""

    start: datetime
    uncontrolled_ev_kwh: float
    uncontrolled_cost: float
    real_cost: float
    component: str = "ev"
    """Component the correction belongs to (the car's device id)."""
    note: str | None = None
    """A correction booked outside the accounting's own course (a repair of
    recorded slots): what it is, kept with the slot (``detail["booked"]``)
    so it is booked once."""

    @property
    def ev_saving(self) -> float:
        return self.uncontrolled_cost - self.real_cost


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


# ---------------------------------------------------------------------------
# Tracker
# ---------------------------------------------------------------------------


class SavingsTracker:
    """Runs both houses over fixed accounting slots.

    Feed it one ``LiveSample`` per control tick; whenever a slot is complete
    ``tick`` returns it.  Ticks without a usable sample are simply not fed —
    that time is then missing from both houses alike.
    """

    def __init__(
        self,
        batteries: Sequence[StorageConstraints],
        step_minutes: int,
        state: SavingsState | None = None,
        devices: Sequence[ThresholdConstraints] = (),
        power_charges: PowerCharges | None = None,
        chargers: Mapping[str, ChargerBaseline] | None = None,
    ) -> None:
        self._batteries = {sc.device_id: sc for sc in batteries}
        # Baseline behaviour per charger; one not named: PV surplus, then the
        # last moment.
        self._chargers = dict(chargers or {})
        # Longest time between two samples that is still booked.  Live
        # samples: _MAX_GAP_S; a forecast over plan steps: no limit.
        self._max_gap_s = _MAX_GAP_S
        # What a regulating battery leaves at its meter (core/regulation):
        # "full" = live samples; "net" = means over minutes, in which import
        # and export at the same time are netted in the real house too;
        # "off" = a plan, which regulates perfectly in both houses.
        self.regulation_error = "full"
        self._power = power_charges or PowerCharges()
        self._devices = {tc.device_id: tc for tc in devices}
        # Thermal model and current ambient per threshold device (the server
        # updates them from the learned models; configured rates until then).
        self._thermal: dict[str, tuple[ThermalModel, float | None]] = {
            tc.device_id: (ThermalModel.from_constraints(tc), None) for tc in devices
        }
        self._step_minutes = step_minutes
        self.state = state or SavingsState()
        self._slot: SavingsSlot | None = None
        self._last_ts: datetime | None = None
        # Import price of recent closed slots (for early-unplug recalculation)
        # and corrections to closed slots waiting to be persisted.
        self._prices: dict[datetime, float] = {}
        self._corrections: list[SlotCorrection] = []
        self.forecast_ev_ahead: dict[str, tuple[float, float]] = {}
        """After ``forecast``: per car ``(kWh, €)`` the real car got beyond
        the uncontrolled one by the end of the steps."""
        self.forecast_car_values: dict[str, float] = {}
        """After ``forecast``: per car holding energy ahead (key as in
        ``held``) what a kWh of it is expected to bring, from what the
        uncontrolled car pays for it in the steps (``set_held_values``'
        *car_forecast*)."""
        # A forecast's twin: per charger the uncontrolled car's purchases,
        # [kWh, €] in order (None: not recorded).
        self._ev_bought: dict[str, list[list[float]]] | None = None
        # Last measured value per threshold device (for ``held``).
        self._dev_values: dict[str, float] = {}
        # A forecast: held entries kept as they are (threshold devices, which
        # a forecast does not simulate).
        self._held_fixed: dict[str, dict[str, Any]] = {}

    @property
    def batteries(self) -> list[StorageConstraints]:
        """The battery constraints both houses run on."""
        return list(self._batteries.values())

    def set_batteries(self, batteries: Sequence[StorageConstraints]) -> None:
        """Run both houses on new battery constraints — the learned
        efficiency once it is in use.  The ledgers are kept."""
        self._batteries = {sc.device_id: sc for sc in batteries}

    def charger_baseline(self, charger_id: str) -> ChargerBaseline:
        """The baseline behaviour of *charger_id*."""
        return self._chargers.get(charger_id) or ChargerBaseline()

    # -- planned saving ------------------------------------------------------

    def forecast(self, start: datetime, steps: Sequence[LiveSample]) -> list[SavingsSlot]:
        """The slots both houses would book if the real house ran as *steps*
        say — the **planned saving** of a plan (#171).

        *steps*: one sample per plan step, stamped with the step's END and
        carrying the plan's flows for it (batteries, cars, stored energy,
        load, PV, prices), the first step beginning at *start*.  The
        uncontrolled house starts from its present state (its batteries'
        stored energy and ledgers, the cars' sessions and what each has
        charged) and runs its baseline on the same load, PV and prices, so
        realized and planned savings join without a gap or an overlap.

        Nothing of this tracker changes.  Threshold devices are not simulated:
        a plan carries their energy in its load, the same in both houses.
        Energy a car charges within the steps that the uncontrolled car
        charges after them stays unmatched (neutral), as in the accounting;
        ``forecast_ev_ahead`` holds it per car afterwards (with what the car
        got beyond the uncontrolled one before), for ``planned_saving``.

        ``forecast_car_values`` holds afterwards what a kWh each car holds
        ahead now is expected to bring: the kWh the uncontrolled car buys of
        them within the steps at what it pays for them there, as booked
        (the first ones it buys, FIFO, are matched with them), the rest
        (bought after the steps, or the car is away: the steps keep each
        charger's plug state) at the car's value without the forecast.
        """
        ahead_now = self._cars_ahead()
        twin = SavingsTracker(
            self.batteries, self._step_minutes,
            state=SavingsState.from_dict(self.state.to_dict()),
            power_charges=self._power, chargers=self._chargers,
        )
        twin.state.devices = {}
        twin._held_fixed = {k: v for k, v in self.held().items() if v["kind"] == "device"}
        twin.regulation_error = "off"
        twin._max_gap_s = float("inf")
        twin._last_ts = start
        twin._ev_bought = {}
        slots: list[SavingsSlot] = []
        for step in steps:
            slots += twin.tick(step)
        if twin._slot is not None and twin._slot.hours > 0:
            slots.append(twin._slot)
        ahead: dict[str, list[float]] = {}
        queues = [(ev.vehicle_id, ev.real_queue) for ev in twin.state.evs.values()]
        queues += list(twin.state.ev_carry.items())
        for vehicle_id, queue in queues:
            if vehicle_id is None:
                continue
            acc = ahead.setdefault(vehicle_id, [0.0, 0.0])
            acc[0] += sum(q[0] for q in queue)
            acc[1] += sum(q[1] for q in queue)
        self.forecast_ev_ahead = {k: (v[0], v[1]) for k, v in ahead.items() if v[0] > 1e-6}
        self.forecast_car_values = self._car_values_bought(ahead_now, twin._ev_bought)
        return slots

    def _cars_ahead(self) -> dict[str, tuple[str | None, float, dict[str, float]]]:
        """Per car holding energy (key as in ``held``): ``(vehicle id, kWh
        held, {charger: kWh its open session is ahead})``."""
        cars: dict[str, tuple[str | None, float, dict[str, float]]] = {}
        for charger_id, ev in self.state.evs.items():
            key = ev.vehicle_id or charger_id
            ahead = sum(q[0] for q in ev.real_queue) - sum(q[0] for q in ev.unc_queue)
            vehicle_id, kwh, sessions = cars.get(key, (ev.vehicle_id, 0.0, {}))
            if ahead > 0:
                sessions[charger_id] = ahead
            cars[key] = (vehicle_id, kwh + ahead, sessions)
        for vehicle_id, queue in self.state.ev_carry.items():
            _v, kwh, sessions = cars.get(vehicle_id, (vehicle_id, 0.0, {}))
            cars[vehicle_id] = (vehicle_id, kwh + sum(q[0] for q in queue), sessions)
        return {k: v for k, v in cars.items() if v[1] > HELD_EMPTY_KWH}

    def holds_car_energy(self) -> bool:
        """Whether a car holds energy ahead of the uncontrolled one."""
        return bool(self._cars_ahead())

    def _car_values_bought(
        self,
        cars: Mapping[str, tuple[str | None, float, Mapping[str, float]]],
        bought: Mapping[str, Sequence[Sequence[float]]],
    ) -> dict[str, float]:
        """``forecast_car_values`` from the cars ahead before a forecast
        (``_cars_ahead``) and what the uncontrolled car bought in it, per
        charger in order."""
        out: dict[str, float] = {}
        for key, (vehicle_id, held_kwh, sessions) in cars.items():
            seen = paid = 0.0
            for charger_id, ahead in sessions.items():
                queue = bought.get(charger_id) or []
                kwh = min(ahead, sum(q[0] for q in queue))
                seen += kwh
                paid += _peek(queue, kwh)
            if seen < HELD_EMPTY_KWH:
                continue
            base = self._car_value(key, vehicle_id, forecast=False)
            rest = max(0.0, held_kwh - seen)
            if base is None or rest < 1e-9:
                out[key] = paid / seen
            else:
                out[key] = (paid + rest * base) / (seen + rest)
        return out

    def pop_corrections(self) -> list[SlotCorrection]:
        """Corrections to already closed slots since the last call."""
        out, self._corrections = self._corrections, []
        return out

    def set_thermal_model(
        self, device_id: str, model: ThermalModel, ambient: float | None = None
    ) -> None:
        """Model (and current ambient) the uncontrolled thermostat runs on."""
        if device_id in self._devices:
            self._thermal[device_id] = (model, ambient)

    # -- charge plans -------------------------------------------------------

    def set_ev_goal(
        self,
        device_id: str,
        remaining_kwh: float | None,
        deadline: datetime | None,
        pv_only: bool = False,
        vehicle_id: str | None = None,
        held_kwh: float | None = None,
    ) -> None:
        """Tell the uncontrolled car what the real car's charge plan asks for.

        Called whenever the charging goal is re-evaluated, for plugged-in cars
        only.  ``remaining_kwh=None`` (no plan) lets the uncontrolled car
        charge like the real one.  *remaining_kwh* is what the real car still
        needs for the target, negative when it is above the target already:
        the uncontrolled car, which holds what the real car got beyond it
        less, charges up to the target, never what the real car charges
        beyond it.  *vehicle_id* (None: a guest) brings the energy that car
        got beyond the uncontrolled one in earlier sessions into this one.
        *held_kwh* (wall energy of the car's charge level) bounds what the
        real car can be ahead of the uncontrolled one: more than that is
        dropped, oldest first, without being booked.  A deadline that has
        passed when a new goal comes marks the session (``deadline_passed``).
        """
        ev = self.state.evs.setdefault(device_id, EvSession())
        if vehicle_id is not None and ev.vehicle_id is None:
            ev.vehicle_id = vehicle_id
        old_deadline = ev.deadline_dt() if ev.mode == "deadline" else None
        if old_deadline is not None and self._last_ts is not None and old_deadline <= self._last_ts:
            ev.deadline_passed = True
        if pv_only:
            ev.mode, ev.deadline = "pv_only", None
        elif remaining_kwh is None or deadline is None:
            ev.mode, ev.deadline = "follow", None
        else:
            ev.mode = "deadline"
            ev.deadline = deadline.astimezone(timezone.utc).isoformat()
            carry = self.state.ev_carry.pop(ev.vehicle_id, None) if ev.vehicle_id else None
            if carry:
                kwh = sum(q[0] for q in carry)
                ev.real_queue[:0] = carry
                ev.real_kwh += kwh
                ev.carry_kwh += kwh
            ahead = ev.real_kwh - ev.unc_kwh
            if held_kwh is not None and ahead > max(0.0, held_kwh) + 1e-9:
                excess = min(ahead - max(0.0, held_kwh), sum(q[0] for q in ev.real_queue))
                _release(ev.real_queue, excess)
                ev.real_kwh -= excess
                ev.carry_kwh = max(0.0, ev.carry_kwh - excess)
            ev.need_kwh = max(ev.unc_kwh, ev.real_kwh + remaining_kwh)

    # -- live data ----------------------------------------------------------

    def stored(self) -> dict[str, dict[str, dict[str, float]]]:
        """Energy still stored per house and battery (kWh and ledger value)."""
        return {
            house: {
                device_id: {"kwh": led.stored_kwh, "value_eur": led.value_eur}
                for device_id, led in ledgers.items()
            }
            for house, ledgers in (("real", self.state.real), ("uncontrolled", self.state.unc))
        }

    def set_held_values(
        self,
        batteries: Mapping[str, float] | None = None,
        cars: Mapping[str, float] | None = None,
        devices: Mapping[str, float] | None = None,
        car_forecast: Mapping[str, float] | None = None,
    ) -> None:
        """What the active plan expects a held kWh to bring (€/kWh): per
        battery the plan's value of a stored kWh, per car (vehicle id) what
        charging later costs, per threshold device the price its thermostat
        would pay.  Kinds not given keep their values.

        A car keeps its value until a plan gives it a new one: its kWh
        charged ahead are worth what they were charged ahead for while it
        holds them, also once no plan wants to charge ahead any more.
        ``CAR_DEFAULT``: what a kWh of a car without a value of its own (no
        driving habits, a guest) is worth.

        *car_forecast*: per car holding energy ahead (key as in ``held``)
        what the plan's forecast expects it to bring (``forecast_car_values``);
        it takes the place of the values above, and of the forecast before
        it as a whole."""
        for kind, values in (("batteries", batteries), ("cars", cars), ("devices", devices),
                             (CAR_FORECAST, car_forecast)):
            if values is None:
                continue
            new = {k: float(v) for k, v in values.items()}
            if kind == "cars":
                new = {**self.state.held_values.get(kind, {}), **new}
            self.state.held_values[kind] = new

    def held(self) -> dict[str, dict[str, Any]]:
        """What the real house holds beyond the uncontrolled one right now,
        per group: ``batteries`` (together), each car (by vehicle id, a guest
        by charger id) and each threshold device (by device id)::

            {"kind": "batteries" | "car" | "device",
             "kwh":   energy held beyond the uncontrolled house (− = behind),
             "cost_eur": what that energy cost, real minus uncontrolled,
             "value_eur_per_kwh": what the plan expects a kWh to bring (None: no plan yet),
             "expected_eur": kwh × value − cost (0 without a value),
             # cars: "vehicle_id", "charger_id" (None between sessions)
             # devices: "delta", measured − simulated value (device unit)}

        See the module docstring, *Held for later*."""
        values = self.state.held_values
        out: dict[str, dict[str, Any]] = {}

        def entry(kind: str, kwh: float, cost: float, value: float | None, **extra: Any) -> dict[str, Any]:
            expected = kwh * value - cost if value is not None else 0.0
            return {"kind": kind, "kwh": round(kwh, 5), "cost_eur": round(cost, 5),
                    "value_eur_per_kwh": round(value, 5) if value is not None else None,
                    "expected_eur": round(expected, 5), **extra}

        # Batteries: usable energy above the minimum SoC, at its ledger cost.
        if self._batteries:
            kwh = cost = expected = 0.0
            valued: list[float] = []
            for device_id, sc in self._batteries.items():
                real, unc = self.state.real.get(device_id), self.state.unc.get(device_id)
                if real is None or unc is None:
                    continue
                floor = sc.capacity_kwh * sc.min_soc_pct / 100.0
                b_kwh = b_cost = 0.0
                for led, sign in ((real, 1.0), (unc, -1.0)):
                    usable = max(0.0, led.stored_kwh - floor)
                    b_kwh += sign * usable
                    b_cost += sign * usable * led.cost_per_kwh
                kwh += b_kwh
                cost += b_cost
                value = (values.get("batteries") or {}).get(device_id)
                if value is not None:
                    valued.append(value)
                    expected += b_kwh * value - b_cost
            if self.state.real:
                value = (expected + cost) / kwh if valued and abs(kwh) > 1e-6 else (
                    sum(valued) / len(valued) if valued else None)
                out[BATTERIES] = {**entry("batteries", kwh, cost, value),
                                  "expected_eur": round(expected, 5)}

        # Cars: the open sessions' unmatched energy and what each car carries.
        cars: dict[str, list[Any]] = {}
        for charger_id, ev in self.state.evs.items():
            key = ev.vehicle_id or charger_id
            acc = cars.setdefault(key, [0.0, 0.0, ev.vehicle_id, charger_id])
            acc[0] += sum(q[0] for q in ev.real_queue) - sum(q[0] for q in ev.unc_queue)
            acc[1] += sum(q[1] for q in ev.real_queue) - sum(q[1] for q in ev.unc_queue)
        for vehicle_id, queue in self.state.ev_carry.items():
            acc = cars.setdefault(vehicle_id, [0.0, 0.0, vehicle_id, None])
            acc[0] += sum(q[0] for q in queue)
            acc[1] += sum(q[1] for q in queue)
        for key, (kwh, cost, vehicle_id, charger_id) in cars.items():
            if abs(kwh) < 1e-6 and abs(cost) < 1e-6:
                continue
            value = self._car_value(key, vehicle_id)
            out[key] = entry("car", kwh, cost, value, vehicle_id=vehicle_id, charger_id=charger_id)

        # Threshold devices: the value difference as the energy to catch up,
        # at what the house that is ahead paid for those kWh.
        for device_id, tc in self._devices.items():
            sim = self.state.devices.get(device_id)
            real_value = self._dev_values.get(device_id)
            if sim is None or sim.value is None or real_value is None:
                continue
            model, _ambient = self._thermal[device_id]
            gain = model.gains.get(device_mode(tc), 0.0)
            delta = real_value - sim.value
            kwh = delta / gain * tc.rated_power_kw if abs(gain) > 1e-9 else 0.0
            # Ahead: energy the real device used that is not matched yet;
            # behind: energy the thermostat used.  Their next kWh to be
            # matched (FIFO) are what the held energy cost: the cost refers
            # to the held kWh, not to all the queues hold.  Where the queue
            # is shorter than the held energy, the rest costs as its kWh do
            # on average (nothing with an empty queue).
            queue = sim.real_queue if kwh > 0 else sim.unc_queue
            covered = min(abs(kwh), sum(q[0] for q in queue))
            paid = _peek(queue, covered) / covered * abs(kwh) if covered > 1e-9 else 0.0
            cost = paid if kwh > 0 else -paid
            value = (values.get("devices") or {}).get(device_id)
            out[device_id] = entry("device", kwh, cost, value, delta=round(delta, 4))
        out.update(self._held_fixed)
        return out

    def _car_value(self, key: str, vehicle_id: str | None, forecast: bool = True) -> float | None:
        """What a kWh car *key* holds is expected to bring (``set_held_values``):
        the plan's forecast of it (unless *forecast* is False), else the
        car's own value, else ``CAR_DEFAULT``."""
        values = self.state.held_values
        value = (values.get(CAR_FORECAST) or {}).get(key) if forecast else None
        car_values = values.get("cars") or {}
        if value is None and vehicle_id:
            value = car_values.get(vehicle_id)
        if value is None:
            value = car_values.get(CAR_DEFAULT)
        return value

    def position(self) -> float:
        """What the real house holds beyond the uncontrolled one, at what it
        cost (€), as the accounting carries it: the batteries' ledgers
        without their wear (which is no purchase), the cars' unmatched
        energy and what they carry, the threshold devices' unmatched energy
        and what a resync matched but did not book yet.

        Unlike ``held`` (what is still usable or still to catch up) this is
        all the accounting holds, so over any span of slots
        saving = bill difference + change of the position + wear difference
        (``core/savings_bridge``)."""
        total = 0.0
        for ledgers, sign in ((self.state.real, 1.0), (self.state.unc, -1.0)):
            total += sign * sum(led.value_eur - led.wear_eur for led in ledgers.values())
        for ev in self.state.evs.values():
            total += sum(q[1] for q in ev.real_queue) - sum(q[1] for q in ev.unc_queue)
        for queue in self.state.ev_carry.values():
            total += sum(q[1] for q in queue)
        for sim in self.state.devices.values():
            total += sum(q[1] for q in sim.real_queue) - sum(q[1] for q in sim.unc_queue)
            total += sim.pending_eur[0] - sim.pending_eur[1]
        return total

    def resume(
        self,
        prices: Mapping[datetime, float] | None = None,
        device_values: Mapping[str, float] | None = None,
        at: datetime | None = None,
    ) -> None:
        """Go on from a stored state (``state`` given to the constructor) as
        the accounting that stored it would: *prices*, the import price of
        the slots before (an early unplug recalculates into them),
        *device_values*, the last measured value per threshold device, and
        *at*, the moment the state is of (the next sample books the time
        since, without syncing the real ledgers to its readings first)."""
        self._prices.update(prices or {})
        self._dev_values.update(device_values or {})
        if at is not None:
            self._last_ts = at

    def tick(self, sample: LiveSample) -> list[SavingsSlot]:
        """Book the time since the previous sample; return finished slots.

        An interval belongs to the slot it starts in and is priced with the
        readings of the sample that ends it.
        """
        self._init_batteries(sample)
        previous, self._last_ts = self._last_ts, sample.timestamp
        gap_s = (sample.timestamp - previous).total_seconds() if previous else None
        if previous is None or gap_s <= 0 or gap_s > self._max_gap_s:
            if previous is not None and gap_s > RESET_AFTER_GAP.total_seconds():
                self._reset(sample)
            self._sync_real(sample)
            return self._roll(sample.timestamp)

        if self._slot is None:
            self._slot = SavingsSlot(start=slot_start(previous, self._step_minutes))
        hours = gap_s / 3600.0
        slot = self._slot
        slot.hours += hours
        slot.price_hours += sample.import_price * hours

        secondary = [(max(0.0, kw) * hours, price) for kw, price in sample.secondary]
        secondary_total = sum(load for load, _ in secondary)
        prices = (sample.import_price, sample.export_price)

        # ── Real house: measured flows ────────────────────────────────────
        charge: dict[str, float] = {}
        discharge: dict[str, float] = {}
        forced: dict[str, float] = {}
        mirrored: dict[str, float] = {}
        flex_kwh = 0.0
        for device_id, sc in self._batteries.items():
            kw = sample.storage_kw.get(device_id, 0.0)
            if device_id in sample.mirrored:
                mirrored[device_id] = 0.0   # idle in both houses unless it moves
            if abs(kw) * 1000.0 <= sc.standby_w:
                continue  # standby draw: household load in both houses
            kwh = kw * hours
            flex_kwh += kwh
            if kwh > 0:
                charge[device_id] = kwh
                stored = sample.stored_kwh.get(device_id)
                if device_id in sample.mirrored:
                    pass
                elif device_id in sample.forced_charge:
                    forced[device_id] = kwh
                    slot.forced_kwh[device_id] = slot.forced_kwh.get(device_id, 0.0) + kwh
                elif stored is not None and stored < sc.capacity_kwh * sc.min_soc_pct / 100.0 - 1e-6:
                    forced[device_id] = kwh
            else:
                discharge[device_id] = -kwh
            if device_id in sample.mirrored:
                mirrored[device_id] = kwh
                slot.mirrored_kwh[device_id] = slot.mirrored_kwh.get(device_id, 0.0) + abs(kwh)
        real_ev: dict[str, float] = {}
        for device_id, ev in sample.ev.items():
            if ev.plugged:
                real_ev[device_id] = max(0.0, ev.power_kw) * hours
                flex_kwh += real_ev[device_id]
        real_dev: dict[str, float] = {}
        for device_id in self._devices:
            live = sample.devices.get(device_id)
            if live is not None and live.power_kw is not None:
                real_dev[device_id] = max(0.0, live.power_kw) * hours
                flex_kwh += real_dev[device_id]
        household = sample.site_net_kw * hours - flex_kwh - secondary_total

        real = _house_costs(
            household, secondary, *prices, self._batteries, self.state.real,
            charge, discharge, {**real_ev, **{_dev(d): e for d, e in real_dev.items()}},
            hours,
        )

        # ── Uncontrolled house: simulated flows ───────────────────────────
        self._update_sessions(sample, previous)
        u_dev = self._step_devices(sample, previous, hours)
        u_charge, u_discharge, u_ev, u_churn, u_topup, u_spent = self._simulate(
            sample, household, forced, hours, extra_load=sum(u_dev.values()),
            mirrored=mirrored,
        )
        unc = _house_costs(
            household, secondary, *prices, self._batteries, self.state.unc,
            u_charge, u_discharge, {**u_ev, **{_dev(d): e for d, e in u_dev.items()}},
            hours, churn_kwh=u_churn, topup_kwh=u_topup, spent_kwh=u_spent,
        )
        for res, ledgers, paid in (
            (real, self.state.real, {}), (unc, self.state.unc, u_spent),
        ):
            cost, wear = self._self_consume(ledgers, hours, paid)
            res.cost += cost
            res.wear += wear
        slot.real_wear += real.wear
        slot.uncontrolled_wear += unc.wear
        for device_id in sample.forced_charge | sample.mirrored:
            # What a charge of the device's own did not fit into the
            # uncontrolled battery is paid for and stored nowhere.
            sc, u_led = self._batteries.get(device_id), self.state.unc.get(device_id)
            if sc is not None and u_led is not None:
                u_led.resize(min(u_led.stored_kwh, sc.capacity_kwh * sc.max_soc_pct / 100.0))
        slot.add_component(BATTERIES, unc.cost - real.cost)

        # ── Power charges: each house's 15-minute import and month peak ──
        if self._power:
            charged: dict[str, float] = {}
            for house, res in (("real", real), ("unc", unc)):
                meter = self.state.power.setdefault(house, PowerChargeMeter())
                import_kw = max(0.0, res.net_kwh + secondary_total) / hours
                charged[house] = sum(
                    self._power.interval_cost(iv.import_kwh)
                    + self._power.peak_cost(iv.old_peak_kw, iv.new_peak_kw)
                    for iv in meter.add(previous, sample.timestamp, import_kw)
                )
            slot.real_bill += charged["real"]
            slot.uncontrolled_bill += charged["unc"]
            slot.real_cost += charged["real"]
            slot.uncontrolled_cost += charged["unc"]
            if charged["real"] or charged["unc"]:
                slot.add_component(POWER_COMPONENT, charged["unc"] - charged["real"])

        # ── Cars: book matched energy ─────────────────────────────────────
        ev_real_booked = ev_unc_booked = 0.0
        for device_id, ev in self.state.evs.items():
            before = ev.matched_kwh
            if real_ev.get(device_id, 0.0) > 0:
                ev.real_kwh += real_ev[device_id]
                ev.real_queue.append([real_ev[device_id], real.ev_cost.get(device_id, 0.0)])
            if u_ev.get(device_id, 0.0) > 0:
                ev.unc_kwh += u_ev[device_id]
                ev.unc_queue.append([u_ev[device_id], unc.ev_cost.get(device_id, 0.0)])
                key = slot.start.isoformat()
                ev.unc_by_slot[key] = ev.unc_by_slot.get(key, 0.0) + u_ev[device_id]
            if self._ev_bought is not None and u_ev.get(device_id, 0.0) > 0:
                self._ev_bought.setdefault(device_id, []).append(
                    [u_ev[device_id], unc.ev_cost.get(device_id, 0.0)])
            matched = ev.matched_kwh - before
            if matched > 0:
                r = _release(ev.real_queue, matched)
                u = _release(ev.unc_queue, matched)
                ev_real_booked += r
                ev_unc_booked += u
                slot.add_component(device_id, u - r)
        for device_id in {*real_ev, *u_ev}:
            d = slot.evs.setdefault(device_id, {"real_kwh": 0.0, "unc_kwh": 0.0})
            d["real_kwh"] += real_ev.get(device_id, 0.0)
            d["unc_kwh"] += u_ev.get(device_id, 0.0)

        # ── Threshold devices: book matched energy ────────────────────────
        dev_real_booked = dev_unc_booked = 0.0
        for device_id, sim in self.state.devices.items():
            if device_id not in self._devices:
                continue
            pending_real, pending_unc = sim.pending_eur
            if pending_real or pending_unc:
                dev_real_booked += pending_real
                dev_unc_booked += pending_unc
                slot.add_component(device_id, pending_unc - pending_real)
                sim.pending_eur = [0.0, 0.0]
            before = sim.matched_kwh
            if real_dev.get(device_id, 0.0) > 0:
                sim.real_kwh += real_dev[device_id]
                sim.real_queue.append([real_dev[device_id], real.ev_cost.get(_dev(device_id), 0.0)])
            if u_dev.get(device_id, 0.0) > 0:
                sim.unc_kwh += u_dev[device_id]
                sim.unc_queue.append([u_dev[device_id], unc.ev_cost.get(_dev(device_id), 0.0)])
            matched = sim.matched_kwh - before
            if matched > 0:
                r = _release(sim.real_queue, matched)
                u = _release(sim.unc_queue, matched)
                dev_real_booked += r
                dev_unc_booked += u
                slot.add_component(device_id, u - r)
            live = sample.devices.get(device_id)
            d = slot.devices.setdefault(device_id, {"real_kwh": 0.0, "unc_kwh": 0.0})
            d["real_kwh"] += real_dev.get(device_id, 0.0)
            d["unc_kwh"] += u_dev.get(device_id, 0.0)
            d["real_value"] = live.value if live is not None else None
            d["unc_value"] = sim.value
            if sim.resynced:
                d["resync"] = True
                sim.resynced = False

        slot.real_bill += real.bill
        slot.uncontrolled_bill += unc.bill
        slot.real_cost += real.cost + ev_real_booked + dev_real_booked
        slot.uncontrolled_cost += unc.cost + ev_unc_booked + dev_unc_booked
        slot.ev_saving += ev_unc_booked - ev_real_booked
        slot.real_battery_kwh += sum(charge.values()) - sum(discharge.values())
        slot.uncontrolled_battery_kwh += (
            sum(u_charge.values()) + sum(u_topup.values()) - sum(u_discharge.values())
        )
        slot.real_ev_kwh += sum(real_ev.values())
        slot.uncontrolled_ev_kwh += sum(u_ev.values())

        self._sync_real(sample)
        self._housekeeping(
            sample.timestamp, active={*charge, *discharge, *u_charge, *u_discharge}
        )
        slot.real_stored = {d: led.stored_kwh for d, led in self.state.real.items()}
        slot.uncontrolled_stored = {d: led.stored_kwh for d, led in self.state.unc.items()}
        slot.real_stored_value = {d: led.value_eur for d, led in self.state.real.items()}
        slot.uncontrolled_stored_value = {d: led.value_eur for d, led in self.state.unc.items()}
        slot.real_stored_wear = {d: led.wear_eur for d, led in self.state.real.items()}
        slot.uncontrolled_stored_wear = {d: led.wear_eur for d, led in self.state.unc.items()}
        for device_id, live in sample.devices.items():
            if live.value is not None:
                self._dev_values[device_id] = live.value
        slot.held = self.held()
        slot.position = self.position()
        return self._roll(sample.timestamp)

    # -- helpers ------------------------------------------------------------

    def _init_batteries(self, sample: LiveSample) -> None:
        """A battery seen for the first time starts with the same ledger in
        both houses."""
        for device_id in self._batteries:
            stored = sample.stored_kwh.get(device_id)
            if stored is None:
                continue
            if device_id not in self.state.real:
                basis = sample.cost_basis.get(device_id, 0.0)
                self.state.real[device_id] = Ledger(stored, stored * basis)
            if device_id not in self.state.unc:
                led = self.state.real[device_id]
                self.state.unc[device_id] = Ledger(led.stored_kwh, led.value_eur, wear_eur=led.wear_eur)
                self.state.last_resync[device_id] = sample.timestamp.isoformat()

    def _sync_real(self, sample: LiveSample) -> None:
        """The real ledgers' kWh follow the SoC readings.  The value is kept
        for what the modelled flows explain; beyond ``DRIFT_BAND_PCT`` the
        rest leaves or enters at the average cost (``Ledger.follow``)."""
        for device_id, led in self.state.real.items():
            stored = sample.stored_kwh.get(device_id)
            if stored is None:
                continue
            sc = self._batteries.get(device_id)
            band = sc.capacity_kwh * DRIFT_BAND_PCT / 100.0 if sc is not None else float("inf")
            led.follow(stored, band)

    def _self_consume(
        self, ledgers: Mapping[str, Ledger], hours: float, paid: Mapping[str, float]
    ) -> tuple[float, float]:
        """Take the batteries' constant self-consumption out of *ledgers*;
        return what those kWh cost (average cost), a cost of this interval,
        and the part of it that is wear.
        In the real house the SoC readings show the same loss, so the ledger
        is ahead of the reading by it and ``_sync_real`` finds no drift.

        *paid*: stored kWh per battery already paid for by this interval's
        charge (an uncontrolled battery resting at its minimum), not taken."""
        cost = wear = 0.0
        for device_id, led in ledgers.items():
            sc = self._batteries.get(device_id)
            if sc is not None and sc.self_consumption_w > 0:
                loss = max(0.0, _self_loss(sc, hours) - paid.get(device_id, 0.0))
                c, w = led.take_split(min(led.stored_kwh, loss))
                cost += c
                wear += w
        return cost, wear

    def _update_sessions(self, sample: LiveSample, previous: datetime) -> None:
        """Open a session at plug-in; close it at unplug."""
        for device_id, ev in sample.ev.items():
            if ev.plugged is True:
                session = self.state.evs.setdefault(device_id, EvSession())
                if session.plugged_at is None:
                    session.plugged_at = previous.isoformat()
                deadline = session.deadline_dt() if session.mode == "deadline" else None
                if deadline is not None and sample.timestamp >= deadline:
                    session.deadline_passed = True
            elif ev.plugged is False:
                self.close_ev_session(device_id, previous, ev.max_kw, sample.import_price)

    def close_ev_session(
        self, device_id: str, at: datetime, max_kw: float, price: float
    ) -> None:
        """End the session of charger *device_id*, the car left at *at*: an
        early unplug is recalculated (*max_kw*: the charger's power, *price*:
        the import price where no slot price is known), what the real car
        holds beyond the uncontrolled one stays with the car."""
        session = self.state.evs.pop(device_id, None)
        if session is not None:
            settled = self._settle_early_unplug(device_id, session, at, max_kw, price)
            self._keep_carry(session, settled)

    def _keep_carry(self, ev: EvSession, settled_kwh: float) -> None:
        """At unplug: what the real car got beyond the uncontrolled one stays
        with the car (after *settled_kwh* the early-unplug recalculation
        matched)."""
        if settled_kwh > 0:
            _release(ev.real_queue, settled_kwh)
        if ev.vehicle_id is None:
            return
        kwh = sum(q[0] for q in ev.real_queue)
        if kwh > 0.01:
            # One entry per session: the kWh at their average cost.
            self.state.ev_carry.setdefault(ev.vehicle_id, []).append(
                [kwh, sum(q[1] for q in ev.real_queue)])

    def _settle_early_unplug(
        self,
        device_id: str,
        ev: EvSession,
        unplugged: datetime,
        max_kw: float,
        fallback_price: float,
    ) -> float:
        """Recalculate the uncontrolled car of a session that ended before its
        deadline: it charges the energy the real car got (up to the plan's
        target) as late as possible before *unplugged*.  Booked into the open
        slot or emitted as corrections for closed slots.  Returns the kWh
        matched that way.  Nothing once a deadline of the session has passed
        (the next target only took over): leaving is a normal departure."""
        deadline = ev.deadline_dt()
        if (ev.mode != "deadline" or deadline is None or unplugged >= deadline or max_kw <= 0
                or ev.deadline_passed):
            return 0.0
        unmatched_real = sum(q[0] for q in ev.real_queue)
        missing = min(ev.real_kwh, ev.need_kwh) - ev.unc_kwh
        if missing <= 1e-6 or unmatched_real <= 1e-9:
            return 0.0
        missing = min(missing, unmatched_real)
        real_cost_per_kwh = sum(q[1] for q in ev.real_queue) / unmatched_real
        plugged_at = (
            datetime.fromisoformat(ev.plugged_at) if ev.plugged_at else unplugged - timedelta(days=1)
        )

        known = [*self._prices.values()]
        if self._slot is not None and self._slot.import_price is not None:
            known.append(self._slot.import_price)
        default_price = sum(known) / len(known) if known else fallback_price

        # Walk back from the unplug moment through the slots, filling the
        # capacity the uncontrolled car did not use.
        t, rest = unplugged, missing
        while rest > 1e-9 and t > plugged_at:
            start = slot_start(t - timedelta(microseconds=1), self._step_minutes)
            lo = max(start, plugged_at)
            hours = (t - lo).total_seconds() / 3600.0
            free = max(0.0, max_kw * hours - ev.unc_by_slot.get(start.isoformat(), 0.0))
            kwh = min(rest, free)
            t = lo
            if kwh <= 0:
                continue
            rest -= kwh
            if self._slot is not None and start == self._slot.start:
                price = self._slot.import_price or default_price
                unc_cost, real_cost = kwh * price, kwh * real_cost_per_kwh
                self._slot.uncontrolled_ev_kwh += kwh
                self._slot.uncontrolled_cost += unc_cost
                self._slot.uncontrolled_bill += unc_cost
                self._slot.real_cost += real_cost
                self._slot.ev_saving += unc_cost - real_cost
                self._slot.add_component(device_id, unc_cost - real_cost)
                d = self._slot.evs.setdefault(device_id, {"real_kwh": 0.0, "unc_kwh": 0.0})
                d["unc_kwh"] += kwh
            else:
                price = self._prices.get(start, default_price)
                self._corrections.append(SlotCorrection(
                    start=start, uncontrolled_ev_kwh=kwh,
                    uncontrolled_cost=kwh * price, real_cost=kwh * real_cost_per_kwh,
                    component=device_id,
                ))
        return missing - rest

    def _simulate(
        self,
        sample: LiveSample,
        household: float,
        forced: Mapping[str, float],
        hours: float,
        extra_load: float = 0.0,
        mirrored: Mapping[str, float] | None = None,
    ) -> tuple[
        dict[str, float], dict[str, float], dict[str, float], float,
        dict[str, float], dict[str, float],
    ]:
        """Flows of the uncontrolled house for one interval (AC kWh), the
        energy bought and fed in at the same time by regulating batteries,
        and per battery resting at its minimum its top-up (AC kWh from the
        grid) and the stored kWh of its self-consumption this interval's
        charge pays for (``_house_costs``' *topup_kwh* / *spent_kwh*).

        *extra_load*: energy of the uncontrolled threshold devices — ordinary
        load, covered by PV before the batteries charge.

        *mirrored*: AC energy per battery under a self-test (+ charge,
        − discharge): the uncontrolled battery does the same and nothing else.
        """
        mirrored = mirrored or {}
        churn = 0.0

        def left_at_meter(import_w: float, export_w: float) -> tuple[float, float]:
            """(net import, simultaneous import and export) in kWh that a
            regulating battery leaves this interval."""
            if self.regulation_error == "off":
                return 0.0, 0.0
            both = min(import_w, export_w) if self.regulation_error == "full" else 0.0
            return (import_w - export_w) / 1000.0 * hours, both / 1000.0 * hours

        charge: dict[str, float] = {}
        discharge: dict[str, float] = {}
        ev_kwh: dict[str, float] = {}
        led = self.state.unc

        def room(device_id: str) -> float:
            sc = self._batteries[device_id]
            full = sc.capacity_kwh * sc.max_soc_pct / 100.0
            to_full = sc.ac_for_stored_kwh(full - led[device_id].stored_kwh, hours)
            return max(0.0, to_full - charge.get(device_id, 0.0))

        def charge_headroom(device_id: str) -> float:
            sc = self._batteries[device_id]
            # At most what it takes at its SoC (learned power curve, #203).
            soc = led[device_id].stored_kwh / sc.capacity_kwh * 100.0 if sc.capacity_kwh > 0 else None
            return max(0.0, sc.charge_limit_kw(soc) * hours - charge.get(device_id, 0.0))

        def short(device_id: str) -> float:
            """Stored kWh the battery lacks to end this interval at its minimum
            after its self-consumption (> 0: it rests at its minimum)."""
            sc = self._batteries[device_id]
            return _floor(sc) + _self_loss(sc, hours) - led[device_id].stored_kwh

        def usable(device_id: str) -> float:
            """Stored kWh it can give and still cover its self-consumption
            above its minimum."""
            return max(0.0, -short(device_id))

        # A recharge below min SoC and a charge the device does on its own
        # (calibration) happen in both houses.
        for device_id, kwh in forced.items():
            if device_id in led:
                # The device's own charge draws the same from the grid with a
                # full battery (``tick`` drops what does not fit).
                take = kwh if device_id in sample.forced_charge else min(kwh, room(device_id))
                lacks = short(device_id)
                if device_id not in sample.forced_charge and lacks > 1e-12:
                    # Resting at its minimum it tops itself up anyway: the
                    # real battery's recharge is not bought a second time.
                    take = min(take, self._batteries[device_id].ac_for_stored_kwh(lacks, hours))
                charge[device_id] = charge.get(device_id, 0.0) + take
        # A battery under a self-test does what the real one does: a charge
        # is drawn the same (what does not fit is dropped after the
        # interval), a discharge as far as the uncontrolled battery holds it.
        mirrored_out = 0.0
        for device_id, kwh in mirrored.items():
            if device_id not in led:
                continue
            if kwh > 0:
                charge[device_id] = charge.get(device_id, 0.0) + kwh
            elif kwh < 0:
                sc = self._batteries[device_id]
                give = min(-kwh, sc.ac_from_stored_kwh(usable(device_id), hours))
                if give > 0:
                    discharge[device_id] = give
                    mirrored_out += give

        surplus = max(0.0, -(household + extra_load))
        if sample.pv_kw is not None:
            surplus = min(surplus, max(0.0, sample.pv_kw) * hours)
        # A mirrored charge takes the surplus first, as it does in the real house.
        surplus = max(0.0, surplus - sum(kwh for kwh in mirrored.values() if kwh > 0))
        secondary_kwh = sum(max(0.0, kw) * hours for kw, _ in sample.secondary)
        end = sample.timestamp

        def car(device_id: str, ev: EvSession, pv_before_batteries: bool) -> None:
            """Energy of one uncontrolled car this interval (see the module
            docstring); takes its PV share from *surplus*."""
            nonlocal surplus
            live = sample.ev.get(device_id)
            if live is None or not live.plugged:
                return
            base = self.charger_baseline(device_id)
            if (base.profile == PV_CAR_FIRST) != pv_before_batteries:
                return
            # Without a plan it charges like the real car this session; what
            # the real car got beyond it before stays with the car.
            need = ev.need_kwh if ev.mode == "deadline" else ev.real_kwh - ev.carry_kwh + max(
                0.0, live.power_kw * hours
            )
            missing = max(0.0, need - ev.unc_kwh)
            cap = live.max_kw * hours
            pv = grid = 0.0
            if ev.mode == "deadline":
                profile = base.profile
                if profile in (PV_SURPLUS, PV_CAR_FIRST):
                    pv = min(surplus, cap, missing)
                elif profile == MIN_PV:
                    pv = min(surplus, cap, missing)
                    grid = min(cap, missing, max(pv, base.min_kw * hours)) - pv
                elif profile == PLUG_IN or (
                    profile == START_AT and base.started(
                        end, datetime.fromisoformat(ev.plugged_at) if ev.plugged_at else None)
                ):
                    pv = min(surplus, cap, missing)
                    grid = min(cap, missing) - pv
                # Every profile: what is still missing, as late as possible.
                rest = missing - pv - grid
                if rest > 0:
                    deadline = ev.deadline_dt()
                    left_h = max(0.0, (deadline - end).total_seconds() / 3600.0) if deadline else 0.0
                    grid += min(cap - pv - grid, max(0.0, rest - live.max_kw * left_h))
            else:
                pv = min(surplus, cap, missing)
                if ev.mode == "follow":
                    grid = min(cap - pv, missing - pv)
            surplus -= pv
            if pv + grid > 0:
                ev_kwh[device_id] = pv + grid

        # Cars that take the PV surplus before the batteries …
        for device_id, ev in self.state.evs.items():
            car(device_id, ev, pv_before_batteries=True)

        # … the batteries (configuration order).  A battery regulating on the
        # grid connection point on its own: the surplus a separately billed
        # load (heat pump) takes is gone for it.
        site_surplus = max(0.0, surplus - secondary_kwh)
        for device_id, sc in self._batteries.items():
            if device_id not in led or device_id in mirrored or surplus <= 1e-12:
                continue
            avail = min(surplus, site_surplus) if sc.own_meter == "grid_connection" else surplus
            # Regulating, it leaves part of the surplus at the meter.  (Taking
            # more than the surplus, i.e. charging from the grid, is left out:
            # another battery would discharge for it.)
            net, both = left_at_meter(sc.regulation.charge_import_w, sc.regulation.charge_export_w)
            wanted = max(0.0, avail - max(0.0, -net))
            take = min(wanted, charge_headroom(device_id), room(device_id))
            if take > 0 and take >= wanted - 1e-12:
                churn += min(both, take)
            if take > 0:
                charge[device_id] = charge.get(device_id, 0.0) + take
                surplus -= take
                site_surplus = max(0.0, site_surplus - take)

        # … then the other cars.
        for device_id, ev in self.state.evs.items():
            car(device_id, ev, pv_before_batteries=False)

        # Deficit of the zone (household + cars): batteries discharge.  One
        # regulating on the grid connection point also covers what the
        # separately billed loads still draw there.
        zone = (household + extra_load + sum(charge.values()) + sum(ev_kwh.values())
                - mirrored_out)
        deficit = max(0.0, zone)
        behind = max(0.0, secondary_kwh - max(0.0, -zone))
        for device_id, sc in self._batteries.items():
            if device_id not in led or device_id in mirrored or charge.get(device_id, 0.0) > 0:
                continue
            want = deficit + (behind if sc.own_meter == "grid_connection" else 0.0)
            if want <= 1e-12:
                continue
            # Regulating, it leaves part of the load at the meter (or gives a
            # little more than the load, which is then fed in).
            net, both = left_at_meter(
                sc.regulation.discharge_import_w, sc.regulation.discharge_export_w)
            wanted = max(0.0, want - net)
            soc = led[device_id].stored_kwh / sc.capacity_kwh * 100.0 if sc.capacity_kwh > 0 else None
            give = min(
                wanted, sc.discharge_limit_kw(soc) * hours,
                sc.ac_from_stored_kwh(usable(device_id), hours),
            )
            if give > 0 and give >= wanted - 1e-12:
                churn += min(both, give)
            if give > 0:
                discharge[device_id] = give
                for_zone = min(give, deficit)
                deficit -= for_zone
                behind = max(0.0, behind - (give - for_zone))

        # A battery resting at its minimum covers its self-consumption as the
        # device does: with what it charged this interval (PV surplus, its own
        # recharge), the rest as a steady draw from the grid.  Last, so no
        # other battery discharges for it.  Never above its minimum.
        topup: dict[str, float] = {}
        spent: dict[str, float] = {}
        for device_id, sc in self._batteries.items():
            if device_id not in led:
                continue
            lacks = short(device_id)
            if lacks <= 1e-12:
                continue
            # Discharged nothing (nothing usable); what it charged counts.
            gained = sc.stored_from_ac_kwh(charge.get(device_id, 0.0), hours)
            if lacks - gained > 1e-12 and sc.charge_efficiency > 0:
                topup[device_id] = (lacks - gained) / sc.charge_efficiency
            # The part of the self-consumption below the minimum is paid by
            # this interval's charge, not from the ledger at its old cost.
            spent[device_id] = min(_self_loss(sc, hours), lacks)
        return charge, discharge, ev_kwh, churn, topup, spent

    def _step_devices(
        self, sample: LiveSample, previous: datetime, hours: float
    ) -> dict[str, float]:
        """Advance each uncontrolled thermostat by one interval; return the
        energy each device used (kWh)."""
        used: dict[str, float] = {}
        if sample.uncontrolled_devices is not None:
            for device_id, rec in sample.uncontrolled_devices.items():
                if device_id not in self._devices:
                    continue
                sim = self.state.devices.setdefault(device_id, DeviceSim())
                if rec.value is not None:
                    sim.value = rec.value
                used[device_id] = max(0.0, rec.power_kw or 0.0) * hours
            return used
        for device_id, tc in self._devices.items():
            sim = self.state.devices.setdefault(device_id, DeviceSim())
            live = sample.devices.get(device_id)
            if sim.value is None:
                if live is None or live.value is None:
                    continue
                self._resync_device(device_id, sim, live, sample)
            model, ambient = self._thermal[device_id]
            mode = device_mode(tc)
            lo, hi = tc.bottom_threshold, tc.top_threshold
            if mode == "cool":
                want = sim.value >= hi or (sim.running and sim.value > lo)
            else:
                want = sim.value <= lo or (sim.running and sim.value < hi)
            if want != sim.running:
                since = datetime.fromisoformat(sim.since) if sim.since else None
                held_h = (previous - since).total_seconds() / 3600.0 if since else float("inf")
                if (sim.running and held_h < tc.min_runtime_h) or (
                    not sim.running and held_h < tc.min_offtime_h
                ):
                    want = sim.running
            if want != sim.running:
                sim.running = want
                sim.since = previous.isoformat()
            on = {mode: 1.0 if sim.running else 0.0}
            sim.value += hours * model.rate(sim.value, ambient, on)
            used[device_id] = tc.rated_power_kw * hours if sim.running else 0.0
        return used

    def _resync_device(
        self, device_id: str, sim: DeviceSim, live: DeviceLive, sample: LiveSample
    ) -> None:
        """Set the simulated value to the measured one.  The thermostat
        restarts as a thermostat would be at that value — off inside the
        band, whatever the planner is doing.

        Nothing is dropped: the difference between the two values is energy
        the house that is behind (warmer for a cooler, colder for a heater)
        still has to use, see ``_book_gap``."""
        old, sim.value = sim.value, live.value
        tc = self._devices.get(device_id)
        running = False
        if tc is not None and sim.value is not None:
            running = (
                sim.value >= tc.top_threshold if device_mode(tc) == "cool"
                else sim.value <= tc.bottom_threshold
            )
            if old is not None:
                self._book_gap(device_id, tc, sim, sim.value - old, sample.import_price)
        if running != sim.running:
            sim.running, sim.since = running, sample.timestamp.isoformat()
        sim.resynced = True
        sim.last_resync = sample.timestamp.isoformat()

    def _book_gap(
        self, device_id: str, tc: ThresholdConstraints, sim: DeviceSim,
        delta: float, price: float,
    ) -> None:
        """Book the energy a value difference *delta* (measured − simulated)
        stands for: the running time that moves the value by *delta*
        (``delta / gain``) at rated power, added to the house that is behind
        at *price* and matched against the other house's energy.  The matched
        part is booked with the next slot (``pending_eur``)."""
        model, _ambient = self._thermal[device_id]
        gain = model.gains.get(device_mode(tc), 0.0)
        if abs(gain) < 1e-9 or abs(delta) < 1e-9:
            return
        # > 0: the real house is ahead (cooler for a cooler), the
        # uncontrolled one still has to run that long; < 0 the other way.
        run_h = delta / gain
        kwh = abs(run_h) * tc.rated_power_kw
        before = sim.matched_kwh
        if run_h > 0:
            sim.unc_kwh += kwh
            sim.unc_queue.append([kwh, kwh * price])
        else:
            sim.real_kwh += kwh
            sim.real_queue.append([kwh, kwh * price])
        matched = sim.matched_kwh - before
        if matched > 0:
            sim.pending_eur[0] += _release(sim.real_queue, matched)
            sim.pending_eur[1] += _release(sim.unc_queue, matched)

    def _resync_devices(self, sample: LiveSample) -> None:
        """Set every simulated value back to the measured one (after a gap).
        Not in a replay: the recorded values already are what happened."""
        if sample.uncontrolled_devices is not None:
            return
        for device_id, sim in self.state.devices.items():
            live = sample.devices.get(device_id)
            if live is None or live.value is None:
                continue
            self._resync_device(device_id, sim, live, sample)

    def _housekeeping(self, now: datetime, active: set[str] | frozenset[str] = frozenset()) -> None:
        """Set uncontrolled batteries to the real ledger at natural resync points
        (both idle at the same SoC limit).  Nowhere else: apart from a limit the
        real battery's extra energy is what the optimisation bought, and the
        uncontrolled house must not be given it.

        *active*: batteries that charged or discharged this tick in either
        house — one just leaving a limit must not be pulled back to it, and the
        other house must not be handed energy the real battery is just storing.

        The uncontrolled battery keeps what it could still use: near empty it
        goes to the lower of the two, but not below its minimum, where it
        rests; near full it is not lowered below its maximum (see the module
        docstring, *Housekeeping*).
        """
        for device_id, sc in self._batteries.items():
            real, unc = self.state.real.get(device_id), self.state.unc.get(device_id)
            if real is None or unc is None:
                continue
            band = sc.capacity_kwh * LIMIT_BAND_PCT / 100.0
            floor = sc.capacity_kwh * sc.min_soc_pct / 100.0
            ceiling = sc.capacity_kwh * sc.max_soc_pct / 100.0
            low, high = floor + band, ceiling - band
            if device_id in active:
                continue
            if real.stored_kwh <= low and unc.stored_kwh <= low:
                unc.match(real, max(floor, min(real.stored_kwh, unc.stored_kwh)))
            elif real.stored_kwh >= high and unc.stored_kwh >= high:
                unc.match(real, max(real.stored_kwh, min(unc.stored_kwh, ceiling)))
            else:
                continue
            self.state.last_resync[device_id] = now.isoformat()

    def _reset(self, sample: LiveSample) -> None:
        """Restart the uncontrolled house level with reality (after a gap)."""
        self._sync_real(sample)
        for device_id, real in self.state.real.items():
            unc = self.state.unc.get(device_id)
            if unc is not None:
                unc.match(real)
                self.state.last_resync[device_id] = sample.timestamp.isoformat()
        for ev in self.state.evs.values():
            ev.unc_kwh = ev.real_kwh
            ev.real_queue.clear()
            ev.unc_queue.clear()
        self._resync_devices(sample)

    def _roll(self, now: datetime) -> list[SavingsSlot]:
        """Close the open slot once *now* has left it."""
        slot = self._slot
        if slot is None or slot.start == slot_start(now, self._step_minutes):
            return []
        self._slot = None
        if slot.import_price is not None:
            self._prices[slot.start] = slot.import_price
            cutoff = now - timedelta(days=3)
            self._prices = {k: v for k, v in self._prices.items() if k >= cutoff}
        return [slot] if slot.hours > 0 else []


def mean_price(prices: Sequence[tuple[float, float]]) -> float | None:
    """Mean of ``(price, hours)`` weighted by the hours; None without any."""
    hours = sum(h for _p, h in prices)
    return sum(p * h for p, h in prices) / hours if hours > 0 else None


CAR_DEFAULT = "*"
"""Key in the cars' held values (``set_held_values``) of what a kWh of a car
without a value of its own is worth: what charging later costs
(``car_default_value``)."""

CAR_FORECAST = "car_forecast"
"""Kind in the held values (``set_held_values``) of what the plan's forecast
expects of each car's energy ahead (``SavingsTracker.forecast_car_values``)."""

CAR_DEFAULT_HOURS = 2.0
"""Hours a day of charging that ``car_default_value`` prices."""


def car_default_value(
    past: Iterable[tuple[datetime, float, float | None]],
    prices: Sequence[float],
) -> float | None:
    """What a kWh a car holds is worth when no plan gave it a value (a car
    without driving habits, a guest): what charging it later costs, as the
    learned value of a charge plan has it (``later_charging_price``): the
    mean price of each past day's cheapest ``CAR_DEFAULT_HOURS`` (*past*:
    ``(slot start, hours, import price)`` of the days before, local days),
    without enough of them the lower quarter of the plan's *prices*.  None
    without either."""
    from .driving_habits import later_charging_price, quantile

    # Local days: the local time read as UTC.
    local = ((ts.astimezone().replace(tzinfo=UTC), hours, price) for ts, hours, price in past)
    value = later_charging_price(local, UTC, CAR_DEFAULT_HOURS)
    if value is None and prices:
        value = quantile(prices, 25)
    return max(value, 0.0) if value is not None else None


def fallback_held_values(
    prices: Sequence[tuple[float, float]],
    day_prices: Sequence[tuple[float, float]],
    batteries: Sequence[StorageConstraints],
    threshold_ids: Sequence[str],
) -> dict[str, dict[str, float]]:
    """What a held kWh is expected to bring when no plan says so: a stored
    kWh replaces the mean import price ahead (*prices*: ``(price, hours)``),
    after the discharge loss; a heating or cooling device ahead of its
    thermostat is worth what the thermostat pays, which runs when it must:
    the mean import price of the next 24 hours (*day_prices*).  Kinds
    without prices are left out (``set_held_values`` keeps their values)."""
    out: dict[str, dict[str, float]] = {}
    mean, day = mean_price(prices), mean_price(day_prices)
    if mean is not None:
        out["batteries"] = {sc.device_id: mean * sc.discharge_efficiency for sc in batteries}
    if day is not None:
        out["devices"] = {device_id: day for device_id in threshold_ids}
    return out


def held_values_of(
    plan: EnergyPlan,
    batteries: Sequence[StorageConstraints],
    threshold_ids: Sequence[str],
    ev_values: Mapping[str, float],
    car_default: float | None = None,
) -> dict[str, dict[str, float]] | None:
    """What energy held now is expected to bring according to *plan* (the
    keyword arguments of ``SavingsTracker.set_held_values``), or None when
    the plan carries no economics:

    * a stored kWh at the plan's value of it at its first step, else as
      ``fallback_held_values`` over the plan's steps;
    * a car's kWh charged ahead at what charging it later costs (*ev_values*,
      per vehicle: the learned value of its charge plan; *car_default*, as
      ``CAR_DEFAULT``: for a car without one, ``car_default_value``);
    * a heating or cooling device as ``fallback_held_values``.
    """
    flows = [f for f in plan.flows if f.load_kw is not None and f.hours and f.hours > 0
             and f.import_price is not None]
    if not flows:
        return None
    day_end = flows[0].timestep + timedelta(hours=24)
    out = fallback_held_values(
        [(f.import_price, f.hours) for f in flows],
        [(f.import_price, f.hours) for f in flows if f.timestep < day_end],
        batteries, threshold_ids,
    )
    battery_ids = {sc.device_id for sc in batteries}
    first: dict[str, tuple[datetime, float]] = {}
    for intent in plan.intents:
        if intent.device_id in battery_ids and intent.energy_value_eur_per_kwh is not None:
            seen = first.get(intent.device_id)
            if seen is None or intent.timestep < seen[0]:
                first[intent.device_id] = (intent.timestep, intent.energy_value_eur_per_kwh)
    out["batteries"].update({device_id: value for device_id, (_at, value) in first.items()})
    out["cars"] = {k: float(v) for k, v in ev_values.items() if v > 0}
    if car_default is not None:
        out["cars"][CAR_DEFAULT] = float(car_default)
    return out


def _valued(entry: Mapping[str, Any]) -> bool:
    """Whether a ``held`` entry carries what it is expected to bring: it
    holds nothing, or it has a value per kWh."""
    return abs(float(entry.get("kwh") or 0.0)) < 1e-6 or entry.get("value_eur_per_kwh") is not None


def _expected_by_key(
    held: Mapping[str, Mapping[str, Any]] | None, groups: AbstractSet[str] | None,
) -> dict[str, float] | None:
    """``expected_eur`` per valued entry of a slot's ``held`` (of *groups*);
    None for a slot recorded without it."""
    if held is None:
        return None
    return {k: float(e.get("expected_eur") or 0.0) for k, e in held.items()
            if (groups is None or e.get("group", k) in groups) and _valued(e)}


class HeldExpectation:
    """What the **saved** figure counts of what is held, entered and
    released per entry of ``held`` (a battery group, a car, a device), slot
    by slot over the recorded slots oldest first (``step``).

    An entry enters the figure where it first carries a value per kWh
    (``_valued``): from nothing (it holds nothing, or is not there in the
    slot before, the history begins holding nothing) its whole expected
    value counts, so the day energy is bought for later shows what it is
    expected to bring.  Where its energy was already held without a value (a
    slot recorded before ``held`` was, an entry no plan had valued yet), it
    enters at the level it has: no jump.  From then on each change of its
    ``expected_eur`` counts.  What it counted since it entered is released
    again in the slot

    * where it holds nothing any more (no longer appears, or neither kWh nor
      an expected value are left, ``HELD_EMPTY_KWH``): the energy was used,
      and the booked result takes the place of the expectation;
    * where it loses its value (or the slot was recorded without ``held``).

    So over the life of any held energy what was entered and what was
    released cancel, and only the booked result remains.  Run from the first
    recorded slot, the counted level at each slot depends on the history
    only, not on where a window starts, and windows and their days add up.
    """

    def __init__(self, groups: AbstractSet[str] | None = None) -> None:
        self.groups = groups
        # Per valued entry: (kWh, expected €, what the figure counts of it).
        self._in: dict[str, tuple[float, float, float]] = {}
        self._unvalued: set[str] = set()
        self._known = True            # the history begins holding nothing

    @property
    def counted(self) -> float:
        """What the figure counts of what is held now (€)."""
        return sum(c for _kwh, _e, c in self._in.values())

    def step(self, held: Mapping[str, Mapping[str, Any]] | None) -> float:
        """Take the next slot's ``held`` (None: recorded without it) and
        return how much what the figure counts changed."""
        before = self.counted
        if held is None:
            self._in, self._unvalued, self._known = {}, set(), False
            return -before
        entries = {k: e for k, e in held.items()
                   if self.groups is None or e.get("group", k) in self.groups}
        new: dict[str, tuple[float, float, float]] = {}
        unvalued: set[str] = set()
        for key in {*entries, *self._in}:
            e = entries.get(key)
            if e is not None and not _valued(e):
                unvalued.add(key)          # released: not carried into *new*
                continue
            kwh = float(e.get("kwh") or 0.0) if e is not None else 0.0
            expected = float(e.get("expected_eur") or 0.0) if e is not None else 0.0
            prev = self._in.get(key)
            empty = abs(kwh) < HELD_EMPTY_KWH and abs(expected) < HELD_EMPTY_EUR
            if prev is None:
                # Enters: from nothing its whole value, else at its level.
                counted = expected if self._known and key not in self._unvalued else 0.0
            elif empty:
                counted = expected        # used: released, counted anew from nothing
            else:
                counted = prev[2] + expected - prev[1]
            if not empty or abs(counted) >= HELD_EMPTY_EUR:
                new[key] = (kwh, expected, counted)
        self._in, self._unvalued, self._known = new, unvalued, True
        return self.counted - before


HELD_EMPTY_KWH = 1e-3
HELD_EMPTY_EUR = 5e-3
"""Below these (kWh, and € expected) a ``held`` entry holds nothing: its
energy was used."""


def expected_change(
    before: Mapping[str, Mapping[str, Any]] | None,
    after: Mapping[str, Mapping[str, Any]] | None,
    groups: AbstractSet[str] | None = None,
) -> float:
    """How much the saved figure counts of what is held changes from one
    slot's ``held`` to the next one's, *before* being the first slot seen
    (``HeldExpectation``; a series carries the state from slot to slot)."""
    state = HeldExpectation(groups)
    state.step(before)
    return state.step(after)


def held_expected(
    held: Mapping[str, Mapping[str, Any]] | None, groups: AbstractSet[str] | None = None,
) -> float:
    """Σ ``expected_eur`` of a slot's ``held`` (0 for a slot recorded before
    it was), of the entries whose ``group`` (default: their key) is in
    *groups* when given."""
    if not held:
        return 0.0
    return sum(float(e.get("expected_eur") or 0.0) for k, e in held.items()
               if groups is None or e.get("group", k) in groups)


def _local_midnight(day: date) -> datetime:
    # A naive datetime is read as local time (correct across DST changes).
    return datetime(day.year, day.month, day.day).astimezone(UTC)


def window_start(days: int, now: datetime) -> datetime:
    """Start of the window of *days* local calendar days, today included."""
    return _local_midnight(now.astimezone().date() - timedelta(days=max(1, days) - 1))


def saved_series(
    rows: Sequence[Mapping[str, Any]],
    start: datetime,
    step_minutes: int = 15,
    groups: AbstractSet[str] | None = None,
) -> dict[str, Any]:
    """The **saved** figure of the window from *start* on, slot by slot.

    *rows*: savings slots oldest first (``query_savings_slots``, wear added),
    each with ``slot_start``, ``saving``, ``components`` and ``held`` (None
    for a slot recorded before it was).  The slot before *start* gives the
    expected value the window starts from.  *groups*: only these groups
    (component keys, ``held`` entries by their ``group``).

    ``saved(t) = booked(start..t) +`` the change of what the figure counts
    of what is held (``HeldExpectation``, run from the first slot of *rows*
    so that the counted level does not depend on where the window starts): a
    day's change is its booked saving plus that change, and the days add up
    to the window.  While every entry keeps its value that is ``booked +
    expected(t) − expected(start)``; an expectation entered is released when
    its energy is used or its value is lost, so it never stays in the figure
    beside the booked result that takes its place.  ``state``: the
    ``HeldExpectation`` after the last slot (to continue it with a plan)::

        {"expected_start": €, "booked": €, "expected_end": €, "saved": €,
         "expected_change": €,                                   # saved − booked
         "points": [{"start", "end", "booked", "expected", "saved"}],
         "days": [{"date", "booked", "change", "expected_end"}]}   # local days
    """
    step = timedelta(minutes=step_minutes)
    e0 = 0.0
    state = HeldExpectation(groups)
    points: list[dict[str, Any]] = []
    booked_total = change_total = 0.0
    for row in rows:
        held = row.get("held")
        if row["slot_start"] < start:
            e0 = held_expected(held, groups)
            state.step(held)
            continue
        if groups is None:
            booked = float(row.get("saving", row["uncontrolled_cost"] - row["real_cost"]))
        else:
            booked = sum(v for k, v in (row.get("components") or {}).items() if k in groups)
        booked_total += booked
        change_total += state.step(held)
        points.append({"start": row["slot_start"], "end": row["slot_start"] + step,
                       "booked": booked, "expected": held_expected(held, groups),
                       "saved": booked_total + change_total})
    days: dict[str, dict[str, Any]] = {}
    before = 0.0
    for p in points:
        key = p["start"].astimezone().date().isoformat()
        day = days.get(key)
        if day is None:
            day = days[key] = {"date": key, "booked": 0.0, "change": 0.0, "before": before}
        day["booked"] += p["booked"]
        day["change"] = p["saved"] - day["before"]
        day["expected_end"] = p["expected"]
        before = p["saved"]
    for day in days.values():
        del day["before"]
    return {
        "expected_start": e0,
        "booked": booked_total,
        "expected_end": points[-1]["expected"] if points else e0,
        "expected_change": change_total,
        "saved": points[-1]["saved"] if points else 0.0,
        "points": points,
        "days": list(days.values()),
        "state": state,
    }


def planned_saving(
    slots: Sequence[SavingsSlot],
    batteries: Sequence[StorageConstraints],
    stored_values: Mapping[str, float],
    ev_ahead: Mapping[str, tuple[float, float]] | None = None,
    ev_values: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Sum the slots of ``SavingsTracker.forecast`` to the planned saving.

    *stored_values*: what the plan holds a stored kWh of each battery to be
    worth at its end (€/kWh stored).  Returns::

        {"start", "end",                  # ISO, of the slots
         "days": [{"date", "planned", "hours", "components", "wear"}],   # local days
         "stored_at_end": €,              # energy the real house still holds
                                          # beyond the uncontrolled one then
         "total": €}                      # the days and stored_at_end

    Battery wear (each kWh stored costs ``degradation_cost_per_kwh``) is a
    cost in both houses, booked as in the realized saving when the stored
    energy is used: part of the ``batteries`` component, and ``wear`` says
    how much of it (uncontrolled minus real).  ``stored_at_end`` counts
    usable energy (above the minimum SoC) at its value minus what it cost to
    store (its ledger share, wear included), real minus uncontrolled.  A car with a value in *ev_values* (€/kWh at the
    wall: what charging later is expected to cost, ``core/driving_habits``)
    adds the energy it got beyond the uncontrolled car, *ev_ahead*
    ``(kWh, €)`` from ``SavingsTracker.forecast``, at that value minus its cost.
    """
    by_id = {sc.device_id: sc for sc in batteries}
    days: dict[str, dict[str, Any]] = {}
    for slot in slots:
        day = days.setdefault(
            slot.start.astimezone().date().isoformat(),
            {"planned": 0.0, "hours": 0.0, "components": {}, "wear": 0.0},
        )
        day["wear"] += slot.uncontrolled_wear - slot.real_wear
        day["planned"] += slot.saving
        day["hours"] += slot.hours
        for key, value in slot.components.items():
            day["components"][key] = day["components"].get(key, 0.0) + value

    stored_at_end = 0.0
    if slots:
        last = slots[-1]
        for kwh_by, value_by, sign in (
            (last.real_stored, last.real_stored_value, 1.0),
            (last.uncontrolled_stored, last.uncontrolled_stored_value, -1.0),
        ):
            for device_id, kwh in kwh_by.items():
                sc = by_id.get(device_id)
                if sc is None or kwh <= 1e-9 or device_id not in stored_values:
                    continue
                usable = max(0.0, kwh - sc.capacity_kwh * sc.min_soc_pct / 100.0)
                avg_cost = value_by.get(device_id, 0.0) / kwh
                stored_at_end += sign * usable * (stored_values[device_id] - avg_cost)
    for vehicle_id, (kwh, cost) in (ev_ahead or {}).items():
        value = (ev_values or {}).get(vehicle_id)
        if value is not None and kwh > 0:
            stored_at_end += kwh * value - cost
    rows = [{"date": date, **values} for date, values in sorted(days.items())]
    return {
        "start": slots[0].start.isoformat() if slots else None,
        "end": (slots[-1].start + timedelta(hours=slots[-1].hours)).isoformat() if slots else None,
        "days": rows,
        "stored_at_end": stored_at_end,
        "total": sum(r["planned"] for r in rows) + stored_at_end,
    }


def day_ahead_window_end(now: datetime, lead: timedelta) -> datetime:
    """End (exclusive) of the local day a plan made at *now* plans ahead for.

    Within *lead* before local midnight this is the end of the coming day;
    otherwise the end of the current day.
    """
    day = (now + lead).astimezone().date() + timedelta(days=1)
    # A naive datetime is read as local time, which keeps midnight correct
    # across daylight-saving changes.
    return datetime(day.year, day.month, day.day).astimezone(timezone.utc)
