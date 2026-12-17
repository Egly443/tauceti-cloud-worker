import subprocess

import pytest

from runsbranch import Conflict, RunsBranch, is_local


@pytest.fixture
def remote(tmp_path):
    bare = tmp_path / "harness.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    return str(bare)


def write(name, text):
    def change(tree):
        (tree / name).write_text(text)
        return f"write {name}"
    return change


def test_creates_branch_on_first_write(remote, tmp_path):
    a = RunsBranch(remote, workdir=tmp_path / "a")
    assert a.read("x.txt") is None
    assert a.update(write("x.txt", "1"))
    assert RunsBranch(remote, workdir=tmp_path / "b").read("x.txt") == "1"


def test_no_change_no_commit(remote, tmp_path):
    a = RunsBranch(remote, workdir=tmp_path / "a")
    a.update(write("x.txt", "1"))
    assert not a.update(write("x.txt", "1"))
    assert not a.update(lambda tree: None)
    assert a.pushes == 1


def test_lost_race_is_retried_on_new_state(remote, tmp_path):
    a = RunsBranch(remote, workdir=tmp_path / "a")
    b = RunsBranch(remote, workdir=tmp_path / "b")
    a.update(write("log", "start\n"))
    calls = []

    def append_b(tree):
        calls.append(1)
        if len(calls) == 1:  # someone else pushes between our fetch and our push
            a.update(lambda t: ((t / "log").write_text((t / "log").read_text() + "a\n"), "a")[1])
        (tree / "log").write_text((tree / "log").read_text() + "b\n")
        return "b"

    assert b.update(append_b)
    assert len(calls) == 2
    assert RunsBranch(remote, workdir=tmp_path / "c").read("log") == "start\na\nb\n"


def test_gives_up_after_attempts(remote, tmp_path):
    a = RunsBranch(remote, workdir=tmp_path / "a")
    b = RunsBranch(remote, workdir=tmp_path / "b")
    a.update(write("n", "0"))
    counter = iter(range(1, 100))  # each call really changes the file

    def always_raced(tree):
        a.update(write("n", str(next(counter))))
        (tree / "mine").write_text("x")
        return "mine"

    with pytest.raises(Conflict):
        b.update(always_raced, attempts=3)


def test_never_pushes_to_github_without_live(tmp_path):
    gh = RunsBranch("https://github.com/Egly443/tauceti-cloud-worker.git", workdir=tmp_path / "w")
    assert not gh.may_push and not is_local(gh.remote)
    # the fetch fails anonymously/offline or finds nothing; either way the commit stays local
    gh._git("init", "-q")
    gh._git("remote", "add", "origin", "/nonexistent/remote")  # no network in tests
    assert gh.update(write("x", "1"))
    assert gh.pushes == 0
    assert gh.planned == [{"push": "https://github.com/Egly443/tauceti-cloud-worker.git runs", "message": "write x"}]


def test_live_flag_required_for_remote():
    assert RunsBranch("https://github.com/o/r.git", live=True).may_push
    assert RunsBranch("/tmp/x.git").may_push
    assert RunsBranch("file:///tmp/x.git").may_push
