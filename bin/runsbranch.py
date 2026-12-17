"""Read and update files on the harness repository's `runs` branch (run log, claims, self-test).

Every write is: fetch the branch, apply a change, commit, push without force. If another run
pushed first, the push is rejected as non-fast-forward; we re-fetch, re-apply the change to the
new state and try again, so concurrent runs never overwrite each other (docs/PROPOSAL.md §3.4).

Pushing is refused unless the remote is a local path (tests use a throwaway bare repository) or
the caller passes live=True. Without push permission, changes are committed in the local clone
only and reported as planned.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

BRANCH = "runs"


class Conflict(RuntimeError):
    """The change could not be applied after the allowed number of attempts."""


def is_local(remote: str) -> bool:
    return remote.startswith("/") or remote.startswith("file://")


@dataclass
class RunsBranch:
    remote: str
    branch: str = BRANCH
    live: bool = False
    workdir: Path | None = None
    author: tuple = ("tauceti-cloud-worker", "tauceti-cloud-worker@users.noreply.github.com")
    planned: list = field(default_factory=list)
    pushes: int = 0

    def __post_init__(self):
        if self.workdir is None:
            self.workdir = Path(tempfile.mkdtemp(prefix="runs-branch-"))
        self.workdir = Path(self.workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)

    @property
    def may_push(self) -> bool:
        return self.live or is_local(self.remote)

    # ---- git plumbing ------------------------------------------------------------------

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME=self.author[0], GIT_AUTHOR_EMAIL=self.author[1],
                   GIT_COMMITTER_NAME=self.author[0], GIT_COMMITTER_EMAIL=self.author[1])
        return subprocess.run(["git", "-C", str(self.workdir), *args], env=env, check=check,
                              capture_output=True, text=True)

    def _sync(self) -> None:
        """Make the work tree equal the remote branch, or an empty orphan if it doesn't exist."""
        if not (self.workdir / ".git").exists():
            self._git("init", "-q")
            self._git("remote", "add", "origin", self.remote)
        fetched = self._git("fetch", "-q", "--depth=1", "origin", self.branch, check=False)
        if fetched.returncode == 0:
            self._git("checkout", "-q", "-B", self.branch, "FETCH_HEAD")
            self._git("reset", "-q", "--hard", "FETCH_HEAD")
            self._git("clean", "-qfdx")
        else:  # the branch doesn't exist yet
            self._git("checkout", "-q", "--orphan", self.branch)
            self._git("rm", "-rqf", "--ignore-unmatch", ".")
            self._git("clean", "-qfdx")

    # ---- public API --------------------------------------------------------------------

    def read(self, path: str) -> str | None:
        self._sync()
        f = self.workdir / path
        return f.read_text() if f.exists() else None

    def update(self, change: Callable[[Path], str | None], attempts: int = 4) -> bool:
        """Apply `change(worktree) -> commit message | None` and push. Returns True if a commit
        was made. `change` must be safe to run again on a newer state (it is, after a lost race)."""
        for _ in range(attempts):
            self._sync()
            message = change(self.workdir)
            if message is None:
                return False
            self._git("add", "-A")
            if not self._git("status", "--porcelain").stdout.strip():
                return False
            self._git("commit", "-qm", message)
            if not self.may_push:
                self.planned.append({"push": f"{self.remote} {self.branch}", "message": message})
                return True
            pushed = self._git("push", "-q", "origin", f"HEAD:refs/heads/{self.branch}", check=False)
            if pushed.returncode == 0:
                self.pushes += 1
                return True
            if "rejected" not in pushed.stderr and "fetch first" not in pushed.stderr \
                    and "non-fast-forward" not in pushed.stderr:
                raise RuntimeError(f"push failed: {pushed.stderr.strip()}")
        raise Conflict(f"could not apply the change after {attempts} attempts")
