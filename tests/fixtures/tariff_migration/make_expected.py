"""Writes ``expected.json``: what the code before purchase and feed-in tariffs
were separate made of the legacy configs here.  Run it against that code::

    git archive <commit before the change> src | tar -x -C /tmp/old
    PYTHONPATH=/tmp/old/src uv run python tests/fixtures/tariff_migration/make_expected.py

Per config: the purchase tariff of every device (its ``tariff:``, else the
default tariff), the default tariff, and the feed-in prices the planner used
(the first tariff with a non-zero feed-in schedule).
"""

import asyncio
import json
from datetime import timedelta
from pathlib import Path

from nornwatt.config.yaml import YamlConfigLoader
from nornwatt.loader.device_loader import make_build_context
from nornwatt.plugins import registry as plugin_registry

HERE = Path(__file__).parent


async def feed_in(cfg) -> list[float]:
    ctx = make_build_context(cfg)
    ctx.tariffs = {}
    from nornwatt.loader.config_validation import tariff_build_order
    for name in tariff_build_order(cfg.tariffs):
        t = plugin_registry.build_tariff(name, cfg.tariffs[name], ctx)
        if t is not None:
            ctx.tariffs[name] = t
    for name in cfg.tariffs:        # the order the planner went through them
        sched = await ctx.tariffs[name].export_price_schedule(timedelta(hours=24))
        if sched and any(p.price_eur_per_kwh > 0.001 for p in sched):
            return sorted({round(p.price_eur_per_kwh, 6) for p in sched})
    return [0.0]


async def main() -> None:
    out = {}
    for path in sorted(HERE.glob("*.yaml")):
        cfg = YamlConfigLoader(path).load()
        out[path.stem] = {
            "default_tariff": cfg.default_tariff_id,
            "device_tariffs": {d: s.tariff or cfg.default_tariff_id for d, s in cfg.devices.items()},
            "feed_in_prices": await feed_in(cfg),
        }
    (HERE / "expected.json").write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
