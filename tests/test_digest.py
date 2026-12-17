import json
import subprocess

import pytest

import digest
import preflight
from conftest import FIXTURES
from ghrest import GitHub

CFG = preflight.load_config()
README = json.loads(next(FIXTURES.glob("get_*ArithmeticRamseyTheory_README_md_*.json")).read_text())["body"]

LEAN = """/-! module doc -/
namespace TauCeti

/-- The `j`-th row of the set. -/
def mpcRow (p c : ℕ) {m : ℕ} (x : Fin m → ℤ) (j : Fin m) : Set ℤ :=
  {z | True}

/-- Rows grow with `p`. -/
theorem mpcRow_mono (hp : p ≤ p') (x : Fin m → ℤ) (j : Fin m) :
    mpcRow p c x j ⊆ mpcRow p' c x j := by
  sorry

@[simp]
theorem mpcSet_eq (x : Fin m → ℤ) : mpcSet p c x = ⋃ j, mpcRow p c x j := rfl
end TauCeti
"""


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path):
    """A throwaway stand-in for the TauCeti checkout: one Ramsey file, AGENTS.md, the template."""
    repo = tmp_path / "TauCeti"
    (repo / "TauCeti/Combinatorics/Ramsey").mkdir(parents=True)
    (repo / ".github").mkdir()
    (repo / "TauCeti/Combinatorics/Ramsey/MPCSet.lean").write_text(LEAN)
    (repo / "TauCeti/Other.lean").write_text("theorem unrelated : True := trivial\n")
    (repo / "AGENTS.md").write_text("# Working in Tau Ceti\n\nRoadmap: line rules.\n")
    (repo / ".github/pull_request_template.md").write_text("Quality pass:\n- Q1 Mathlib duplicates: …\n")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "main")
    return repo


def replay_decision():
    return json.loads(json.dumps(preflight.asdict(preflight.decide(CFG, GitHub(mode="replay"), "replay"))))


# ---- helpers -----------------------------------------------------------------------------


def test_md_section_target_stops_at_next_target():
    sec = digest.md_section(README, r"^###\s+3\.1\b")
    assert sec.startswith("### 3.1") and "lt_of_mpcSet_pos" in sec
    assert "### 3.2" not in sec


def test_md_section_conventions_stops_at_layer_1():
    sec = digest.md_section(README, r"^##\s+Conventions")
    assert sec.startswith("## Conventions") and "## Layer 1" not in sec


def test_signatures_multiline_and_docstrings(checkout):
    sig = digest.signatures(checkout / "TauCeti/Combinatorics/Ramsey/MPCSet.lean")
    assert "-- Rows grow with `p`." in sig
    assert "mpcRow p c x j ⊆ mpcRow p' c x j" in sig  # second line of the statement kept
    assert "sorry" not in sig and ":=" not in sig  # proofs dropped
    assert "theorem mpcSet_eq" in sig  # attribute line before the declaration


def test_search_keys():
    assert digest.search_keys(["lt_of_mpcSet_pos"], []) == ["mpcSet"]
    assert digest.search_keys([], ["Brauer", "mpcNumber"]) == ["Brauer", "mpcNumber"]


def test_related_files_respects_paths(checkout):
    assert digest.related_files(checkout, ["mpcRow"], ["TauCeti/Combinatorics/Ramsey"]) == \
        ["TauCeti/Combinatorics/Ramsey/MPCSet.lean"]
    assert digest.related_files(checkout, ["unrelated"], ["TauCeti/Combinatorics/Ramsey"]) == []


def test_declared_on_main_reads_the_revision_not_the_worktree(checkout):
    f = checkout / "TauCeti/Combinatorics/Ramsey/MPCSet.lean"
    f.write_text(f.read_text() + "\ntheorem lt_of_mpcSet_pos : True := trivial\n")  # uncommitted work
    assert digest.declared_on_main(checkout, ["mpcRow_mono", "lt_of_mpcSet_pos"], "HEAD") == ["mpcRow_mono"]


# ---- whole digests -----------------------------------------------------------------------


def test_author_digest(checkout):
    text = digest.build(replay_decision(), CFG, GitHub(mode="replay"), checkout)
    for title in ("## Job", "## Roadmap conventions", "## Target 3.1 (roadmap README)",
                  "## Target check against main", "## Existing declarations in TauCeti/Combinatorics/Ramsey/MPCSet.lean",
                  "## STATUS frontier", "## PR template", "## Open PRs in the area", "## TauCeti AGENTS.md"):
        assert title in text, title
    assert "None of them is declared on main yet." in text
    assert "PR #61574" in text and "PR #60145" in text
    assert len(text) <= digest.BUDGET + 200


def test_author_digest_flags_target_already_on_main(checkout):
    f = checkout / "TauCeti/Combinatorics/Ramsey/MPCSet.lean"
    f.write_text(f.read_text() + "\ntheorem lt_of_mpcSet_pos : True := trivial\n")
    git(checkout, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "landed")
    text = digest.build(replay_decision(), CFG, GitHub(mode="replay"), checkout)
    assert "**Already declared on main: lt_of_mpcSet_pos.**" in text


class ReviewThreads(GitHub):
    """Replays PR #57277's real review threads for any PR number."""

    def get(self, path, **params):
        if path.endswith("/comments") and "/pulls/" in path:
            return super().get("/repos/TauCetiProject/TauCeti/pulls/57277/comments", **params)
        return super().get(path, **params)


def test_fix_digest_keeps_only_current_head_and_blocking_rubric(checkout):
    second_round_head = "d8bc25f0c2d910b9e6c0ae1366226b6020a85c12"
    d = {"job": "fix", "pr": 57277, "reason": "review blocking", "candidates": [], "area_open_prs": [],
         "own_prs": [{"number": 57277, "head_sha": second_round_head, "blocking": ["api-design"], "ci_failed": []}]}
    text = digest.build(d, CFG, ReviewThreads(mode="replay"), checkout)
    section = text.split("## Blocking findings at the current head")[1].split("\n## ")[0]
    assert section.count("#### api-design") == 1  # the round-2 thread, not round 1's
    assert "claude/claude-opus-5-5" in section and "codex/gpt-6.1-sol" not in section
    assert "documentation" not in section and "quality-pass" not in section
    assert "<!--" not in section  # hidden metadata stripped


class FailedCheck(GitHub):
    def get(self, path, **params):
        return {"check_runs": [
            {"name": "pr-build / sandboxed-build", "html_url": "u",
             "output": {"title": "Build failed", "summary": "error: unknown identifier `foo`", "text": ""}},
            {"name": "reconcile", "output": {"title": "should not appear"}}]}


def test_fix_ci_digest(checkout):
    d = {"job": "fix-ci", "pr": 5, "reason": "pr-build check failed", "candidates": [], "area_open_prs": [],
         "own_prs": [{"number": 5, "head_sha": "h", "blocking": [], "ci_failed": ["pr-build / sandboxed-build"]}]}
    text = digest.build(d, CFG, FailedCheck(mode="replay"), checkout)
    assert "unknown identifier `foo`" in text and "should not appear" not in text


def test_budget_clips_huge_sections(checkout):
    (checkout / "AGENTS.md").write_text("x" * 100_000)
    text = digest.build(replay_decision(), CFG, GitHub(mode="replay"), checkout)
    assert len(text) <= digest.BUDGET + 200
    assert "cut at" in text or "omitted" in text


def test_digest_never_writes(checkout):
    gh = GitHub(mode="replay")
    digest.build(replay_decision(), CFG, gh, checkout)
    assert gh.planned == [] and gh.requests_made == 0
