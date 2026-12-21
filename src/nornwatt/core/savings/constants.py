"""Versions, limits and group names of the savings accounting."""

from __future__ import annotations

from datetime import timedelta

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
MAX_GAP_S = 120.0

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
