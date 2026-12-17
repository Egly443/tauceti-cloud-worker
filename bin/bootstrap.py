#!/usr/bin/env python3
"""One-time setup for a new operator (PROPOSAL §4.1), run from any Claude Code session.

    bootstrap.py            print every step and what it would run (default; changes nothing)
    bootstrap.py --live     do it

Steps, each skipped when already done:
  1. check `gh` is logged in as config.toml's `operator`, and that the fork exists
  2. create the harness repository (private) from this folder and push it
  3. create its `runs` branch
  4. point config.toml at the mirror (releases/latest/download), turn on record_runs, push
  5. start the cache-mirror workflow once
  6. write work/scheduled-task.json: the scheduled task to create

A plain script can't create a Claude scheduled task: that takes Claude Code's own scheduling
(`/schedule`, or the scheduling tool in a session), using the file from step 6. It also can't
connect GitHub to Claude's cloud (`/web-setup`), a credential grant only the user can make.
publish_live stays false: turning publishing on is a separate, deliberate change.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runsbranch import RunsBranch  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CRON = "7 * * * *"  # hourly, at :07


@dataclass
class Step:
    name: str
    done: Callable[[], bool]
    do: Callable[[], None]
    shows: str


def sh(*cmd: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(list(cmd), cwd=cwd, capture_output=True, text=True, check=check)


def ok(*cmd: str, cwd: Path | None = None) -> bool:
    return subprocess.run(list(cmd), cwd=cwd, capture_output=True, text=True).returncode == 0


def set_config(root: Path, key: str, value) -> bool:
    """Set `key = value` in config.toml; True if the file changed."""
    f = root / "config.toml"
    text = f.read_text()
    line = f"{key} = {json.dumps(value)}"
    new, n = re.subn(rf"^{re.escape(key)}\s*=.*$", line, text, flags=re.M)
    if n == 0:
        new = text.rstrip("\n") + f"\n{line}\n"
    if new != text:
        f.write_text(new)
        return True
    return False


def task_spec(cfg: dict, root: Path) -> dict:
    return {
        "name": f"Tau Ceti {cfg['area']} worker",
        "cron": CRON,
        "prompt": (root / "task-prompt.md").read_text(),
        "repositories": [cfg["harness_repo"], cfg["upstream"], cfg["roadmap_repo"], cfg["claims_repo"], cfg["fork"]],
        "environment": "the Default environment, or a Tau Ceti environment that allows the Lean cache hosts",
        "note": "Create with /schedule or the scheduling tool in a Claude Code session; a script can't.",
    }


def steps(cfg: dict, root: Path, runs_remote: str | None) -> list[Step]:
    harness, operator = cfg["harness_repo"], cfg["operator"]
    mirror_url = f"https://github.com/{harness}/releases/latest/download"
    remote = runs_remote or f"https://github.com/{harness}.git"

    def login_matches():
        r = sh("gh", "api", "user", "--jq", ".login", check=False)
        if r.returncode or r.stdout.strip().lower() != operator.lower():
            raise SystemExit(f"bootstrap: gh is logged in as {r.stdout.strip() or 'nobody'}, "
                             f"config.toml's operator is {operator}: run `gh auth login` first")
        if not ok("gh", "repo", "view", cfg["fork"]):
            raise SystemExit(f"bootstrap: fork {cfg['fork']} not found: fork {cfg['upstream']} first")

    def make_runs_branch():
        RunsBranch(remote, live=True).update(lambda tree: (
            (tree / "README.md").write_text("Run records, claims and self-test results. Written by runs.\n"),
            "runs branch")[1])

    def point_config():
        changed = set_config(root, "mirror_url", mirror_url) | set_config(root, "record_runs", True)
        if changed:
            sh("git", "add", "config.toml", cwd=root)
            sh("git", "commit", "-qm", "config: use the cache mirror and record runs", cwd=root)
            sh("git", "push", "-q", "origin", "HEAD", cwd=root)

    def write_task():
        out = root / "work" / "scheduled-task.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(task_spec(cfg, root), indent=2))

    def config_done():
        text = (root / "config.toml").read_text()
        return f'mirror_url = "{mirror_url}"' in text and re.search(r"^record_runs = true$", text, re.M) is not None

    return [
        Step("check the GitHub login and fork", lambda: False, login_matches,
             f"gh api user (must be {operator}); gh repo view {cfg['fork']}"),
        Step("create the harness repository", lambda: ok("gh", "repo", "view", harness),
             lambda: sh("gh", "repo", "create", harness, "--private", "--source", str(root), "--push", "--remote", "origin"),
             f"gh repo create {harness} --private --source {root} --push"),
        Step("create the runs branch", lambda: ok("git", "ls-remote", "--exit-code", remote, "refs/heads/runs"),
             make_runs_branch, f"push an initial commit to {remote} branch runs"),
        Step("point config.toml at the mirror", config_done, point_config,
             f"mirror_url = {mirror_url}; record_runs = true; commit and push"),
        Step("start the cache mirror", lambda: ok("gh", "release", "view", "-R", harness),
             lambda: sh("gh", "workflow", "run", "mirror.yml", "-R", harness),
             f"gh workflow run mirror.yml -R {harness}"),
        Step("write the scheduled-task spec", lambda: (root / "work" / "scheduled-task.json").exists(), write_task,
             f"work/scheduled-task.json ({CRON}, five repositories, task-prompt.md)"),
    ]


def main(argv=None) -> int:
    from preflight import load_config
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", action="store_true", help="make the changes (default: print the plan)")
    ap.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    ap.add_argument("--runs-remote", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    cfg = load_config(args.root / "config.toml")
    for i, step in enumerate(steps(cfg, args.root, args.runs_remote), 1):
        if not args.live:
            print(f"{i}. {step.name}\n     would run: {step.shows}")
            continue
        if step.done():
            print(f"{i}. {step.name}: already done")
            continue
        step.do()
        print(f"{i}. {step.name}: done")
    if args.live:
        print("\nNext, in a Claude Code session: create the scheduled task from work/scheduled-task.json "
              "(/schedule). Publishing stays off until you set publish_live = true.")
    else:
        print("\nDry run: nothing was changed. Run with --live to do it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
