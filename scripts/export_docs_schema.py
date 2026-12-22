"""Export the configuration schema for the documentation site.

    uv run python scripts/export_docs_schema.py > schema.json

The output is what ``GET /api/config/schema`` returns (every device type,
preset, tariff, forecast and setting with its label, description and default),
plus the Nornwatt version.  ``.github/workflows/sync-docs.yml`` sends it to
CyberDNS/nornwatt.com, where the settings tables are built from it and the
pages are checked against it.

Labels and descriptions name the installation's currency as ``{currency}``
(the web UI puts in the installation's own); the documentation is for every
currency, so it reads the generic word: "Supplier markup (currency/kWh)".
"""

from __future__ import annotations

import json
import sys
from importlib.metadata import version
from typing import Any

from nornwatt.core.param_spec import CURRENCY
from nornwatt.server.config_api import config_schema

#: What ``{currency}`` reads as in the documentation.
CURRENCY_WORD = "currency"


def generic_currency(value: Any) -> Any:
    """*value* with every ``{currency}`` in its strings replaced by the generic word."""
    if isinstance(value, str):
        return value.replace(CURRENCY, CURRENCY_WORD)
    if isinstance(value, dict):
        return {k: generic_currency(v) for k, v in value.items()}
    if isinstance(value, list):
        return [generic_currency(v) for v in value]
    return value


def main() -> None:
    json.dump({"version": version("nornwatt"), **generic_currency(config_schema())}, sys.stdout,
              indent=1, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
