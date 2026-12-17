#!/usr/bin/env python3
"""The run driver: the fixed steps of a run, around the agent's mathematics.

    run.py begin    prepare (background), preflight, self-test, claim, branch, digest
    ... the agent works from work/digest.md and procedures/<job>.md, commits, writes publish.json
    run.py end      verify, publish, record the PR on the claim, write the run record
    run.py giveup   release the claim and record why (when the job can't be done)

The agent never pushes and never decides whether verification ran: `end` always verifies the
exact commit before publish.py will write anything, and publish.py itself refuses an unverified
or moved branch.

State between the steps lives in the work folder (default ./work): run-state.json, the pending
run record, digest.md, prepare.json, verify.json, publish.json.

Exit codes: 0 done (begin: a job is ready, or nothing to do; see run-state.json "job");
1 the candidate failed verification (fix and run `end` again); 2 harness problem; 3 refused.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import digest  # noqa: E402
import preflight  # noqa: E402
from claims import Claims  # noqa: E402
from ghrest import GitHub, scrub_credentials  # noqa: E402
from runlog import RunLog  # noqa: E402
from runsbranch import RunsBranch  # noqa: E402

BIN = Path(__file__).resolve().parent
ROOT = BIN.parent
MAX_VERIFY_ATTEMPTS = 3


# ---- shared helpers ----------------------------------------------------------------------


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "work"


def runs_branch(cfg: dict, work: Path, remote: str | None, live: bool) -> RunsBranch:
    return RunsBranch(remote or f"https://github.com/{cfg['harness_repo']}.git", live=live, workdir=work / "runs")


def selftest_key(checkout: Path) -> str:
    """The self-test result holds for one toolchain and one Mathlib pin."""
    toolchain = (checkout / "lean-toolchain").read_text().strip()
    manifest = json.loads((checkout / "lake-manifest.json").read_text())
    mathlib = next((p.get("rev", "") for p in manifest.get("packages", []) if p.get("name") == "mathlib"), "")
    return f"{toolchain}@{mathlib}"


def save_state(work: Path, state: dict) -> None:
    (work / "run-state.json").write_text(json.dumps(state, indent=2))


def load_state(work: Path) -> dict:
    return json.loads((work / "run-state.json").read_text())


# ---- steps (each replaceable in tests) ---------------------------------------------------


def start_prepare(checkout: Path, work: Path, mirror_url: str = "") -> subprocess.Popen:
    env = dict(os.environ, MIRROR_URL=mirror_url, MIRROR_DIR=str(work / "mirror"))
    return subprocess.Popen([str(BIN / "prepare.sh"), "--checkout", str(checkout), "--out", str(work),
                             "--mark", str(work / "prepare.done")],
                            env=env, stdout=subprocess.DEVNULL, stderr=open(work / "prepare.log", "w"))


def run_verify(checkout: Path, work: Path, selftest: bool = False) -> int:
    cmd = [str(BIN / "verify-lazy.sh"), "--checkout", str(checkout), "--out", str(work)]
    if selftest:
        cmd.append("--selftest")
    env = dict(os.environ, PREPARE_MARK=str(work / "prepare.done"))
    if (work / "mirror").is_dir():
        env.setdefault("MIRROR_DIR", str(work / "mirror"))
    return subprocess.run(cmd, env=env).returncode


def run_publish(checkout: Path, work: Path, live: bool, fork_remote: str | None) -> int:
    import publish
    args = ["--checkout", str(checkout), "--job", str(work / "publish.json"), "--verify", str(work / "verify.json")]
    if fork_remote:
        args += ["--fork-remote", fork_remote]
    if live:
        args.append("--live")
    return publish.main(args)


def decide(cfg: dict, mode: str, claims: Claims) -> preflight.Decision:
    return preflight.decide(cfg, GitHub(mode=mode), mode, read_claims=lambda open_prs: claims.read(open_prs))


# ---- begin -------------------------------------------------------------------------------


def selftest_gate(checkout: Path, work: Path, runs: RunsBranch) -> bool:
    """Run the verifier on the unchanged checkout once per toolchain and Mathlib pin; cache the
    answer on the runs branch. False means the harness can't verify anything: stop the run."""
    key = selftest_key(checkout)
    cached = json.loads(runs.read("selftest.json") or "{}")
    if cached.get(key) == "ok":
        return True
    ok = run_verify(checkout, work, selftest=True) == 0
    if (work / "verify.json").exists():
        (work / "verify.json").rename(work / "selftest-verify.json")

    def record(tree: Path):
        f = tree / "selftest.json"
        data = json.loads(f.read_text()) if f.exists() else {}
        data[key] = "ok" if ok else "broken"
        f.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        return f"self-test {key}: {data[key]}"

    runs.update(record)
    return ok


def begin(args, cfg) -> int:
    work, checkout = args.work, args.checkout
    work.mkdir(parents=True, exist_ok=True)
    log = RunLog.start(args.trigger, args.platform)
    runs = runs_branch(cfg, work, args.runs_remote, args.live or cfg.get("record_runs", False))
    claims = Claims(runs)
    state = {"run_id": log.run_id, "checkout": str(checkout), "verify_attempts": 0}
    if not args.skip_prepare:
        start_prepare(checkout, work, cfg.get("mirror_url", ""))
    else:
        (work / "prepare.done").touch()

    def stop(outcome: str, note: str, code: int = 0) -> int:
        log.notes = note
        log.finish(outcome, runs)
        save_state(work, state | {"job": "nothing", "outcome": outcome, "note": note})
        print(f"run: {outcome}: {note}")
        return code

    with log.phase("preflight"):
        d = decide(cfg, args.mode, claims)
    log.set(job=d.job, pr=d.pr)
    print(f"run: preflight chose {d.job}: {d.reason}")
    if d.job == "nothing":
        return stop("nothing-to-do", d.reason)
    if not args.skip_selftest:
        t0 = time.monotonic()
        ok = selftest_gate(checkout, work, runs)
        log.add("verify", time.monotonic() - t0)
        if not ok:
            return stop("verify-broken", "the verifier failed on the unchanged checkout; no agent time spent", 2)

    remote = "upstream" if "upstream" in git(checkout, "remote").split() else "origin"
    git(checkout, "fetch", "-q", remote, "main")
    if d.job == "author":
        target = next(c for c in d.candidates if c["available"] and c["section"] in d.reason)
        if not claims.claim(target["section"], log.run_id, target["remaining"], args.platform):
            return stop("nothing-to-do", f"{target['section']} was claimed by another run first")
        branch = f"{cfg.get('branch_prefix', 'claude/')}{slug(cfg['area'])}-{slug(target['section'] + '-' + '-'.join(target['remaining'][:1]))}"
        git(checkout, "checkout", "-q", "-B", branch, f"{remote}/main")
        state |= {"target": target["section"], "names": target["remaining"]}
        log.set(target=f"{target['section']} {', '.join(target['remaining'])}".strip())
    else:
        pr = next(p for p in d.own_prs if p["number"] == d.pr)
        branch = pr["head_ref"]
        git(checkout, "fetch", "-q", "origin", branch)
        git(checkout, "checkout", "-q", "-B", branch, f"origin/{branch}")
        current = GitHub(mode=args.mode).get(f"/repos/{cfg['upstream']}/pulls/{d.pr}").get("body") or ""
        (work / "pr-body.current.md").write_text(current)
        if not (work / "pr-body.md").exists():
            (work / "pr-body.md").write_text(current)
    with log.phase("digest"):
        text = digest.build(json.loads(json.dumps(preflight.asdict(d))), cfg, GitHub(mode=args.mode),
                            checkout, f"{remote}/main")
        (work / "digest.md").write_text(text)
    state |= {"job": d.job, "pr": d.pr, "branch": branch, "agent_started": time.time()}
    save_state(work, state)
    log.save(work / "runlog.pending.json")
    print(f"run: ready. Branch {branch}. Read {work / 'digest.md'} and procedures/{d.job}.md, "
          f"commit the work, write {work / 'publish.json'}, then run: bin/run.py end")
    return 0


# ---- end and giveup ----------------------------------------------------------------------


def end(args, cfg) -> int:
    work = args.work
    state = load_state(work)
    if state.get("job") in (None, "nothing"):
        print("run: nothing to end", file=sys.stderr)
        return 2
    log = RunLog.load(work / "runlog.pending.json")
    runs = runs_branch(cfg, work, args.runs_remote, args.live or cfg.get("record_runs", False))
    checkout = Path(state["checkout"])
    if "agent_started" in state and "agent" not in log.phases_s:
        log.add("agent", time.time() - state["agent_started"])
    if not (work / "publish.json").exists():
        print(f"run: write {work / 'publish.json'} first (see procedures/{state['job']}.md)", file=sys.stderr)
        return 2
    state["verify_attempts"] += 1
    t0 = time.monotonic()
    rc = run_verify(checkout, work)
    log.add("verify", time.monotonic() - t0)
    if rc == 1:
        if state["verify_attempts"] < MAX_VERIFY_ATTEMPTS:
            save_state(work, state)
            log.save(work / "runlog.pending.json")
            print(f"run: verification failed (attempt {state['verify_attempts']} of {MAX_VERIFY_ATTEMPTS}); "
                  f"see {work / 'verify.log'}, fix, commit, and run end again")
            return 1
        return finish_giveup(work, state, log, runs, f"verification still failing after {MAX_VERIFY_ATTEMPTS} attempts")
    if rc != 0:
        log.set(failed_phase="verify", first_error="the verifier could not run (see verify.log)")
        log.finish("failed", runs)
        save_state(work, state | {"outcome": "failed"})
        return 2
    t0 = time.monotonic()
    rc = run_publish(checkout, work, args.live or cfg.get("publish_live", False), args.fork_remote)
    log.add("publish", time.monotonic() - t0)
    if rc != 0:
        log.set(failed_phase="publish", first_error=f"publish.py exited {rc}")
        log.finish("failed", runs)
        save_state(work, state | {"outcome": "failed"})
        return 3 if rc == 3 else 2
    result = json.loads((work / "publish.result.json").read_text())
    if state["job"] == "author" and result.get("pr"):
        Claims(runs).attach(state["target"], state["run_id"], result["pr"])
    log.set(pr=result.get("pr"), verify=json.loads((work / "verify.json").read_text()).get("harness", {}))
    if not result.get("live"):
        log.notes = "dry run: nothing sent to GitHub"
    log.finish(result["outcome"], runs)
    save_state(work, state | {"outcome": result["outcome"], "pr": result.get("pr")})
    print(f"run: {result['outcome']}" + (f" (PR #{result['pr']})" if result.get("pr") else ""))
    return 0


def finish_giveup(work: Path, state: dict, log: RunLog, runs: RunsBranch, reason: str) -> int:
    if state.get("job") == "author" and state.get("target"):
        Claims(runs).release(state["target"], state["run_id"])
    log.notes = reason
    log.finish("gave-up", runs)
    save_state(work, state | {"outcome": "gave-up", "note": reason})
    print(f"run: gave up: {reason}")
    return 0


def giveup(args, cfg) -> int:
    state = load_state(args.work)
    log = RunLog.load(args.work / "runlog.pending.json")
    runs = runs_branch(cfg, args.work, args.runs_remote, args.live or cfg.get("record_runs", False))
    return finish_giveup(args.work, state, log, runs, args.reason)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("step", choices=("begin", "end", "giveup"))
    ap.add_argument("--work", type=Path, default=Path("work"))
    ap.add_argument("--checkout", type=Path, default=Path("TauCeti"))
    ap.add_argument("--mode", choices=("live", "replay"), default="live", help="GitHub reads (replay: offline fixtures)")
    ap.add_argument("--trigger", default="schedule")
    ap.add_argument("--platform", default="claude")
    ap.add_argument("--runs-remote", help="runs-branch remote (default: the harness repository)")
    ap.add_argument("--fork-remote", help="push URL for the work branch (default: the fork on GitHub)")
    ap.add_argument("--live", action="store_true",
                    help="publish and record for real this once (normally config.toml decides: publish_live, record_runs)")
    ap.add_argument("--skip-prepare", action="store_true")
    ap.add_argument("--skip-selftest", action="store_true")
    ap.add_argument("--reason", default="no reason given")
    args = ap.parse_args(argv)
    args.work = args.work.resolve()
    args.checkout = args.checkout.resolve()
    if args.mode == "live" and not args.live:
        scrub_credentials()  # dry runs read anonymously, so GitHub refuses any write
    cfg = preflight.load_config()
    return {"begin": begin, "end": end, "giveup": giveup}[args.step](args, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
