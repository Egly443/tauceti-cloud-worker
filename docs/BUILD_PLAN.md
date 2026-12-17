# Build and test plan

How the harness in `docs/PROPOSAL.md` gets built, in what order, and how each piece is tested
without being able to change anything on GitHub.

## Safety rails (apply to every stage)

1. **No credentials in tests.** Live checks run with `GH_TOKEN`, `GITHUB_TOKEN` and `gh` credentials
   removed. GitHub then refuses every write, so safety does not depend on our code being right.
   Anonymous reads are limited to 60 requests an hour, which is plenty.
2. **One HTTP client, GET-only by default.** Every GitHub call goes through `bin/ghrest.py`. It
   refuses any non-GET request unless it was constructed with `allow_writes=True`, which only
   `publish.py --live` and `bootstrap.py --live` do. Tests assert this.
3. **Dry run is the default** for every script that could write (`publish.py`, `bootstrap.py`, claim
   writes): it prints the plan and exits. `--live` is needed to act, and tests never pass it.
4. **Offline first.** Unit tests replay recorded responses from `tests/fixtures/` and make no network
   calls. Fixtures are recorded once, anonymously, with `bin/record_fixtures.py`.
5. **Git writes go to throwaway local repositories** (`git init --bare` in a temp dir) in tests,
   never to a real remote.
6. **Nothing is pushed to GitHub** (no harness repository, no scheduled task) without the user's
   explicit approval at stage 8.

## Stages

| Stage | Files | Depends on | Read-only test |
|---|---|---|---|
| **0. Foundations** | `config.toml`, `bin/ghrest.py`, `bin/record_fixtures.py`, `tests/conftest.py` | — | Unit: GET-only guard, fixture key naming, replay mode never touches the network. Live: one anonymous GET |
| **1. Read path** | `bin/scoreboard.py`, `bin/preflight.py` | 0 | Unit: real scoreboards (PR #57277: blocking → stale → green), synthetic CI states, job cascade. Live: anonymous `preflight.py --dry-run` prints the job it would pick |
| **2. Context** | `bin/digest.py` | 0, 1 | Unit: digest built from recorded README/STATUS/AGENTS files is complete and under a size budget |
| **3. State** | `bin/runlog.py`, `bin/claims.py` | 0 | Unit: run record schema; claims expiry, renewal, race (non-fast-forward) against a local bare repo |
| **4. Verification** | `bin/prepare.sh`, `bin/verify-lazy.sh`, `bin/mirror-fetch.py` | 0 | `bash -n` syntax checks; `verify-lazy.sh` in `direct` mode on a real local change (laptop, slow disk: run rarely); `mirror-fetch.py` against a local `http.server` serving fake release files |
| **5. Publishing** | `bin/publish.py` | 0, 3, 4 | Unit: refuses without a passing `verify.json`; dry run prints the exact REST calls and PR body (Roadmap line, Quality pass block, attribution); branch push goes to a local bare repo |
| **6. Agent text** | `AGENTS.md`, `CLAUDE.md`, `procedures/*.md`, `task-prompt.md`, `.claude/settings.json` | 1–5 | Unit: every script a procedure names exists; settings JSON is valid and has the timeout env block; no procedure names `tauceti-local-checks` |
| **7. Automation** | `.github/workflows/mirror.yml`, `.github/workflows/publish.yml`, `bin/bootstrap.py`, `bin/summary.py`, `setup.sh`, `README.md` | all | Unit: workflows parse; `bootstrap.py` dry run prints the repo, workflow and scheduled-task request it would make; `summary.py` over a sample run log; `bash -n setup.sh` |
| **8. End-to-end dry run, then pilot** | — | all | Local: a full run with `--dry-run` from preflight to the publish plan. Then, **only with approval**: create the GitHub repository and a cloud task with publishing off, and answer the pilot questions |

Stages 2–3 can be built in either order; 4 is independent of 1–3 and can proceed in parallel.

## Running the tests

```bash
.venv/bin/python -m pytest -q                 # offline unit tests (default)
.venv/bin/python -m pytest -q -m live         # anonymous live reads (no token)
```

## Status (2026-12-17)

Stages 0–7 built and tested: 216 offline tests, 2 read-only live tests. Stage 8 (end-to-end and
cloud pilot) is next; see PROPOSAL.md section 10. Since the audit against guiding principle 1
(PROPOSAL.md 2.1), the self-test is a seconds-long probe rather than a whole verification, and the
mirror rebuilds daily.
