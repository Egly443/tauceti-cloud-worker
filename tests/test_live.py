"""Anonymous live reads. Run with: pytest -m live. GitHub refuses writes without a token."""
import os

import pytest

import preflight
from ghrest import GitHub, scrub_credentials

pytestmark = pytest.mark.live


def test_live_preflight_is_anonymous_and_decides():
    scrub_credentials()
    assert not any(os.environ.get(v) for v in ("GH_TOKEN", "GITHUB_TOKEN"))
    gh = GitHub(mode="live")
    d = preflight.decide(preflight.load_config(), gh, "live")
    assert d.job in ("rebase", "fix-ci", "fix", "author", "nothing")
    assert gh.requests_made <= 20


def test_live_real_lake_reads_mirror_layout_over_localhost(tmp_path):
    """Real Lake, one real TauCeti artifact: a 127.0.0.1 server works where file:// fails."""
    import shutil
    import subprocess
    import urllib.request
    from test_stage4 import Server

    clone = os.path.expanduser("~/Projects/tauceti")
    if not shutil.which("lake") or not os.path.isdir(clone):
        pytest.skip("needs lake and a TauCeti clone")
    h = "04bdf865d8b37d3d"
    mirror = tmp_path / "mirror" / "artifacts/TauCetiProject/TauCeti"
    mirror.mkdir(parents=True)
    req = urllib.request.Request(f"https://cache.taucetiproject.org/artifacts/TauCetiProject/TauCeti/{h}.art",
                                 headers={"User-Agent": "tauceti-cloud-worker"})
    (mirror / f"{h}.art").write_bytes(urllib.request.urlopen(req, timeout=60).read())
    (tmp_path / "map.jsonl").write_text(f'"2026-03-17"\n["3c3a725538bd76d6","{h}.ltar"]\n')
    server = Server(tmp_path / "mirror")
    try:
        results = {}
        for kind, base in (("file", f"file://{tmp_path / 'mirror'}"), ("http", server.url)):
            cache = tmp_path / f"cache-{kind}"
            (tmp_path / f"{kind}.toml").write_text(
                f'[[cache.service]]\nname = "m"\nkind = "s3"\nartifactEndpoint = "{base}/artifacts"\n'
                f'revisionEndpoint = "{base}/revisions"\n')
            env = dict(os.environ, LAKE_CONFIG=str(tmp_path / f"{kind}.toml"), LAKE_CACHE_DIR=str(cache))
            subprocess.run(["lake", "cache", "get", str(tmp_path / "map.jsonl"), "--service=m",
                            "--scope=TauCetiProject/TauCeti"], cwd=clone, env=env, capture_output=True, timeout=300)
            results[kind] = (cache / "artifacts" / f"{h}.ltar").exists()
    finally:
        server.close()
    assert results == {"file": False, "http": True}
