"""Why a threshold device runs in a slot, or does not."""

from __future__ import annotations

import pulp

from ...core.models import ThresholdConstraints
from .explain_common import ExplainInputs, PlanExplanation, SlotReason, _price, _when


def _explain_threshold(tc: ThresholdConstraints, inp: ExplainInputs, marginal,
                       out: PlanExplanation) -> None:
    v = inp.variables
    n = len(inp.timestamps)
    unit = tc.unit or ""
    span = f"{tc.bottom_threshold:g}–{tc.top_threshold:g}{unit}"
    held = (v.get("hold_steps") or {}).get(tc.device_id, 0)
    loss_min = inp.start_loss_h.get(tc.device_id, 0.0) * 60.0
    runs = [(pulp.value(v["run"].get((tc.device_id, t))) or 0.0) > 0.5 for t in range(n)]
    price = inp.prices
    shown = inp.threshold_values.get(tc.device_id)

    def _cheaper_off_later(t: int) -> int | None:
        """Of a run going on at *t*: the first off slot after it, up to the
        next start, that is clearly cheaper — where the plan could have run
        instead if a start were free."""
        k = t + 1
        while k < n and runs[k]:
            k += 1
        while k < n and not runs[k]:
            if price[k] < price[t] - 0.005:
                return k
            k += 1
        return None

    def _dearer_run_later(t: int) -> int | None:
        """Of an off slot *t* between two runs: the first slot of the next
        run, when it is clearly dearer than *t*."""
        if not any(runs[:t]):
            return None
        k = t + 1
        while k < n and not runs[k]:
            k += 1
        if k < n and price[k] > price[t] + 0.005:
            return k
        return None

    for t in range(n):
        running = runs[t]
        value = pulp.value(v["val"].get((tc.device_id, t)))
        if value is None or marginal[t] is None:
            continue
        binding: list[str] = []
        if value >= tc.top_threshold - 1e-6:
            binding.append("threshold_top")
        elif value <= tc.bottom_threshold + 1e-6:
            binding.append("threshold_bottom")
        # The text quotes the value the plan shows (the learned model's, for
        # a device planned with the simple one); the binding is the solver's.
        past = ""
        if shown is not None:
            value = shown.values[t]
            minutes = shown.switched_h[t] * 60.0
            if minutes >= 1.0:
                past = (f" The control loop keeps it off for about {minutes:.0f} min here, at a "
                        f"threshold or for its minimum off time." if running else
                        f" The control loop runs it for about {minutes:.0f} min here, at a "
                        f"threshold or for its minimum run time.")
        # Shown with one decimal: a value that rounds onto the threshold is
        # still within it.
        outside = (value > tc.top_threshold + 0.05 or value < tc.bottom_threshold - 0.05)
        if t < held:
            binding.append("min_runtime" if running else "min_offtime")
            text = (
                f"Kept running: its minimum run time of {tc.min_runtime_h * 60:g} min "
                f"is not over yet (predicted {value:.1f}{unit})."
                if running else
                f"Kept off: its minimum off time of {tc.min_offtime_h * 60:g} min "
                f"is not over yet (predicted {value:.1f}{unit})."
            ) + past
        elif running:
            text = (
                f"Running at {_price(marginal[t], inp.estimated(t) and marginal[t] >= inp.prices[t] - 0.005)} "
                f"to keep it within {span} "
                f"(predicted {value:.1f}{unit})."
            ) + past
            if loss_min and t > 0 and runs[t - 1] and (cheaper := _cheaper_off_later(t)) is not None:
                binding.append("start_loss")
                text += (f" Kept running rather than stopping and starting again at "
                         f"{_when(inp.timestamps[cheaper])}: a start loses about {loss_min:.0f} min "
                         f"of running, more than the lower price saves.")
        else:
            text = (f"Off: predicted {value:.1f}{unit} stays within {span}." if not outside
                    else f"Off: predicted {value:.1f}{unit}, outside {span}.") + past
            if loss_min and (dearer := _dearer_run_later(t)) is not None:
                binding.append("start_loss")
                text += (f" Not run here although cheaper than at {_when(inp.timestamps[dearer])}: "
                         f"a separate start loses about {loss_min:.0f} min of running, "
                         f"more than the lower price saves.")
        out.reasons[(tc.device_id, t)] = SlotReason(reason=text, binding=binding)
