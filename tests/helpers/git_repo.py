"""A throwaway git repository with fixed commit times, for the release scripts in scripts/."""

from __future__ import annotations

import os
import shutil
import subprocess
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

    def commit(self, name: str, when: str) -> str:
        (self.path / name).write_text(name)
        self.git("add", name)
        self.git("commit", "-q", "-m", name, when=when)
        return self.git("rev-parse", "HEAD")

    def copy(self, commit: str, when: str) -> None:
        """A fix of main copied onto the checked-out branch: authored then, committed `when`."""
        env = dict(self.env, GIT_COMMITTER_DATE=when)
        subprocess.run(
            ["git", "cherry-pick", commit], cwd=self.path, env=env, capture_output=True, check=True
        )

    def run(self, script: str, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", f"scripts/{script}", *args], cwd=self.path, env=self.env, capture_output=True, text=True
        )
