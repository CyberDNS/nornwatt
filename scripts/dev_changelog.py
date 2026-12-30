#!/usr/bin/env python3
"""Prints the body of the dev add-on's changelog entry for one commit (sync-hassio-addons.yml).

What the version on trial brings is the text of the release branch's version commit
(`chore(release): bump version to X.Y.Z`, or `chore: …`), as written: its message without the subject line and
without trailers such as Co-authored-by. A version commit without text (made by hand) gets the
titles of the changes since the newest release tag instead, without chores, tests and CI.

After a fix during the trial, the entry first says what was fixed since the version before: the
text of the newer version commit (or the titles of the changes since the version commit before
it), or, for fixes pushed ahead of their version commit, their titles. Then comes what the version
brings. The entry ends with a short line linking the commit and naming the branch.

A version commit belongs to the trial when its version has no release tag yet; that leaves out
the version commits of earlier releases that main carries. "Since the newest release" means the
commits in the history of the commit built that are not in the newest tag's history (release tags
sit on release branches, not on main), without the changes copied there as fixes.

The text is printed as it is and never run: the workflow writes it to a file and prepends that
file to the changelog. Only the standard library, as the workflow runs it with the runner's
python3.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# `chore(release): bump version to X.Y.Z` as RELEASE.md writes it; a plain `chore: …` counts too.
VERSION_SUBJECT = re.compile(r"chore(?:\(release\))?: bump version to (\d+\.\d+\.\d+)(?: \(#\d+\))?")
LEFT_OUT = re.compile(r"(?:chore|test|tests|ci)(?:\([^)]*\))?!?:", re.IGNORECASE)
PR_SUFFIX = re.compile(r"\s*\(#\d+\)$")
# Only real trailers: a hyphenated key ending in "-by" (Co-authored-by, Signed-off-by, Reviewed-by,
# Helped-by, …) or a Change-Id. A closing "Note: …" or "Important: …" is part of the text.
TRAILER = re.compile(r"(?:[A-Za-z]+-)+by: \S|Change-Id: \S", re.IGNORECASE)
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str
    body: str

    @property
    def version(self) -> str | None:
        match = VERSION_SUBJECT.fullmatch(self.subject.strip())
        return match.group(1) if match else None


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout


def newest_tag() -> str | None:
    tags = [t for t in git("tag", "--list", "v[0-9]*.[0-9]*.[0-9]*").split() if TAG.fullmatch(t)]
    return max(tags, key=lambda t: tuple(int(n) for n in TAG.fullmatch(t).groups()), default=None)  # type: ignore[union-attr]


def commits(rev: str, since: str | None) -> list[Commit]:
    """The commits of `rev` not in `since` (all without), oldest first, merges and copies left out."""
    revs = ["--right-only", "--cherry-pick", f"{since}...{rev}"] if since else [rev]
    # NUL ends a field, so no text of a message can pass for a separator.
    out = git("log", "--reverse", "--no-merges", "-z", "--format=%H%x00%s%x00%b", *revs, "--")
    fields = out.split("\0")
    return [Commit(*fields[i : i + 3]) for i in range(0, len(fields) - 2, 3)]


def text(commit: Commit) -> str:
    """The message without its subject line and without a closing block of trailers."""
    paragraphs = re.split(r"\n[ \t]*\n", commit.body.strip())
    if paragraphs and all(TRAILER.match(line) for line in paragraphs[-1].splitlines()):
        paragraphs.pop()
    return "\n\n".join(paragraphs).strip()


def titles(changes: list[Commit]) -> str:
    lines = [
        f"- {PR_SUFFIX.sub('', c.subject.strip())}"
        for c in changes
        if c.version is None and not LEFT_OUT.match(c.subject.strip())
    ]
    return "\n".join(lines)


def entry(rev: str, branch: str, url: str) -> str:
    sha = git("rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}").strip()
    tag = newest_tag()
    released = {t[1:] for t in git("tag", "--list", "v[0-9]*").split()}
    history = commits(sha, tag)
    bumps = [i for i, c in enumerate(history) if c.version and c.version not in released]

    def own_text_or_titles(end: int, start: int) -> str:
        """The version commit's text at `end`, else the titles of the changes since `start`."""
        return text(history[end]) or titles(history[start:end])

    parts: list[str] = []
    if not bumps:
        parts.append(titles(history) or "No changes since the last release.")
    else:
        first, last = bumps[0], bumps[-1]
        if last < len(history) - 1:
            fixed = titles(history[last + 1 :])
        elif len(bumps) > 1:
            fixed = own_text_or_titles(last, bumps[-2] + 1)
        else:
            fixed = ""
        brings = own_text_or_titles(first, 0)
        if fixed:
            parts += ["### Fixed since the version before", fixed, "### What this version brings"]
        parts.append(brings or "No changes since the last release.")
    parts.append(f"Commit [{sha[:7]}]({url}/commit/{sha}) on `{branch}`.")
    return "\n\n".join(parts) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("rev", nargs="?", default="HEAD", help="the commit built (default: HEAD)")
    parser.add_argument("--branch", required=True, help="the branch it was built from")
    parser.add_argument("--repo-url", default="https://github.com/CyberDNS/nornwatt")
    args = parser.parse_args()
    sys.stdout.write(entry(args.rev, args.branch, args.repo_url.rstrip("/")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
