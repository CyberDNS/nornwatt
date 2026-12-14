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


def test_takes_the_user_part_of_the_repository_readme() -> None:
    text = addon_readme.render("dev", "abc123")
    assert "## What it does" in text and "**Explains itself.**" in text
    assert "## What you need" in text and "## The name" in text
    assert "## How it is built" not in text
    assert "## Development" not in text
    assert "source code" not in text


def test_leaves_out_the_readmes_install_steps_for_its_own() -> None:
    text = addon_readme.render("prod", "abc123")
    assert "## Start in three steps" not in text
    assert text.count("## Getting started") == 1


@pytest.mark.parametrize("channel", ["dev", "edge", "prod"])
def test_no_migration_from_the_old_name(channel: str) -> None:
    text = addon_readme.render(channel, "v1.2.3")
    assert "Energy Assistant" not in text and "energy-assistant" not in text
    assert "old_slug" not in addon_readme.CHANNELS[channel]


def test_fails_clearly_without_the_developer_part() -> None:
    with pytest.raises(SystemExit, match="'## How it is built'"):
        addon_readme.about("## What it does\n\nText.\n", "abc123")


def test_a_left_out_section_at_the_end_of_the_user_part() -> None:
    readme = "## What it does\n\nA.\n\n## Start in three steps\n\n1. B\n\n## How it is built\n\nC.\n"
    assert addon_readme.about(readme, "abc123") == "## What it does\n\nA."


def test_relative_links_point_to_github_at_the_ref() -> None:
    readme = (
        '<img src="branding/logo.svg"> [Arch](ARCHITECTURE.md) [Site](https://nornwatt.com) [Top](#x)\n'
        "## What it does\n\nText.\n\n## Start in three steps\n\n1. Go.\n\n## How it is built\n\nNext.\n"
    )
    text = addon_readme.about(readme, "abc123")
    assert 'src="https://raw.githubusercontent.com/CyberDNS/nornwatt/abc123/branding/logo.svg"' in text
    assert "(https://github.com/CyberDNS/nornwatt/blob/abc123/ARCHITECTURE.md)" in text
    assert "(https://nornwatt.com)" in text and "(#x)" in text
    assert "How it is built" not in text and "Next." not in text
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
