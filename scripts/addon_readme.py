"""Write the README of a Nornwatt add-on channel for CyberDNS/hassio-addons-repository.

    python scripts/addon_readme.py <dev|edge|prod> <commit or tag> > README.md

Fills ``ha-addon/README.md`` with the channel's name and notes, and with the
logo, screenshot and "What it is" section of the repository's ``README.md``.
Relative links and images point to GitHub at the given commit or tag, so the
add-on page in Home Assistant shows them, and shows the README of the version
the channel runs. Standard library only: CI runs it without installing anything.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "CyberDNS/nornwatt"

CHANNELS = {
    "dev": {
        "name": "Nornwatt (dev)",
        "slug": "nornwatt-dev",
        "old_slug": "energy-assistant-dev",
        "channel_note": (
            "__This is the development channel of Nornwatt. It runs a build of every merge to the `main` "
            "branch and may be unstable. Do not use in a production environment unless you fully understand "
            "the implications.__"
        ),
        "channel_source": (
            f"The dev channel tracks the `main` branch of [{REPO}](https://github.com/{REPO}) "
            "and is updated on every merge to `main`."
        ),
    },
    "edge": {
        "name": "Nornwatt (edge)",
        "slug": "nornwatt-edge",
        "old_slug": "energy-assistant-edge",
        "channel_note": (
            "__This is the edge channel of Nornwatt. It runs a tagged, validated version that hasn't yet been "
            "promoted to the stable channel.__"
        ),
        "channel_source": (
            f"The edge channel tracks the most recent release of [{REPO}](https://github.com/{REPO}). "
            "It is updated whenever a new release is published."
        ),
    },
    "prod": {
        "name": "Nornwatt",
        "slug": "nornwatt",
        "old_slug": "energy-assistant",
        "channel_note": "",
        "channel_source": (
            "This is the stable channel: it runs whichever version a maintainer has promoted from edge "
            "after validating it."
        ),
    },
}

_ABOUT_HEADING = "## What it is"
# Markdown links/images "](target)" and HTML attributes src="…", srcset="…", href="…".
_MD_LINK = re.compile(r"(\]\()([^)\s]+)(\))")
_HTML_ATTR = re.compile(r'((?:src|srcset|href)=")([^"]+)(")')
# The logo of README.md: a light and a dark variant chosen by the browser's colour preference. Home
# Assistant's theme does not follow that preference, so the add-on page gets one logo on its own tile.
_LOGO_PICTURE = re.compile(r"<picture>(?:(?!</picture>).)*?nornwatt-logo-on-(?:(?!</picture>).)*</picture>", re.DOTALL)
_LOGO_BADGE = '<img alt="Nornwatt" src="branding/nornwatt-logo-badge.svg" height="72">'


def _absolute(target: str, ref: str) -> str:
    if re.match(r"^[a-z][a-z0-9+.-]*:|^#|^/", target, re.IGNORECASE):
        return target
    path = target.removeprefix("./")
    if re.search(r"\.(png|jpe?g|gif|svg|webp)$", path, re.IGNORECASE):
        return f"https://raw.githubusercontent.com/{REPO}/{ref}/{path}"
    return f"https://github.com/{REPO}/blob/{ref}/{path}"


def about(readme: str, ref: str) -> str:
    """Everything of README.md up to the end of its "What it is" section."""
    start = readme.find(_ABOUT_HEADING)
    if start < 0:
        raise SystemExit(f"README.md has no '{_ABOUT_HEADING}' section; update scripts/addon_readme.py")
    end = readme.find("\n## ", start + len(_ABOUT_HEADING))
    text = readme[: end if end >= 0 else len(readme)].strip()
    text = text.replace(" This repository is the source code.", "")  # true of the repository only
    text = _LOGO_PICTURE.sub(_LOGO_BADGE, text, count=1)
    text = _MD_LINK.sub(lambda m: m[1] + _absolute(m[2], ref) + m[3], text)
    return _HTML_ATTR.sub(lambda m: m[1] + _absolute(m[2], ref) + m[3], text)


def render(channel: str, ref: str) -> str:
    template = (ROOT / "ha-addon" / "README.md").read_text(encoding="utf-8")
    template = re.sub(r"\A<!--.*?-->\s*", "", template, flags=re.DOTALL)
    values = {**CHANNELS[channel], "about": about((ROOT / "README.md").read_text(encoding="utf-8"), ref)}
    text = re.sub(r"\{\{(\w+)\}\}", lambda m: values[m[1]], template)
    return re.sub(r"\n{3,}", "\n\n", text)


def main(argv: list[str]) -> None:
    if len(argv) != 3 or argv[1] not in CHANNELS:
        raise SystemExit(f"usage: {argv[0]} <{'|'.join(CHANNELS)}> <commit or tag>")
    sys.stdout.write(render(argv[1], argv[2]))


if __name__ == "__main__":
    main(sys.argv)
