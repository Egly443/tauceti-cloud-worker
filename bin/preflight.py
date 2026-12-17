#!/usr/bin/env python3
"""Pick at most one job for this run, from GitHub state only. Read-only.

Cascade (docs/PROPOSAL.md §3.2): rebase > fix-ci > fix (review) > author > nothing.

Usage:
  preflight.py                    replay recorded fixtures (offline)
  preflight.py --mode live        anonymous live reads (no token; GitHub refuses any write)
  preflight.py --mode record      live, and save responses under tests/fixtures/
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scoreboard  # noqa: E402
from ghrest import FIXTURES, GitHub, scrub_credentials  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
COVERAGE_RE = re.compile(r"<!--tauceti-coverage:v1 (\{.*?\})-->", re.S)
# Declaration targets are names with an underscore (`lt_of_mpcSet_pos`); bare camelCase names
# (`mpcNumber`, `vdWNumber`) are often existing definitions mentioned in passing, so they only
# serve as fallback evidence, like "Brauer's theorem".
DECL_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9']*(?:_[A-Za-z0-9']+)+\b")
CAMEL_RE = re.compile(r"\b[a-z]+[A-Z][A-Za-z0-9']*\b")
NAMED_RE = re.compile(r"\b([A-Z][a-z]+)'s\b")  # "Brauer's theorem" -> Brauer
SECTION_RE = re.compile(r"\((\d+\.\d+)\)")


@dataclass
class OwnPR:
    number: int
    title: str
    head_sha: str
    mergeable: bool | None
    area: str | None
    head_ref: str = ""
    ci_failed: list = field(default_factory=list)
    review: str = "none"
    blocking: list = field(default_factory=list)


@dataclass
class Candidate:
    section: str
    text: str
    identifiers: list
    remaining: list
    terms: list = field(default_factory=list)
    taken_by: list = field(default_factory=list)

    @property
    def available(self) -> bool:
        return bool(self.remaining) if self.identifiers else not self.taken_by


@dataclass
class Decision:
    job: str  # rebase | fix-ci | fix | author | nothing
    pr: int | None
    reason: str
    own_prs: list
    area_open_prs: list
    candidates: list
    notes: list


# ---- reading GitHub ----------------------------------------------------------------------


def roadmap_line(body: str) -> str | None:
    match = re.search(r"^Roadmap:\s*(\S+)\s*$", body or "", re.M)
    return match.group(1) if match else None


def own_prs(gh: GitHub, cfg: dict) -> list[OwnPR]:
    q = f"repo:{cfg['upstream']} is:pr is:open author:{cfg['operator']}"
    found = gh.get("/search/issues", q=q, per_page=100)["items"]
    result = []
    for item in sorted(found, key=lambda i: i["number"]):
        n = item["number"]
        pull = gh.get(f"/repos/{cfg['upstream']}/pulls/{n}")
        head = pull["head"]["sha"]
        checks = gh.get(f"/repos/{cfg['upstream']}/commits/{head}/check-runs", per_page=100)
        comments = gh.get(f"/repos/{cfg['upstream']}/issues/{n}/comments", per_page=100)
        pr = OwnPR(n, pull["title"], head, pull.get("mergeable"), roadmap_line(pull.get("body")),
                   pull["head"].get("ref", ""))
        pr.ci_failed = sorted(
            c["name"] for c in checks.get("check_runs", [])
            if c["name"].startswith("pr-build") and c.get("conclusion") == "failure"
        )
        r = scoreboard.review(comments, head)
        pr.review, pr.blocking = r.status, r.blocking
        result.append(pr)
    return result


def area_open_prs(gh: GitHub, cfg: dict) -> list[dict]:
    """Open PRs by anyone that name the area in their Roadmap line, with the declarations they add."""
    q = f'repo:{cfg["upstream"]} is:pr is:open "Roadmap: {cfg["area"]}"'
    items = gh.get("/search/issues", q=q, per_page=100)["items"]
    result = []
    for item in sorted(items, key=lambda i: i["number"]):
        if roadmap_line(item.get("body")) != cfg["area"]:
            continue
        files = gh.get(f"/repos/{cfg['upstream']}/pulls/{item['number']}/files", per_page=100)
        added = set()
        for f in files:
            for line in (f.get("patch") or "").splitlines():
                m = re.match(r"^\+\s*(?:@\[[^\]]*\]\s*)?(?:private\s+|protected\s+|noncomputable\s+)*"
                             r"(?:theorem|lemma|def|abbrev|instance|structure|class)\s+([^\s:({\[]+)", line)
                if m:
                    added.add(m.group(1).split(".")[-1])
        result.append({"number": item["number"], "title": item["title"],
                       "author": item["user"]["login"], "adds": sorted(added)})
    return result


def intentions(gh: GitHub, cfg: dict) -> list[dict]:
    items = gh.get(f"/repos/{cfg['roadmap_repo']}/issues", labels="intention", state="open", per_page=100)
    return [{"number": i["number"], "title": i["title"], "body": i.get("body") or "",
             "labels": [lab["name"] for lab in i.get("labels", [])]}
            for i in items if "pull_request" not in i]


def leases(cfg: dict, mode: str) -> list[str]:
    """Shared author leases for the area, read with anonymous `git ls-remote`."""
    fixture = FIXTURES / "ls_remote_claims.txt"
    pattern = f"refs/tauceti-claims/author/{cfg['area']}/*"
    if mode == "replay":
        text = fixture.read_text() if fixture.exists() else ""
    else:
        text = subprocess.run(
            ["git", "-c", "credential.helper=", "ls-remote",
             f"https://github.com/{cfg['claims_repo']}", pattern],
            capture_output=True, text=True, timeout=60,
            env={"GIT_TERMINAL_PROMPT": "0", "PATH": "/usr/bin:/bin"},
        ).stdout
        if mode == "record":
            fixture.write_text(text)
    return [line.split()[1] for line in text.splitlines() if line.strip()]


# ---- the roadmap frontier ----------------------------------------------------------------


def candidates(status_md: str) -> list[Candidate]:
    match = COVERAGE_RE.search(status_md)
    if not match:
        return []
    found = []
    for layer in json.loads(match.group(1)).get("layers", []):
        if layer.get("state") == "done":
            continue
        for clause in re.split(r";\s*", layer.get("remaining") or ""):
            if not clause.strip():
                continue
            section = SECTION_RE.search(clause)
            idents = sorted(set(DECL_RE.findall(clause)))
            terms = sorted(set(CAMEL_RE.findall(clause)) | set(NAMED_RE.findall(clause)))
            found.append(Candidate(section.group(1) if section else layer["id"], clause.strip(),
                                   idents, list(idents), terms))
    return found


def mark_taken(cands: list[Candidate], open_prs: list[dict], intents: list[dict], lease_refs: list[str],
               fleet_claims: list[dict] = ()):
    for c in cands:
        for pr in open_prs:
            hit = [i for i in c.identifiers if i in pr["adds"]]
            fallback = not c.identifiers and any(t in pr["adds"] or t in pr["title"] for t in c.terms)
            if hit or fallback:
                c.taken_by.append(f"PR #{pr['number']}")
                c.remaining = [i for i in c.remaining if i not in hit]
        for it in intents:
            text = it["title"] + "\n" + it["body"]
            if any(i in text for i in c.identifiers) or "administrative-hold" in it["labels"] and c.section in text:
                c.taken_by.append(f"intention #{it['number']}")
                c.remaining = [i for i in c.remaining if i not in text]
        for ref in lease_refs:
            if any(i in ref for i in c.identifiers):
                c.taken_by.append(f"lease {ref}")
        for claim in fleet_claims:
            names = set(claim.get("names") or [])
            if claim["target"] == c.section and (not names or names & set(c.remaining) or not c.identifiers):
                c.taken_by.append(f"own fleet claim by {claim['run_id']}")
                c.remaining = [i for i in c.remaining if names and i not in names]


# ---- the decision ------------------------------------------------------------------------


def decide(cfg: dict, gh: GitHub, mode: str, read_claims=None) -> Decision:
    """`read_claims(open_pr_numbers) -> list` returns our fleet's live claims (claims.py); None
    skips them (offline replay)."""
    mine = own_prs(gh, cfg)
    notes = []
    for job, test, why in (
        ("rebase", lambda p: p.mergeable is False, "conflicts with main"),
        ("fix-ci", lambda p: p.ci_failed, "pr-build check failed"),
        ("fix", lambda p: p.review == "blocking", "review blocking"),
    ):
        hit = next((p for p in mine if test(p)), None)
        if hit:
            detail = ", ".join(hit.ci_failed or hit.blocking) or why
            return Decision(job, hit.number, f"PR #{hit.number}: {why} ({detail})",
                            [asdict(p) for p in mine], [], [], notes)
    open_area = area_open_prs(gh, cfg)
    own_area = [p for p in mine if p.area == cfg["area"]]
    status = gh.raw(cfg["roadmap_repo"], "main", f"TauCetiRoadmap/{cfg['area']}/STATUS.md")
    cands = candidates(status)
    fleet = read_claims({p.number for p in mine}) if read_claims else []
    mark_taken(cands, open_area, intentions(gh, cfg), leases(cfg, mode), fleet)
    shown = [asdict(c) | {"available": c.available} for c in cands]
    if len(own_area) >= cfg["max_open"]:
        return Decision("nothing", None, f"{len(own_area)} own PRs open in {cfg['area']} (max {cfg['max_open']})",
                        [asdict(p) for p in mine], open_area, shown, notes)
    order = {s: k for k, s in enumerate(cfg.get("prefer", []))}
    free = sorted((c for c in cands if c.available), key=lambda c: order.get(c.section, len(order)))
    if not free:
        return Decision("nothing", None, "no untaken frontier item", [asdict(p) for p in mine], open_area, shown, notes)
    notes.append("STATUS.md may lag recently merged work; digest.py re-checks the chosen target against main")
    pick = free[0]
    return Decision("author", None, f"author {pick.section}: {', '.join(pick.remaining) or pick.text}",
                    [asdict(p) for p in mine], open_area, shown, notes)


def load_config(path: Path = ROOT / "config.toml") -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mode", choices=("replay", "live", "record"), default="replay")
    ap.add_argument("--json", action="store_true", help="print the full decision as JSON")
    args = ap.parse_args(argv)
    if args.mode != "replay":
        scrub_credentials()
    gh = GitHub(mode=args.mode)
    d = decide(load_config(), gh, args.mode)
    if args.json:
        print(json.dumps(asdict(d), indent=2))
    else:
        print(f"job: {d.job}" + (f"  (PR #{d.pr})" if d.pr else ""))
        print(f"why: {d.reason}")
        for p in d.own_prs:
            print(f"  own PR #{p['number']}: review={p['review']} ci_failed={p['ci_failed'] or '-'} "
                  f"mergeable={p['mergeable']}")
        for c in d.candidates:
            flag = "free " if c["available"] else "taken"
            left = f"  remaining: {', '.join(c['remaining'])}" if c["identifiers"] and c["available"] else ""
            by = f"  <- {', '.join(c['taken_by'])}" if c["taken_by"] else ""
            print(f"  [{flag}] {c['section']}: {c['text']}{left}{by}")
        for n in d.notes:
            print(f"  note: {n}")
    if gh.requests_made:
        print(f"({gh.requests_made} anonymous GitHub requests)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
