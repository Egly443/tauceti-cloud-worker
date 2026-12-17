"""Stage 4: prepare.sh, verify-lazy.sh, verify_result.py and mirror-fetch.py.

Lean tools are replaced by stand-in scripts that log their arguments; cache hosts by local web
servers. Nothing here touches the network or the real Lean installation.
"""

import hashlib
import http.server
import importlib.util
import json
import os
import socket
import subprocess
import threading
import time
from functools import partial
from pathlib import Path

import pytest

from conftest import ROOT

BIN = ROOT / "bin"
spec = importlib.util.spec_from_file_location("mirror_fetch", BIN / "mirror-fetch.py")
mirror_fetch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mirror_fetch)

SUCCESS = {"status": "success", "phases": {"build": {"status": "success"}, "axioms": {"status": "success"}}}


# ---- helpers -----------------------------------------------------------------------------


class Server:
    """A quiet local web server for a folder."""

    def __init__(self, root: Path):
        handler = partial(QuietHandler, directory=str(root))
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture
def served(tmp_path):
    servers = []

    def serve(root):
        s = Server(root)
        servers.append(s)
        return s.url

    yield serve
    for s in servers:
        s.close()


def closed_port_url():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}/probe"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


STUB = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$STUB_LOG"
{body}
"""

TAUCETI_STUB = r"""
if [ "${2:-}" = "--help" ]; then echo "${TAUCETI_HELP:-}"; exit 0; fi
if [ -n "${LAKE_CONFIG:-}" ]; then cp "$LAKE_CONFIG" "$STUB_DIR/lake.toml.seen"; fi
if [ -n "${FETCH_FROM_SERVICE:-}" ]; then
  art=$(sed -n 's/^artifactEndpoint = "\(.*\)"/\1/p' "$LAKE_CONFIG")
  curl -sf "$art/$FETCH_FROM_SERVICE" > "$STUB_DIR/fetched" || echo FAILED > "$STUB_DIR/fetched"
fi
[ -n "${TAUCETI_SLEEP:-}" ] && sleep "$TAUCETI_SLEEP"
printf '%s' "${TAUCETI_RESULT:-}"
exit "${TAUCETI_EXIT:-0}"
"""


@pytest.fixture
def env(tmp_path):
    """Stand-in tools on PATH, a fake TauCeti checkout with upstream and a stale fork."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "stub.log"
    bodies = {
        # Like real elan: `toolchain install` fails if the toolchain is already installed.
        "elan": 'if [ "$1 $2" = "toolchain list" ]; then echo "${ELAN_LIST:-}"; exit 0; fi\n'
                'if [ "$1 $2" = "toolchain install" ]; then case "${ELAN_LIST:-}" in *"${3#leanprover/lean4:}"*) '
                'echo "error: already installed" >&2; exit 1;; esac; fi\nexit 0',
        "lake": 'exit "${LAKE_EXIT:-0}"',
        "uv": 'exit 0',  # present, so prepare.sh never installs anything for real
        "tauceti": TAUCETI_STUB,
    }
    for name, body in bodies.items():
        p = stubs / name
        p.write_text(STUB.format(body=body))
        p.chmod(0o755)

    upstream = tmp_path / "upstream.git"
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
    (seed / "lean-toolchain").write_text("leanprover/lean4:v4.37.0\n")
    git(seed, "add", "-A")
    git(seed, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "old main")
    old = git(seed, "rev-parse", "HEAD")
    (seed / "Main.lean").write_text("-- newer main\n")
    git(seed, "add", "-A")
    git(seed, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "new main")
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(upstream)], check=True)
    fork = tmp_path / "fork.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(fork)], check=True)
    git(fork, "update-ref", "refs/heads/main", old)  # the fork's main is stale

    checkout = tmp_path / "TauCeti"
    subprocess.run(["git", "clone", "-q", str(fork), str(checkout)], check=True)
    git(checkout, "remote", "add", "upstream", str(upstream))
    git(checkout, "fetch", "-q", "upstream")
    git(checkout, "checkout", "-q", "-b", "work", "upstream/main")
    (checkout / "New.lean").write_text("theorem t : True := trivial\n")
    git(checkout, "add", "-A")
    git(checkout, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "work")

    out = tmp_path / "out"
    out.mkdir()
    e = dict(os.environ, PATH=f"{stubs}:/usr/bin:/bin", STUB_LOG=str(log), STUB_DIR=str(stubs),
             HOME=str(tmp_path / "home"), TAUCETI_RESULT=json.dumps(SUCCESS), CACHE_PROBE_URL=closed_port_url())
    for k in ("CACHE_SOURCE", "MIRROR_DIR", "MIRROR_URL", "PREPARE_MARK", "LAKE_CONFIG"):
        e.pop(k, None)
    return {"env": e, "checkout": checkout, "out": out, "stubs": stubs, "log": log,
            "upstream_main": git(checkout, "rev-parse", "upstream/main"), "tmp": tmp_path}


def run(script, env, *args, **extra):
    e = dict(env["env"], **{k: str(v) for k, v in extra.items()})
    return subprocess.run([str(BIN / script), "--checkout", str(env["checkout"]), "--out", str(env["out"]), *args],
                          env=e, capture_output=True, text=True, timeout=120)


def calls(env):
    return env["log"].read_text().splitlines() if env["log"].exists() else []


def verify_json(env):
    return json.loads((env["out"] / "verify.json").read_text())


# ---- verify-lazy.sh ----------------------------------------------------------------------


def test_direct_mode_success(env):
    r = run("verify-lazy.sh", env, CACHE_SOURCE="direct")
    assert r.returncode == 0, r.stderr
    tauceti = [c for c in calls(env) if c.startswith("tauceti ")]
    assert tauceti == [f"tauceti verify --lazy-build --base {env['upstream_main']} --json"]
    toml = (env["stubs"] / "lake.toml.seen").read_text()
    assert 'name = "tauceti-public"' in toml and "https://cache.taucetiproject.org/artifacts" in toml
    h = verify_json(env)["harness"]
    assert h["outcome"] == "verified" and h["cache_source"] == "direct" and h["phases"]["axioms"] == "success"


def test_base_is_upstream_merge_base_not_stale_fork_main(env):
    run("verify-lazy.sh", env, CACHE_SOURCE="direct")
    fork_main = git(env["checkout"], "rev-parse", "origin/main")
    assert fork_main != env["upstream_main"]
    assert verify_json(env)["harness"]["base"] == env["upstream_main"]


def test_toolchain_installed_before_verify(env):
    run("verify-lazy.sh", env, CACHE_SOURCE="direct")
    c = calls(env)
    assert c.index("elan toolchain install leanprover/lean4:v4.37.0") < next(
        i for i, x in enumerate(c) if x.startswith("tauceti "))


def test_installed_toolchain_is_not_reinstalled(env):
    r = run("verify-lazy.sh", env, CACHE_SOURCE="direct", ELAN_LIST="leanprover/lean4:v4.37.0")
    assert r.returncode == 0, r.stderr
    assert not any(c.startswith("elan toolchain install") for c in calls(env))


def test_missing_mathlib_fetched_in_direct_mode(env):
    run("verify-lazy.sh", env, CACHE_SOURCE="direct")
    assert "lake exe cache get" in calls(env)
    (env["checkout"] / ".lake/packages/mathlib/.lake/build").mkdir(parents=True)
    env["log"].unlink()
    run("verify-lazy.sh", env, CACHE_SOURCE="direct")
    assert "lake exe cache get" not in calls(env)


@pytest.fixture
def probe_env(env, tmp_path):
    """A Mathlib build present, a cache service answering on localhost, tauceti with the flags."""
    import http.server
    import threading
    (env["checkout"] / ".lake/packages/mathlib/.lake/build").mkdir(parents=True)
    site = tmp_path / "site/artifacts/TauCetiProject/TauCeti"
    site.mkdir(parents=True)
    (site / "04bdf865d8b37d3d.art").write_bytes(b"x")
    handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=str(tmp_path / "site"), **k)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    env["mirror_dir"] = tmp_path / "site"
    yield env
    srv.shutdown()


def test_selftest_is_a_probe_not_a_verification(probe_env):
    r = run("verify-lazy.sh", probe_env, "--selftest", CACHE_SOURCE="mirror", MIRROR_DIR=probe_env["mirror_dir"],
            TAUCETI_HELP="--lazy-build --base --json")
    assert r.returncode == 0, r.stderr
    tauceti = [c for c in calls(probe_env) if c.startswith("tauceti ")]
    assert tauceti == ["tauceti verify --help"]  # never a full `tauceti verify` run
    h = verify_json(probe_env)["harness"]
    assert h["outcome"] == "verified" and h["base"] == git(probe_env["checkout"], "rev-parse", "HEAD")


def test_selftest_catches_a_missing_flag(probe_env):
    r = run("verify-lazy.sh", probe_env, "--selftest", CACHE_SOURCE="mirror", MIRROR_DIR=probe_env["mirror_dir"],
            TAUCETI_HELP="--base --json")
    assert r.returncode == 2 and "--lazy-build" in r.stderr


def test_selftest_catches_missing_mathlib(env, tmp_path):
    (tmp_path / "m").mkdir()
    r = run("verify-lazy.sh", env, "--selftest", CACHE_SOURCE="mirror", MIRROR_DIR=tmp_path / "m",
            TAUCETI_HELP="--lazy-build --base --json", LAKE_EXIT=1)
    assert r.returncode == 2


def test_candidate_failure_exits_1(env):
    bad = {"status": "failure", "phases": {"build": {"status": "success"}, "axioms": {"status": "failure"}}}
    r = run("verify-lazy.sh", env, CACHE_SOURCE="direct", TAUCETI_RESULT=json.dumps(bad), TAUCETI_EXIT=1)
    assert r.returncode == 1
    assert verify_json(env)["harness"]["outcome"] == "candidate-failed"


@pytest.mark.parametrize("result", ["", "not json", "[]", '{"status": "incomplete"}'])
def test_no_usable_result_is_broken_not_a_failure(env, result):
    r = run("verify-lazy.sh", env, CACHE_SOURCE="direct", TAUCETI_RESULT=result, TAUCETI_EXIT=3)
    assert r.returncode == 2


def test_timeout_is_broken(env):
    r = run("verify-lazy.sh", env, CACHE_SOURCE="direct", VERIFY_TIMEOUT=1, TAUCETI_SLEEP=5)
    assert r.returncode == 2 and "timed out" in r.stderr
    assert verify_json(env)["status"] == "broken"


def test_missing_tauceti_is_broken(env):
    (env["stubs"] / "tauceti").unlink()
    r = run("verify-lazy.sh", env, CACHE_SOURCE="direct")
    assert r.returncode == 2 and "tauceti is not installed" in r.stderr


def test_auto_picks_direct_when_cache_host_answers(env, served, tmp_path):
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "x.art").write_bytes(b"x")
    r = run("verify-lazy.sh", env, CACHE_PROBE_URL=served(probe) + "/x.art")
    assert r.returncode == 0
    assert verify_json(env)["harness"]["cache_source"] == "direct"


def test_auto_falls_back_to_mirror_and_needs_mirror_dir(env):
    r = run("verify-lazy.sh", env)  # probe URL is a closed port
    assert r.returncode == 2 and "MIRROR_DIR" in r.stderr


def test_mirror_mode_serves_folder_on_localhost_and_stops_server(env):
    mirror = env["tmp"] / "mirror"
    art = mirror / "artifacts/TauCetiProject/TauCeti"
    art.mkdir(parents=True)
    (art / "abc.art").write_bytes(b"ARTIFACT")
    r = run("verify-lazy.sh", env, CACHE_SOURCE="mirror", MIRROR_DIR=mirror,
            FETCH_FROM_SERVICE="TauCetiProject/TauCeti/abc.art")
    assert r.returncode == 0, r.stderr
    assert (env["stubs"] / "fetched").read_bytes() == b"ARTIFACT"  # Lake's service URL works
    toml = (env["stubs"] / "lake.toml.seen").read_text()
    assert "http://127.0.0.1:" in toml and "file://" not in toml
    port = int(toml.split("127.0.0.1:")[1].split("/")[0])
    time.sleep(0.3)
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) != 0  # server stopped after the run


def test_prepare_mark_is_waited_for(env):
    mark = env["tmp"] / "prepare.done"
    r = run("verify-lazy.sh", env, CACHE_SOURCE="direct", PREPARE_MARK=mark, PREPARE_WAIT=1)
    assert r.returncode == 2 and "prepare.sh did not finish" in r.stderr
    mark.touch()
    assert run("verify-lazy.sh", env, CACHE_SOURCE="direct", PREPARE_MARK=mark).returncode == 0


# ---- prepare.sh --------------------------------------------------------------------------


def prepare_json(env):
    return json.loads((env["out"] / "prepare.json").read_text())


def test_prepare_with_everything_present(env, served, tmp_path):
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "x.art").write_bytes(b"x")
    mark = tmp_path / "done"
    r = run("prepare.sh", env, "--mark", str(mark), CACHE_PROBE_URL=served(probe) + "/x.art", ELAN_LIST="v4.37.0")
    assert r.returncode == 0, r.stderr
    p = prepare_json(env)
    assert p["elan"] == p["uv"] == p["tauceti"] == "present"
    assert p["toolchain"] == "cached" and p["cache_source"] == "direct" and p["mathlib"] == "unpacked"
    assert mark.exists() and "lake exe cache get" in calls(env)


def test_prepare_installs_missing_toolchain(env):
    run("prepare.sh", env)
    assert prepare_json(env)["toolchain"] == "installed"
    assert "elan toolchain install leanprover/lean4:v4.37.0" in calls(env)


def test_prepare_without_any_cache_skips_mathlib(env):
    run("prepare.sh", env, ELAN_LIST="v4.37.0")
    p = prepare_json(env)
    assert p["cache_source"] == "none" and p["mathlib"] == "skipped"
    assert "lake exe cache get" not in calls(env)


def test_prepare_marks_done_even_when_steps_fail(env, tmp_path):
    mark = tmp_path / "done"
    r = run("prepare.sh", env, "--mark", str(mark), ELAN_LIST="v4.37.0", LAKE_EXIT=1,
            CACHE_PROBE_URL=closed_port_url(), MIRROR_URL="http://127.0.0.1:9/none")
    assert r.returncode == 0 and mark.exists()
    p = prepare_json(env)
    assert p["cache_source"] == "mirror" and p["mirror"] == "failed"


# ---- mirror-fetch.py ---------------------------------------------------------------------


spec2 = importlib.util.spec_from_file_location("mirror_build", BIN / "mirror-build.py")
mirror_build = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(mirror_build)

FILES = {"artifacts/TauCetiProject/TauCeti/aaa.art": b"A",
         "revisions/TauCetiProject/TauCeti/tc/leanprover--lean4---v4.37.0/r.jsonl": b'"2026"\n["i","aaa.ltar"]\n',
         "mathlib/m1.ltar": b"M"}


def make_release(root: Path, files: dict = FILES, bundle_bytes: int = 1500 * 2**20):
    """Build a release with mirror-build.py's own packer."""
    src = root.parent / (root.name + "-src")
    items = []
    for layout, data in files.items():
        p = src / layout.replace("/", "__")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        items.append((p, layout))
    return mirror_build.pack(items, root, "r", "leanprover/lean4:v4.37.0", bundle_bytes)


def test_mirror_rebuilds_layout(tmp_path, served):
    make_release(tmp_path / "rel")
    into, ml = tmp_path / "into", tmp_path / "mathlib"
    res = mirror_fetch.run(served(tmp_path / "rel"), into, ml)
    assert res["fetched"] == 3 and res["failed"] == 0
    for path, data in FILES.items():
        dest = ml / "m1.ltar" if path.startswith("mathlib/") else into / path
        assert dest.read_bytes() == data
    again = mirror_fetch.run(served(tmp_path / "rel"), into, ml)
    assert again["present"] == 3 and again["fetched"] == 0


def test_mirror_without_mathlib_dir_skips_mathlib(tmp_path, served):
    make_release(tmp_path / "rel")
    res = mirror_fetch.run(served(tmp_path / "rel"), tmp_path / "into", None)
    assert res["fetched"] == 2 and not (tmp_path / "into" / "mathlib").exists()


def test_mirror_rejects_tampered_bundle(tmp_path, served):
    make_release(tmp_path / "rel")
    b = tmp_path / "rel" / "bundle-000.tar"
    b.write_bytes(b.read_bytes()[:-10] + b"x" * 10)
    res = mirror_fetch.run(served(tmp_path / "rel"), tmp_path / "into", None)
    assert res["failed"] == 1 and "bundle-000.tar: SHA-256 mismatch" in res["failures"][0]
    assert not (tmp_path / "into" / "artifacts").exists()


def test_mirror_rejects_tampered_file_inside_valid_bundle(tmp_path, served):
    m = make_release(tmp_path / "rel")
    m["files"][1]["sha256"] = "0" * 64  # the manifest disagrees with the file
    (tmp_path / "rel" / "manifest.json").write_text(json.dumps(m))
    res = mirror_fetch.run(served(tmp_path / "rel"), tmp_path / "into", None)
    assert res["failed"] == 1 and "SHA-256 mismatch" in res["failures"][0]


def test_mirror_ignores_unlisted_tar_members(tmp_path, served):
    import io
    import tarfile
    rel = tmp_path / "rel"
    m = make_release(rel)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:  # a bundle smuggling an extra path
        for name, data in [("artifacts/TauCetiProject/TauCeti/aaa.art", b"A"), ("../../evil", b"x")]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    (rel / "bundle-000.tar").write_bytes(buf.getvalue())
    m["bundles"][0]["sha256"] = hashlib.sha256(buf.getvalue()).hexdigest()
    m["files"] = [m["files"][1]] if m["files"][1]["path"].startswith("artifacts") else [m["files"][0]]
    (rel / "manifest.json").write_text(json.dumps(m))
    res = mirror_fetch.run(served(rel), tmp_path / "into", None)
    assert res["failed"] == 0 and res["fetched"] == 1
    assert not (tmp_path / "evil").exists() and not (tmp_path.parent / "evil").exists()


def test_pack_splits_into_bundles(tmp_path, served):
    files = {f"artifacts/TauCetiProject/TauCeti/{i:03d}.art": bytes([i]) * 600 for i in range(10)}
    m = make_release(tmp_path / "rel", files, bundle_bytes=2000)  # three files per bundle
    assert len(m["bundles"]) == 4 and {f["bundle"] for f in m["files"]} == {b["asset"] for b in m["bundles"]}
    res = mirror_fetch.run(served(tmp_path / "rel"), tmp_path / "into", None)
    assert res["fetched"] == 10


def test_pack_refuses_more_than_github_allows(tmp_path):
    files = {f"artifacts/TauCetiProject/TauCeti/{i:04d}.art": b"xx" for i in range(1000)}
    with pytest.raises(ValueError, match="1000-file release limit"):
        make_release(tmp_path / "rel", files, bundle_bytes=2)


@pytest.mark.parametrize("path", ["../escape.art", "/etc/passwd", "artifacts/../../x", "other/x.art",
                                  "artifacts\\..\\x", "artifacts"])
def test_mirror_refuses_unsafe_paths(path):
    with pytest.raises(mirror_fetch.ManifestError):
        mirror_fetch.safe_relpath(path)


@pytest.mark.parametrize("name", ["../x", "a/b", ".hidden", ""])
def test_mirror_refuses_unsafe_names(name):
    with pytest.raises(mirror_fetch.ManifestError):
        mirror_fetch.safe_name(name)


def test_mirror_bad_manifest_exit_2(tmp_path, served):
    rel = tmp_path / "rel"
    rel.mkdir()
    (rel / "manifest.json").write_text(json.dumps({"version": 1, "files": []}))
    r = subprocess.run(["python3", str(BIN / "mirror-fetch.py"), "--base", served(rel), "--into", str(tmp_path / "i")],
                       capture_output=True, text=True)
    assert r.returncode == 2 and "version" in r.stderr
    r = subprocess.run(["python3", str(BIN / "mirror-fetch.py"), "--base", closed_port_url(), "--into", str(tmp_path / "i")],
                       capture_output=True, text=True)
    assert r.returncode == 2


def test_mirror_then_verify_end_to_end(env, served, tmp_path):
    """prepare.sh fetches the mirror; verify-lazy.sh serves it; the stand-in Lake fetch succeeds."""
    make_release(tmp_path / "rel")
    r = run("prepare.sh", env, ELAN_LIST="v4.37.0", MIRROR_URL=served(tmp_path / "rel"))
    assert prepare_json(env)["mirror"] == "ok", r.stderr
    r = run("verify-lazy.sh", env, MIRROR_DIR=env["out"] / "mirror",
            FETCH_FROM_SERVICE="TauCetiProject/TauCeti/aaa.art")
    assert r.returncode == 0, r.stderr
    assert verify_json(env)["harness"]["cache_source"] == "mirror"
    assert (env["stubs"] / "fetched").read_bytes() == b"A"
