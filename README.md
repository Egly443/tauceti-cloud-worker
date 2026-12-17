# Tau Ceti cloud worker

An automated contributor to [Tau Ceti](https://github.com/TauCetiProject/TauCeti) for one
roadmap area, designed for Claude's cloud (and Codex cloud). Each scheduled run does at most one
job (rebase, fix CI, answer review, or author a new roadmap target) and opens or updates a PR
from the operator's fork. Review and merging stay with Tau Ceti's own pipeline.

The design, its constraints and the pilot questions are in [docs/PROPOSAL.md](docs/PROPOSAL.md);
the build and test plan in [docs/BUILD_PLAN.md](docs/BUILD_PLAN.md).

## How a run works

```
bin/run.py begin   prepare (background) → preflight → self-test → claim → branch → digest
   agent           does the mathematics from work/digest.md and procedures/<job>.md
bin/run.py end     lazy verification of the exact commit → publish → claim update → run record
```

The agent's contract is [AGENTS.md](AGENTS.md). The agent never pushes: `bin/publish.py` checks
the PR description (`Roadmap:` line, completed Quality pass), that verification passed on this
exact commit, and that only `TauCeti/` files changed, before making any of the four writes it
is allowed.

## Setup (once)

1. Fork TauCetiProject/TauCeti to your account, and set `operator`, `fork` and `harness_repo` in
   [config.toml](config.toml), plus the `area` and its `area_paths`.
2. In Claude Code on the web, connect GitHub (`/web-setup`). Only you can grant this.
3. From any Claude Code session in this folder: `bin/bootstrap.py` shows the plan;
   `bin/bootstrap.py --live` creates the harness repository and its `runs` branch, starts the
   cache mirror, and writes `work/scheduled-task.json`.
4. Create the scheduled task from that file with `/schedule`.

Runs start as **dry runs**: `publish_live = false` in config.toml. Read a few run records first
(`bin/summary.py --remote https://github.com/<harness_repo>.git`), then set it to true.

## Safety switches (config.toml)

| Setting | Effect |
|---|---|
| `publish_live` | `true`: push the work branch and open or update PRs. `false`: plan only. |
| `record_runs` | `true`: push run records, claims and self-test results to the `runs` branch. |
| `max_open` | Most of your PRs open in the area at once. |

## Tests

```
uv venv .venv && uv pip install --python .venv/bin/python pytest pyyaml
.venv/bin/python -m pytest -q          # offline: fixtures, throwaway git repos, stand-in tools
.venv/bin/python -m pytest -q -m live  # anonymous read-only GitHub reads, and real Lake on a mirror
```

No test writes to GitHub: live tests run without a token, so GitHub refuses any write.

## Files

| Path | Role |
|---|---|
| `bin/run.py` | The run driver (begin, end, giveup) |
| `bin/preflight.py`, `bin/scoreboard.py` | Pick the job from GitHub state, read review scoreboards |
| `bin/digest.py` | The compact context the agent starts from |
| `bin/prepare.sh`, `bin/verify-lazy.sh`, `bin/verify_result.py` | Tools, caches, lazy verification |
| `bin/mirror-build.py`, `bin/mirror-fetch.py`, `.github/workflows/mirror.yml` | The closure-only cache mirror |
| `bin/publish.py`, `.github/workflows/publish.yml` | Publishing, and the fallback publisher |
| `bin/ghrest.py` | The only GitHub client: anonymous reads, guarded writes |
| `bin/runlog.py`, `bin/claims.py`, `bin/runsbranch.py` | Run records and claims on the `runs` branch |
| `bin/bootstrap.py`, `bin/summary.py`, `setup.sh` | Setup, weekly summary, environment setup script |
| `AGENTS.md`, `CLAUDE.md`, `procedures/`, `task-prompt.md` | What the agent reads |
