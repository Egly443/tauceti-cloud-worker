#!/usr/bin/env python3
"""Write the compact context Claude starts from, for the job preflight chose. Read-only.

The digest replaces broad exploration (a 40 KB roadmap README, whole source trees) with what the
job needs (docs/PROPOSAL.md §5.1 item 4):

  every job   the job and why; TauCeti's AGENTS.md (whichever agent runs, §9.2)
  author      the roadmap's Conventions and the target's section; the STATUS frontier; signatures of
              existing declarations in the files the target builds on; whether the target already
              exists on main; the PR template; open PRs, intentions and leases in the area
  fix         the current findings of each blocking rubric, with replies
  fix-ci      the failed pr-build checks' output
  rebase      the PR's branch and the rebase instructions

Usage:
  digest.py --decision decision.json --tauceti PATH [--mode replay|live] [--out digest.md]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ghrest import GitHub, scrub_credentials  # noqa: E402
from preflight import load_config  # noqa: E402

BUDGET = 60_000  # characters in the whole digest
SECTION_BUDGET = 14_000  # characters in any one section
MAX_FILES = 4
RUBRIC_RE = re.compile(r"<!--tauceti-rubric:([a-z0-9-]+)-->")
META_RE = re.compile(r"<!--tauceti-meta:v1 (.*?)-->", re.S)
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
DECL_START = re.compile(r"^(?:@\[[^\]]*\]\s*)?(?:private\s+|protected\s+|noncomputable\s+)*"
                        r"(theorem|lemma|def|abbrev|instance|structure|class|inductive)\b")


# ---- small text helpers ------------------------------------------------------------------


def clip(text: str, limit: int = SECTION_BUDGET) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rsplit("\n", 1)[0] + f"\n\n… (cut at {limit} characters)"


def md_section(text: str, heading_re: str) -> str:
    """The Markdown section whose heading matches `heading_re`, up to the next heading of the same
    or higher level."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"^(#+)\s", line)
        if m and re.search(heading_re, line):
            level = len(m.group(1))
            end = next((j for j in range(i + 1, len(lines))
                        if (h := re.match(r"^(#+)\s", lines[j])) and len(h.group(1)) <= level), len(lines))
            return "\n".join(lines[i:end])
    return ""


def strip_comments(text: str) -> str:
    return COMMENT_RE.sub("", text or "").strip()


# ---- the TauCeti checkout ----------------------------------------------------------------


def git_grep(checkout: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(checkout), "grep", *args], capture_output=True, text=True)
    return r.stdout


def declared_on_main(checkout: Path, names: list[str], ref: str = "HEAD") -> list[str]:
    """Which of `names` are already declared in TauCeti/ at git revision `ref` (main, in a run)."""
    found = []
    for name in names:
        pattern = rf"^\s*(@\[[^]]*\]\s*)?(private |protected |noncomputable )*(theorem|lemma|def|abbrev) ([A-Za-z0-9_.']*\.)?{re.escape(name)}\b"
        if git_grep(checkout, "-lE", pattern, ref, "--", "TauCeti"):
            found.append(name)
    return found


def search_keys(identifiers: list[str], terms: list[str]) -> list[str]:
    """Words worth searching the tree for: camelCase parts of target names, plus fallback terms."""
    keys = set(terms)
    for ident in identifiers:
        keys.update(p for p in ident.split("_") if re.search(r"[a-z][A-Z]", p))
    return sorted(k for k in keys if len(k) >= 4)


def related_files(checkout: Path, keys: list[str], paths: list[str]) -> list[str]:
    """The files under `paths` that mention the most of `keys`."""
    if not keys:
        return []
    counts: dict[str, int] = {}
    for key in keys:
        for path in git_grep(checkout, "-lw", key, "--", *paths).split():
            counts[path] = counts.get(path, 0) + 1
    return sorted(counts, key=lambda p: (-counts[p], p))[:MAX_FILES]


def signatures(path: Path) -> str:
    """Each top-level declaration's statement (up to `:=`), with the first line of its docstring."""
    lines = path.read_text().splitlines()
    out, doc = [], ""
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("/--"):
            doc = line[3:].strip().removesuffix("-/").strip()
        elif DECL_START.match(line):
            stmt = [line]
            while ":=" not in stmt[-1] and " where" not in stmt[-1] and i + 1 < len(lines) and len(stmt) < 8:
                i += 1
                stmt.append(lines[i])
            text = "\n".join(stmt).split(":=")[0].rstrip()
            out.append((f"-- {doc}\n" if doc else "") + text)
            doc = ""
        i += 1
    return "\n\n".join(out)


# ---- sections per job --------------------------------------------------------------------


def author_sections(d: dict, cfg: dict, gh: GitHub, checkout: Path, ref: str) -> list[tuple[str, str]]:
    target = next((c for c in d["candidates"] if c["available"] and c["section"] in d["reason"]), None)
    if target is None:
        target = next((c for c in d["candidates"] if c["available"]), None)
    readme = gh.raw(cfg["roadmap_repo"], "main", f"TauCetiRoadmap/{cfg['area']}/README.md")
    status = gh.raw(cfg["roadmap_repo"], "main", f"TauCetiRoadmap/{cfg['area']}/STATUS.md")
    secs = [("Roadmap conventions", md_section(readme, r"^##\s+Conventions"))]
    if target:
        heading = rf"^###\s+{re.escape(target['section'])}\b" if re.match(r"\d+\.\d+", target["section"]) \
            else rf"^##\s+{re.escape(target['section'])}\b"
        secs.append((f"Target {target['section']} (roadmap README)", md_section(readme, heading)))
        already = declared_on_main(checkout, target["remaining"], ref)
        secs.append(("Target check against main", (
            f"Remaining names: {', '.join(target['remaining']) or '(none: a named result)'}\n"
            + (f"**Already declared on main: {', '.join(already)}.** Re-read STATUS.md and pick again "
               "if the target is done." if already else "None of them is declared on main yet."))))
        files = related_files(checkout, search_keys(target["identifiers"], target.get("terms", [])),
                              cfg.get("area_paths") or ["TauCeti/*.lean"])
        for rel in files:
            secs.append((f"Existing declarations in {rel}", "```lean\n" + signatures(checkout / rel) + "\n```"))
    secs.append(("STATUS frontier", md_section(status, r"^##\s+The frontier")))
    template = checkout / ".github" / "pull_request_template.md"
    if template.exists():
        secs.append(("PR template (copy the Quality pass block into the PR body)", template.read_text()))
    peers = [f"- PR #{p['number']} by {p['author']}: {p['title']} (adds {', '.join(p['adds']) or 'nothing parsed'})"
             for p in d.get("area_open_prs", [])]
    secs.append(("Open PRs in the area (do not duplicate)", "\n".join(peers) or "None."))
    return secs


def fix_sections(d: dict, cfg: dict, gh: GitHub) -> list[tuple[str, str]]:
    pr = next(p for p in d["own_prs"] if p["number"] == d["pr"])
    threads = gh.get(f"/repos/{cfg['upstream']}/pulls/{d['pr']}/comments", per_page=100)
    roots = {}
    for c in threads:
        m = RUBRIC_RE.search(c.get("body") or "")
        meta = META_RE.search(c.get("body") or "")
        head = json.loads(meta.group(1)).get("head_sha") if meta else None
        if m and m.group(1) in pr["blocking"] and head == pr["head_sha"]:
            roots[c["id"]] = (m.group(1), c, [])
    for c in threads:
        if c.get("in_reply_to_id") in roots:
            roots[c["in_reply_to_id"]][2].append(c)
    parts = []
    for rubric, root, replies in roots.values():
        where = f"{root.get('path')}:{root.get('line') or root.get('original_line') or '?'}"
        text = f"#### {rubric} — thread {root['id']} at `{where}`\n\n{strip_comments(root['body'])}"
        for r in replies:
            text += f"\n\n> reply by {r['user']['login']}:\n> " + strip_comments(r["body"]).replace("\n", "\n> ")
        parts.append(text)
    return [("Blocking findings at the current head",
             "\n\n".join(parts) or f"Blocking rubrics {', '.join(pr['blocking'])}, but no finding threads "
                                   "matched the current head: read the newest scoreboard comment.")]


def fix_ci_sections(d: dict, cfg: dict, gh: GitHub) -> list[tuple[str, str]]:
    pr = next(p for p in d["own_prs"] if p["number"] == d["pr"])
    runs = gh.get(f"/repos/{cfg['upstream']}/commits/{pr['head_sha']}/check-runs", per_page=100)
    parts = []
    for c in runs.get("check_runs", []):
        if c["name"] in pr["ci_failed"]:
            out = c.get("output") or {}
            parts.append(f"#### {c['name']}\n{c.get('html_url', '')}\n\n"
                         f"{out.get('title') or ''}\n\n{clip(out.get('summary') or '', 4000)}\n\n"
                         f"{clip(out.get('text') or '', 4000)}")
    return [("Failed checks", "\n\n".join(parts) or "No output attached to the failed checks.")]


def rebase_sections(d: dict, cfg: dict) -> list[tuple[str, str]]:
    return [("Rebase", f"PR #{d['pr']} conflicts with `{cfg['upstream']}` main. Fetch `upstream main`, "
                       "rebase the PR branch onto it, resolve conflicts keeping only this PR's work, "
                       "re-run verify-lazy.sh, then publish (a force-push of the PR branch is expected).")]


# ---- assembly ----------------------------------------------------------------------------


def build(d: dict, cfg: dict, gh: GitHub, checkout: Path, ref: str = "HEAD") -> str:
    secs = [("Job", f"**{d['job']}**" + (f" on PR #{d['pr']}" if d.get("pr") else "") + f"\n\n{d['reason']}")]
    if d["job"] == "author":
        secs += author_sections(d, cfg, gh, checkout, ref)
    elif d["job"] == "fix":
        secs += fix_sections(d, cfg, gh)
    elif d["job"] == "fix-ci":
        secs += fix_ci_sections(d, cfg, gh)
    elif d["job"] == "rebase":
        secs += rebase_sections(d, cfg)
    agents = checkout / "AGENTS.md"
    if d["job"] != "nothing" and agents.exists():
        secs.append(("TauCeti AGENTS.md (binding rules)", agents.read_text()))
    out = [f"# Digest: {cfg['area']}\n"]
    used = len(out[0])
    for title, body in secs:
        block = f"## {title}\n\n{clip(body) if body else '(empty)'}\n"
        if used + len(block) > BUDGET:
            out.append(f"## {title}\n\n(omitted: digest budget of {BUDGET} characters reached)\n")
            continue
        out.append(block)
        used += len(block)
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--decision", type=Path, required=True, help="preflight.py --json output")
    ap.add_argument("--tauceti", type=Path, required=True, help="the TauCeti checkout")
    ap.add_argument("--ref", default="HEAD", help="revision treated as main for the already-declared check")
    ap.add_argument("--mode", choices=("replay", "live", "record"), default="replay")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    if args.mode != "replay":
        scrub_credentials()
    text = build(json.loads(args.decision.read_text()), load_config(), GitHub(mode=args.mode),
                 args.tauceti, args.ref)
    if args.out:
        args.out.write_text(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
