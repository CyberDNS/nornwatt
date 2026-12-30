"""A throwaway git repository with fixed commit times, for the release scripts in scripts/."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent.parent / "scripts"


class Repo:
    def __init__(self, path: Path, *scripts: str) -> None:
        self.path = path
        (path / "scripts").mkdir()
        for script in scripts:
            shutil.copy(SCRIPTS / script, path / "scripts" / script)
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        }
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str, when: str | None = None) -> str:
        env = dict(self.env)
        if when:
            env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
        result = subprocess.run(
            ["git", *args], cwd=self.path, env=env, capture_output=True, text=True, check=True
        )
        return result.stdout.strip()

    def commit(self, name: str, when: str, message: str | None = None) -> str:
        """A commit adding the file `name`; its message is `name` unless given."""
        (self.path / name).write_text(name)
        self.git("add", name)
        self.git("commit", "-q", "--cleanup=verbatim", "-m", message or name, when=when)
        return self.git("rev-parse", "HEAD")

    def bump(self, version: str, when: str, text: str = "", kind: str = "chore(release)") -> str:
        """A release branch's version commit: pyproject.toml names `version`, `text` is its body."""
        (self.path / "pyproject.toml").write_text(f'[project]\nname = "x"\nversion = "{version}"\n')
        self.git("add", "pyproject.toml")
        subject = f"{kind}: bump version to {version}"
        message = f"{subject}\n\n{text}" if text else subject
        self.git("commit", "-q", "--cleanup=verbatim", "-m", message, when=when)
        return self.git("rev-parse", "HEAD")

    def copy(self, commit: str, when: str) -> None:
        """A fix of main copied onto the checked-out branch: authored then, committed `when`."""
        env = dict(self.env, GIT_COMMITTER_DATE=when)
        subprocess.run(
            ["git", "cherry-pick", commit], cwd=self.path, env=env, capture_output=True, check=True
        )

    def run(self, script: str, *args: str) -> subprocess.CompletedProcess[str]:
        runner = sys.executable if script.endswith(".py") else "bash"
        return subprocess.run(
            [runner, f"scripts/{script}", *args], cwd=self.path, env=self.env, capture_output=True, text=True
        )
