"""publish.py: every check that guards a write, the write allowlist, and dry run vs live.

Git pushes go to throwaway local repositories; GitHub is a stand-in that records writes.
"""

import json
import subprocess
import urllib.request

import pytest

import publish
from ghrest import GitHub
from preflight import load_config
from publish import Refused

CFG = load_config()
QP = """Quality pass:
- Q1 Mathlib duplicates: checked — no Mathlib lemma for mpcSet positivity
- Q2 Tau Ceti duplicates, on main and in open PRs: checked — only #61574 touches mpcSet
- Q3 Hypotheses: changed — dropped c ≥ 1 (implied by positivity)
- Q4 Section variables: checked — no instance arguments
- Q5 Proofs of at most 50 lines: checked — 12 lines
"""
BODY = f"Adds lt_of_mpcSet_pos (3.1).\n\nRoadmap: {CFG['area']}\n\n{QP}"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, msg, files):
    for name, text in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
    commit(seed, "main", {"TauCeti/A.lean": "-- a\n", "lakefile.toml": "x\n"})
    upstream, fork = tmp_path / "upstream.git", tmp_path / "fork.git"
    for bare in (upstream, fork):
        subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    co = tmp_path / "TauCeti"
    subprocess.run(["git", "clone", "-q", str(fork), str(co)], check=True)
    git(co, "remote", "add", "upstream", str(upstream))
    git(co, "fetch", "-q", "upstream")
    git(co, "checkout", "-q", "-b", "claude/lt-of-mpcset-pos", "upstream/main")
    head = commit(co, "feat: lt_of_mpcSet_pos", {"TauCeti/A.lean": "-- a\ntheorem t : True := trivial\n"})
    base = git(co, "rev-parse", "upstream/main")
    return {"co": co, "fork": str(fork), "head": head, "base": base, "tmp": tmp_path}


def verified(repo, **over):
    h = {"outcome": "verified", "head": repo["head"], "base": repo["base"], "mode": "lazy", "phases": {}}
    h.update(over)
    return {"status": "success", "harness": h}


def author_job(**over):
    return {"job": "author", "branch": "claude/lt-of-mpcset-pos", "title": "feat: lt_of_mpcSet_pos",
            "body_file": "pr-body.md", "pr": None, "replies": [], **over}


class FakeGitHub(GitHub):
    """Stand-in: answers PR reads, records sent writes, never touches the network."""

    def __init__(self, pr=None, **kw):
        super().__init__(mode="live", allow_writes=True, dry_run=kw.pop("dry_run", True))
        self.pr, self.sent = pr, []

    def get(self, path, **params):
        return self.pr

    def _send(self, method, url, body):
        self.sent.append((method, url, body))
        return json.dumps({"number": 61600} if url.endswith("/pulls") else {})


def own_pr(repo, **over):
    pr = {"state": "open", "user": {"login": CFG["operator"]}, "body": BODY, "labels": [],
          "head": {"ref": "claude/lt-of-mpcset-pos", "repo": {"full_name": CFG["fork"]}}}
    pr.update(over)
    return pr


def plan(repo, job=None, verify=None, body=BODY, gh=None):
    return publish.build_plan(job or author_job(), CFG, gh or FakeGitHub(), repo["co"],
                              verify or verified(repo), body, repo["fork"])


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network used")
    monkeypatch.setattr(urllib.request, "urlopen", boom)


# ---- the happy paths ---------------------------------------------------------------------


def test_author_plan(repo):
    p = plan(repo)
    assert len(p.checks) == 4
    [(method, path, body)] = p.rest
    assert (method, path) == ("POST", f"/repos/{CFG['upstream']}/pulls")
    assert body["head"] == f"{CFG['fork'].split('/')[0]}:claude/lt-of-mpcset-pos" and body["base"] == "main"
    assert body["body"] == BODY
    assert "--force-with-lease" not in p.push[0]


def test_dry_run_sends_nothing_but_pushes_to_local_fork(repo):
    gh = FakeGitHub()
    p = plan(repo, gh=gh)
    result = publish.execute(p, gh, live=False, fork_remote=repo["fork"])
    assert gh.sent == [] and gh.planned[0]["method"] == "POST"
    assert result["pushed"]
    assert git(repo["fork"], "rev-parse", "claude/lt-of-mpcset-pos") == repo["head"]


def test_dry_run_never_pushes_to_github(repo, monkeypatch):
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: ran.append(a) or subprocess.CompletedProcess(a, 0))
    gh = FakeGitHub()
    p = publish.Plan(push=[["git", "-C", "x", "push", "https://github.com/Egly443/tauceti.git", "HEAD:refs/heads/b"]])
    result = publish.execute(p, gh, live=False, fork_remote="https://github.com/Egly443/tauceti.git")
    assert ran == [] and not result["pushed"]


def test_live_sends_and_reads_pr_number(repo):
    gh = FakeGitHub(dry_run=False)
    result = publish.execute(plan(repo, gh=gh), gh, live=True, fork_remote=repo["fork"])
    assert [s[0] for s in gh.sent] == ["POST"]
    assert result["rest"][0]["response"] == {"number": 61600}


def test_fix_job_updates_body_only_when_changed_and_replies(repo):
    gh = FakeGitHub(pr=own_pr(repo))
    job = author_job(job="fix", pr=61574, replies=[{"comment_id": 4876240564, "body": "Added @[simp]."}])
    p = plan(repo, job=job, gh=gh)
    assert [(m, path) for m, path, _ in p.rest] == [
        ("POST", f"/repos/{CFG['upstream']}/pulls/61574/comments/4876240564/replies")]
    p = plan(repo, job=job, gh=gh, body=BODY + "\nNote: Q3 re-run.\n")
    assert p.rest[0][0] == "PATCH" and p.rest[0][1].endswith("/pulls/61574")


def test_rebase_uses_force_with_lease(repo):
    p = plan(repo, job=author_job(job="rebase", pr=61574), gh=FakeGitHub(pr=own_pr(repo)))
    assert "--force-with-lease" in p.push[0]


# ---- refusals: nothing is written ----------------------------------------------------------


@pytest.mark.parametrize("body,why", [
    (QP, "Roadmap"),
    (BODY.replace(CFG["area"], "SomeOtherArea"), "Roadmap"),
    (f"Roadmap: {CFG['area']}\n", "Quality pass"),
    (BODY.replace("- Q5 Proofs of at most 50 lines: checked — 12 lines", "- Q5 Proofs of at most 50 lines: …"), "Q5"),
    (BODY.replace("checked — 12 lines", "fine"), "Q5"),
    (BODY + "\nAll checks passed (self-tested).\n", "self-tested"),
])
def test_refuses_bad_body(repo, body, why):
    with pytest.raises(Refused, match=why):
        plan(repo, body=body)


def test_refuses_failed_verification(repo):
    with pytest.raises(Refused, match="verification did not pass"):
        plan(repo, verify={"status": "failure", "harness": {"outcome": "candidate-failed"}})
    with pytest.raises(Refused, match="verification did not pass"):
        plan(repo, verify={"status": "broken"})


def test_refuses_commit_after_verification(repo):
    commit(repo["co"], "sneaky", {"TauCeti/A.lean": "-- changed after verify\n"})
    with pytest.raises(Refused, match="moved after verification"):
        plan(repo)


def test_refuses_stale_base(repo):
    with pytest.raises(Refused, match="re-verify"):
        plan(repo, verify=verified(repo, base="0" * 40))


def test_refuses_uncommitted_changes(repo):
    (repo["co"] / "TauCeti/A.lean").write_text("dirty\n")
    with pytest.raises(Refused, match="uncommitted"):
        plan(repo)


@pytest.mark.parametrize("path,why", [
    (".github/workflows/ci.yml", "human-owned"), ("scripts/x.lean", "human-owned"),
    ("lakefile.toml", "human-owned"), ("lake-manifest.json", "human-owned"),
    ("lean-toolchain", "human-owned"), ("README.md", "outside TauCeti/")])
def test_refuses_paths(repo, path, why):
    head = commit(repo["co"], "touch", {path: "changed\n"})
    with pytest.raises(Refused, match=why):
        plan(repo, verify=verified(repo, head=head))


def test_refuses_empty_branch(repo):
    git(repo["co"], "reset", "-q", "--hard", "upstream/main")
    with pytest.raises(Refused, match="changes nothing"):
        plan(repo, verify=verified(repo, head=repo["base"]))


@pytest.mark.parametrize("over,why", [
    ({"branch": "main"}, "must start with"),
    ({"branch": "feature/x"}, "must start with"),
    ({"pr": 61574}, "must not name one"),
    ({"replies": [{"comment_id": 1, "body": "x"}]}, "no threads"),
    ({"job": "merge"}, "unknown job"),
    ({"job": "fix", "pr": None}, "must name its PR"),
])
def test_refuses_bad_job(repo, over, why):
    with pytest.raises(Refused, match=why):
        plan(repo, job=author_job(**over), gh=FakeGitHub(pr=own_pr(repo)))


@pytest.mark.parametrize("over,why", [
    ({"state": "closed"}, "not open"),
    ({"user": {"login": "someone-else"}}, "not ours"),
    ({"head": {"ref": "claude/other", "repo": {"full_name": CFG["fork"]}}}, "is not on"),
    ({"head": {"ref": "claude/lt-of-mpcset-pos", "repo": {"full_name": "other/tauceti"}}}, "is not on"),
    ({"labels": [{"name": "bors-staging"}]}, "staging"),
])
def test_refuses_pr_that_is_not_ours_to_touch(repo, over, why):
    with pytest.raises(Refused, match=why):
        plan(repo, job=author_job(job="fix", pr=61574), gh=FakeGitHub(pr=own_pr(repo, **over)))


@pytest.mark.parametrize("method,path", [
    ("POST", "/repos/TauCetiProject/TauCeti/issues/61574/labels"),
    ("POST", "/repos/TauCetiProject/TauCeti/pulls/61574/reviews"),
    ("PUT", "/repos/TauCetiProject/TauCeti/pulls/61574/merge"),
    ("POST", "/repos/TauCetiProject/TauCeti/issues/61574/comments"),
    ("PATCH", "/repos/TauCetiProject/TauCeti/pulls/99999"),
    ("POST", "/repos/TauCetiProject/TauCetiRoadmap/issues"),
])
def test_allowlist_refuses_everything_else(method, path):
    with pytest.raises(Refused, match="not allowed"):
        publish.allowed(method, path, CFG, {"pr": 61574})


# ---- the command line --------------------------------------------------------------------


def write_inputs(repo, job=None, verify=None, body=BODY):
    d = repo["tmp"] / "run"
    d.mkdir(exist_ok=True)
    (d / "publish.json").write_text(json.dumps(job or author_job()))
    (d / "verify.json").write_text(json.dumps(verify or verified(repo)))
    (d / "pr-body.md").write_text(body)
    return d


def cli(repo, d, *extra):
    return publish.main(["--checkout", str(repo["co"]), "--job", str(d / "publish.json"),
                         "--verify", str(d / "verify.json"), "--fork-remote", repo["fork"], *extra])


def test_cli_dry_run(repo, capsys):
    d = write_inputs(repo)
    assert cli(repo, d) == 0
    out = capsys.readouterr().out
    assert "[dry run] POST /repos/TauCetiProject/TauCeti/pulls  (not sent)" in out
    assert json.loads((d / "publish.result.json").read_text()) == {
        "outcome": "pr-opened", "pr": None, "live": False, "pushed": True}


def test_cli_refusal_exit_3(repo, capsys):
    d = write_inputs(repo, body="no roadmap line")
    assert cli(repo, d) == 3
    assert "REFUSED" in capsys.readouterr().err
    assert not (d / "publish.result.json").exists()
    with pytest.raises(subprocess.CalledProcessError):
        git(repo["fork"], "rev-parse", "--verify", "claude/lt-of-mpcset-pos")  # nothing pushed


def test_cli_bad_input_exit_2(repo):
    d = write_inputs(repo)
    (d / "verify.json").write_text("{not json")
    assert cli(repo, d) == 2
