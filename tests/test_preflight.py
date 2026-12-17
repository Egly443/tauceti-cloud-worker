import preflight
from ghrest import GitHub
from preflight import Candidate, OwnPR

CFG = preflight.load_config()


def test_replay_decision_picks_lt_of_mpcSet_pos():
    d = preflight.decide(CFG, GitHub(mode="replay"), "replay")
    assert d.job == "author"
    assert "lt_of_mpcSet_pos" in d.reason
    taken = {c["section"]: c["available"] for c in d.candidates}
    assert taken["3.3"] is False and taken["3.4"] is False and taken["3.1"] is True


def test_roadmap_line():
    assert preflight.roadmap_line("x\nRoadmap: ArithmeticRamseyTheory\ny") == "ArithmeticRamseyTheory"
    assert preflight.roadmap_line("Roadmap: none") == "none"
    assert preflight.roadmap_line("no line") is None


def test_candidates_from_coverage_block():
    status = ('<!--tauceti-coverage:v1 {"layers":[{"id":"Layer 1","state":"done"},'
              '{"id":"Layer 3","state":"partial","remaining":"foo_bar and baz_qux (3.1); Brauer\'s theorem (3.4)"}]}-->')
    cands = preflight.candidates(status)
    assert [(c.section, c.identifiers) for c in cands] == [("3.1", ["baz_qux", "foo_bar"]), ("3.4", [])]
    assert cands[1].terms == ["Brauer"]


def test_mark_taken_partial_and_by_title():
    cands = [Candidate("3.1", "", ["a_b", "c_d"], ["a_b", "c_d"]), Candidate("3.4", "", [], [], ["Brauer"])]
    prs = [{"number": 1, "title": "feat: Brauer's theorem", "adds": ["a_b"]}]
    preflight.mark_taken(cands, prs, [], [])
    assert cands[0].remaining == ["c_d"] and cands[0].available
    assert not cands[1].available


def _decide_with(monkeypatch, prs):
    monkeypatch.setattr(preflight, "own_prs", lambda gh, cfg: prs)
    return preflight.decide(CFG, GitHub(mode="replay"), "replay")


def test_cascade_order(monkeypatch):
    prs = [OwnPR(1, "a", "h1", True, CFG["area"], review="blocking", blocking=["naming"]),
           OwnPR(2, "b", "h2", True, CFG["area"], ci_failed=["pr-build / sandboxed-build"]),
           OwnPR(3, "c", "h3", False, CFG["area"])]
    assert _decide_with(monkeypatch, prs).job == "rebase"
    assert _decide_with(monkeypatch, prs[:2]).job == "fix-ci"
    assert _decide_with(monkeypatch, prs[:1]).job == "fix"


def test_max_open_stops_authoring(monkeypatch):
    prs = [OwnPR(n, "x", f"h{n}", True, CFG["area"], review="pending") for n in range(CFG["max_open"])]
    d = _decide_with(monkeypatch, prs)
    assert d.job == "nothing" and "max" in d.reason


def test_unknown_mergeable_is_not_a_rebase(monkeypatch):
    d = _decide_with(monkeypatch, [OwnPR(1, "a", "h", None, CFG["area"], review="pending")])
    assert d.job == "author"


def test_ci_filter_ignores_housekeeping_checks(monkeypatch):
    calls = {}

    class Fake(GitHub):
        def get(self, path, **params):
            calls[path] = params
            if path.startswith("/search/issues"):
                return {"items": [{"number": 7}]}
            if path.endswith("/pulls/7"):
                return {"title": "t", "head": {"sha": "h"}, "mergeable": True, "body": ""}
            if "check-runs" in path:
                return {"check_runs": [
                    {"name": "reconcile", "conclusion": "cancelled"},
                    {"name": "cleanup", "conclusion": "skipped"},
                    {"name": "pr-build / sandboxed-build", "conclusion": None},
                    {"name": "pr-build / pick-runner", "conclusion": "failure"}]}
            return []
    prs = preflight.own_prs(Fake(mode="replay"), CFG)
    assert prs[0].ci_failed == ["pr-build / pick-runner"]
