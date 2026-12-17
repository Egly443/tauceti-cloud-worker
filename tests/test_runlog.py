import json
import subprocess

import pytest

import runlog
from runlog import RunLog
from runsbranch import RunsBranch


@pytest.fixture
def branch(tmp_path):
    bare = tmp_path / "harness.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    return RunsBranch(str(bare), workdir=tmp_path / "w")


def lines(branch, month):
    text = branch.read(f"runs/{month}.jsonl") or ""
    return [json.loads(x) for x in text.splitlines()]


def test_phase_timing_with_fake_clock():
    log = RunLog.start()
    t = iter([10.0, 13.5, 20.0, 21.0])
    with log.phase("preflight", clock=lambda: next(t)):
        pass
    with log.phase("preflight", clock=lambda: next(t)):
        pass
    assert log.phases_s == {"preflight": 4.5}


def test_failed_phase_records_first_error_line():
    log = RunLog.start()
    with pytest.raises(RuntimeError):
        with log.phase("verify"):
            raise RuntimeError("lake build failed\nmore detail")
    assert log.failed_phase == "verify" and log.first_error == "lake build failed"
    assert "verify" in log.phases_s


def test_unknown_phase_and_outcome_rejected():
    log = RunLog.start()
    with pytest.raises(ValueError):
        log.add("thinking", 1)
    log.outcome = "great"
    with pytest.raises(ValueError):
        log.record()


def test_failed_needs_a_phase():
    log = RunLog.start()
    log.outcome = "failed"
    with pytest.raises(ValueError):
        log.record()


def test_finish_appends_one_line_per_run(branch):
    a, b = RunLog.start(), RunLog.start()
    a.set(job="author", target="3.1 lt_of_mpcSet_pos")
    a.add("agent", 1800)
    a.finish("pr-opened", branch)
    b.finish("nothing-to-do", branch)
    a.finish("pr-opened", branch)  # a retried finish is not recorded twice
    recs = lines(branch, a.started_at[:7])
    assert [r["outcome"] for r in recs] == ["pr-opened", "nothing-to-do"]
    assert recs[0]["phases_s"] == {"agent": 1800} and recs[0]["target"] == "3.1 lt_of_mpcSet_pos"
    assert "pr" not in recs[0]  # empty fields left out


def test_record_matches_proposal_schema():
    log = RunLog.start(trigger="manual")
    for p in runlog.PHASES:
        log.add(p, 1)
    log.set(job="author", prepare={"mathlib": "snapshot"}, verify={"mode": "lazy"})
    log.sample_disk()
    log.outcome = "pr-opened"
    rec = log.record()
    assert set(rec["phases_s"]) == set(runlog.PHASES)
    assert {"run_id", "started_at", "trigger", "job", "outcome", "prepare", "verify", "disk_peak_gb"} <= set(rec)


def test_shell_interface(tmp_path, monkeypatch, branch):
    monkeypatch.chdir(tmp_path)
    runlog.main(["start", "--trigger", "manual"])
    runlog.main(["phase", "clone", "74"])
    runlog.main(["set", "job=author", "pr=61574", 'verify={"mode": "lazy"}'])
    runlog.main(["finish", "pr-updated", "--remote", branch.remote])
    assert not runlog.PENDING.exists()
    rec = lines(branch, runlog.now().strftime("%Y-%m"))[0]
    assert rec["pr"] == 61574 and rec["verify"] == {"mode": "lazy"} and rec["phases_s"] == {"clone": 74}
