"""The release branch of a release tag (scripts/release_branch_of.sh).

A fix during the trial goes onto the same release branch and raises only the version, so the tag can be
higher than the branch name (release/v0.9.0 goes live as v0.9.1). The documentation's branch is found by
the release branch that holds the tagged commit. Each test builds a small throwaway repository.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from helpers.git_repo import Repo as _Repo

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


class Repo(_Repo):
    def __init__(self, path: Path) -> None:
        super().__init__(path, "release_branch_of.sh")

    def push(self, branch: str) -> None:
        """The branch as a checkout with fetch-depth: 0 sees it: origin/<branch>."""
        self.git("update-ref", f"refs/remotes/origin/{branch}", branch)

    def cut(self, branch: str, start: str, when: str) -> None:
        self.git("checkout", "-q", "-b", branch, start)
        self.commit("version-" + branch.replace("/", "-"), when)
        self.push(branch)

    def fix(self, branch: str, name: str, when: str) -> None:
        """A fix on main, copied onto the release branch with a version commit, as a trial fix."""
        self.git("checkout", "-q", "main")
        fix = self.commit(name, when)
        self.git("checkout", "-q", branch)
        self.copy(fix, when)
        self.commit(f"version-{name}", when)
        self.push(branch)

    def branch_of(self, tag: str) -> str:
        result = self.run("release_branch_of.sh", tag)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    repo = Repo(tmp_path)
    repo.commit("a", "2027-01-01T10:00:00Z")
    repo.git("tag", "v0.8.0")
    repo.commit("reviewed", "2027-01-04T10:00:00Z")
    repo.cut("release/v0.9.0", "main", "2027-01-04T12:00:00Z")
    return repo


def test_no_fix_the_tag_names_its_branch(repo: Repo) -> None:
    repo.git("tag", "v0.9.0", "release/v0.9.0")
    assert repo.branch_of("v0.9.0") == "release/v0.9.0"


def test_one_fix_the_tag_is_higher_than_the_branch_name(repo: Repo) -> None:
    repo.fix("release/v0.9.0", "fix-1", "2027-01-05T10:00:00Z")
    repo.git("tag", "v0.9.1", "release/v0.9.0")
    assert repo.branch_of("v0.9.1") == "release/v0.9.0"


def test_two_fixes(repo: Repo) -> None:
    repo.fix("release/v0.9.0", "fix-1", "2027-01-05T10:00:00Z")
    repo.fix("release/v0.9.0", "fix-2", "2027-01-06T10:00:00Z")
    repo.git("tag", "v0.9.2", "release/v0.9.0")
    assert repo.branch_of("v0.9.2") == "release/v0.9.0"


def test_two_release_branches_at_the_same_time(repo: Repo) -> None:
    repo.git("checkout", "-q", "main")
    repo.commit("next-feature", "2027-01-05T09:00:00Z")
    repo.cut("release/v0.10.0", "main", "2027-01-05T12:00:00Z")
    repo.fix("release/v0.9.0", "fix-1", "2027-01-06T10:00:00Z")
    repo.git("tag", "v0.9.1", "release/v0.9.0")
    repo.git("tag", "v0.10.0", "release/v0.10.0")
    assert repo.branch_of("v0.9.1") == "release/v0.9.0"
    assert repo.branch_of("v0.10.0") == "release/v0.10.0"


def test_a_tag_whose_branch_moved_on_still_finds_it(repo: Repo) -> None:
    repo.git("tag", "v0.9.0", "release/v0.9.0")
    repo.fix("release/v0.9.0", "fix-1", "2027-01-05T10:00:00Z")
    assert repo.branch_of("v0.9.0") == "release/v0.9.0"


def test_stops_when_no_release_branch_holds_the_commit(repo: Repo) -> None:
    repo.git("checkout", "-q", "main")
    repo.commit("next-feature", "2027-01-05T09:00:00Z")
    repo.git("tag", "v0.9.1", "main")
    result = repo.run("release_branch_of.sh", "v0.9.1")
    assert result.returncode == 1 and result.stdout == ""
    assert "No release branch (release/v*) holds the commit of v0.9.1" in result.stderr


def test_stops_when_more_than_one_release_branch_holds_the_commit(repo: Repo) -> None:
    repo.git("tag", "v0.9.0", "release/v0.9.0")
    repo.cut("release/v0.10.0", "release/v0.9.0", "2027-01-05T12:00:00Z")
    result = repo.run("release_branch_of.sh", "v0.9.0")
    assert result.returncode == 1 and result.stdout == ""
    assert "More than one release branch" in result.stderr
    assert "release/v0.10.0" in result.stderr and "release/v0.9.0" in result.stderr


def test_stops_without_the_tag(repo: Repo) -> None:
    result = repo.run("release_branch_of.sh", "v0.9.0")
    assert result.returncode == 1
    assert "No tag v0.9.0" in result.stderr
