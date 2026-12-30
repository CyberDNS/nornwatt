"""The version of a dev build (scripts/dev_version.sh).

Home Assistant offers an update only when the new version is higher than the installed one, so the
version of a release branch's build has to grow with every fix copied onto it, must not move when main
gets a merge, and the first dev build after a release has to rank above everything before it.
Each test builds a small throwaway repository with fixed commit times.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from helpers.git_repo import Repo as _Repo

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

# Commit times, UTC.
REVIEWED = "2027-01-04T10:00:00Z"
CUT = "2027-01-04T12:00:00Z"  # the version commit on the release branch
MAIN_LATER = "2027-01-05T09:00:00Z"
COPIED = "2027-01-05T10:00:00Z"


class Repo(_Repo):
    def __init__(self, path: Path) -> None:
        super().__init__(path, "dev_version.sh")

    def version(self, rev: str = "HEAD") -> str:
        result = self.run("dev_version.sh", rev)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()


def _key(version: str) -> tuple:
    """Order as Home Assistant compares: a pre-release ranks below its release."""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-dev\.(\d{14}))?", version)
    assert match, version
    major, minor, patch, stamp = match.groups()
    return (int(major), int(minor), int(patch), stamp is None, int(stamp or 0))


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    """main with release v0.8.0 and the reviewed commit; release/v0.9.0 cut from it plus a version commit."""
    repo = Repo(tmp_path)
    repo.commit("a", "2027-01-01T10:00:00Z")
    repo.git("tag", "v0.8.0")
    repo.commit("reviewed", REVIEWED)
    repo.git("checkout", "-q", "-b", "release/v0.9.0")
    repo.commit("version", CUT)
    return repo


def test_the_cut_is_a_dev_build_after_the_newest_release(repo: Repo) -> None:
    assert repo.version() == "0.8.1-dev.20270104120000"


def test_a_fix_copied_onto_the_release_branch_comes_out_higher(repo: Repo) -> None:
    cut = repo.version()
    repo.git("checkout", "-q", "main")
    fix = repo.commit("fix", "2027-01-05T08:00:00Z")
    repo.git("checkout", "-q", "release/v0.9.0")
    repo.copy(fix, COPIED)
    assert repo.version() == "0.8.1-dev.20270105100000"
    assert _key(repo.version()) > _key(cut)


def test_a_fix_copied_one_second_after_the_cut_is_higher(repo: Repo) -> None:
    cut = repo.version()
    repo.git("checkout", "-q", "main")
    fix = repo.commit("fix", "2027-01-04T11:00:00Z")
    repo.git("checkout", "-q", "release/v0.9.0")
    repo.copy(fix, "2027-01-04T12:00:01Z")
    assert _key(repo.version()) > _key(cut)


def test_a_fix_with_a_clock_behind_the_cut_never_drops_below_it(repo: Repo) -> None:
    cut = repo.version()
    repo.git("checkout", "-q", "main")
    fix = repo.commit("fix", "2027-01-04T09:00:00Z")
    repo.git("checkout", "-q", "release/v0.9.0")
    repo.copy(fix, "2027-01-04T11:59:59Z")
    assert repo.version() == cut


def test_a_merge_to_main_after_the_cut_leaves_the_release_branch_alone(repo: Repo) -> None:
    cut = repo.version()
    repo.git("checkout", "-q", "main")
    repo.commit("next-feature", MAIN_LATER)
    assert repo.version("release/v0.9.0") == cut
    # What main would build by hand is its own version, not the release branch's.
    assert repo.version("main") == "0.8.1-dev.20270105090000"


def test_the_first_dev_build_after_the_release_ranks_above_all_before(repo: Repo) -> None:
    repo.git("checkout", "-q", "main")
    repo.commit("next-feature", MAIN_LATER)  # a later dev build from main, by hand
    before = [repo.version("release/v0.9.0"), repo.version("main")]
    repo.git("checkout", "-q", "release/v0.9.0")
    repo.git("tag", "v0.9.0")  # the release sits on the release branch, not on main
    assert repo.version() == "0.9.1-dev.20270104120000"  # the tagged commit itself, built by hand
    repo.git("checkout", "-q", "-b", "release/v0.10.0", "main")
    repo.commit("version-0.10", "2027-01-06T09:00:00Z")
    first = repo.version()
    assert first == "0.9.1-dev.20270106090000"
    assert _key(first) > _key("0.9.0")
    assert all(_key(first) > _key(v) for v in before)


def test_a_fix_on_an_older_release_branch_after_a_newer_release_still_comes_out_higher(repo: Repo) -> None:
    repo.git("tag", "v0.9.0")
    repo.git("checkout", "-q", "-b", "release/v0.8.1", "v0.8.0")
    repo.commit("hotfix", "2027-01-07T09:00:00Z")
    assert repo.version() == "0.9.1-dev.20270107090000"
    assert _key(repo.version()) > _key("0.9.0")


def test_without_a_release_tag_starts_at_0_0_1(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    repo.commit("a", "2027-01-01T10:00:00Z")
    assert repo.version() == "0.0.1-dev.20270101100000"
