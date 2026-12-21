"""Write ``src/nornwatt/core/ev/place_names.json``: the names of the countries and
regions the public holiday calendars (the ``holidays`` library) know, from the
Unicode CLDR.

The holidays library has codes only (and local-language aliases for some
regions), so the settings show names from this file (``core/ev/public_holidays``).
Run it again after updating the holidays library or for another UI language.

The CLDR data comes from two npm packages; unpack them anywhere::

    npm pack cldr-localenames-full cldr-subdivisions-full
    mkdir names subdivisions
    tar xzf cldr-localenames-full-*.tgz -C names
    tar xzf cldr-subdivisions-full-*.tgz -C subdivisions
    uv run python scripts/update_place_names.py names/package subdivisions/package [en de …]

Only names for codes the holidays library knows are written; the
``place_names.LICENSE`` next to the output is the CLDR's licence notice.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import holidays

OUT = Path(__file__).resolve().parent.parent / "src" / "nornwatt" / "core" / "ev" / "place_names.json"


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def names_for(locale: str, names_dir: Path, subdivisions_dir: Path) -> dict:
    territories = _load(names_dir / "main" / locale / "territories.json")
    territories = territories["main"][locale]["localeDisplayNames"]["territories"]
    sub_file = subdivisions_dir / "subdivisions" / locale / f"{locale}.json"
    subdivisions = (_load(sub_file)["subdivisions"]["localeDisplayNames"]["subdivisions"]
                    if sub_file.exists() else {})
    countries: dict[str, str] = {}
    regions: dict[str, dict[str, str]] = {}
    for code in sorted(holidays.list_supported_countries(include_aliases=False)):
        if code in territories:
            countries[code] = territories[code]
        cal = holidays.country_holidays(code, years=())
        codes = [*cal.subdivisions, *getattr(cal, "_deprecated_subdivisions", ())]
        found = {s: subdivisions[key] for s in codes
                 if (key := f"{code}{s}".lower().replace("-", "")) in subdivisions}
        if found:
            regions[code] = dict(sorted(found.items()))
    return {"countries": countries, "regions": regions}


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        raise SystemExit(__doc__)
    names_dir, subdivisions_dir = Path(argv[0]), Path(argv[1])
    locales = argv[2:] or ["en"]
    data = {
        "_source": "Unicode CLDR (cldr-localenames-full, cldr-subdivisions-full), see "
                   "place_names.LICENSE; written by scripts/update_place_names.py for the "
                   f"holidays library {holidays.__version__}",
        **{loc: names_for(loc, names_dir, subdivisions_dir) for loc in locales},
    }
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=0, sort_keys=False) + "\n",
                   encoding="utf-8")
    print(f"{OUT}: {', '.join(locales)}")


if __name__ == "__main__":
    main(sys.argv[1:])
