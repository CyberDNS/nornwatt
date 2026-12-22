"""Why a battery charges, discharges or holds in a slot."""

from __future__ import annotations

from datetime import timedelta

import pulp

from ...core import money
from .explain_common import (
    _EPS_DUAL,
    _EPS_WH,
    _WH,
    ExplainInputs,
    PlanExplanation,
    SlotReason,
    _eur,
    _price,
    _when,
)

#: Readable names of the binding-constraint codes.
CONSTRAINT_LABELS: dict[str, str] = {
    "min_soc": "minimum state of charge",
    "max_soc": "maximum state of charge",
    "max_charge_power": "maximum charge power",
    "max_discharge_power": "maximum discharge power",
    "no_grid_charge": "charging from PV only",
    "house_load": "house load (feed-in pays too little)",
    "conversion_loss": "inverter loss at low power",
    "trade_margin": "minimum gain for a battery trade",
    "price_caution": "caution with estimated prices",
    "grid_limit": "grid connection limit",
    "power_charge": "power charge",
    "ev_deadline": "charge deadline",
    "ev_mandatory": "instant charging before the deadline",
    "pv_surplus": "PV surplus",
    "threshold_top": "upper threshold",
    "threshold_bottom": "lower threshold",
    "min_runtime": "minimum run time",
    "min_offtime": "minimum off time",
    "start_loss": "start-up loss",
}


def _kw(v: float) -> str:
    return f"{v:.1f} kW" if v >= 1 else f"{v * 1000:.0f} W"


def _limited(binding: list[str], details: dict[str, str]) -> str:
    """" Limited by: …." for the binding constraints worth naming."""
    parts = [details.get(b, CONSTRAINT_LABELS.get(b, b)) for b in binding]
    return f" Limited by: {', '.join(parts)}." if parts else ""


def _explain_battery(sc, inp: ExplainInputs, duals, marginal, imports, zone_imports, exports,
                     site_binding, out: PlanExplanation) -> None:
    b = sc.device_id
    v = inp.variables
    n = len(inp.timestamps)
    eta_c, eta_d = sc.charge_efficiency, sc.discharge_efficiency
    wear = sc.degradation_cost_per_kwh
    e_min = sc.capacity_kwh * sc.min_soc_pct / 100.0 * _WH
    e_max = sc.capacity_kwh * sc.max_soc_pct / 100.0 * _WH

    c = [pulp.value(v["c"][(b, t)]) or 0.0 for t in range(n)]
    d = [pulp.value(v["d"][(b, t)]) or 0.0 for t in range(n)]
    e = [pulp.value(v["e"][(b, t)]) or 0.0 for t in range(n)]
    value = [duals.get(f"soc__{b}__{t}") for t in range(n)]
    value = [None if x is None else -x * _WH for x in value]
    if any(x is None for x in value):
        return

    # Share kept / extra taken for the fixed loss while converting, per step
    # (see the optimizer's SoC dynamics).
    conv = v.get("conversion", {})

    def use_value(s: int) -> float:
        """€/kWh one discharged AC kWh is worth in slot *s*."""
        return inp.export_prices[s] if exports[s] > _EPS_WH else inp.prices[s]

    up = inp.price_up or [0.0] * n
    down = inp.price_down or [0.0] * n

    def next_use(t: int, bought: bool = False) -> tuple[str, float]:
        """Where energy stored in slot *t* goes: ("from 18:00 (€0.41/kWh)",
        €/kWh per AC kWh discharged) — the next discharge block, its prices
        weighted by the energy discharged — or, when nothing is discharged
        any more, the battery's own standby consumption (when it drains the
        battery to its minimum before the plan ends: below it the grid would
        have to supply it) or the end of the plan."""
        s = next((s for s in range(t + 1, n) if d[s] > _EPS_WH), None)
        if s is None:
            if sc.self_consumption_w > 0:
                low = next((k for k in range(t + 1, n) if e[k] <= e_min + _EPS_WH), None)
                if low is not None:
                    empty_at = inp.slot_starts[low] + timedelta(hours=inp.dur_h[low])
                    where = (
                        "by its own standby consumption, which drains it to its minimum "
                        f"by {_when(empty_at)}"
                    )
                    return where, inp.prices[low] / eta_d
            tv = inp.terminal_value.get(b, 0.0)
            # No "(valued …)" here: what one more kWh is worth is the
            # stored-energy value the reasons quote (the end value is not
            # it, e.g. above the next day's PV refill).
            return "beyond the end of the plan", tv * eta_d
        block = [s]
        while block[-1] + 1 < n and d[block[-1] + 1] > _EPS_WH:
            block.append(block[-1] + 1)
        price = sum(use_value(k) * d[k] for k in block) / sum(d[k] for k in block)
        # Estimated when any step of the block is: its price is a mean over them.
        est = any(inp.estimated(k) for k in block if exports[k] <= _EPS_WH)
        when = _when(inp.slot_starts[s])
        # Energy bought from the grid is counted at the lower edge where the
        # price it replaces is an estimate.
        counted = price - sum(down[k] * d[k] for k in block) / sum(d[k] for k in block)
        if bought and price - counted > 0.005:
            where = (f"from {when} (estimated {_eur(price)}/kWh, counted at {_eur(counted)}/kWh, "
                     "the lower edge of its range)")
            return where, counted
        return f"from {when} ({_price(price, est)})", price

    def next_charge(t: int) -> str:
        s = next((s for s in range(t + 1, n) if c[s] > _EPS_WH), None)
        return "" if s is None else f", next charging at {_when(inp.slot_starts[s])}"

    # The highest price the site pays for grid energy after each slot: what
    # a kWh stored there could save at best (for the planning margin's reason).
    # Also as counted by the caution with estimated prices (the lower edge
    # where the price is an estimate).
    best_later: list[float | None] = [None] * n
    best_later_counted: list[float | None] = [None] * n
    for t in range(n - 2, -1, -1):
        bought = imports[t + 1] > _EPS_WH
        for best, here in ((best_later, inp.prices[t + 1]),
                           (best_later_counted, inp.prices[t + 1] - down[t + 1])):
            later = best[t + 1]
            here = here if bought else None
            best[t] = here if later is None else (later if here is None else max(here, later))

    for t in range(n):
        dur = inp.dur_h[t]
        mu = marginal[t]
        val_t = value[t]
        f_c, f_d = conv.get((b, t), (1.0, 1.0))
        if mu is None:
            continue
        c_max = sc.max_charge_kw * _WH * dur
        d_max = sc.max_discharge_kw * _WH * dur
        e_prev = e[t - 1] if t > 0 else None
        at_min = e[t] <= e_min + _EPS_WH and (e_prev is None or e_prev <= e_min + _EPS_WH)
        at_max = e[t] >= e_max - _EPS_WH and (e_prev is None or e_prev >= e_max - _EPS_WH)

        binding: list[str] = []
        details: dict[str, str] = {}
        if c[t] > _EPS_WH:
            if c[t] >= c_max - _EPS_WH:
                binding.append("max_charge_power")
                details["max_charge_power"] = f"max charge {_kw(sc.max_charge_kw)}"
            if e[t] >= e_max - _EPS_WH:
                binding.append("max_soc")
                details["max_soc"] = f"max SoC {sc.max_soc_pct:.0f}%"
            if abs(duals.get(f"no_grid_charge__{b}__{t}", 0.0)) > _EPS_DUAL:
                binding.append("no_grid_charge")
                details["no_grid_charge"] = "PV surplus only (no grid charging)"
            binding += site_binding(t)
            grid = not sc.no_grid_charge and zone_imports[t] > _EPS_WH
            where, later = next_use(t, bought=grid)
            if grid:
                # One AC kWh now: costs μ plus wear on η_c kWh stored, and
                # returns η_c·η_d kWh when used.  At an estimated price the
                # plan counted the upper edge of its range.
                buy = mu + up[t]
                gain = eta_c * f_c * (eta_d * later - wear) - buy
                text = f"Charging from grid at {_price(mu, inp.estimated(t) and up[t] <= 0.005)}"
                if up[t] > 0.005:
                    text += (f" (estimated, counted at {_eur(buy)}/kWh, the upper edge of "
                             "its range)")
                text += f" for use {where}"
                text += f": gain {_eur(gain)}/kWh after losses and wear." if gain > 0.005 else "."
            elif exports[t] > _EPS_WH or mu <= inp.export_prices[t] + 0.005:
                text = (
                    f"Storing PV surplus instead of feeding it in at "
                    f"{_eur(inp.export_prices[t])}/kWh, for use {where}."
                )
            elif imports[t] > _EPS_WH:
                # Nothing is bought for it: the surplus would otherwise have
                # covered part of a load on its own tariff.
                text = (
                    "Storing PV surplus that would otherwise replace cheaper energy of a "
                    f"separately billed load, for use {where}."
                )
            else:
                text = f"Storing PV surplus for use {where}."
        elif d[t] > _EPS_WH:
            if d[t] >= d_max - _EPS_WH:
                binding.append("max_discharge_power")
                details["max_discharge_power"] = f"max discharge {_kw(sc.max_discharge_kw)}"
            if e[t] <= e_min + _EPS_WH:
                binding.append("min_soc")
                details["min_soc"] = f"min SoC {sc.min_soc_pct:.0f}%"
            worth = (
                f"the stored energy is worth {_eur(val_t * f_d / eta_d)}/kWh here "
                f"({_eur(val_t)}/kWh / {eta_d:.2f} efficiency"
                + (f", plus {(f_d - 1) * 100:.0f}% for the inverter's {sc.discharge_loss_w:.0f} W)"
                   if f_d > 1.0 else ")")
            )
            if exports[t] > _EPS_WH:
                text = f"Feeding in at {_eur(inp.export_prices[t])}/kWh; {worth}."
            else:
                if (
                    "max_discharge_power" not in binding and "min_soc" not in binding
                    and imports[t] <= _EPS_WH
                ):
                    binding.append("house_load")
                    x = inp.export_prices[t]
                    details["house_load"] = (
                        f"house load (feed-in pays only {_eur(x)}/kWh)" if x > 0.005
                        else "house load (feed-in pays nothing)"
                    )
                text = (
                    f"Discharging instead of buying grid energy at "
                    f"{_price(inp.prices[t], inp.estimated(t))}; "
                    f"{worth}."
                )
            binding += site_binding(t)
        elif caution_reason := _caution_reason(
            sc, mu if zone_imports[t] > _EPS_WH else inp.prices[t], up[t], best_later[t],
            best_later_counted[t], f_c, exports[t], at_max):
            binding.append("price_caution")
            text = caution_reason
        elif margin_reason := _margin_reason(
            sc, mu if zone_imports[t] > _EPS_WH else inp.prices[t], best_later[t], f_c,
            exports[t], at_max, inp.estimated(t)):
            binding.append("trade_margin")
            text = margin_reason
        elif at_min:
            binding.append("min_soc")
            text = f"Idle: battery at minimum state of charge ({sc.min_soc_pct:.0f}%){next_charge(t)}."
        elif at_max:
            where, _ = next_use(t)
            binding.append("max_soc")
            text = f"Idle: battery full ({sc.max_soc_pct:.0f}%), stored energy used {where}."
        else:
            where, _ = next_use(t)
            # One more kWh discharged now is worth μ: the import price while
            # the site imports, less once other sources cover the load.
            covered = imports[t] <= _EPS_WH and mu < inp.prices[t] - 0.005
            # Fixed loss while converting: it is the reason when the stored
            # energy would be worth using here without it.
            low_power = (
                f_d > 1.0 and imports[t] > _EPS_WH
                and val_t / eta_d <= mu + 0.005 and val_t * f_d / eta_d >= mu - 0.005
            )
            load_w = sc.discharge_loss_w / (f_d - 1.0) if f_d > 1.0 else 0.0
            if low_power:
                binding.append("conversion_loss")
                text = (
                    f"Holding the charge for use {where}: covering the {load_w:.0f} W bought "
                    f"here would lose {sc.discharge_loss_w:.0f} W in the inverter "
                    f"({sc.discharge_loss_w / load_w * 100:.0f}% on top of the efficiency), more "
                    "than it saves."
                )
            else:
                # Both on the same basis, per kWh stored: the value of keeping
                # it against what it saves discharged now (η_d of it reaches
                # the house).
                text = (
                    f"Holding the charge for use {where}: it is worth {_eur(val_t)}/kWh stored, "
                    f"discharging now would save only {_eur(mu * eta_d)}/kWh stored "
                    f"({_price(mu, inp.estimated(t) and imports[t] > _EPS_WH)} × {eta_d:.2f} efficiency"
                    + ("; the house load is already covered)." if covered else ").")
                )
        out.reasons[(b, t)] = SlotReason(
            reason=text + _limited(binding, details)
            if binding and not text.startswith("Idle")
            and binding not in (["conversion_loss"], ["trade_margin"], ["price_caution"])
            else text,
            binding=binding,
            energy_value=round(val_t, 4),
        )


def _margin_reason(sc, buy: float, best_later: float | None, f_c: float, export_wh: float,
                   at_max: bool, estimated: bool = False) -> str | None:
    """The reason for an idle slot when the planning margin is what keeps the
    battery from charging from the grid: even at the highest later price
    the site buys at (*best_later*), a kWh bought here gains something after
    losses and wear, but less than the margin.  Not while the site feeds in:
    charging then stores PV, which pays no margin."""
    margin = sc.planning_margin_per_kwh
    if (margin <= 0 or sc.no_grid_charge or at_max or export_wh > _EPS_WH
            or best_later is None):
        return None
    eta = sc.charge_efficiency * f_c
    if eta <= 0:
        return None
    # Per stored kWh: saves best_later × η_d later, costs buy/η_c here plus
    # wear (buy: what one more kWh from the grid costs in the slot).
    gain = best_later * sc.discharge_efficiency - buy / eta - sc.degradation_cost_per_kwh
    if gain <= 0.0005 or gain >= margin - 0.0005:
        return None
    return (
        f"Not charging from grid at {_price(buy, estimated)}: it would gain only {money.amount(gain, 3)}/kWh "
        f"stored after losses and wear, less than the {money.amount(margin, 3)}/kWh a battery trade "
        "must earn before it is planned."
    )


def _caution_reason(sc, buy: float, up: float, best_later: float | None,
                    best_later_counted: float | None, f_c: float, export_wh: float,
                    at_max: bool) -> str | None:
    """The reason for an idle slot when the caution with estimated prices is
    what keeps the battery from charging from the grid: at the estimates a
    kWh bought here would clear the planning margin, but not with the
    purchase counted at the upper edge of its range (*up* above *buy*) and
    the later use at the lower edge (*best_later_counted*)."""
    if (sc.no_grid_charge or at_max or export_wh > _EPS_WH
            or best_later is None or best_later_counted is None):
        return None
    eta = sc.charge_efficiency * f_c
    if eta <= 0 or (up <= 0.0005 and best_later - best_later_counted <= 0.0005):
        return None
    margin = sc.planning_margin_per_kwh
    eta_d = sc.discharge_efficiency
    wear = sc.degradation_cost_per_kwh
    gain = best_later * eta_d - buy / eta - wear
    counted = best_later_counted * eta_d - (buy + up) / eta - wear
    if gain <= margin + 0.0005 or counted >= margin - 0.0005:
        return None
    parts = []
    if up > 0.0005:
        parts.append(f"buying here counted at its upper edge {_eur(buy + up)}/kWh")
    if best_later - best_later_counted > 0.0005:
        parts.append(f"the later price of up to {_eur(best_later)}/kWh counted at its lower "
                     f"edge {_eur(best_later_counted)}/kWh")
    result = (f"would gain only {money.amount(counted, 3)}/kWh" if counted > 0.0005
              else f"would lose {money.amount(max(-counted, 0.0), 3)}/kWh")
    return (
        f"Not charging from grid at {_eur(buy)}/kWh: the trade pays only if the estimated "
        f"prices are right ({' and '.join(parts)}). A kWh stored {result} after losses and wear "
        f"at the edges of the range, against {money.amount(gain, 3)}/kWh at the estimates"
        + (f"; a battery trade must earn {money.amount(margin, 3)}/kWh." if margin > 0
           else ".")
    )
