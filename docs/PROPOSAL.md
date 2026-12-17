# A cloud-native Tau Ceti worker: proposal for review by the Tau Ceti maintainers

**Goal.** Author and maintain Tau Ceti PRs for one roadmap area (here ArithmeticRamseyTheory) from
a cloud agent environment, at a fraction of the wall-clock and disk cost of the reference
`tauceti` worker on a small host. It must fit within what the cloud environment actually allows,
and it must follow every Tau Ceti rule. The design targets **Claude Code's cloud environment**
first and also runs on **OpenAI's Codex cloud (from ChatGPT)**: everything except a thin platform
adapter is shared (section 9).

**Status (2026-12-17):** a working prototype, not yet run in the cloud. Stages 0–7 of
[BUILD_PLAN.md](BUILD_PLAN.md) are built and pass 216 offline tests plus 2 read-only live tests
(anonymous GitHub reads; real Lake reading a mirror over localhost). Nothing has been pushed,
scheduled or published from it. Section 7 lists what only a cloud pilot can confirm; section 10
lists the work that remains.

---

## 0. Summary for maintainers

**What it is.** A small Python harness that lets one operator contribute to one roadmap area from
a cloud agent session (Claude Code on the web, or Codex cloud), on a schedule, with no full-library
cache. Each run does at most one job (rebase, fix CI, answer review, or author one roadmap
target), and opens or updates a PR from the operator's fork. It is a *client* of the project: it
adds nothing to TauCeti, TauCetiRoadmap or TauCetiTools, and it goes through the same CI, review
rubrics and merge queue as every other PR.

**Why.** The reference worker needs the whole compiled library locally (about 60 GB and hours of
disk work per round on a small host, section 1). A contribution to one area needs Mathlib's cache
and a handful of TauCeti modules.

**What we would like from you.**
1. A view on the guiding principle in 2.1: local checks scoped to the change, with the full build
   left to CI. In particular, whether the evidence each PR states (3.3) is acceptable.
2. Whether TauCetiWorker could offer a diff-scoped `tauceti verify` mode (2.1, finding A), so
   external clients don't re-read the whole library to check a 20-line change.
3. Any rule in section 6 we have missed or misread.
4. Whether the coordination model (3.4: read the shared claims and intentions, keep our own claims
   in our own repository) is acceptable for a non-worker client.

The questions are collected in section 11.

---

## 1. What went wrong locally, and why

| # | Pitfall seen in the 2026-12-16/17 session | Root cause |
|---|---|---|
| P1 | 8+ hours before the agent first ran | Every worker round hydrates **all 71,790 TauCeti modules** (~50 GB unpacked, ~60 GB with Mathlib) onto a spinning disk |
| P2 | Disk nearly filled; the default 25% cache cap is below the store size | The full-library cache does not fit a 192 GB disk at 25%, nor any 30 GB cloud disk |
| P3 | Each local check hit the agent's 1-hour Bash timeout | `lake build --iofail` re-checks all 72k modules; the worker turns off its lazy mode whenever it has installed the full cache |
| P4 | Three rounds died at `lake env lean --version` (120 s) | A toolchain download inside a timed probe; TauCeti bumps toolchains often |
| P5 | The agent hit `OAuth token revoked`, twice | The worker's credential copy has no refresh token; it expired once during a 3-hour cache phase and again about 7 hours into a round, during verification, just before the push |
| P6 | Needed a newer bubblewrap, user namespaces, OverlayFS | The shared-Mathlib design, solving a multi-worker fleet problem we don't have |
| P7 | Background contention (Update Manager, cleanup collector, updatedb) | Shared desktop host |

The ArithmeticRamseyTheory files need almost none of that. Measured on `origin/main`: the
TauCeti import closure of `Ramsey/Deuber`, `Ramsey/MPCSet` and `VanDerWaerden` is **4 modules**,
and only **1 module** imports them. Verification needs Mathlib's prebuilt cache (~7.2 GB unpacked)
plus about 5 TauCeti modules, not 72,000.

## 2. What the cloud environment allows (researched)

From the Claude Code docs ([cloud environments][env], [Claude Code on the web][web],
[scheduled tasks][routines]):

- **Machine:** a fresh Ubuntu 24.04 x86_64 **VM** per session, roughly **4 vCPU, 16 GB RAM,
  30 GB disk** (the docs call these approximate and changeable). Docker is preinstalled. You don't
  get a shell yourself: Claude runs every command.
- **Setup script:** runs as root before Claude starts. If it finishes in about 5 minutes,
  **the resulting filesystem is snapshotted** and reused by later sessions. The snapshot is
  rebuilt when the script or the network list changes, or after about 2 days.
- **Network:** None, Limited or Full. Limited covers the package registries and GitHub, plus any
  domains you list (`*.` wildcards work). Everything goes through an HTTP proxy with rate
  limiting.
- **GitHub:** through a proxy, and your token never enters the VM. **Only branches can be
  pushed**: tags, other ref namespaces and branch deletions are rejected. **GraphQL is blocked**,
  so `gh pr create`, `gh pr view` and `gh issue` fail. Use REST through `gh api`, which works
  without a token of your own for **attached** repositories. Unattached repositories, even
  public ones, get a 403 "GitHub access to … is not enabled for this session", archive downloads
  included. Every repository the harness reads must therefore be attached to the task.
  `/web-setup` connects with your own `gh` token rather than the GitHub App. Pushing to a
  repository other than the attached ones isn't covered by the docs.
- **Timeouts:** foreground commands default to 2 minutes, up to 10, raisable with
  `BASH_DEFAULT_TIMEOUT_MS` and `BASH_MAX_TIMEOUT_MS`. Setting `BASH_DEFAULT_TIMEOUT_MS` above
  1,800,000 ms also lengthens the background-command limit. SessionStart hooks are cancelled
  after 600 s unless given a timeout. An idle VM pauses "after a few minutes without activity"
  and can later be reclaimed; running processes don't survive a reclaim. Maximum session length
  and maximum scheduled-run length are **not stated**.
- **Default allowlist (Limited):** includes `github.com`, `api.github.com`,
  `raw.githubusercontent.com`, `objects.githubusercontent.com`,
  `release-assets.githubusercontent.com`, `codeload.github.com`, the Python, Rust and Ubuntu
  mirrors, and Cloudflare R2 (`*.r2.cloudflarestorage.com`). **No Lean, Mathlib or Tau Ceti host
  is included**, and there's no `*.githubusercontent.com` wildcard. A blocked host returns HTTP 403
  with `x-deny-reason: host_not_allowed`.
- **Isolation tooling:** Docker is installed. Whether user namespaces or bubblewrap work is not
  stated. The harness doesn't need either.
- **Scheduled tasks:** cron, API or GitHub-event triggers, **at most once an hour**. Each
  repository is cloned fresh per run. They run in auto mode, under your GitHub identity, and
  draw on your subscription. This is a research preview.
- **Anthropic API keys used from scripts inside the session** are blocked under Limited network
  since the week of 2026-12-14. That doesn't matter here: the cloud session's own Claude is the
  author, so there's no nested `claude -p` and no API key.

Consequences for the design:

1. The 60 GB full-library cache is **impossible** (30 GB disk). Lazy, closure-only builds are
   mandatory. That's good news, because they are also what makes this fast.
2. The worker's claim leases (`refs/tauceti-claims/*` pushes) **cannot be written**. Coordination
   must use reads plus branch-only writes.
3. Every GitHub interaction has to go through REST. GraphQL is unavailable.
4. The shared-Mathlib bubblewrap sandbox isn't needed: one VM is one worker.

### 2.1 Guiding principles

1. **No massive local runs; don't duplicate CI.** Every PR already gets Tau Ceti's sandboxed
   full build, audits and lint in CI. A run does locally only what it needs to be confident the
   change will pass there: compile the changed modules and their importers from cache, check their
   axioms and the source guard, and lint the touched modules. Anything whose cost scales with the
   whole library (a full `lake build`, re-checking 72,000 modules, hydrating the full cache,
   re-scanning every source file) is CI's job and is not repeated. Where the project's own tool
   still does whole-library work, the harness records it as a gap and asks for a scoped mode,
   rather than routing around the project's checks (finding A below).
2. **The project's rules first.** Roadmap gating, the PR template, no stacking, no human-owned
   paths, standard axioms only (section 6). The harness enforces these in code before any write.
3. **Fixed steps are code, judgement is the agent's.** Job choice, claims, verification and
   publishing are deterministic scripts; the agent writes mathematics and PR text.
4. **Read-only by default, honest evidence always.** Fresh installs only dry-run
   (`publish_live = false`). Each PR states exactly what was checked locally and never claims
   `self-tested`.
5. **Cheap when idle.** A run with nothing to do ends at preflight, within a minute.

**Audit against principle 1** (prototype as of 2026-12-17):

| Step | What it touches | Duplicates CI? | Decision |
|---|---|---|---|
| Mathlib | Prebuilt cache, only what's missing (`lake exe cache get`) | No: CI fetches it too, but this is a download, not a build | Keep |
| TauCeti | Revision map plus the artifacts the change needs; never the full cache | No | Keep |
| Agent iteration | `lake env lean <file>` on the files being edited | No | Keep |
| Final build | Changed modules and their importers (`tauceti verify --lazy-build`) | Partly: CI rebuilds these too, but a failure here saves a CI cycle and a review round | Keep, scoped |
| Axioms, source guard, lint | Changed modules | Partly, same reason | Keep, scoped |
| **A. `tauceti verify` whole-tree reads** | It fingerprints every file in the checkout for its evidence store, and its import-header audit (`check-imports.py`) inventories all ~73,000 sources, even in lazy mode | **Yes**: CI runs the import audit on every PR | Gap, measured: about 1 GB read and over 45 minutes on a spinning disk; probably a few minutes on a cloud SSD. Asked upstream for a diff-scoped mode (question 2) rather than bypassing the project's checks |
| Self-test | Was a full `tauceti verify` on an unchanged checkout | Yes | **Changed:** now a seconds-long probe (entry point and flags, toolchain, cache service, Mathlib cache); cached per toolchain and Mathlib pin |
| Mirror (`mirror.yml`) | The area's closure only, on a GitHub runner | No | Changed from every 6 hours to **daily**, skipped when the newest mirror is already for `main` |
| Fallback publisher (`publish.yml`) | Re-verifies the branch on a runner | Repeats the session's own check, not CI's | Kept, but only for platforms that can't open PRs themselves (9.3) |
| Digest (`git grep` at `main`) | Text search for the target's names | No | Keep (seconds on SSD) |
| `lake test`, full `lake lint` | Whole library | Yes | **Not run** locally |

## 3. Architecture

```
Scheduled task "tauceti-arith" (hourly, e.g. 07 * * * *)
  repos: Egly443/tauceti (fork, working copy; pushes go here)
         Egly443/tauceti-cloud-worker (this harness: setup, procedures, helpers, run log)
         TauCetiProject/TauCeti, TauCetiProject/TauCetiRoadmap,
         TauCetiProject/tauceti-claims (attached read-only, so REST and git reads aren't refused)
  env:   the Default environment (zero-config, §4.1), or a Tau Ceti environment with the four
         cache hosts allowed and a setup script, when one exists

Run
 ├─ 0. preflight.py      deterministic, cheap: survey own PRs + area state via REST, pick ONE job
 │                       (or exit "nothing to do" in under a minute, spending almost no usage)
 ├─ 1. prepare.sh &      BACKGROUND: toolchain for the checkout's pin; Mathlib cache top-up;
 │                       TauCeti revision map (overlaps with steps 1b–2, see 5.1)
 ├─ 1b. digest.py        compact job context: target section, frontier, signatures, template, peers
 ├─ 2. Claude does the job, following TauCetiWorker's own prompt for that kind of job,
 │     iterating on single files (`lake env lean <file>`) rather than builds
 ├─ 3. verify-lazy.sh    changed modules + importers + closure; guards; lint on touched modules
 └─ 4. publish.py        push branch to fork; open/update the PR via REST; write the run record
```

### 3.1 Harness repository (`Egly443/tauceti-cloud-worker`)

Small and human-reviewed. No Lean in it.

- `setup.sh`: the environment setup script (section 4).
- `AGENTS.md`: the run contract, one file for every agent. Pick a job only from preflight, follow
  the matching procedure, never break the integrity rules in section 6. Codex reads it natively, and
  so does Claude Code from v2.1.277 when no `CLAUDE.md` is present. A one-line `CLAUDE.md` containing
  `@AGENTS.md` is kept beside it anyway (9.2 explains why). A scheduled task clones its
  repositories side by side, and Claude only loads instruction files from its working folder and
  above. So the task prompt starts by reading the harness `AGENTS.md` by path, and Claude works
  from the harness folder, treating the TauCeti checkout as a subfolder it operates on.
- `procedures/`: one file per job, named after it (`author.md`, `fix.md`, `fix-ci.md`,
  `rebase.md`), plus `local-verification.md`. They follow TauCetiWorker's `prompts/` in substance
  and add the cloud specifics: the run driver, lazy verification, the branch prefix.
- **`bin/run.py`, the run driver.** It does every fixed step itself, so the model only does the
  mathematics and can't skip a step:
  - `run.py begin`: start `prepare.sh` in the background; preflight; the self-test (once per
    toolchain and Mathlib pin, cached in `selftest.json` on the `runs` branch; a broken verifier
    ends the run as `verify-broken` before any agent time); claim the target; check out the branch
    from upstream `main` (or the PR's branch, saving its current description); write the digest.
  - The agent works from `work/digest.md` and `procedures/<job>.md`, commits, and writes
    `work/pr-body.md` and `work/publish.json`.
  - `run.py end`: verify the exact commit, publish, attach the PR to the claim, write the run
    record. A failed check returns to the agent (at most 3 attempts), then the run gives up and
    releases the claim. `run.py giveup` records an honest give-up.
- `bin/preflight.py`, `bin/digest.py`, `bin/verify-lazy.sh`, `bin/publish.py`, `bin/scoreboard.py`,
  `bin/claims.py`: deterministic helpers, so the model spends its budget on mathematics, not plumbing.
- **Two switches in `config.toml`:** `publish_live` (really push and open PRs) and `record_runs`
  (push run records and claims to the `runs` branch). Both start false, so a fresh install is a
  dry run; the task prompt never passes `--live`.
- `state/`: nothing. State lives on GitHub (PRs, comments, branches) and in a small `runs` branch
  of this repository for the run log, which is a branch push and therefore allowed.
- `bin/runlog.py`: a context manager every helper and procedure step runs under. It appends one
  JSON line per run to `runs/YYYY-MM.jsonl` on the `runs` branch, with per-phase timings
  (section 5.2).

### 3.2 Job selection (preflight)

This mirrors the reference worker's cascade, restricted to what one operator needs:

1. **Rebase**: one of our PRs conflicts with `main`.
2. **Fix CI**: one of our PRs has a failed `pr-build / …` check on its current head
   (`GET /repos/{o}/{r}/commits/{sha}/check-runs`). TauCeti's PR checks are `pr-build /
   pick-runner` and `pr-build / sandboxed-build`, alongside housekeeping checks (`reconcile`,
   `cleanup`, `rebuild`) that are routinely `cancelled` or `skipped`. Only a `failure` conclusion
   on a `pr-build / …` check counts as red; queued, cancelled and skipped checks don't.
3. **Fix review**: current-head review findings on one of our PRs. Parse the head-pinned
   scoreboard comment with REST `GET /issues/{n}/comments`, accepting only boards from
   `@TauCetiProject/reviewers` signers or the review Apps, as the worker does.
4. **Author**: only if open PRs in the area are fewer than `MAX_OPEN` (default 2). The target comes
   from the area's `README.md` and `STATUS.md` frontier, minus anything taken (section 3.4).
5. **Nothing to do**: exit straight away.

The same code runs at the start of every hourly run, so fixes follow review within an hour,
without needing GitHub event triggers on the upstream repository (which would require installing
the Claude App on the TauCetiProject org).

### 3.3 Builds and verification: closure-only by design

- **Toolchain:** `elan` comes from the snapshot. `prepare.sh` runs
  `elan toolchain install $(cat lean-toolchain)` *before* any timed Lean probe, so P4 can't
  happen. In a datacentre a toolchain downloads in seconds.
- **Mathlib:** `lake exe cache get` (from `cache.mathlib.org`). That's about 5 GB to download and
  7.2 GB unpacked, a few minutes on datacentre bandwidth. Every run clones TauCeti fresh, so a
  cache unpacked at setup time is in the wrong folder. What the snapshot can keep is Mathlib's
  downloaded archives in `~/.cache/mathlib`: the setup script fills that for current `main`'s
  Mathlib pin when it fits the 5-minute budget (`timeout 200 … || true`). Each run then runs
  `lake exe cache get` in its own clone, which only downloads what's missing (nothing, if the pin
  hasn't moved) and unpacks into `.lake`, about 1–3 minutes.
- **TauCeti:** never the full cache. Fetch the **revision map** only
  (`lake cache get --mappings-only`, from `cache.taucetiproject.org`). Lake then downloads the
  artifacts of exactly the modules the build needs. This is the worker's own `--lazy-build`
  path. If `tauceti verify --lazy-build --json` runs in the VM (the worker CLI is installed by the
  setup script), use it as is. Otherwise `verify-lazy.sh` reproduces its plan: changed modules,
  plus their transitive importers, plus lint modules.
- **Checks before publishing:** the project's own `tauceti verify --lazy-build --base <merge-base>
  --json`, which builds the changed modules and their importers from cache, then runs the source
  guard, the axiom check (standard axioms only, no `sorry`), the module-system check and lint on
  the touched modules. **The full-library build, `lake test` and full lint are left to Tau Ceti's
  CI**, which runs on every PR regardless (principle 1, 2.1). This is the same split TauCeti's PR
  CI already makes ("PR builds lint only the modules a change touches").
- **Evidence in the PR:** `publish.py` refuses to publish unless `verify.json` shows every phase
  passed on this exact commit against the current merge-base. The PR description states what was
  checked locally, for example: *"Local checks: lazy build of the changed modules and their
  importers, source guard, axioms, module system, lint on touched modules (`tauceti verify
  --lazy-build`). Full build, `lake test` and full lint: left to CI."* The harness **never applies
  `self-tested`**, because that label claims the full `lake build --iofail && lake test && lake
  lint`.
- **Timeouts:** set `BASH_DEFAULT_TIMEOUT_MS` and `BASH_MAX_TIMEOUT_MS` to 2,700,000 ms (45 min).
  This raises both the foreground limit and the background limit, which follows the default once
  it's above 30 minutes. Run verification in the foreground, as TauCetiWorker's prompt asks, which
  also keeps the session active against idle pausing. Cap each job at a wall-clock budget, so a
  stuck build fails cleanly instead of reaching the 1-hour wall seen locally (P3).

Disk budget: clone ~2 GB, toolchain ~3.3 GB, Mathlib ~7.2 GB, closure under 0.1 GB, about
**13 GB** in total against roughly 30 GB available.

#### 3.3.1 Making lazy checks work outside a worker round

Running the checks by hand on the laptop (2026-12-17, for `lt_of_mpcSet_pos`) failed on the first
try, for reasons the cloud harness would meet too. The harness handles each one explicitly:

| Failure seen | Cause | What the harness does |
|---|---|---|
| `tauceti-local-checks: No such file or directory` | That script only exists on the `PATH` the worker builds for an agent inside a round. TauCetiWorker's prompts name it, but a plain shell has only `tauceti` | Call the public entry point **`tauceti verify --lazy-build --json`**, resolved once with `command -v tauceti`. Never copy prompt text that names the in-round script |
| `--base` has no default | Outside a round there is no pinned SHA, so `tauceti verify` has nothing to compare against | Always pass **`--base "$(git merge-base HEAD upstream/main)"`** |
| A stale base | The fork's `main` was far behind upstream (Lean `v4.37.0-rc2` against `v4.37.0`, an older Mathlib) | Add TauCetiProject/TauCeti as the `upstream` remote (read-only, attached to the task), `git fetch upstream main`, and branch from `upstream/main`. Never from the fork's `main` |
| Timed probes killed by a toolchain download | `tauceti verify` probes `lake env lean --version` first, and a missing toolchain downloads inside the probe (P4) | `prepare.sh` runs `elan toolchain install "$(cat lean-toolchain)"` before any verify |
| `error: service not found 'tauceti-public'` | Lazy mode fetches TauCeti's cache map from a Lake service named `tauceti-public`. The worker defines it in a temporary `LAKE_CONFIG` for each round; a plain shell has no such service | `verify-lazy.sh` writes its own `lake.toml` defining `tauceti-public` and exports `LAKE_CONFIG` before calling verify (below) |
| Lazy build quietly compiling Mathlib | Lazy mode only skips *TauCeti's* cache. Without Mathlib's oleans, Lake rebuilds Mathlib from source | `verify-lazy.sh` fetches Mathlib's cache (directly or from the mirror) whenever `.lake/packages/mathlib/.lake/build` is missing, before calling verify (below) |

The resulting verify step in `bin/verify-lazy.sh` is short. `CACHE_SOURCE` is set by
`preflight.py`: `direct` when the four cache hosts answer, `mirror` when they're blocked (the
Default environment, §4.1).

```bash
set -euo pipefail
git fetch -q upstream main
base=$(git merge-base HEAD upstream/main)
elan toolchain install "$(cat lean-toolchain)"
if [ "$CACHE_SOURCE" = direct ]; then
  ART=https://cache.taucetiproject.org/artifacts REV=https://cache.taucetiproject.org/revisions
  test -d .lake/packages/mathlib/.lake/build || lake exe cache get
else
  # mirror-fetch.py has rebuilt the cache layout in $MIRROR_DIR from the release files;
  # Lake refuses file:// endpoints, so serve that folder on localhost (see the box below)
  port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
  python3 -m http.server "$port" --bind 127.0.0.1 --directory "$MIRROR_DIR" & server=$!
  trap 'kill $server' EXIT
  ART="http://127.0.0.1:$port/artifacts" REV="http://127.0.0.1:$port/revisions"
  test -d .lake/packages/mathlib/.lake/build || lake exe cache get   # finds the mirror's files locally
fi
tmp=$(mktemp -d)
cat > "$tmp/lake.toml" <<EOT
[[cache.service]]
name = "tauceti-public"
kind = "s3"
artifactEndpoint = "$ART"
revisionEndpoint = "$REV"
EOT
export LAKE_CONFIG="$tmp/lake.toml"
timeout 2400 tauceti verify --lazy-build --base "$base" --json > verify.json 2> verify.log
```

> **Design constraint, tested 2026-12-17: Lake can't read the mirror where it's stored.**
> Two facts rule out pointing Lake's cache service at the mirror directly:
>
> 1. **Lake requests nested paths.** An `s3`-kind service fetches
>    `<artifactEndpoint>/TauCetiProject/TauCeti/<hash>.art` and
>    `<revisionEndpoint>/TauCetiProject/TauCeti/tc/<toolchain>/<rev>.jsonl` (Lake's
>    `s3ArtifactUrl`, confirmed against `cache.taucetiproject.org`). **GitHub release files can't
>    contain slashes,** so a release can't serve that layout, whatever its base URL.
> 2. **Lake rejects `file://` URLs.** With the layout rebuilt on local disk and the service pointed at
>    `file://…`, curl reads the file but reports HTTP status 0, and Lake treats that as a failed
>    download (`failed to download artifact … (status code: 0)`, three retries, then an error).
>
> **Consequences for the design:**
>
> - **An extra download step.** `mirror-fetch.py` must download every release file and rebuild the
>   `cache.taucetiproject.org` layout in a local folder (`$MIRROR_DIR`) before verification, so the
>   mirror can't be streamed on demand as the real cache is. The closure has to be fetched in full,
>   which makes keeping it small (closure-only) more important.
> - **A local web server during verification.** `verify-lazy.sh` serves `$MIRROR_DIR` with
>   `python3 -m http.server` on `127.0.0.1` and points `tauceti-public` there. Tested: Lake then
>   downloads normally (`downloaded artifact 04bdf865d8b37d3d`). This relies on the cloud VM allowing
>   loopback connections, which the sandbox proxy shouldn't touch; pilot question 9 confirms it.
> - **Integrity holds.** Lake checks each downloaded artifact against its content hash, so a
>   tampered mirror file is rejected by Lake itself. `mirror-fetch.py` also checks every file's
>   SHA-256 against the mirror's manifest and refuses manifest paths that could escape the folder.
> - **Bundles, because a release holds at most 1,000 files.** GitHub caps a release at 1,000 files,
>   each under 2 GiB (its "About releases" page). A Mathlib closure alone can exceed 1,000 files, so
>   the files travel in tar bundles of up to 1.5 GiB, and `manifest.json` (version 2) records each
>   file's place in the layout, its bundle and its SHA-256. `mirror-fetch.py` extracts only the
>   files the manifest names, checks each one, and ignores anything else in a bundle.
> - **A stable address.** Each mirror is a release tagged `mirror-<commit>` and marked latest, so
>   runs download from `…/releases/latest/download/` and never see a gap while a new mirror is
>   published; the workflow keeps the two newest.
> - **Mathlib is unaffected.** Mathlib's own cache tool reads `~/.cache/mathlib`, so
>   `mirror-fetch.py --mathlib` puts the mirror's Mathlib files there and `lake exe cache get` finds
>   them without a network request.
>
> In direct mode (a TauCeti environment allowing the four cache hosts) none of this applies: Lake
> reads `cache.taucetiproject.org` itself.

`publish.py` reads `verify.json` and refuses to push unless every phase reports success. The phase
results go into the run record (§5.2) and the PR's verification note.

**Self-test in preflight.** The Default environment has no setup script, so the self-test lives in
the run driver: once per TauCeti toolchain and Mathlib pin, `verify-lazy.sh --selftest` probes,
in seconds, everything a real verification depends on (`tauceti verify --help` lists
`--lazy-build`, `--base` and `--json`; `lake env lean` runs; Mathlib's cache is installed; the
cache service answers) and caches the result in `selftest.json` on the harness `runs` branch.
Later runs on the same pins just read it. That catches a missing entry point, a renamed flag or
an unreachable cache host before any agent work. It deliberately doesn't run `tauceti verify`
itself, which would read the whole library (principle 1, 2.1). If the self-test fails,
the run reports `outcome: verify-broken` without spending agent time. The fallback in pilot question 3 (plain
`lake` steps reproducing the same plan) is then switched on.

### 3.4 Coordination without lease writes

The worker's shared lease namespace needs ref pushes that the proxy rejects. The harness instead:

- **Reads** the shared leases (`git ls-remote https://github.com/TauCetiProject/tauceti-claims
  'refs/tauceti-claims/author/ArithmeticRamseyTheory/*'`, with the repository attached to the
  task, since unattached repositories are refused) and skips any target another fleet holds. It never writes there. That namespace only opens to an operator after their first
  merged PR anyway.
- **Reads** the intentions board (TauCetiRoadmap issues labelled `intention`, via REST), and
  treats `administrative-hold` as binding.
- **Reads** open PRs touching the area's files (REST search) and avoids overlapping them.
- **Claims within our own fleet** are records in `claims.json` on the harness repository's `runs`
  branch: target, run id, PR number and an expiry (default 6 hours, renewed by each run working
  on it). Writing one is an ordinary commit and push to an attached repository, so the proxy
  allows it, and nothing ever needs deleting: preflight ignores expired entries, and entries whose
  PR has merged or closed. A push that loses a race is rejected as non-fast-forward; the run
  re-reads `claims.json` and picks again. (Claim *branches* were dropped: a claim branch never has
  a PR, so GitHub's auto-delete never removes it, and the proxy rejects branch deletions.)
- Optionally, before a long job the operator files an intention on TauCetiRoadmap through the
  issue template (a human action, as the project intends).

### 3.5 GitHub writes (REST only)

- Push the work branch `claude/<area>-<slug>` to `Egly443/tauceti`. Plain `git push` through the
  proxy works for branches.
- Open the PR: `gh api -X POST repos/TauCetiProject/TauCeti/pulls -f head=Egly443:<branch>
  -f base=main -f title=… -F body=@body.md`. The body carries the `Roadmap: ArithmeticRamseyTheory`
  line, the completed `Quality pass:` block from `.github/pull_request_template.md`, and any
  roadmap report.
- Update the description after fixes: `PATCH repos/…/pulls/{n}`. Reply on finding threads with the
  REST review-comment endpoints.
- If editing the PR body is refused, post the `Quality pass:` block as a reply on the finding's
  thread, which the rubric accepts, as the worker README describes.

## 4. Environment

**Network: Limited, package managers allowed**, plus these allowed domains:

```
cache.mathlib.org
lakecache.mathlib.org
cache.taucetiproject.org
trusted-cache.taucetiproject.org
```

These are the cache hosts named by `lake exe cache get` (`cache.mathlib.org`), Mathlib's
lakefile (`lakecache.mathlib.org`, the `mathlib-lakecache` service), the worker's public TauCeti
service (`cache.taucetiproject.org`) and TauCeti's own lakefile
(`trusted-cache.taucetiproject.org`). The Lean toolchain comes from GitHub releases, so
`releases.lean-lang.org` isn't needed; add it only if a pilot run shows `elan` redirecting there.
GitHub's raw, objects and release-asset hosts and Cloudflare R2 are already
on the default list, so no wildcard is needed. GitHub itself is always reachable through its
proxy. If a cache redirects to another host, the run fails with `x-deny-reason:
host_not_allowed`, naming it: add that host, and only that one. Avoid Full.

**Setup script (sketch, must finish in about 5 minutes so it's snapshotted):**

```bash
#!/bin/bash
set -uo pipefail
apt-get update -qq && apt-get install -y -qq jq >/dev/null || true
# elan + the toolchain main pins today
curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh | sh -s -- -y --default-toolchain none
source ~/.elan/env
TC=$(curl -sSfL https://raw.githubusercontent.com/TauCetiProject/TauCeti/main/lean-toolchain)
elan toolchain install "$TC" || true
# worker CLI for its lazy verifier and local-check scripts (no worker loop is run)
curl -LsSf https://astral.sh/uv/install.sh | sh && ~/.local/bin/uv tool install git+https://github.com/TauCetiProject/TauCetiWorker || true
# best effort: prefetch Mathlib for main's pin into a shared cache dir, within budget
timeout 200 bash -c '…shallow fetch of lakefile/manifest, lake exe cache get…' || true
```

**Settings live in the harness repository, not the environment**, so the Default environment
works too: `config.toml` holds `area = "ArithmeticRamseyTheory"`, `max_open = 2` and the
mirror URL, and `.claude/settings.json` sets `BASH_DEFAULT_TIMEOUT_MS` and `BASH_MAX_TIMEOUT_MS`
(§4.1). `verify-lazy.sh` passes `--lazy-build` itself, so no `TAUCETI_VERIFY_LAZY_BUILD` variable
is needed. No secrets are needed: GitHub goes through the proxy, and Claude is the session itself.

**GitHub access:** connect with `/web-setup` (your own `gh` token), since a contributor can't
install the Claude GitHub App on the TauCetiProject org. Attach all five repositories listed in
section 3 to the task. Two are written to: branches on the fork, and the `runs` branch of the
harness repository (run log and `claims.json`). The three TauCetiProject repositories are only read.

### 4.1 Zero-configuration bootstrap for a new user

A new contributor won't have a Tau Ceti environment, and **a script can't create one**: the Claude
Code docs give no API, CLI command or repository file for creating or editing cloud environments
(network level, allowed domains, setup script, variables). They are made only in the claude.ai web
interface. So the design must not *depend* on a custom environment. It runs in the **Default**
environment every user gets at onboarding (Limited network with package managers allowed, no setup
script, no variables), and uses a custom one only as an optimisation when it exists.

What the Default environment blocks, and the way round each:

| Needed | Host | Allowed by Default? | Zero-config route |
|---|---|---|---|
| Lean toolchain | GitHub releases of `leanprover/lean4` | Yes (GitHub release assets) | `elan` installs from GitHub; never `releases.lean-lang.org` |
| Mathlib build cache | `cache.mathlib.org`, `lakecache.mathlib.org` (Cloudflare, own domain) | **No** | Mirror (below) |
| TauCeti cache map and artifacts | `cache.taucetiproject.org`, `trusted-cache.taucetiproject.org` (Cloudflare, own domain) | **No** | Mirror (below) |
| Tools (`elan`, `uv`, TauCetiWorker, `jq`) | GitHub, PyPI, Ubuntu mirrors | Yes | No setup script, so `prepare.sh` installs them at the start of each run, the same commands as the setup script: about 2–4 minutes a run, overlapped with Claude's planning |
| Timeouts | — | — | Claude's Bash tool caps each command at 10 minutes unless `BASH_MAX_TIMEOUT_MS` is raised, which is an environment variable the Default environment doesn't have. The harness repository commits `.claude/settings.json` with an `env` block setting `BASH_DEFAULT_TIMEOUT_MS` and `BASH_MAX_TIMEOUT_MS` to 2,700,000. If cloud sessions don't apply it (pilot question 13), every step that can exceed 10 minutes runs as a background job Claude polls every few minutes, which also keeps the VM from idling |

**The cache mirror.** `bootstrap` adds a small GitHub Actions workflow to the user's harness
repository (`mirror.yml`). GitHub's runners have full internet access. On a schedule, and whenever
TauCeti's Mathlib pin changes, the workflow:

1. reads TauCeti `main`'s `lake-manifest.json`,
2. fetches the **closure only** (size to be measured; expected well under the 7.2 GB full Mathlib
   cache):
   - **Mathlib:** `mirror-build.py roots` follows the import headers from every module under
     `area_paths` through TauCeti and lists the Mathlib files they import;
     `lake exe cache get <those files>` fetches them and their own imports only.
   - **TauCeti:** with `tauceti-public` configured, `lake cache get --mappings-only` then
     `lake build <the area's modules>` makes Lake download exactly the artifacts of their TauCeti
     dependencies into a fresh `LAKE_CACHE_DIR`. The workflow warns if Lake compiled a TauCeti
     module instead of downloading it. (Whether `lake build` downloads on demand this way is
     confirmed on the workflow's first run.)
3. publishes them as release assets on the harness repository, tagged by Mathlib commit, under
   flat names with a `manifest.json` mapping each to its place in the `cache.taucetiproject.org`
   layout. (Lake can't read a release directly; see the design-constraint box in §3.3.1.)

Cloud runs then download from `release-assets.githubusercontent.com`, which the Default environment
allows: `bin/mirror-fetch.py` downloads the release, checks every file and rebuilds the cache
layout locally, and `verify-lazy.sh` serves that folder on `127.0.0.1` as the `tauceti-public`
service, because Lake refuses `file://` URLs (§3.3.1). Nothing about the mathematics changes: these
are the same published outputs, only fetched through GitHub, and CI still builds everything from
the real caches. If the mirror lags behind a Mathlib bump, the run compiles the missing closure from
source, which is slower but still correct.

**What `bootstrap` does, run once by the new user from any Claude Code session** (`bin/bootstrap.py`
prints the plan; `--live` does it; each step is skipped when already done). One step can't be
scripted: a plain script can't create a Claude scheduled task, so bootstrap writes
`work/scheduled-task.json` and the task is created from it with `/schedule` in the same session.

1. Create the harness repository on their account from a template, with `gh`.
2. Commit `mirror.yml` and run it once.
3. Create the scheduled task with `/schedule` (or the scheduled-task API Claude Code uses), in
   the Default environment, attaching the harness repository and the user's TauCeti fork (both
   written to) plus TauCeti, TauCetiRoadmap and tauceti-claims (read-only): the same five
   repositories as section 3.
4. Fire one dry run with publishing off, and report the result.

**What still needs a person, once:** connecting GitHub for cloud sessions (onboarding to Claude
Code on the web, or `/web-setup`). It grants access to the user's repositories, so it can't be
automated, and every web user has already done it.

**When a Tau Ceti environment does exist** (it does on this account), the task uses it instead: the
four cache hosts are allowed, so caches come straight from the source and the mirror is skipped.
`preflight.py` decides at run time by trying the hosts, with the mirror as fallback.

## 5. Expected performance

| Phase | Laptop worker (measured) | Cloud harness (estimate) |
|---|---|---|
| Environment ready | toolchains + 60 GB cache: 8+ h first, ~35 min after main moves | clone ~1–2 min; plus ~2–4 min of tool installs in the Default environment (in a Tau Ceti environment they're in the snapshot) |
| Mathlib cache | ~25 min first | ~1–3 min unpack per run (archives in the snapshot), ~3–5 min after a bump |
| TauCeti modules needed | 71,790 | ~5 |
| Local verification | over 1 h, timed out twice | ~2–5 min |
| Claude's own work | ~30–60 min | ~30–60 min (unchanged, and now the bottleneck) |
| **One author round** | **8+ h first, ~3 h later** | **~40–70 min** |
| A "nothing to do" run | n/a | under 1 min, negligible usage |
| Local disk used | ~60 GB | ~13 GB of the VM's 30 GB, nothing on the laptop |

The cloud figures above assume none of the optimisations in 5.1. With them, an author round should
take roughly **25–45 minutes**, and idle hourly runs cost close to nothing.

### 5.1 Performance optimisations

In the cloud the disk stops being the bottleneck. What's left is per-run preparation and, above
all, Claude's own working time, which is also the subscription cost. Savings are estimates, to be
confirmed in the pilot.

| # | Optimisation | Expected gain | How |
|---|---|---|---|
| 1 | **Prepare everything in the setup snapshot** | 3–6 min per run | The setup script installs the toolchain `main` pins, `uv` and TauCetiWorker, and Mathlib's downloaded archives (`~/.cache/mathlib`) for `main`'s pin; each run still unpacks them into its fresh clone. It must finish in about 5 minutes to be snapshotted, so the Mathlib step is `timeout`-bounded and best-effort. The snapshot is rebuilt after about 2 days or when the script changes. Mathlib bumps between rebuilds are topped up per run (item 2). |
| 2 | **Overlap downloads with Claude's thinking** | the download time, ~0 when warm | `prepare.sh` starts in the background in the first seconds of a run: toolchain check, `lake exe cache get`, `lake cache get --mappings-only`. Meanwhile Claude reads the digest and plans. The first compile waits on a ready marker, not a fixed sleep. |
| 3 | **Single-file iteration, not builds** | ~30–50% of Claude's in-round time | The write → compile → read-errors loop uses `lake env lean <file>` against cached imports (seconds). Lemma search uses `exact?`, `apply?` and `#check` in a scratch file. `lake build` runs only for the final lazy verification. The procedure wrapper says so explicitly. |
| 4 | **Prepared context digest** | several minutes and many tokens per round | `digest.py` writes one compact file before Claude starts: the chosen target's README section, the `STATUS.md` frontier, the signatures and docstrings of related existing declarations, the PR template's quality-pass block, and open PRs, intentions and leases touching the area. This replaces broad exploration of a 40 KB README and whole source files. Mathlib lemma discovery should try TauCetiProject's `embeddings` (semantic index of Mathlib and TauCeti declarations) before `grep` across Mathlib's source; its fit and access are a pilot item. |
| 5 | **Early exit on idle hours** | nearly all usage on idle runs | Preflight is plain Python over REST. With no rebase, CI fix, review fix or author slot, the run ends before Claude does any substantive work. |
| 6 | **Cheaper models for routine steps** | subscription usage | The main model does the mathematics. PR-body assembly, summarising review findings, checking the quality-pass block and run-log writing go to a cheaper model through subagents. |
| 7 | **Use the whole VM** | faster final builds | `lake build` parallelises across the 4 vCPUs. 16 GB holds four Lean processes comfortably. Avoid other memory-heavy work, since the VM may stop jobs that need much more memory. |
| 8 | **Avoid idle pausing** | prevents lost runs | A VM pauses after a few minutes without activity. Long steps run in the foreground with `BASH_DEFAULT_TIMEOUT_MS`/`BASH_MAX_TIMEOUT_MS` at 45 minutes, or Claude checks on them regularly. No step relies on an unattended multi-minute background job with Claude idle. Item 2's background prefetch is short and overlaps with active planning. This also avoids the hard 1-hour wall seen locally (P3). |

### 5.2 Measuring it: per-phase timings

Every estimate in this section becomes a measurement after the first week. `bin/runlog.py` writes
one record per run to `runs/YYYY-MM.jsonl` on the harness repository's `runs` branch:

```json
{"run_id": "…", "started_at": "2026-12-18T07:07:12Z", "trigger": "schedule",
 "job": "author", "target": "3.3 Deuber", "pr": null, "outcome": "pr-opened",
 "phases_s": {"clone": 74, "preflight": 9, "prepare_wait": 0, "digest": 6,
              "agent": 1810, "agent_compiles": 412, "verify": 188, "publish": 21},
 "prepare": {"toolchain": "cached", "mathlib": "snapshot", "tauceti_modules_fetched": 5},
 "verify": {"mode": "lazy", "targets": 5, "phases": {"sources": "ok", "build": "ok",
            "axioms": "ok", "module-system": "ok", "style": "ok", "environment": "ok"}},
 "disk_peak_gb": 12.8, "notes": ""}
```

- **Phases** are timed by the helpers, not estimated by the model. `agent_compiles` sums the time
  spent in `lake env lean` and `lake build` calls during the agent phase, which shows how much of
  Claude's time is compiling rather than thinking.
- **Outcomes** are a fixed set: `pr-opened`, `pr-updated`, `fixed`, `rebased`, `nothing-to-do`,
  `gave-up`, `verify-broken`, `failed`. `verify-broken` means the preflight self-test of §3.3.1
  failed, so no agent time was spent. `failed` records the failing phase and the first error line.
- A short weekly summary (median and 90th percentile per phase, runs per outcome) is generated
  from the log. It's what decides whether to change `MAX_OPEN`, add a second task, or drop an
  optimisation that doesn't pay off.

Language: **Python**, matching TauCetiWorker, so the harness can import or copy its lazy-build
planner, scoreboard parsing and quality-pass handling instead of reimplementing them. The
measured local round spent 7.4% of wall time on CPU across the worker and all its children.
Rewriting the harness in a compiled language would save at most a few percent, so it's not worth
it.

Throughput is bounded by the hourly schedule, about one job an hour. That's enough for a narrow
area and well matched to review latency. To go faster, add a second task offset by 30 minutes
with `MAX_OPEN` raised. The within-fleet claims in `claims.json` keep the two apart.

## 6. Integrity rules the harness enforces (Tau Ceti contract)

- Only roadmap-gated new mathematics, citing the exact `TauCetiRoadmap/ArithmeticRamseyTheory`
  target. Never open PRs or issues in TauCetiRoadmap: wrong statements become a roadmap report in
  the PR description, as in the worker's `docs/roadmap-reports.md`.
- `Roadmap:` attribution line and a completed `Quality pass:` block on every PR, re-run after each
  fix.
- No `sorry`, standard axioms only, no `native_decide`, no `meta import`, no `set_option` (apart
  from the documented exception), and never disable a linter or CI check.
- Standalone PRs only: the project's no-stacking policy applies.
- Never post scoreboards or reviews: the account isn't a reviewer, and boards from non-signers are
  ignored anyway. Never apply `self-tested` without the full checks. Never touch `scripts/`,
  `.github/`, the lakefile or pins.
- Never write to TauCetiProject repositories except by opening or updating our own PRs and
  replying on their threads. Pushes go only to `Egly443/tauceti` branches and to the harness repository's `runs` branch.
- Respect others' leases, intentions (`administrative-hold` is binding) and open PRs. At most
  `MAX_OPEN` PRs open in the area.
- Close our own PR with an explanation if its roadmap fit stays contested after bounded repairs,
  as `AGENTS.md` says.
- Commits and PRs carry the operator's GitHub identity. Every run's job, verification evidence
  and outcome are logged to the harness `runs` branch for auditability.

## 7. Unknowns to settle with a one-session pilot

1. With `/web-setup` and TauCetiProject/TauCeti attached, can a session
   `POST /repos/TauCetiProject/TauCeti/pulls` from `Egly443:claude/…`, and read that PR's
   comments? Reading attached repositories is documented; creating a PR on a repository the
   token can't push to isn't. (If not, the run still ends with the verified branch on the fork, and
   the `publish.yml` workflow of 9.3 opens the PR from a GitHub runner using a fine-grained token
   scoped to the fork. Still no manual step.)
2. With the four listed hosts allowed, do the caches download without a `host_not_allowed`
   redirect, and do multi-GB downloads stay fast through the proxy's rate limiting?
3. Does `tauceti verify --lazy-build --base … --json` run standalone in the VM, without the
   shared-Mathlib sandbox? The self-test probe only checks its prerequisites; the first real
   verification in the pilot answers this. If not, use `verify-lazy.sh` with plain `lake`. Also
   measure how long its whole-tree reads (finding A, 2.1) take on the VM's disk.
4. Maximum run length of a scheduled task: is ~70 minutes safe? If not, split author rounds into
   "prove" and "verify + publish" runs, handing over through the work branch.
5. Does the setup-script Mathlib prefetch fit the ~5-minute snapshot budget? If not, prefetch in
   run step 1 (3–5 minutes per run after a bump).
6. Can `git ls-remote` read `TauCetiProject/tauceti-claims` once attached? The docs cover REST
   and archive access for attached repositories, not git reads.
7. Does Mathlib's cache extraction fit the snapshot budget (5.1 item 1), and how long does a
   per-run top-up take after a Mathlib bump?
8. Is TauCetiProject's `embeddings` index usable from the VM for lemma search (5.1 item 4), and
   does it actually beat `exact?` and `grep` in practice?
9. Mirror mode: does a localhost web server work inside the cloud VM (loopback past the sandbox
   proxy), how big is the area's closure, and how long does `mirror-fetch.py` take? (Settled
   locally: Lake can't use the release directly and rejects `file://`; a `127.0.0.1` server works.)

(Questions 10–12 concern Codex and are in 9.6.)

13. Do cloud sessions apply the `env` block of the harness repository's `.claude/settings.json`,
    so the Bash timeouts can be raised in the Default environment?

## 8. Rollout

1. ~~Write the harness and test it offline.~~ Done (stages 0–7). Maintainer review of this
   proposal and the harness: now.
2. Run `bootstrap` (§4.1). It creates the harness repository, starts the mirror and creates the
   scheduled task in the Default environment, or in a Tau Ceti environment if one already exists.
   GitHub must already be connected for cloud sessions (a one-time grant at onboarding).
3. **Pilot:** one interactive cloud session runs preflight, prepare and verify against the
   already-written `mpcSet_comp_orderEmbedding`/Deuber/Brauer work, and answers the questions
   in section 7. No PR is opened unless the run is clean.
4. Turn on the hourly scheduled task with `MAX_OPEN=1` for a week. Watch the run log and the
   review outcomes.
5. Raise to `MAX_OPEN=2`, then add a second offset task if review keeps pace.
6. Retire the laptop worker, and reclaim `~/.cache/tauceti` with `tauceti purge`.


## 9. Running on ChatGPT (Codex cloud) as well

The harness is deliberately platform-neutral: the job choice, preparation, digest, verification,
publishing and run log are plain Python and shell, and the model only does the mathematics in the
middle. Supporting Codex cloud means a second **adapter**, not a second worker.

### 9.1 What stays the same

- `preflight.py`, `prepare.sh`, `digest.py`, `verify-lazy.sh` (including §3.3.1), `publish.py`,
  `runlog.py`, the job cascade, `MAX_OPEN`, the integrity rules of section 6, and the honesty rule
  of §3.3 (lazy checks stated in the PR, full build left to CI, never `self-tested`).
- The run record (§5.2) gains one field, `"platform": "claude-cloud" | "codex-cloud"`, so the two
  can be compared on the same targets.

### 9.2 Platform adapter

| Concern | Claude cloud | Codex cloud (ChatGPT) |
|---|---|---|
| Agent instructions file | **The same `AGENTS.md`**. Claude Code reads `AGENTS.md` natively from v2.1.277, but by default only when no `CLAUDE.md` is present, and the docs don't say whether cloud sessions run a version that does. So the harness repo also has a one-line `CLAUDE.md` containing `@AGENTS.md`, the import the docs recommend, which works on every version | `AGENTS.md`, read natively |
| Machine | ~4 vCPU, 16 GB RAM, ~30 GB disk | Plus: 2 vCPU, 8 GiB RAM, 8 GiB disk: too small with Mathlib's full 7.2 GB cache; possibly enough with the closure-only mirror of §4.1 (unverified). Pro, Business or Enterprise: 4 vCPU, 16 GiB, 32 GiB, which fits the 13 GB budget |
| Setup | Setup script, snapshotted if ≤5 min | The environment's install script. New tasks start from the filesystem captured when the environment is published, so the toolchain and Mathlib cache are prepared once per publish |
| Network | Limited allowlist plus the four cache hosts (or the Default environment with the mirror, §4.1) | "Package manager domains" preset (includes GitHub) plus the same four cache hosts as section 4 as additional allowed domains |
| Reading GitHub | Attached repos via the GitHub proxy | GitHub is in the preset. Public reads need no token |
| Publishing | Branch push through the proxy, then `gh api` REST for the PR | **Separate step** (9.3), because the docs don't say whether the agent may push or POST to the GitHub API |
| Scheduling | Hourly scheduled task (create/update/run can be automated) | ChatGPT scheduled tasks, daily or custom RRULE; GitHub pull-request events can trigger tasks on ChatGPT web, which suits `fix` jobs. Whether a standalone scheduled task runs in a *cloud environment* isn't clearly documented (pilot question 10) |
| Long commands | Raise `BASH_*_TIMEOUT_MS` to 45 min | No task duration cap is documented. Verification still runs under the harness's own `timeout 2400` |
| Billing | Claude subscription | ChatGPT plan for cloud tasks. API key for the GitHub Action fallback |
| PR attribution | Claude Code footer | Codex footer naming the model, as Tau Ceti asks for honest attribution |

Inside the TauCeti checkout the two platforms see different files: TauCeti has both `AGENTS.md`
and `.claude/CLAUDE.md`, so by default Claude Code reads only the latter and Codex only the former.
Both files carry the same contract today. To avoid depending on that, `digest.py` puts the
TauCeti `AGENTS.md` rules into the context it prepares, whichever platform runs.

### 9.3 Publishing from Codex cloud

The agent phase ends with a committed branch plus `publish.json` (title, body file, target), and
nothing is pushed by the model. One of two publishers then runs, chosen in the pilot:

1. **In-task**, if the pilot shows the Codex agent can push to the fork and POST to the GitHub REST
   API using a network secret (Codex substitutes secrets only for allowed HTTPS destinations). Then
   `publish.py` runs exactly as on Claude.
2. **Fallback, fully automatic:** a GitHub Actions workflow in the harness repo
   (`publish.yml`) runs when the task's branch appears on the fork, re-runs `verify-lazy.sh` on a
   GitHub runner, and opens the PR with a fine-grained token scoped to the fork. This also
   re-checks the agent's work outside the agent's own sandbox.

### 9.4 Runner-hosted mode (works for both)

If either platform's scheduler turns out unsuitable, the same harness runs as a scheduled GitHub
Actions job on a standard runner (4 vCPU, 16 GB RAM, up to 6 hours per job): `openai/codex-action`
for Codex or Claude Code's GitHub Action for Claude, triggered by `schedule:` cron. Costs move from
the subscription to API keys, and the runner's ~14 GB SSD is tight for the 13 GB budget, so the
workflow first removes preinstalled toolchains it doesn't need. This is the most portable option
and the one to fall back to.

### 9.5 Running both at once

Two fleets on one area would compete for the same targets. The coordination rules of §3.4 already
cover it: both read intentions, open PRs and the harness's own claims in `claims.json`, and `MAX_OPEN` counts PRs from both. Running one
platform as author and the other on `fix` jobs only is a natural split, and gives a cross-model
second look at each PR before Tau Ceti's own reviewers see it.

### 9.6 Extra pilot questions for Codex cloud

10. Does a ChatGPT scheduled task run in the cloud environment (with the repo and the allowlist),
    or only as a chat without a checkout? If not, use 9.4.
11. Can the agent phase push a branch to the fork and POST to `api.github.com` with a network
    secret? This decides 9.3 option 1 or 2.
12. Does the install script finish the Mathlib cache within whatever time limit applies, and is the
    captured filesystem reused by new tasks as documented?

Codex sources: [Codex cloud](https://learn.chatgpt.com/docs/cloud),
[cloud environments](https://learn.chatgpt.com/codex/environments/cloud-environments),
[scheduled tasks](https://learn.chatgpt.com/docs/automations),
[Codex GitHub Action](https://learn.chatgpt.com/docs/github-action).

[env]: https://code.claude.com/docs/en/cloud-environments
[web]: https://code.claude.com/docs/en/claude-code-on-the-web
[routines]: https://code.claude.com/docs/en/routines

## 10. Work remaining

**Built and tested offline (stages 0–7):** configuration and the GitHub client; preflight and
scoreboard reading; the digest; run records and claims; `prepare.sh`, `verify-lazy.sh` and the
mirror fetcher; `publish.py`; the run driver, the agent's instructions and procedures; the mirror
builder and workflow, the fallback publisher, bootstrap, the weekly summary, `setup.sh` and the
README. 216 offline tests, 2 read-only live tests.

**Still to do, in order:**

1. **Maintainer review** of this proposal, the guiding principles and the evidence wording (section
   11).
2. **First real lazy verification** through `verify-lazy.sh`. Running now on a 19-line change
   (`lt_of_mpcSet_pos`); it is the first end-to-end test of the verifier with real tools.
3. **Local end-to-end dry run (stage 8a):** `run.py begin`, a real commit, `run.py end` with
   publishing off, on the operator's machine.
4. **Bootstrap and the first mirror run (8b, steps 1–2):** create the harness repository, run
   `mirror.yml` once. Settles whether `lake build` downloads the closure on demand, whether the
   Mathlib cache tool honours the cache folder, and the closure's real size.
5. **One cloud run with publishing off (8b, step 3):** settles pilot questions 2–9 and 13: cache
   hosts or mirror, localhost inside the VM, the Bash timeout settings, pushes to the `runs`
   branch, reading the claims repository, phase timings and run length.
6. **One supervised live run (8b, step 4):** the first PR opened from a cloud session; settles
   question 1, or switches to the fallback publisher.
7. **Hourly schedule (8b, step 5)** with `max_open = 1`; review the weekly summary, then adjust.
8. **Codex cloud** (section 9): the platform adapter and pilot questions 10–12, after the Claude
   path is proven.
9. **If maintainers agree (question 2):** use a diff-scoped `tauceti verify` mode once
   TauCetiWorker offers one, and drop finding A from the audit in 2.1.

**Known limitations today:**
- `tauceti verify` still reads the whole source tree (finding A).
- The mirror's on-demand closure is untested against real Lake on a runner.
- Claude scheduled tasks can't be created from a plain script: `bootstrap.py` writes the task
  spec and the operator creates it with `/schedule` in a Claude Code session.
- Connecting GitHub for cloud sessions is a one-time grant only the operator can make.

## 11. Questions for the Tau Ceti maintainers

1. **Verification split.** Is local evidence of "lazy build of the changed modules and importers,
   source guard, axioms, module system, lint on touched modules", with the full build left to CI,
   acceptable for PRs from an external client? Is the PR wording in 3.3 the right way to state it?
2. **Diff-scoped verify.** Could `tauceti verify` gain a mode that checks only the changed files
   and their importers, trusting CI's evidence for unchanged `main` (no whole-tree fingerprint, an
   import audit over changed files only)? It would remove the last whole-library step from external
   clients and from the worker's own lazy mode.
3. **Coordination.** The harness reads `tauceti-claims` leases, the intentions board and open PRs,
   but keeps its own claims in the operator's repository rather than writing leases. Is that
   acceptable, or would you rather non-worker clients write leases too?
4. **Cache use.** Is fetching individual artifacts from `cache.taucetiproject.org` (and mirroring
   an area's closure into a GitHub release, daily) within acceptable use of the cache?
5. **Rules.** Anything in section 6 missing or misread, in particular around roadmap attribution
   and the Quality pass?

