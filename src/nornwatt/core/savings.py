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

The other way round works the same: a profile that charges early (at the
plug-in, on a timer) can hold energy the real car never bought, when the
goal is lowered or dropped after it charged (it cannot un-charge) or the
real car reaches its target with fewer kWh than first estimated.  That
head start stays with the car too (``SavingsState.ev_unc_carry``): past a
deadline in the session (it counts toward the next target), and at unplug.
In the car's next session with a plan the uncontrolled car starts with it
and charges that much less; it is booked when the real car buys the
matching kWh.  A car carries in one direction only: what both carry is
matched and booked at once.

The energy the real car is ahead can never exceed what its battery holds
(``set_ev_goal``'s *held_kwh*), nor the uncontrolled car's what the battery
can still take above the real car's level (*room_kwh*): a larger figure is
cut back, oldest first, and booked (what was paid for nothing).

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
configured).  Each start pays the model's start-up loss: the first minutes
of a run use energy but do not act yet, as in the real house and the plan.
A replay with the uncontrolled devices recorded takes their energy as
recorded (the loss is in it already).  Its energy is ordinary load there, so PV covers it before the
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

Neutral holding: settled and open
---------------------------------
A saving counts only when it is realized.  While one house has used (a
battery) or bought (a car, a threshold device) energy whose counterpart the
other house still has ahead of it, the cost difference of those kWh is not
booked: it is set aside as **open** money of its group (``SavingsTracker.
held``, recorded with each slot).  When the other house uses or buys the
counterpart kWh, the pair is complete and its share of the open money is
booked in that slot, together with that slot's own difference.  When held
energy loses its use (it shrinks without a counterpart: self-consumption,
a calibration, PV that fills the other battery anyway, a resync; a car's
charge-ahead cut back to what its battery holds, a car that leaves for
good), its open money is booked at that moment, as a loss if it is one.
Nothing stays open after the energy it belongs to is gone.  Open money is
real minus uncontrolled: above zero the real house has paid in advance,
below zero the uncontrolled one has.  No plan value or forecast enters the
saved figure.

* **Batteries** (one group): the held energy is the usable energy (above the
  minimum SoC) the real batteries hold beyond the uncontrolled ones.  While
  it moves away from zero, the share of the slot's battery difference that
  belongs to the kWh that moved it (``_hold_batteries``) goes into a FIFO
  queue of ``[kWh, €]`` (``SavingsState.battery_open``); while it moves back,
  the oldest entries leave the queue and are booked.  A night charge sets
  nothing aside (charging books nothing): its result is booked when the
  energy is used.
* **Cars**: the energy one car got that the other has not yet is held in the
  session's queues and in what the car carries (``ev_carry``,
  ``ev_unc_carry``) at its cost;
  that is its open money.  A matched pair is booked.
* **Threshold devices**: the head start (the value difference as the energy
  the thermostat needs to catch up) is held at what the house that is ahead
  paid for those kWh, the next ones to be matched.  Energy in the queues
  beyond the head start has no counterpart (the house that ran earlier loses
  more heat): it is booked as it occurs and does not pile up.

So over the life of held energy the booked result is what plain accounting
books (``settled − change of open = the slot's own differences``); only
when it is booked changes.  Every slot's ``saving`` and ``components`` are
settled; ``open`` and the open money per group (``held``) are what waits.

Comparison profiles
-------------------
The uncontrolled house need not have every device (``UncontrolledHouse``,
one per comparison profile, ``core/savings_profiles``): without PV its load
is the measured load alone and what the PV is worth to it (its bill with the
PV against without, on the flows it had) is the ``PV`` component, so it does
not end up in the batteries' figure; a battery it does not have stores
nothing there (no wear, no open money), and what the real one saves is booked
when its energy is used.  Each profile runs its own tracker on the same
samples.

A profile can also set timers that houses without an optimizer have
(``UncontrolledHouse``): a battery that charges from the grid in a time
window up to a level (night tariff) and does not discharge then, or one that
discharges for the load only in a time window (peak hours); a charger that
charges only in a window; a thermostat that may only run in allowed hours.
A window is local time, may cross midnight and is judged at the middle of
an interval (``Window.contains``).  The grid charge is priced like any
charge (moved into the battery's ledger with its wear); the other batteries
do not discharge for it.

Planned saving
--------------
What the plan expects is the **planned saving**: ``SavingsTracker.forecast``
runs both houses over a plan's steps -- the real house as planned, the
uncontrolled one on its baseline, from its present state -- with plain
accounting (no open money), and ``planned_saving`` sums the result per local
day.  Energy the real house still holds beyond the uncontrolled one at the
end of the plan is valued at the plan's own value of stored energy.  A
planned saving is a forecast of hours that the next plan forecasts again:
it is shown per day next to the realized saving and never added to a total.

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

from collections.abc import Set as AbstractSet
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from .models import StorageConstraints, ThresholdConstraints
from .power_charge import POWER_COMPONENT, PowerChargeMeter, PowerCharges
from .thermal_model import ThermalModel, device_mode

PROFILE_REPAIR = 1
"""One-time recomputes of every comparison profile's recorded slots over the
5-minute history (``SavingsState.repaired``), for slots a profile recorded
wrongly while its house stayed the same (unlike ``BASELINE_VERSION``, the
projected savings are not recomputed):
1 = profiles were resolved at start-up before the PV was known: the house
    without PV ran with PV, and the levels that need PV were not recorded."""

STATE_VERSION = 3
"""3 = open money (``battery_open``, ``pending``, ``held_since``); a state of
version 2 is taken over with none open yet (``SavingsState.from_dict``)."""

BASELINE_VERSION = 15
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
    that forecast at each recorded plan);
14 = neutral holding: a saving is booked only when it is realized, what one
    house paid ahead of the other is open money until its counterpart is
    used or bought (or the held energy loses its use), and no plan value
    enters the saved figure;
15 = what the uncontrolled car charged beyond the real one stays with the
    car (past a deadline and the unplug) until the real car buys it, instead
    of being booked as a saving when the session ends."""

# Live samples further apart than this are not bridged: the time in between
# is left out of both houses instead of being priced with a stale reading.
_MAX_GAP_S = 120.0

RESET_AFTER_GAP = timedelta(hours=1)
"""After a data gap this long the uncontrolled house restarts level with
reality (nothing is booked for the gap)."""

BATTERIES = "batteries"
"""Component key of the battery part of the saving."""

PV = "pv"
"""Component key of what the measured PV saved, in a comparison house without
PV (``UncontrolledHouse.pv``); otherwise PV is in both houses and saves
nothing against the other."""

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
    """What the uncontrolled car's count (``unc_kwh``) must reach by the
    deadline; it charges nothing while it is at or above it."""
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
    unc_carry_kwh: float = 0.0
    """The same for the uncontrolled car: energy it held beyond the real one
    when the session got its plan, put in front of ``unc_queue``."""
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
WINDOW = "window"
CHARGER_BASELINES = (PLUG_IN, PV_SURPLUS, PV_CAR_FIRST, MIN_PV, START_AT, LAST_MOMENT, WINDOW)
"""Baseline behaviours of a charger (see the module docstring)."""

START_AT_WINDOW = timedelta(hours=8)
"""``start_at``: a car plugged in up to this long after the start time starts
at once (the timer's night is still running); later it waits for the next."""


@dataclass(frozen=True)
class Window:
    """A daily time window in local time (the machine's, like the plan's
    days), from *start_minute* up to *end_minute* (minutes of the day); it
    crosses midnight when the end is before the start."""

    start_minute: int
    end_minute: int

    def contains(self, moment: datetime) -> bool:
        local = moment.astimezone()
        minute = local.hour * 60 + local.minute + (local.second + local.microsecond / 1e6) / 60.0
        if self.start_minute <= self.end_minute:
            return self.start_minute <= minute < self.end_minute
        return minute >= self.start_minute or minute < self.end_minute

    def during(self, end: datetime, hours: float) -> bool:
        """Whether the interval of *hours* that ends at *end* is in the
        window: its middle is (a 5-minute bucket and an hourly plan step
        alike)."""
        return self.contains(end - timedelta(hours=hours / 2.0))


@dataclass(frozen=True)
class ChargerBaseline:
    """What a charger does with a planned car without Nornwatt."""

    profile: str = PV_SURPLUS
    start_minute: int = 22 * 60
    """``start_at``: minute of the local day charging starts."""
    min_kw: float = 0.0
    """``min_pv``: the charger's lowest charging power."""
    end_minute: int = 6 * 60
    """``window``: minute of the local day charging stops (from
    *start_minute*; crosses midnight when it is earlier)."""

    @property
    def window(self) -> Window:
        """``window``: the hours it charges in."""
        return Window(self.start_minute, self.end_minute)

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
    lose_h: float = 0.0
    """Running time the current run still loses to its start (start-up
    loss, ``ThermalModel.start_loss_h``): it runs, but does not act yet."""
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


@dataclass(frozen=True)
class UncontrolledHouse:
    """Which devices the uncontrolled house has (a comparison profile,
    ``core/savings_profiles``).  The real house always has all of them.

    *pv* False: the measured PV is not there, the uncontrolled house's
    household energy is the measured load alone (no production, no feed-in),
    and what the PV was worth there is booked as the ``PV`` component.  An
    interval without a PV reading is a gap for such a house (nothing is
    booked, in neither house), not a guess.

    *absent*: batteries the uncontrolled house does not have: no storage, no
    wear and no open money for them; the real house keeps its ledgers.

    *grid_charge*: batteries on a night timer, each with its window and the
    level (% of capacity, at most its maximum) it charges up to from the
    grid in it, as fast as it takes; it does not discharge in the window.
    Outside it, self-consumption as usual.

    *discharge_window*: batteries that store PV surplus at any time but
    cover the load only in their window (peak hours).

    *device_hours*: threshold devices whose thermostat may run only in
    these hours: outside them it stays off, past its threshold too.

    The mappings are not part of the hash (a house is compared by
    ``core/savings_profiles.Resolved.key``)."""

    pv: bool = True
    absent: frozenset[str] = frozenset()
    grid_charge: Mapping[str, tuple[Window, float]] = field(default_factory=dict, hash=False)
    discharge_window: Mapping[str, Window] = field(default_factory=dict, hash=False)
    device_hours: Mapping[str, Window] = field(default_factory=dict, hash=False)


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
    repaired: int = 0
    """``PROFILE_REPAIR`` the recorded slots went through."""
    rebuilt: dict[str, Any] | None = None
    """The last recomputation of recorded slots: ``from`` / ``to`` (ISO) and
    ``at``, the totals ``before`` and ``after`` (€) and the slot count."""
    ev_carry: dict[str, list[list[float]]] = field(default_factory=dict)
    """Per car: ``[kWh, €]`` the real car charged beyond the uncontrolled one
    in past sessions and that is not matched yet (FIFO)."""
    ev_unc_carry: dict[str, list[list[float]]] = field(default_factory=dict)
    """Per car: ``[kWh, €]`` the uncontrolled car charged beyond the real one
    in past sessions and that is not matched yet (FIFO, € what the
    uncontrolled car paid).  A car carries in one direction at a time."""
    battery_open: dict[str, list[list[float]]] = field(default_factory=dict)
    """Per battery group (``BATTERIES``): ``[kWh, €]`` set aside while the
    held energy moved away from zero, oldest first (FIFO); € real minus
    uncontrolled.  See the module docstring, *Neutral holding*."""
    battery_usable: dict[str, list[float]] = field(default_factory=dict)
    """Per battery group: ``[real, uncontrolled]`` usable kWh (above the
    minimum SoC) the open queue was last brought up to date with."""
    pending: dict[str, list[float]] = field(default_factory=dict)
    """Per component: ``[real, uncontrolled]`` € booked outside a slot (a
    car's charge-ahead cut back, a session that ended between slots), booked
    with the next slot."""
    held_since: dict[str, list[Any]] = field(default_factory=dict)
    """Per ``held`` entry: ``[ISO time, sign]`` since when it holds energy
    in that direction."""

    def to_dict(self) -> dict[str, Any]:
        return {"version": STATE_VERSION, **asdict(self)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SavingsState | None":
        """Restore a saved state; ``None`` for an older format.  A state of
        version 2 (before open money) is taken over with nothing open: the
        batteries' open queue starts at what they hold, at no money."""
        if data.get("version") not in (2, STATE_VERSION):
            return None
        return cls(
            real={k: Ledger(**v) for k, v in (data.get("real") or {}).items()},
            unc={k: Ledger(**v) for k, v in (data.get("unc") or {}).items()},
            last_resync=dict(data.get("last_resync") or {}),
            evs={k: EvSession(**v) for k, v in (data.get("evs") or {}).items()},
            devices={k: DeviceSim(**v) for k, v in (data.get("devices") or {}).items()},
            power={k: PowerChargeMeter.from_dict(v) for k, v in (data.get("power") or {}).items()},
            baseline=int(data.get("baseline") or 0),
            repaired=int(data.get("repaired") or 0),
            rebuilt=data.get("rebuilt"),
            ev_carry={k: [list(q) for q in v] for k, v in (data.get("ev_carry") or {}).items()},
            ev_unc_carry={k: [list(q) for q in v]
                          for k, v in (data.get("ev_unc_carry") or {}).items()},
            battery_open={k: [list(q) for q in v] for k, v in (data.get("battery_open") or {}).items()},
            battery_usable={k: list(v) for k, v in (data.get("battery_usable") or {}).items()},
            pending={k: list(v) for k, v in (data.get("pending") or {}).items()},
            held_since={k: list(v) for k, v in (data.get("held_since") or {}).items()},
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
    the slot, per group, with its open money (``SavingsTracker.held``)."""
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
        house: UncontrolledHouse | None = None,
    ) -> None:
        self._batteries = {sc.device_id: sc for sc in batteries}
        self.house = house or UncontrolledHouse()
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
        for device_id in self.house.absent:
            # A battery this house does not have holds nothing in it.
            self.state.unc.pop(device_id, None)
        self._slot: SavingsSlot | None = None
        self._last_ts: datetime | None = None
        # Import price of recent closed slots (for early-unplug recalculation)
        # and corrections to closed slots waiting to be persisted.
        self._prices: dict[datetime, float] = {}
        self._corrections: list[SlotCorrection] = []
        self.forecast_ev_ahead: dict[str, tuple[float, float]] = {}
        """After ``forecast``: per car ``(kWh, €)`` the real car got beyond
        the uncontrolled one by the end of the steps."""
        self.neutral = True
        """Neutral holding (see the module docstring); off in a forecast,
        whose planned saving is plain accounting."""
        # Last measured value per threshold device (for ``held``).
        self._dev_values: dict[str, float] = {}
        # A forecast: held entries kept as they are (threshold devices, which
        # a forecast does not simulate).
        self._held_fixed: dict[str, dict[str, Any]] = {}
        # Slot the batteries' open queue last grew in (one entry per slot).
        self._open_slot: datetime | None = None

    @property
    def batteries(self) -> list[StorageConstraints]:
        """The battery constraints both houses run on."""
        return list(self._batteries.values())

    def set_batteries(self, batteries: Sequence[StorageConstraints]) -> None:
        """Run both houses on new battery constraints — the learned
        efficiency once it is in use.  The ledgers are kept."""
        self._batteries = {sc.device_id: sc for sc in batteries}

    def set_devices(self, devices: Sequence[ThresholdConstraints]) -> None:
        """Run the threshold devices already tracked on new constraints (the
        learned power while running once in use); their state is kept, and
        slots already booked keep the power they were booked with."""
        for tc in devices:
            if tc.device_id in self._devices:
                self._devices[tc.device_id] = tc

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
        """
        twin = SavingsTracker(
            self.batteries, self._step_minutes,
            state=SavingsState.from_dict(self.state.to_dict()),
            power_charges=self._power, chargers=self._chargers, house=self.house,
        )
        twin.state.devices = {}
        twin._held_fixed = {k: v for k, v in self.held().items() if v["kind"] == "device"}
        twin.regulation_error = "off"
        twin.neutral = False
        twin._max_gap_s = float("inf")
        twin._last_ts = start
        slots: list[SavingsSlot] = []
        for step in steps:
            slots += twin.tick(step)
        if twin._slot is not None and twin._slot.hours > 0:
            slots.append(twin._slot)
        ahead: dict[str, list[float]] = {}
        queues = [(ev.vehicle_id, ev.real_queue, 1.0) for ev in twin.state.evs.values()]
        queues += [(ev.vehicle_id, ev.unc_queue, -1.0) for ev in twin.state.evs.values()]
        queues += [(v, q, 1.0) for v, q in twin.state.ev_carry.items()]
        queues += [(v, q, -1.0) for v, q in twin.state.ev_unc_carry.items()]
        for vehicle_id, queue, sign in queues:
            if vehicle_id is None:
                continue
            acc = ahead.setdefault(vehicle_id, [0.0, 0.0])
            acc[0] += sign * sum(q[0] for q in queue)
            acc[1] += sign * sum(q[1] for q in queue)
        self.forecast_ev_ahead = {k: (v[0], v[1]) for k, v in ahead.items() if v[0] > 1e-6}
        return slots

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
        room_kwh: float | None = None,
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
        real car can be ahead of the uncontrolled one: more than that has
        lost its use and is booked as a loss, oldest first.  *room_kwh* (wall
        energy from the car's charge level up to full) bounds the same for
        the uncontrolled car: what it holds beyond the real car beyond that
        has lost its use and is booked (what it paid for nothing).  A deadline
        that has passed when a new goal comes marks the session
        (``deadline_passed``).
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
            before = ev.matched_kwh
            carry = self.state.ev_carry.pop(ev.vehicle_id, None) if ev.vehicle_id else None
            if carry:
                kwh = sum(q[0] for q in carry)
                ev.real_queue[:0] = carry
                ev.real_kwh += kwh
                ev.carry_kwh += kwh
            carry = self.state.ev_unc_carry.pop(ev.vehicle_id, None) if ev.vehicle_id else None
            if carry:
                kwh = sum(q[0] for q in carry)
                ev.unc_queue[:0] = carry
                ev.unc_kwh += kwh
                ev.unc_carry_kwh += kwh
            matched = ev.matched_kwh - before
            if matched > 1e-12:
                # What one car carried in meets what the other got this session.
                r = _release(ev.real_queue, matched)
                self._book(device_id, r, _release(ev.unc_queue, matched), car=True)
            behind = ev.unc_kwh - ev.real_kwh
            if room_kwh is not None and behind > max(0.0, room_kwh) + 1e-9:
                excess = min(behind - max(0.0, room_kwh), sum(q[0] for q in ev.unc_queue))
                # More than the car could take: the uncontrolled car paid for nothing.
                self._book(device_id, 0.0, _release(ev.unc_queue, excess), car=True)
                ev.unc_kwh -= excess
                ev.unc_carry_kwh = max(0.0, ev.unc_carry_kwh - excess)
            ahead = ev.real_kwh - ev.unc_kwh
            if held_kwh is not None and ahead > max(0.0, held_kwh) + 1e-9:
                excess = min(ahead - max(0.0, held_kwh), sum(q[0] for q in ev.real_queue))
                # The energy is gone: what it cost is booked, a loss.
                self._book(device_id, _release(ev.real_queue, excess), 0.0, car=True)
                ev.real_kwh -= excess
                ev.carry_kwh = max(0.0, ev.carry_kwh - excess)
            # From the real car's count, not the uncontrolled one's: what that
            # car holds beyond it (also after a restart level) counts toward it.
            ev.need_kwh = max(0.0, ev.real_kwh + remaining_kwh)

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

    def held(self) -> dict[str, dict[str, Any]]:
        """What the real house holds beyond the uncontrolled one right now,
        per group: ``batteries`` (together), each car (by vehicle id, a guest
        by charger id) and each threshold device (by device id)::

            {"kind": "batteries" | "car" | "device",
             "kwh":   energy held beyond the uncontrolled house (− = behind),
             "cost_eur": what that energy cost, real minus uncontrolled,
             "open_eur": the cost difference set aside for it and not booked
                         yet, real minus uncontrolled (> 0: the real house
                         paid in advance),
             "since": ISO time it holds energy in this direction (None: nothing),
             # cars: "vehicle_id", "charger_id" (None between sessions)
             # devices: "delta", measured − simulated value (device unit)}

        See the module docstring, *Neutral holding*."""
        out: dict[str, dict[str, Any]] = {}
        since = self.state.held_since

        def entry(key: str, kind: str, kwh: float, cost: float, open_eur: float,
                  **extra: Any) -> dict[str, Any]:
            mark = since.get(key)
            return {"kind": kind, "kwh": round(kwh, 5), "cost_eur": round(cost, 5),
                    "open_eur": round(open_eur, 5), "since": mark[0] if mark else None, **extra}

        # Batteries: usable energy above the minimum SoC, at its ledger cost
        # (only those the uncontrolled house has: what a battery it does not
        # have saves is realized when the real one uses the energy).
        if any(d not in self.house.absent for d in self._batteries) and self.state.real:
            kwh = cost = 0.0
            for device_id, sc in self._batteries.items():
                real, unc = self.state.real.get(device_id), self.state.unc.get(device_id)
                if real is None or unc is None:
                    continue
                floor = _floor(sc)
                for led, sign in ((real, 1.0), (unc, -1.0)):
                    usable = max(0.0, led.stored_kwh - floor)
                    kwh += sign * usable
                    cost += sign * usable * led.cost_per_kwh
            open_eur = sum(q[1] for q in self.state.battery_open.get(BATTERIES, []))
            out[BATTERIES] = entry(BATTERIES, "batteries", kwh, cost, open_eur)

        # Cars: the open sessions' unmatched energy and what each car carries.
        cars: dict[str, list[Any]] = {}
        for charger_id, ev in self.state.evs.items():
            key = ev.vehicle_id or charger_id
            acc = cars.setdefault(key, [0.0, 0.0, ev.vehicle_id, charger_id])
            acc[0] += sum(q[0] for q in ev.real_queue) - sum(q[0] for q in ev.unc_queue)
            acc[1] += sum(q[1] for q in ev.real_queue) - sum(q[1] for q in ev.unc_queue)
        for carries, sign in ((self.state.ev_carry, 1.0), (self.state.ev_unc_carry, -1.0)):
            for vehicle_id, queue in carries.items():
                acc = cars.setdefault(vehicle_id, [0.0, 0.0, vehicle_id, None])
                acc[0] += sign * sum(q[0] for q in queue)
                acc[1] += sign * sum(q[1] for q in queue)
        for key, (kwh, cost, vehicle_id, charger_id) in cars.items():
            if abs(kwh) < 1e-6 and abs(cost) < 1e-6:
                continue
            out[key] = entry(key, "car", kwh, cost, cost,
                             vehicle_id=vehicle_id, charger_id=charger_id)

        # Threshold devices: the value difference as the energy to catch up,
        # at what the house that is ahead paid for those kWh: the unmatched
        # energy in its queue, which ``_trim_devices`` keeps to the head start.
        for device_id in self._devices:
            kwh, delta = self._device_head_start(device_id)
            if kwh is None:
                continue
            sim = self.state.devices[device_id]
            paid = sum(q[1] for q in sim.real_queue) - sum(q[1] for q in sim.unc_queue)
            out[device_id] = entry(device_id, "device", kwh, paid, paid, delta=round(delta, 4))
        out.update(self._held_fixed)
        return out

    def _device_head_start(self, device_id: str) -> tuple[float | None, float]:
        """Of a threshold device: the energy its thermostat needs to catch
        up (kWh, > 0 where the real house is ahead) and the value difference
        (measured − simulated); ``(None, 0)`` without both values."""
        tc = self._devices[device_id]
        sim = self.state.devices.get(device_id)
        real_value = self._dev_values.get(device_id)
        if sim is None or sim.value is None or real_value is None:
            return None, 0.0
        model, _ambient = self._thermal[device_id]
        gain = model.gains.get(device_mode(tc), 0.0)
        delta = real_value - sim.value
        return (delta / gain * tc.rated_power_kw if abs(gain) > 1e-9 else 0.0), delta

    def open_eur(self) -> float:
        """All open money (€, real minus uncontrolled): what ``held`` sets
        aside over every group."""
        return sum(float(e.get("open_eur") or 0.0) for e in self.held().values())

    def position(self) -> float:
        """What the real house holds beyond the uncontrolled one, at what it
        cost (€), as the accounting carries it: the batteries' ledgers
        without their wear (which is no purchase) and their open money, the
        cars' unmatched energy and what they carry, the threshold devices'
        unmatched energy, and what was matched or released but is booked
        with the next slot.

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
        for queue in self.state.ev_unc_carry.values():
            total -= sum(q[1] for q in queue)
        for sim in self.state.devices.values():
            total += sum(q[1] for q in sim.real_queue) - sum(q[1] for q in sim.unc_queue)
            total += sim.pending_eur[0] - sim.pending_eur[1]
        for queue in self.state.battery_open.values():
            total += sum(q[1] for q in queue)
        for real_eur, unc_eur in self.state.pending.values():
            total += real_eur - unc_eur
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
        usable0 = self._usable_before()
        previous, self._last_ts = self._last_ts, sample.timestamp
        gap_s = (sample.timestamp - previous).total_seconds() if previous else None
        # A house without PV needs the PV reading to know the load.
        no_pv_reading = not self.house.pv and sample.pv_kw is None
        if previous is None or gap_s <= 0 or gap_s > self._max_gap_s or no_pv_reading:
            if previous is not None and gap_s > RESET_AFTER_GAP.total_seconds():
                self._reset(sample)
            self._sync_real(sample)
            # Nothing is booked for a gap, but what the batteries' held energy
            # lost there (a restart level with reality) loses its open money.
            self._book_battery_hold(None, usable0, 0.0)
            return self._roll(sample.timestamp)

        if self._slot is None:
            self._slot = SavingsSlot(start=slot_start(previous, self._step_minutes))
        hours = gap_s / 3600.0
        slot = self._slot
        for key, (real_eur, unc_eur, car) in self.state.pending.items():
            self._book_slot(slot, key, real_eur, unc_eur, car=bool(car))
        self.state.pending.clear()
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
        # Without PV its household energy is the load alone: the measured
        # (net) household plus what the PV produced.
        pv_kwh = 0.0 if self.house.pv else max(0.0, sample.pv_kw or 0.0) * hours
        u_household = household if self.house.pv else max(0.0, household + pv_kwh)
        self._update_sessions(sample, previous)
        u_dev = self._step_devices(sample, previous, hours)
        u_charge, u_discharge, u_ev, u_churn, u_topup, u_spent = self._simulate(
            sample, u_household, forced, hours, extra_load=sum(u_dev.values()),
            mirrored=mirrored,
        )
        unc = _house_costs(
            u_household, secondary, *prices, self._batteries, self.state.unc,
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
        battery_diff = unc.cost - real.cost
        if pv_kwh > 0:
            # What the PV is worth to the uncontrolled house as it ran: its
            # bill with the PV production against its bill without.  The rest
            # of the difference is what the batteries and control add.
            pv_value = (settle(unc.net_kwh, secondary, *prices)
                        - settle(unc.net_kwh - pv_kwh, secondary, *prices))
            slot.add_component(PV, pv_value)
            battery_diff -= pv_value
        slot.add_component(BATTERIES, battery_diff)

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
        self._book_battery_hold(slot, usable0, battery_diff)
        slot.real_stored = {d: led.stored_kwh for d, led in self.state.real.items()}
        slot.uncontrolled_stored = {d: led.stored_kwh for d, led in self.state.unc.items()}
        slot.real_stored_value = {d: led.value_eur for d, led in self.state.real.items()}
        slot.uncontrolled_stored_value = {d: led.value_eur for d, led in self.state.unc.items()}
        slot.real_stored_wear = {d: led.wear_eur for d, led in self.state.real.items()}
        slot.uncontrolled_stored_wear = {d: led.wear_eur for d, led in self.state.unc.items()}
        for device_id, live in sample.devices.items():
            if live.value is not None:
                self._dev_values[device_id] = live.value
        if self.neutral:
            self._trim_devices(slot)
        slot.held = self._mark_since(self.held(), sample.timestamp)
        slot.position = self.position()
        return self._roll(sample.timestamp)

    # -- helpers ------------------------------------------------------------

    def _book_slot(
        self, slot: SavingsSlot, key: str, real_eur: float, unc_eur: float, car: bool = False,
    ) -> None:
        """Book *real_eur* / *unc_eur* of component *key* into *slot*."""
        slot.real_cost += real_eur
        slot.uncontrolled_cost += unc_eur
        slot.add_component(key, unc_eur - real_eur)
        if car:
            slot.ev_saving += unc_eur - real_eur

    def _book(self, key: str, real_eur: float, unc_eur: float, car: bool = False) -> None:
        """Book € of component *key* outside the course of a tick: into the
        open slot, else with the next one (``SavingsState.pending``)."""
        if abs(real_eur) < 1e-12 and abs(unc_eur) < 1e-12:
            return
        if self._slot is not None:
            self._book_slot(self._slot, key, real_eur, unc_eur, car)
            return
        acc = self.state.pending.setdefault(key, [0.0, 0.0, 0.0])
        acc[0] += real_eur
        acc[1] += unc_eur
        acc[2] = 1.0 if car else acc[2]

    def _usable(self) -> list[float]:
        """``[real, uncontrolled]`` usable kWh (above the minimum SoC) of all
        batteries."""
        out = [0.0, 0.0]
        for device_id, sc in self._batteries.items():
            real, unc = self.state.real.get(device_id), self.state.unc.get(device_id)
            if real is None or unc is None:
                continue
            out[0] += max(0.0, real.stored_kwh - _floor(sc))
            out[1] += max(0.0, unc.stored_kwh - _floor(sc))
        return out

    def _usable_before(self) -> list[float]:
        """The usable kWh of the batteries now, with the open queue brought
        up to date with what changed since the last tick outside any interval
        (a battery seen for the first time, a minimum SoC changed, a state
        set from outside): a change without a slot difference."""
        now = self._usable()
        seen = self.state.battery_usable.get(BATTERIES)
        if seen is None or max(abs(a - b) for a, b in zip(seen, now)) > 1e-9:
            self._book_battery_hold(None, seen if seen is not None else now, 0.0)
        return now

    def _book_battery_hold(
        self, slot: SavingsSlot | None, before: Sequence[float], diff: float,
    ) -> None:
        """Bring the batteries' open money up to date with their held energy
        after an interval whose battery difference (uncontrolled minus real
        cost, booked into *slot*) was *diff*; *before*: ``[real,
        uncontrolled]`` usable kWh before it (``_usable``).

        While the held energy (real minus uncontrolled) moves away from zero,
        the share of *diff* that belongs to the kWh that moved it is set
        aside: the growth against all the energy the houses moved, where
        what both used or stored alike is a pair completed at once.  While it
        moves back, the oldest open entries are released (FIFO) and booked.
        Changes outside an interval (*slot* None: a restart after a gap)
        only release."""
        after = self._usable()
        self.state.battery_usable[BATTERIES] = list(after)
        if not self.neutral or not self._batteries:
            return
        queue = self.state.battery_open.setdefault(BATTERIES, [])
        h0, h1 = before[0] - before[1], after[0] - after[1]
        d_real, d_unc = after[0] - before[0], after[1] - before[1]
        common = min(abs(d_real), abs(d_unc)) if d_real * d_unc > 0 else 0.0
        if h0 * h1 < 0:
            shrink, grow = abs(h0), abs(h1)
        elif abs(h1) <= abs(h0):
            shrink, grow = abs(h0) - abs(h1), 0.0
        else:
            shrink, grow = 0.0, abs(h1) - abs(h0)
        released = _release(queue, shrink) if shrink > 1e-12 else 0.0
        if h0 * h1 < 0 or abs(h1) < HELD_EMPTY_KWH:
            released += sum(q[1] for q in queue)    # gone: nothing stays open
            queue.clear()
        set_aside = 0.0
        if grow > 1e-12 and abs(h1) >= HELD_EMPTY_KWH:
            set_aside = -diff * grow / (grow + shrink + common) if slot is not None else 0.0
            if queue and slot is not None and self._open_slot == slot.start:
                queue[-1][0] += grow
                queue[-1][1] += set_aside
            else:
                queue.append([grow, set_aside])
            self._open_slot = slot.start if slot is not None else None
        # What the queue holds follows the held energy (a state that had no
        # queue yet, a minimum SoC changed in between).
        missing = abs(h1) - sum(q[0] for q in queue)
        if missing > 1e-6 and abs(h1) >= HELD_EMPTY_KWH:
            queue.append([missing, 0.0])
        elif missing < -1e-6:
            released += _release(queue, -missing)
        if abs(set_aside) < 1e-12 and abs(released) < 1e-12:
            return
        # The house that paid in advance carries what is set aside (its cost
        # waits) and what is released (its cost is booked now).
        real_eur = -max(set_aside, 0.0) + max(released, 0.0)
        unc_eur = min(set_aside, 0.0) - min(released, 0.0)
        if slot is not None:
            self._book_slot(slot, BATTERIES, real_eur, unc_eur)
        else:
            self._book(BATTERIES, real_eur, unc_eur)

    def _trim_devices(self, slot: SavingsSlot) -> None:
        """Keep each threshold device's unmatched energy to its head start
        (``_device_head_start``): the energy beyond it has no counterpart (the
        house that ran earlier lost more heat) and is booked now, oldest
        first."""
        for device_id in self._devices:
            kwh, _delta = self._device_head_start(device_id)
            sim = self.state.devices.get(device_id)
            if kwh is None or sim is None:
                continue
            for queue, real_side, keep in ((sim.real_queue, True, max(0.0, kwh)),
                                           (sim.unc_queue, False, max(0.0, -kwh))):
                extra = sum(q[0] for q in queue) - keep
                if extra <= 1e-9:
                    continue
                eur = _release(queue, extra)
                if real_side:
                    sim.real_kwh -= extra
                    self._book_slot(slot, device_id, eur, 0.0)
                else:
                    sim.unc_kwh -= extra
                    self._book_slot(slot, device_id, 0.0, eur)

    def _mark_since(self, held: dict[str, dict[str, Any]], now: datetime) -> dict[str, dict[str, Any]]:
        """Note since when each entry of *held* holds energy (or money) in its
        direction (``SavingsState.held_since``) and return *held* with it."""
        since = self.state.held_since
        for key in [k for k in since if k not in held]:
            del since[key]
        for key, e in held.items():
            kwh, open_eur = float(e["kwh"]), float(e["open_eur"])
            sign = (1 if kwh > 0 else -1) if abs(kwh) >= HELD_EMPTY_KWH else (
                (1 if open_eur > 0 else -1) if abs(open_eur) >= HELD_EMPTY_EUR else 0)
            mark = since.get(key)
            if sign == 0:
                since.pop(key, None)
            elif mark is None or mark[1] != sign:
                since[key] = [now.isoformat(), sign]
            e["since"] = since[key][0] if key in since else None
        return held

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
            if device_id not in self.state.unc and device_id not in self.house.absent:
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
            self._keep_carry(device_id, session, settled)

    def _keep_carry(self, device_id: str, ev: EvSession, settled_kwh: float) -> None:
        """At unplug: what one car got beyond the other stays with the car
        (after *settled_kwh* the early-unplug recalculation matched), the
        real car's in ``ev_carry``, the uncontrolled car's in
        ``ev_unc_carry``; whatever else is left is booked
        (``_drop_session_queues``)."""
        if settled_kwh > 0:
            _release(ev.real_queue, settled_kwh)
        if ev.vehicle_id is not None:
            for queue, carries in ((ev.real_queue, self.state.ev_carry),
                                   (ev.unc_queue, self.state.ev_unc_carry)):
                kwh = sum(q[0] for q in queue)
                if kwh > 0.01:
                    # One entry per session: the kWh at their average cost.
                    carries.setdefault(ev.vehicle_id, []).append([kwh, sum(q[1] for q in queue)])
                    queue.clear()
            self._match_carries(device_id, ev.vehicle_id)
        self._drop_session_queues(device_id, ev)

    def _match_carries(self, device_id: str, vehicle_id: str) -> None:
        """A car carries in one direction only: what the real car and the
        uncontrolled one both carry is a matched pair, booked now."""
        real = self.state.ev_carry.get(vehicle_id)
        unc = self.state.ev_unc_carry.get(vehicle_id)
        if not real or not unc:
            return
        kwh = min(sum(q[0] for q in real), sum(q[0] for q in unc))
        self._book(device_id, _release(real, kwh), _release(unc, kwh), car=True)
        for carries in (self.state.ev_carry, self.state.ev_unc_carry):
            if not carries.get(vehicle_id) or sum(q[0] for q in carries[vehicle_id]) <= 1e-9:
                carries.pop(vehicle_id, None)

    def _drop_session_queues(self, device_id: str, ev: EvSession) -> None:
        """What a session's queues still hold has lost its counterpart (a
        guest's energy ahead in either car, a restart level with reality):
        its open money is booked now (with neutral holding)."""
        real_eur, unc_eur = sum(q[1] for q in ev.real_queue), sum(q[1] for q in ev.unc_queue)
        ev.real_queue.clear()
        ev.unc_queue.clear()
        if self.neutral:
            self._book(device_id, real_eur, unc_eur, car=True)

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
        if not self.house.pv:
            surplus = 0.0
        elif sample.pv_kw is not None:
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
            need = ev.need_kwh if ev.mode == "deadline" else (
                ev.real_kwh - ev.carry_kwh + ev.unc_carry_kwh + max(0.0, live.power_kw * hours)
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
                ) or (profile == WINDOW and base.window.during(end, hours)):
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

        # A battery on a night timer charges in its window as fast as it
        # takes, from the grid what the surplus did not give, up to its level.
        # The other batteries do not discharge for it (``from_grid`` is left
        # out of the deficit below).
        from_grid = 0.0
        timed = set()
        for device_id, (window, level_pct) in self.house.grid_charge.items():
            if device_id not in led or device_id in mirrored or not window.during(end, hours):
                continue
            timed.add(device_id)
            sc = self._batteries[device_id]
            level = sc.capacity_kwh * min(level_pct, sc.max_soc_pct) / 100.0
            to_level = sc.ac_for_stored_kwh(level - led[device_id].stored_kwh, hours)
            take = min(max(0.0, to_level - charge.get(device_id, 0.0)),
                       charge_headroom(device_id), room(device_id))
            if take > 1e-12:
                charge[device_id] = charge.get(device_id, 0.0) + take
                from_grid += take

        # … then the other cars.
        for device_id, ev in self.state.evs.items():
            car(device_id, ev, pv_before_batteries=False)

        # Deficit of the zone (household + cars): batteries discharge.  One
        # regulating on the grid connection point also covers what the
        # separately billed loads still draw there.
        zone = (household + extra_load + sum(charge.values()) + sum(ev_kwh.values())
                - mirrored_out)
        deficit = max(0.0, zone - from_grid)
        behind = max(0.0, secondary_kwh - max(0.0, -zone))
        for device_id, sc in self._batteries.items():
            if device_id not in led or device_id in mirrored or charge.get(device_id, 0.0) > 0:
                continue
            if device_id in timed:
                continue   # in its charging window: it does not discharge
            peak = self.house.discharge_window.get(device_id)
            if peak is not None and not peak.during(end, hours):
                continue   # it covers the load only in its peak hours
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
        simulate = self._devices
        if sample.uncontrolled_devices is not None:
            # A replay: what each uncontrolled thermostat did is recorded.  A
            # thermostat in allowed hours without a record of its own (the
            # record is of another profile's thermostat) is simulated.
            for device_id, rec in sample.uncontrolled_devices.items():
                if device_id not in self._devices:
                    continue
                sim = self.state.devices.setdefault(device_id, DeviceSim())
                if rec.value is not None:
                    sim.value = rec.value
                used[device_id] = max(0.0, rec.power_kw or 0.0) * hours
            simulate = {d: tc for d, tc in self._devices.items()
                        if d in self.house.device_hours and d not in sample.uncontrolled_devices}
        for device_id, tc in simulate.items():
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
            hours_of = self.house.device_hours.get(device_id)
            if hours_of is not None and not hours_of.during(sample.timestamp, hours):
                want = False   # outside its allowed hours the timer cuts it off
            if want != sim.running:
                sim.running = want
                sim.since = previous.isoformat()
                # A start pays the device's start-up loss, as the real one does.
                sim.lose_h = model.start_loss_h(mode) if want else 0.0
            acting = 0.0
            if sim.running and hours > 0:
                lost = min(sim.lose_h, hours)
                sim.lose_h -= lost
                acting = (hours - lost) / hours
            sim.value += hours * model.rate(sim.value, ambient, {mode: acting})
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
            sim.lose_h = 0.0
            if running and tc is not None:
                sim.lose_h = self._thermal[device_id][0].start_loss_h(device_mode(tc))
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
        for device_id, ev in self.state.evs.items():
            ev.unc_kwh = ev.real_kwh
            ev.carry_kwh = ev.unc_carry_kwh = 0.0
            self._drop_session_queues(device_id, ev)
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


HELD_EMPTY_KWH = 1e-3
HELD_EMPTY_EUR = 5e-3
"""Below these (kWh, and € open) a ``held`` entry holds nothing."""

KINDS = ("batteries", "car", "device")
"""Kinds of ``held`` entries, one held-for-later lane each."""


def _group_of(key: str, entry: Mapping[str, Any]) -> str:
    """The savings group of a ``held`` entry: its ``group`` (a car by its
    charger, set by the server), else its key."""
    return str(entry.get("group") or key)


def open_by_group(
    held: Mapping[str, Mapping[str, Any]] | None, groups: AbstractSet[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """What waits at the end of a slot, per savings group (of *groups* when
    given) from its ``held``::

        {group: {"kind", "eur": open money, "kwh", "cost_eur",
                 "delta": device unit or None, "since": ISO or None,
                 "entries": {key: same, for one car or device}}}

    A slot recorded before open money was (``held`` None or entries without
    ``open_eur``) has none open."""
    out: dict[str, dict[str, Any]] = {}
    for key, e in (held or {}).items():
        gid = _group_of(key, e)
        if groups is not None and gid not in groups:
            continue
        one = {"kind": e.get("kind"), "eur": float(e.get("open_eur") or 0.0),
               "kwh": float(e.get("kwh") or 0.0), "cost_eur": float(e.get("cost_eur") or 0.0),
               "delta": e.get("delta"), "since": e.get("since")}
        g = out.setdefault(gid, {**one, "eur": 0.0, "kwh": 0.0, "cost_eur": 0.0, "delta": None,
                                 "since": None, "entries": {}})
        g["entries"][key] = one
        for field_ in ("eur", "kwh", "cost_eur"):
            g[field_] += one[field_]
        if one["delta"] is not None:
            g["delta"] = (g["delta"] or 0.0) + float(one["delta"])
        if one["since"] and (g["since"] is None or one["since"] < g["since"]):
            g["since"] = one["since"]
    return out


def open_by_kind(
    held: Mapping[str, Mapping[str, Any]] | None, groups: AbstractSet[str] | None = None,
) -> dict[str, float]:
    """Open money (€) per kind (``KINDS``) at the end of a slot."""
    out = dict.fromkeys(KINDS, 0.0)
    for g in open_by_group(held, groups).values():
        if g["kind"] in out:
            out[g["kind"]] += g["eur"]
    return out


def open_total(
    held: Mapping[str, Mapping[str, Any]] | None, groups: AbstractSet[str] | None = None,
) -> float:
    """All open money (€) at the end of a slot, of *groups* when given."""
    return sum(g["eur"] for g in open_by_group(held, groups).values())


def _booked(row: Mapping[str, Any], groups: AbstractSet[str] | None) -> float:
    """The settled saving of a slot row, of *groups* when given."""
    if groups is None:
        return float(row.get("saving", row["uncontrolled_cost"] - row["real_cost"]))
    return sum(v for k, v in (row.get("components") or {}).items() if k in groups)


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
    """The **saved** figure of the window from *start* on, slot by slot:
    the settled saving booked in each slot (neutral holding: completed pairs
    only, see the module docstring), and what is open at its end.

    *rows*: savings slots oldest first (``query_savings_slots``, wear added),
    each with ``slot_start``, ``saving``, ``components`` and ``held``.
    *groups*: only these groups (component keys, ``held`` entries by their
    ``group``)::

        {"saved": €, "open_start": €, "open_end": €,
         "points": [{"start", "end", "booked", "saved", "open"}],
         "days": [{"date", "saved", "open_end"}]}          # local days
    """
    step = timedelta(minutes=step_minutes)
    open_start = 0.0
    points: list[dict[str, Any]] = []
    saved = 0.0
    for row in rows:
        if row["slot_start"] < start:
            open_start = open_total(row.get("held"), groups)
            continue
        booked = _booked(row, groups)
        saved += booked
        points.append({"start": row["slot_start"], "end": row["slot_start"] + step,
                       "booked": booked, "saved": saved,
                       "open": open_total(row.get("held"), groups)})
    days: dict[str, dict[str, Any]] = {}
    for p in points:
        key = p["start"].astimezone().date().isoformat()
        day = days.setdefault(key, {"date": key, "saved": 0.0, "open_end": 0.0})
        day["saved"] += p["booked"]
        day["open_end"] = p["open"]
    return {
        "saved": saved,
        "open_start": open_start,
        "open_end": points[-1]["open"] if points else open_start,
        "points": points,
        "days": list(days.values()),
    }


SAVED_WINDOWS = (1, 3, 7)
"""The windows of local days the saved figure is given for (today, 3, 7)."""


def saved_figures(
    rows: Sequence[Mapping[str, Any]],
    now: datetime,
    ids: Sequence[str],
    step_minutes: int = 15,
    groups: AbstractSet[str] | None = None,
    windows: Sequence[int] = SAVED_WINDOWS,
) -> list[dict[str, Any]]:
    """The saved figure of each window of local days (*windows*: today, the
    last 3, the last 7), for all groups or *groups*; *ids*: the groups to
    give ``by_group`` for (with ``power_charges`` and any component the
    window books).  The one place the figures are summed::

        {"days", "start", "saved": settled €,
         "open": € open now, "open_by_kind": {kind: €},
         "held_by_group": {group: open_by_group entry},
         "by_group": {group: settled €}}

    ``saved`` is the sum of ``by_group``; the open money is not part of it
    (shown next to it, never added)."""
    held = rows[-1].get("held") if rows else None
    held_now = open_by_group(held, groups)
    out = []
    for days in windows:
        start = window_start(days, now)
        seen = {k for r in rows if r["slot_start"] >= start for k in (r.get("components") or {})}
        names = sorted(set(ids) | (seen if groups is None else seen & set(groups)))
        by_group = {gid: saved_series(rows, start, step_minutes, {gid})["saved"] for gid in names}
        out.append({
            "days": days, "start": start.isoformat(),
            "saved": saved_series(rows, start, step_minutes, groups)["saved"],
            "open": sum(g["eur"] for g in held_now.values()),
            "open_by_kind": open_by_kind(held, groups),
            "held_by_group": {gid: {k: v for k, v in g.items() if k != "entries"}
                              for gid, g in held_now.items()},
            "by_group": by_group,
        })
    return out


def saved_days(
    rows: Sequence[Mapping[str, Any]],
    start: datetime,
    ids: Sequence[str],
    step_minutes: int = 15,
) -> dict[str, dict[str, Any]]:
    """Per local day (ISO date) from *start* on: the settled saving and the
    open money at its end, in total and per group of *ids*::

        {date: {"saved", "open", "components": {group: {"saved", "open"}}}}
    """
    out: dict[str, dict[str, Any]] = {}
    for d in saved_series(rows, start, step_minutes)["days"]:
        out[d["date"]] = {"saved": d["saved"], "open": d["open_end"], "components": {}}
    for gid in ids:
        for d in saved_series(rows, start, step_minutes, {gid})["days"]:
            out[d["date"]]["components"][gid] = {"saved": d["saved"], "open": d["open_end"]}
    return out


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
