"""The add-on README written for CyberDNS/hassio-addons-repository (scripts/addon_readme.py)."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "addon_readme.py"
_spec = importlib.util.spec_from_file_location("addon_readme", _SCRIPT)
addon_readme = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(addon_readme)


@pytest.mark.parametrize("channel", ["dev", "edge", "prod"])
def test_every_placeholder_is_filled(channel: str) -> None:
    text = addon_readme.render(channel, "v1.2.3")
    assert "{{" not in text
    assert "<!--" not in text
    assert text.startswith(f"# Home Assistant Add-on: {addon_readme.CHANNELS[channel]['name']}\n")
    assert f"_{addon_readme.CHANNELS[channel]['slug']}/" in text


def test_takes_the_repository_readme_up_to_what_it_is() -> None:
    text = addon_readme.render("dev", "abc123")
    assert "## What it is" in text
    assert "## How it is built" not in text
    assert "## Development" not in text
    assert "This repository is the source code" not in text


def test_relative_links_point_to_github_at_the_ref() -> None:
    readme = (
        '<img src="branding/logo.svg"> [Arch](ARCHITECTURE.md) [Site](https://nornwatt.com) [Top](#x)\n'
        "## What it is\n\nText.\n\n## Next\n"
    )
    text = addon_readme.about(readme, "abc123")
    assert 'src="https://raw.githubusercontent.com/CyberDNS/nornwatt/abc123/branding/logo.svg"' in text
    assert "(https://github.com/CyberDNS/nornwatt/blob/abc123/ARCHITECTURE.md)" in text
    assert "(https://nornwatt.com)" in text and "(#x)" in text
    assert "## Next" not in text
    assert not re.search(r'(src|srcset|href)="(?!https?:|#)', addon_readme.render("edge", "v1.2.3"))


@pytest.mark.parametrize("channel", ["dev", "edge", "prod"])
def test_logo_does_not_depend_on_the_colour_preference(channel: str) -> None:
    """Home Assistant's theme is independent of prefers-color-scheme: one logo on its own tile."""
    text = addon_readme.render(channel, "v1.2.3")
    assert "nornwatt-logo-on-dark" not in text and "nornwatt-logo-on-light" not in text
    assert text.count("https://raw.githubusercontent.com/CyberDNS/nornwatt/v1.2.3/branding/nornwatt-logo-badge.svg") == 1
    assert (addon_readme.ROOT / "branding" / "nornwatt-logo-badge.svg").is_file()
    # the screenshot keeps its light and dark variant
    assert "docs/images/home-dark.png" in text and "docs/images/home-light.png" in text


def test_repository_readme_keeps_the_logo_pair() -> None:
    readme = (addon_readme.ROOT / "README.md").read_text(encoding="utf-8")
    assert "branding/nornwatt-logo-on-dark.svg" in readme and "branding/nornwatt-logo-on-light.svg" in readme
