"""Units, penalties and tolerances of the model.

The amounts (€) are calibrated in euros; a plan in another currency multiplies
them by its money scale (``core/money_scale``), which is exactly 1.0 for the
euro.
"""

from __future__ import annotations

from ...core.money_scale import EUR_REFERENCE_PRICE

# Default electricity price used when no tariff or forecast is available.
_DEFAULT_PRICE_EUR_KWH = EUR_REFERENCE_PRICE

# Internal LP unit scale: all energy variables are in Wh, not kWh.
# Prices are divided by this factor (€/kWh → €/Wh); energies are multiplied
# by it (kWh → Wh) at the _build_model boundary and divided back in the
# extract functions. Using Wh lets whole-watt power values produce exact
# integer energy coefficients, improving LP numerical conditioning.
_WH = 1000.0

# Premium on a battery's self-consumption taken from the grid (€/Wh, on top
# of the import price) — see the SoC dynamics in _build_model.
_SELF_GRID_PREMIUM = 0.25 / _WH

# Cost of importing beyond the grid connection limit (€/kWh).  A
# lexicographic priority far above any energy price: flexible loads are
# always planned below the limit; only a forecast inflexible load above it
# is allowed through (instead of making the model infeasible).
_GRID_LIMIT_PENALTY_EUR_PER_KWH = 10.0


# The solver's absolute gap floor (€): it stops once the plan is provably
# within this much of the best one, however small the relative gap that
# ``precision`` asks for (except at precision 1.0).  Forecast errors are
# far larger; proving the last cents took most of the solve time (#72).
_GAP_ABS_EUR = 0.01

# Rounds of re-solving where a relaxed battery direction charged and
# discharged in the same step (see _build_model, relax_direction).
_MAX_REPAIR_ROUNDS = 2

# A solve that stopped at its time limit before it found any plan is tried
# once more with every car's goal (``MilpHigsOptimizer._solve``): first with
# the cars' on/off decisions relaxed, then the full model from that plan.
# The relaxed solve gets the configured time limit, the full model what is
# left of it but at least this much (s), so the start is taken and checked:
# the plan takes at most twice the limit and this.
_RETRY_MIN_S = 1.5

# Energy (Wh) below which a battery step counts as not charging / not
# discharging when checking the relaxed direction.
_DIRECTION_EPS_WH = 0.5


# The re-solve of the on/off steps of devices with a start-up loss
# (``_refine_starts``): its absolute gap (€; a start loses 0.1–1 ct, so the
# gap is far below one, and proving more takes the solver much longer) and
# time limit (s).
_STARTS_GAP_ABS_EUR = 5e-5
_STARTS_TIME_LIMIT_S = 5.0
# Tie-break per start (€): far below a start's real cost, above the gap of
# the re-solve.
_START_TIEBREAK_EUR = 1e-4


#: What a kWh short of a target (the next one or a later one), or a kWh a
#: trip needs that the car does not have, costs the plan (€/kWh): above
#: every tariff, so the plan charges for it whenever it can.
_EV_TARGET_MISS_EUR_PER_KWH = 5.0
#: The same for the reserve a car should come home with: below a target's.
_EV_RESERVE_MISS_EUR_PER_KWH = 1.0
#: What a kWh of a minimum charging step that the car does not take (it
#: stops at its limit, see ``ev_stop``) costs beyond the import price: a
#: little, so real charging always comes first.
_EV_STOP_EUR_PER_KWH = 0.01
