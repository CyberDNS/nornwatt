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
the next days, ``core/ev/driving_habits``) outlives the session: at unplug it is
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
  leaves there while a battery regulates is measured (``core/learning/regulation``:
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
times), on the device's thermal model (``core/learning/thermal_model``, learned or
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
  nothing aside (charging books nothing, its cost goes into the ledger): its
  result is booked when the energy is used.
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

What is shown as **held for later** follows one rule for every group
(``held_money``, summed by ``reporting.open_by_group``): what one house has
already paid for the energy it still holds beyond the other house, real
minus uncontrolled (below zero: the uncontrolled house paid first).  For a
car or a device that is its open money.  For the batteries it is the cost of
the usable energy the real batteries hold beyond the uncontrolled ones, at
the ledgers' average cost without wear (no money paid), plus the money set
aside: a night charge shows up at what it cost, and where the uncontrolled
battery covered the load while the real house bought from the grid, the real
house paid that grid price for the kWh it still holds.  It is a figure to
show, not to book: the money set aside (``open_eur``) keeps its own meaning
for booking, the bridge and a rebuild.  Over any span of slots, saved plus
the change of what is held is what the two houses paid differently (wear
aside), as long as no battery energy below the minimum SoC changes hands
(that is in the bridge's position only).

Comparison profiles
-------------------
The uncontrolled house need not have every device (``UncontrolledHouse``,
one per comparison profile, ``core/savings/profiles``): without PV its load
is the measured load alone and what the PV is worth to it (its bill with the
PV against without, on the flows it had) is the ``PV`` component, so it does
not end up in the batteries' figure; a battery it does not have stores
nothing there (no wear, no open money), and what the real one saves is booked
when its energy is used; until then the real battery's usable energy is held
for later at its cost.  Each profile runs its own tracker on the same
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

from .baselines import (
    CHARGER_BASELINES,
    LAST_MOMENT,
    MIN_PV,
    PLUG_IN,
    PV_CAR_FIRST,
    PV_SURPLUS,
    START_AT,
    START_AT_WINDOW,
    WINDOW,
    ChargerBaseline,
    Window,
)
from .constants import (
    BASELINE_VERSION,
    BATTERIES,
    DRIFT_BAND_PCT,
    LIMIT_BAND_PCT,
    MAX_GAP_S,
    PROFILE_REPAIR,
    PV,
    RESET_AFTER_GAP,
    STATE_VERSION,
)
from .ledger import (
    EvSession,
    Ledger,
    settle,
    slot_start,
)
from .reporting import (
    HELD_EMPTY_EUR,
    HELD_EMPTY_KWH,
    KINDS,
    MEASURED,
    MEASURING,
    MEASURING_FOR,
    NOT_MEASURED,
    SAVED_WINDOWS,
    day_ahead_window_end,
    held_eur,
    held_money,
    mean_price,
    measurement,
    open_by_group,
    open_by_kind,
    open_total,
    planned_saving,
    saved_curve,
    saved_days,
    saved_figures,
    saved_series,
    saved_share,
    window_start,
)
from .samples import (
    DeviceLive,
    EvLive,
    LiveSample,
    SavingsSlot,
    SlotCorrection,
)
from .state import (
    DeviceSim,
    SavingsState,
    UncontrolledHouse,
)
from .tracker import (
    SavingsTracker,
)

__all__ = [
    "BASELINE_VERSION",
    "BATTERIES",
    "CHARGER_BASELINES",
    "ChargerBaseline",
    "DRIFT_BAND_PCT",
    "DeviceLive",
    "DeviceSim",
    "EvLive",
    "EvSession",
    "HELD_EMPTY_EUR",
    "HELD_EMPTY_KWH",
    "held_eur",
    "held_money",
    "KINDS",
    "LAST_MOMENT",
    "LIMIT_BAND_PCT",
    "Ledger",
    "LiveSample",
    "MAX_GAP_S",
    "MIN_PV",
    "PLUG_IN",
    "PROFILE_REPAIR",
    "PV",
    "PV_CAR_FIRST",
    "PV_SURPLUS",
    "RESET_AFTER_GAP",
    "SAVED_WINDOWS",
    "START_AT",
    "START_AT_WINDOW",
    "STATE_VERSION",
    "SavingsSlot",
    "SavingsState",
    "SavingsTracker",
    "SlotCorrection",
    "UncontrolledHouse",
    "WINDOW",
    "Window",
    "day_ahead_window_end",
    "MEASURED",
    "MEASURING",
    "MEASURING_FOR",
    "NOT_MEASURED",
    "mean_price",
    "measurement",
    "open_by_group",
    "open_by_kind",
    "open_total",
    "planned_saving",
    "saved_curve",
    "saved_days",
    "saved_figures",
    "saved_series",
    "saved_share",
    "settle",
    "slot_start",
    "window_start",
]
