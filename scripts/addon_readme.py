"""Write the README of a Nornwatt add-on channel for CyberDNS/hassio-addons-repository.

    python scripts/addon_readme.py <dev|edge|prod> <commit or tag> > README.md

Fills ``ha-addon/README.md`` with the channel's name and notes, and with the
user part of the repository's ``README.md``: everything above its developer part
("How it is built"), without the steps to install, which the template has for the add-on.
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
        "channel_note": (
            "__This is the development channel of Nornwatt. It runs the next version while it is on trial, "
            "before it goes to the edge channel, and may be unstable. Do not use in a production environment "
            "unless you fully understand the implications.__"
        ),
        "channel_source": (
            f"The dev channel tracks the release branches (`release/v…`) of [{REPO}](https://github.com/{REPO}) "
            "and is updated with every build of the version on trial."
        ),
    },
    "edge": {
        "name": "Nornwatt (edge)",
        "slug": "nornwatt-edge",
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
        "channel_note": "",
        "channel_source": (
            "This is the stable channel: it runs whichever version a maintainer has promoted from edge "
            "after validating it."
        ),
    },
}

# The user part of README.md ends where its developer part begins.
_DEVELOPER_HEADING = "## How it is built"
# Sections of the user part that the add-on page has in its own words (its "Getting started").
_LEFT_OUT = ("## Start in three steps",)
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


def _section(text: str, heading: str) -> tuple[int, int]:
    """Start and end of the section under ``heading`` (a level-2 heading of its own line)."""
    match = re.search(rf"^{re.escape(heading)}$", text, re.MULTILINE)
    if not match:
        raise SystemExit(f"README.md has no '{heading}' section; update scripts/addon_readme.py")
    end = text.find("\n## ", match.end())
    return match.start(), end + 1 if end >= 0 else len(text)


def about(readme: str, ref: str) -> str:
    """The user part of README.md: everything above its developer part, links made absolute."""
    text = readme[: _section(readme, _DEVELOPER_HEADING)[0]]
    for heading in _LEFT_OUT:
        start, end = _section(text, heading)
        text = text[:start] + text[end:]
    text = _LOGO_PICTURE.sub(_LOGO_BADGE, text.strip(), count=1)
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
