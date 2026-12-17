#!/usr/bin/env python3
"""Publish one job's result: push the work branch to the fork, then open or update the PR.

The agent never pushes. It ends with a committed branch and publish.json; this script checks
everything Tau Ceti requires before any write (PROPOSAL §3.5, §6), then makes only these writes:

  git push            the work branch to the fork (force-with-lease only for a rebase)
  POST   /repos/{upstream}/pulls                              open our PR (author jobs)
  PATCH  /repos/{upstream}/pulls/{n}                          update our PR's description
  POST   /repos/{upstream}/pulls/{n}/comments/{id}/replies    reply on a finding thread

Nothing else: no reviews, labels, scoreboards, merges, or writes to the roadmap repository.

publish.json (written by the agent phase):
  {"job": "author|fix|fix-ci|rebase", "branch": "claude/...", "title": "...",
   "body_file": "pr-body.md", "pr": null | N, "replies": [{"comment_id": N, "body": "..."}]}

Default is a dry run: every check runs and the plan is printed, nothing is sent. --live sends.
A push to a local-path remote (tests) is always real.

Exit codes: 0 published (or planned); 3 refused by a check (nothing written); 2 bad input.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ghrest import GitHub  # noqa: E402
from preflight import load_config  # noqa: E402

JOBS = ("author", "fix", "fix-ci", "rebase")
OUTCOME = {"author": "pr-opened", "fix": "fixed", "fix-ci": "fixed", "rebase": "rebased"}
HUMAN_OWNED = re.compile(r"^(scripts/|\.github/|lakefile\.(toml|lean)$|lake-manifest\.json$|lean-toolchain$)")
QP_LINES = ("Q1", "Q2", "Q3", "Q4", "Q5")
QP_ANSWER = re.compile(r"^- (Q[1-5])\b[^:]*:\s*(changed|checked|declined|n/a)\s+[—-]\s+\S", re.M)
FORBIDDEN_LABELS = re.compile(r"self-tested", re.I)


class Refused(Exception):
    """A check failed; nothing has been written."""


@dataclass
class Plan:
    push: list = field(default_factory=list)
    rest: list = field(default_factory=list)
    checks: list = field(default_factory=list)


# ---- checks ------------------------------------------------------------------------------


def git(repo: Path, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if check and r.returncode:
        raise Refused(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout.strip()


def check_body(body: str, area: str) -> None:
    lines = [line.strip() for line in body.splitlines()]
    if f"Roadmap: {area}" not in lines:
        raise Refused(f"the body needs a standalone line 'Roadmap: {area}'")
    if "Quality pass:" not in lines:
        raise Refused("the body needs the 'Quality pass:' block from the PR template")
    answered = {m.group(1) for m in QP_ANSWER.finditer(body)}
    missing = [q for q in QP_LINES if q not in answered]
    if missing:
        raise Refused(f"Quality pass lines not completed (changed/checked/declined/n/a — note): {', '.join(missing)}")
    if "…" in body.split("Quality pass:")[1].split("<!--")[0]:
        raise Refused("the Quality pass block still contains a '…' placeholder")
    if FORBIDDEN_LABELS.search(body):
        raise Refused("the body mentions self-tested: the harness never claims full local checks")


def check_verified(verify: dict, head: str, base: str) -> None:
    h = verify.get("harness") or {}
    if verify.get("status") != "success" or h.get("outcome") != "verified":
        raise Refused(f"verification did not pass (status {verify.get('status')!r}, outcome {h.get('outcome')!r})")
    if h.get("head") != head:
        raise Refused(f"the branch moved after verification ({(h.get('head') or '?')[:12]} verified, {head[:12]} now)")
    if h.get("base") != base:
        raise Refused(f"verified against {(h.get('base') or '?')[:12]}, but the branch's base is {base[:12]}: re-verify")


def check_diff(checkout: Path, base: str) -> list[str]:
    files = [f for f in git(checkout, "diff", "--name-only", f"{base}..HEAD").splitlines() if f]
    if not files:
        raise Refused("the branch changes nothing")
    owned = [f for f in files if HUMAN_OWNED.match(f)]
    if owned:
        raise Refused(f"the branch touches human-owned paths: {', '.join(owned)}")
    outside = [f for f in files if not f.startswith("TauCeti/")]
    if outside:
        raise Refused(f"the branch changes files outside TauCeti/: {', '.join(outside)}")
    return files


def check_job(job: dict, cfg: dict, gh: GitHub) -> dict | None:
    """Job-level rules; returns the existing PR for fix/rebase jobs."""
    if job["job"] not in JOBS:
        raise Refused(f"unknown job {job['job']!r}")
    branch = job["branch"]
    if not branch.startswith(cfg.get("branch_prefix", "claude/")) or branch in ("main", "master"):
        raise Refused(f"branch {branch!r} must start with {cfg.get('branch_prefix', 'claude/')!r}")
    if job["job"] == "author":
        if job.get("pr") is not None:
            raise Refused("an author job opens a new PR; it must not name one")
        if job.get("replies"):
            raise Refused("an author job has no threads to reply to")
        return None
    if not isinstance(job.get("pr"), int):
        raise Refused(f"a {job['job']} job must name its PR")
    pr = gh.get(f"/repos/{cfg['upstream']}/pulls/{job['pr']}")
    if pr.get("state") != "open":
        raise Refused(f"PR #{job['pr']} is not open")
    if pr["user"]["login"].lower() != cfg["operator"].lower():
        raise Refused(f"PR #{job['pr']} is not ours ({pr['user']['login']})")
    if (pr["head"].get("repo") or {}).get("full_name", "").lower() != cfg["fork"].lower() \
            or pr["head"]["ref"] != branch:
        raise Refused(f"PR #{job['pr']} is not on {cfg['fork']}:{branch}")
    if any(lab.get("name") == "bors-staging" for lab in pr.get("labels", [])):
        raise Refused(f"PR #{job['pr']} is in a staging batch: pushing now would not land")
    return pr


# ---- the publish -------------------------------------------------------------------------


def build_plan(job: dict, cfg: dict, gh: GitHub, checkout: Path, verify: dict, body: str,
               fork_remote: str) -> Plan:
    plan = Plan()
    check_body(body, cfg["area"])
    plan.checks.append("body: Roadmap line and completed Quality pass")
    pr = check_job(job, cfg, gh)
    plan.checks.append(f"job: {job['job']} on {job['branch']}" + (f" (PR #{job['pr']})" if pr else ""))
    upstream_ref = git(checkout, "rev-parse", "--verify", "upstream/main")
    base = git(checkout, "merge-base", "HEAD", upstream_ref)
    head = git(checkout, "rev-parse", "HEAD")
    if git(checkout, "status", "--porcelain"):
        raise Refused("the checkout has uncommitted changes")
    check_verified(verify, head, base)
    plan.checks.append(f"verified: {head[:12]} against upstream base {base[:12]}")
    files = check_diff(checkout, base)
    plan.checks.append(f"diff: {len(files)} file(s), all under TauCeti/")

    force = ["--force-with-lease"] if job["job"] == "rebase" else []
    plan.push.append(["git", "-C", str(checkout), "push", *force, fork_remote, f"HEAD:refs/heads/{job['branch']}"])
    owner = cfg["fork"].split("/")[0]
    if job["job"] == "author":
        plan.rest.append(("POST", f"/repos/{cfg['upstream']}/pulls",
                          {"title": job["title"], "head": f"{owner}:{job['branch']}", "base": "main",
                           "body": body, "maintainer_can_modify": True}))
    else:
        if body.strip() != (pr.get("body") or "").strip():
            plan.rest.append(("PATCH", f"/repos/{cfg['upstream']}/pulls/{job['pr']}", {"body": body}))
        for reply in job.get("replies") or []:
            plan.rest.append(("POST", f"/repos/{cfg['upstream']}/pulls/{job['pr']}/comments/{int(reply['comment_id'])}/replies",
                              {"body": reply["body"]}))
    for method, path, _ in plan.rest:
        allowed(method, path, cfg, job)
    return plan


def allowed(method: str, path: str, cfg: dict, job: dict) -> None:
    """The write allowlist: anything else is refused even if a bug builds it."""
    up = re.escape(cfg["upstream"])
    n = str(job.get("pr"))
    rules = [("POST", rf"/repos/{up}/pulls"),
             ("PATCH", rf"/repos/{up}/pulls/{n}"),
             ("POST", rf"/repos/{up}/pulls/{n}/comments/\d+/replies")]
    if not any(method == m and re.fullmatch(p, path) for m, p in rules):
        raise Refused(f"write not allowed: {method} {path}")


def execute(plan: Plan, gh: GitHub, live: bool, fork_remote: str) -> dict:
    local = fork_remote.startswith("/") or fork_remote.startswith("file://")
    result = {"pushed": False, "rest": []}
    for cmd in plan.push:
        if live or local:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode:
                raise Refused(f"push failed: {r.stderr.strip()}")
            result["pushed"] = True
    for method, path, body in plan.rest:
        result["rest"].append({"method": method, "path": path, "response": gh.write(method, path, body)})
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--checkout", type=Path, required=True)
    ap.add_argument("--job", type=Path, default=Path("publish.json"))
    ap.add_argument("--verify", type=Path, default=Path("verify.json"))
    ap.add_argument("--fork-remote", help="push URL (default: https://github.com/<fork>.git)")
    ap.add_argument("--live", action="store_true", help="really push and send the REST writes")
    args = ap.parse_args(argv)
    cfg = load_config()
    try:
        job = json.loads(args.job.read_text())
        verify = json.loads(args.verify.read_text())
        body = (args.job.parent / job["body_file"]).read_text()
    except (OSError, ValueError, KeyError) as e:
        print(f"publish: bad input: {e}", file=sys.stderr)
        return 2
    fork_remote = args.fork_remote or f"https://github.com/{cfg['fork']}.git"
    gh = GitHub(mode="live", allow_writes=True, dry_run=not args.live)
    try:
        plan = build_plan(job, cfg, gh, args.checkout, verify, body, fork_remote)
        result = execute(plan, gh, args.live, fork_remote)
    except Refused as e:
        print(f"publish: REFUSED: {e}", file=sys.stderr)
        return 3
    for c in plan.checks:
        print(f"  ok  {c}")
    mode = "LIVE" if args.live else "dry run"
    for cmd in plan.push:
        print(f"  [{mode}] {' '.join(cmd[3:])}" + ("" if result["pushed"] else "  (not sent)"))
    for method, path, body in plan.rest:
        print(f"  [{mode}] {method} {path}" + ("" if args.live else "  (not sent)"))
    pr = job.get("pr")
    for r in result["rest"]:
        if r["method"] == "POST" and r["path"].endswith("/pulls") and isinstance(r["response"], dict):
            pr = r["response"].get("number", pr)
    out = {"outcome": OUTCOME[job["job"]], "pr": pr,
           "live": args.live, "pushed": result["pushed"]}
    (args.job.parent / "publish.result.json").write_text(json.dumps(out))
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
