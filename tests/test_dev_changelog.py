"""The dev add-on's changelog entry (scripts/dev_changelog.py).

It says what the version on trial brings, in the words of the release branch's version commit, and
after a fix first what was fixed. Each test builds a small throwaway repository like the real one:
release tags on release branches, main carrying an older version commit of its own.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from helpers.git_repo import Repo as _Repo

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

URL = "https://example.invalid/repo"
TEXT = "Cars charge to the new target.\n\nAfter the update, open the car page once."


class Repo(_Repo):
    def __init__(self, path: Path) -> None:
        super().__init__(path, "dev_changelog.py")

    def entry(self, branch: str = "release/v0.9.0") -> str:
        result = self.run("dev_changelog.py", "--branch", branch, "--repo-url", URL)
        assert result.returncode == 0, result.stderr
        return result.stdout

    def link(self, branch: str = "release/v0.9.0") -> str:
        sha = self.git("rev-parse", "HEAD")
        return f"Commit [{sha[:7]}]({URL}/commit/{sha}) on `{branch}`.\n"


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    """v0.8.0 released from its branch; main carries its own 0.8.0 version commit and new changes."""
    repo = Repo(tmp_path)
    repo.commit("a", "2027-01-01T10:00:00Z", "feat(ui): an old page (#1)")
    repo.git("checkout", "-q", "-b", "release/v0.8.0")
    repo.bump("0.8.0", "2027-01-01T11:00:00Z", "What 0.8.0 brought.")
    repo.git("tag", "v0.8.0")
    repo.git("checkout", "-q", "main")
    repo.commit("b", "2027-01-02T10:00:00Z", "chore(release): bump version to 0.8.0 (#2)")
    repo.commit("c", "2027-01-02T11:00:00Z", "feat(ev): a car can be given a target (#3)")
    repo.commit("d", "2027-01-02T12:00:00Z", "test(ev): cover the target")
    repo.commit("e", "2027-01-02T13:00:00Z", "chore(deps): update")
    repo.commit("f", "2027-01-02T14:00:00Z", "ci(release): faster")
    repo.commit("g", "2027-01-02T15:00:00Z", "fix(plan)!: keep the battery's floor (#4)")
    repo.git("checkout", "-q", "-b", "release/v0.9.0")
    return repo


def _fix(repo: Repo, message: str, when: str) -> None:
    """A fix made on main, then copied onto release/v0.9.0."""
    repo.git("checkout", "-q", "main")
    fix = repo.commit(message.split(":")[0].replace("(", "-").replace(")", ""), when, message)
    repo.git("checkout", "-q", "release/v0.9.0")
    repo.copy(fix, when)


def test_a_version_commit_with_text_says_it_as_written(repo: Repo) -> None:
    repo.bump("0.9.0", "2027-01-04T12:00:00Z", TEXT)
    assert repo.entry() == f"{TEXT}\n\n{repo.link()}"


def test_trailers_are_left_out(repo: Repo) -> None:
    repo.bump("0.9.0", "2027-01-04T12:00:00Z", f"{TEXT}\n\nCo-authored-by: A <a@example.invalid>\nSigned-off-by: B")
    assert repo.entry() == f"{TEXT}\n\n{repo.link()}"


@pytest.mark.parametrize(
    "note", ["Important: restart the add-on after the update.", "Note: the token has to be entered again."]
)
def test_a_closing_note_stays(repo: Repo, note: str) -> None:
    repo.bump("0.9.0", "2027-01-04T12:00:00Z", f"{TEXT}\n\n{note}\n\nCo-authored-by: A <a@example.invalid>")
    assert repo.entry() == f"{TEXT}\n\n{note}\n\n{repo.link()}"


def test_a_body_of_one_note_is_the_text(repo: Repo) -> None:
    repo.bump("0.9.0", "2027-01-04T12:00:00Z", "Breaking: the token has to be entered again.")
    assert repo.entry() == f"Breaking: the token has to be entered again.\n\n{repo.link()}"


def test_a_version_commit_of_trailers_only_counts_as_without_text(repo: Repo) -> None:
    repo.bump("0.9.0", "2027-01-04T12:00:00Z", "Co-authored-by: A <a@example.invalid>")
    assert repo.entry().startswith("- feat(ev): a car can be given a target\n")


def test_without_text_the_titles_since_the_last_release_without_chores_tests_and_ci(repo: Repo) -> None:
    repo.bump("0.9.0", "2027-01-04T12:00:00Z")
    assert repo.entry() == (
        "- feat(ev): a car can be given a target\n"
        "- fix(plan)!: keep the battery's floor\n\n"
        f"{repo.link()}"
    )


def test_without_a_version_commit_the_titles_since_the_last_release(repo: Repo) -> None:
    # A build of main by hand: main's own 0.8.0 version commit is an old release's, not the trial's.
    repo.git("checkout", "-q", "main")
    assert repo.entry("main") == (
        "- feat(ev): a car can be given a target\n"
        "- fix(plan)!: keep the battery's floor\n\n"
        f"{repo.link('main')}"
    )


def test_a_fix_copied_onto_the_release_branch_is_not_a_change_since_the_release(repo: Repo) -> None:
    repo.git("checkout", "-q", "release/v0.8.0")
    repo.git("cherry-pick", "release/v0.9.0")  # the fix of 0.8.x
    repo.git("tag", "v0.8.1")
    repo.git("checkout", "-q", "release/v0.9.0")
    repo.bump("0.9.0", "2027-01-04T12:00:00Z")
    assert repo.entry() == f"- feat(ev): a car can be given a target\n\n{repo.link()}"


def test_a_fix_before_its_version_commit_comes_first(repo: Repo) -> None:
    repo.bump("0.9.0", "2027-01-04T12:00:00Z", TEXT)
    _fix(repo, "fix(ev): the target holds overnight (#5)", "2027-01-05T10:00:00Z")
    assert repo.entry() == (
        "### Fixed since the version before\n\n"
        "- fix(ev): the target holds overnight\n\n"
        "### What this version brings\n\n"
        f"{TEXT}\n\n{repo.link()}"
    )


def test_after_a_fix_its_version_commit_says_what_was_fixed(repo: Repo) -> None:
    repo.bump("0.9.0", "2027-01-04T12:00:00Z", TEXT)
    _fix(repo, "fix(ev): the target holds overnight (#5)", "2027-01-05T10:00:00Z")
    repo.bump("0.9.1", "2027-01-05T10:00:01Z", "The car's target now holds overnight.")
    assert repo.entry() == (
        "### Fixed since the version before\n\n"
        "The car's target now holds overnight.\n\n"
        "### What this version brings\n\n"
        f"{TEXT}\n\n{repo.link()}"
    )


def test_after_a_fix_a_version_commit_without_text_lists_the_fixes(repo: Repo) -> None:
    repo.bump("0.9.0", "2027-01-04T12:00:00Z")
    _fix(repo, "fix(ev): the target holds overnight (#5)", "2027-01-05T10:00:00Z")
    _fix(repo, "test(ev): overnight", "2027-01-05T10:00:01Z")
    repo.bump("0.9.1", "2027-01-05T10:00:02Z")
    assert repo.entry() == (
        "### Fixed since the version before\n\n"
        "- fix(ev): the target holds overnight\n\n"
        "### What this version brings\n\n"
        "- feat(ev): a car can be given a target\n"
        "- fix(plan)!: keep the battery's floor\n\n"
        f"{repo.link()}"
    )


def test_hostile_text_is_passed_on_unchanged(repo: Repo) -> None:
    hostile = 'EOF_ENTRY\n$(touch pwned) `touch pwned` ${{ secrets.X }}\n"quoted" \'single\'\nversion=1.0.0'
    repo.bump("0.9.0", "2027-01-04T12:00:00Z", hostile)
    assert repo.entry() == f"{hostile}\n\n{repo.link()}"
    assert not (repo.path / "pwned").exists()


def test_a_plain_chore_version_commit_counts_too(repo: Repo) -> None:
    # `chore: bump version to …`, as release/v0.9.0 was first cut, also before and after a fix.
    repo.bump("0.9.0", "2027-01-04T12:00:00Z", TEXT, kind="chore")
    assert repo.entry() == f"{TEXT}\n\n{repo.link()}"
    _fix(repo, "fix(ev): the target holds overnight (#5)", "2027-01-05T10:00:00Z")
    repo.bump("0.9.1", "2027-01-05T10:00:01Z", "The car's target now holds overnight.", kind="chore")
    assert repo.entry() == (
        "### Fixed since the version before\n\n"
        "The car's target now holds overnight.\n\n"
        "### What this version brings\n\n"
        f"{TEXT}\n\n{repo.link()}"
    )


def test_a_version_commit_of_another_scope_is_a_change(repo: Repo) -> None:
    repo.bump("0.9.0", "2027-01-04T12:00:00Z", TEXT, kind="chore(deps)")
    assert repo.entry() == (
        "- feat(ev): a car can be given a target\n"
        "- fix(plan)!: keep the battery's floor\n\n"
        f"{repo.link()}"
    )
