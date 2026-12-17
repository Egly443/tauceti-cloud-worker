import urllib.request

import pytest

from ghrest import FixtureMissing, GitHub, WriteRefused, fixture_name, scrub_credentials


def test_writes_refused_by_default():
    gh = GitHub(mode="replay")
    for method in ("POST", "PATCH", "PUT", "DELETE"):
        with pytest.raises(WriteRefused):
            gh.write(method, "/repos/o/r/pulls", {"title": "x"})
    assert gh.planned == []


def test_allowed_write_is_only_planned_in_dry_run():
    gh = GitHub(mode="replay", allow_writes=True, dry_run=True)
    assert gh.write("POST", "/repos/o/r/pulls", {"title": "x"}) == {"dry_run": True}
    assert gh.planned == [{"method": "POST", "path": "/repos/o/r/pulls", "body": {"title": "x"}}]


def test_get_through_write_is_rejected():
    with pytest.raises(ValueError):
        GitHub(allow_writes=True).write("GET", "/x")


def test_fixture_name_ignores_query_order():
    a = fixture_name("GET", "https://api.github.com/x?b=2&a=1")
    b = fixture_name("GET", "https://api.github.com/x?a=1&b=2")
    assert a == b and a.startswith("get_api_github_com_x_")


def test_replay_never_touches_network(monkeypatch, tmp_path):
    def boom(*a, **k):
        raise AssertionError("network used in replay mode")
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(FixtureMissing):
        GitHub(mode="replay", fixtures=tmp_path).get("/repos/o/r")


def test_scrub_credentials(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "secret")
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    scrub_credentials()
    import os
    assert "GH_TOKEN" not in os.environ and "GITHUB_TOKEN" not in os.environ
