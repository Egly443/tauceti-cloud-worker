"""Stage 7: mirror builder, workflows, bootstrap, summary, setup script, README."""

import importlib.util
import json
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

import bootstrap
import summary
from conftest import ROOT

spec = importlib.util.spec_from_file_location("mirror_build", ROOT / "bin" / "mirror-build.py")
mb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mb)


# ---- import closure ----------------------------------------------------------------------


HEADER = """/-
Copyright (c) 2026. Released under Apache 2.0 license.
section this word inside the copyright comment must not end the header
-/
module

public import TauCeti.Combinatorics.Ramsey.MPCSet
public import TauCeti.Combinatorics.VanDerWaerden
import Mathlib.Algebra.BigOperators.Fin  -- a trailing comment
meta import Mathlib.Tactic.Linarith

/-! # Module doc
import Mathlib.NotAnImport.InDoc
-/

namespace TauCeti
-- import Mathlib.NotAnImport.Comment
theorem x : True := trivial
"""


def test_imports_of_reads_only_the_header():
    assert mb.imports_of(HEADER) == ["TauCeti.Combinatorics.Ramsey.MPCSet", "TauCeti.Combinatorics.VanDerWaerden",
                                     "Mathlib.Algebra.BigOperators.Fin", "Mathlib.Tactic.Linarith"]


@pytest.fixture
def tree(tmp_path):
    files = {
        "TauCeti/Combinatorics/Ramsey/Deuber.lean": "module\npublic import TauCeti.Combinatorics.Ramsey.MPCSet\n"
                                                    "import Mathlib.Order.Basic\n",
        "TauCeti/Combinatorics/Ramsey/MPCSet.lean": "module\npublic import TauCeti.Util.Fin\nimport Mathlib.Data.Int.Basic\n",
        "TauCeti/Util/Fin.lean": "module\nimport Mathlib.Data.Fin.Basic\n",
        "TauCeti/Unrelated.lean": "module\nimport Mathlib.Topology.Basic\n",
    }
    for p, text in files.items():
        (tmp_path / p).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / p).write_text(text)
    return tmp_path


def test_closure_follows_tauceti_imports_and_collects_mathlib(tree):
    mods = mb.area_modules(tree, ["TauCeti/Combinatorics/Ramsey"])
    assert mods == ["TauCeti.Combinatorics.Ramsey.Deuber", "TauCeti.Combinatorics.Ramsey.MPCSet"]
    seen, mathlib = mb.closure(tree, mods)
    assert "TauCeti.Util.Fin" in seen and "TauCeti.Unrelated" not in seen
    assert mathlib == {"Mathlib.Order.Basic", "Mathlib.Data.Int.Basic", "Mathlib.Data.Fin.Basic"}
    assert mb.mathlib_roots(tree, ["TauCeti/Combinatorics/Ramsey"]) == [
        "Mathlib/Data/Fin/Basic.lean", "Mathlib/Data/Int/Basic.lean", "Mathlib/Order/Basic.lean"]


def test_closure_tolerates_cycles_and_missing_files(tree):
    (tree / "TauCeti/Util/Fin.lean").write_text("module\nimport TauCeti.Combinatorics.Ramsey.MPCSet\nimport TauCeti.Gone\n")
    seen, _ = mb.closure(tree, ["TauCeti.Combinatorics.Ramsey.MPCSet"])
    assert seen == {"TauCeti.Combinatorics.Ramsey.MPCSet", "TauCeti.Util.Fin", "TauCeti.Gone"}


def test_mangle_matches_lake():
    assert mb.mangle("leanprover/lean4:v4.37.0") == "leanprover--lean4---v4.37.0"
    assert mb.mangle("v4.37.0") == "leanprover--lean4---v4.37.0"


def test_sources_layout_matches_cache_taucetiproject_org(tmp_path):
    (tmp_path / "lake/artifacts").mkdir(parents=True)
    (tmp_path / "lake/artifacts/04bdf865d8b37d3d.ltar").write_bytes(b"a")
    (tmp_path / "ml").mkdir()
    (tmp_path / "ml/123.ltar").write_bytes(b"m")
    (tmp_path / "map.jsonl").write_text('"x"\n')
    got = [layout for _, layout in mb.sources(tmp_path / "lake", tmp_path / "ml", tmp_path / "map.jsonl",
                                               "abc", "leanprover/lean4:v4.37.0")]
    assert got == ["revisions/TauCetiProject/TauCeti/tc/leanprover--lean4---v4.37.0/abc.jsonl",
                   "artifacts/TauCetiProject/TauCeti/04bdf865d8b37d3d.art",  # Lake's s3ArtifactUrl form
                   "mathlib/123.ltar"]


def test_pack_is_reproducible(tmp_path):
    src = tmp_path / "a.ltar"
    src.write_bytes(b"same")
    a = mb.pack([(src, "artifacts/TauCetiProject/TauCeti/a.art")], tmp_path / "one", "r", "t")
    b = mb.pack([(src, "artifacts/TauCetiProject/TauCeti/a.art")], tmp_path / "two", "r", "t")
    assert a["bundles"][0]["sha256"] == b["bundles"][0]["sha256"]  # no timestamps or owners leak in


# ---- workflows ---------------------------------------------------------------------------


def workflow(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())


@pytest.mark.parametrize("name", ["mirror.yml", "publish.yml"])
def test_workflow_parses_and_has_minimal_permissions(name):
    wf = workflow(name)
    assert wf["permissions"] == {"contents": "write"}
    assert "pull_request_target" not in wf[True] and "pull_request" not in wf[True]  # `on:` parses as True
    text = (ROOT / ".github/workflows" / name).read_text()
    assert not re.search(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_", text)  # no literal tokens


@pytest.mark.parametrize("name", ["mirror.yml", "publish.yml"])
def test_workflow_env_uses_only_contexts_github_allows_there(name):
    """GitHub rejects the whole file if workflow- or job-level env uses runner, steps or matrix."""
    wf = workflow(name)
    envs = [wf.get("env", {})] + [job.get("env", {}) for job in wf["jobs"].values()]
    for env in envs:
        for value in env.values():
            assert not re.search(r"\$\{\{\s*(runner|steps|job)\.", str(value)), value


@pytest.mark.parametrize("name", ["mirror.yml", "publish.yml"])
def test_workflow_scripts_exist(name):
    text = (ROOT / ".github/workflows" / name).read_text()
    for ref in set(re.findall(r"(?<![\w./$-])bin/[A-Za-z0-9_.-]+", text)):
        assert (ROOT / ref).exists(), ref


def test_mirror_publishes_latest_release_and_prunes():
    text = (ROOT / ".github/workflows/mirror.yml").read_text()
    assert "--latest" in text and "releases/latest/download" in text
    assert "mirror-build.py roots" in text and "mirror-build.py modules" in text and "mirror-build.py pack" in text
    assert "Built TauCeti" in text  # warns when the closure was compiled, not downloaded


def test_publish_workflow_runs_trusted_scripts_only():
    wf = workflow("publish.yml")
    steps = wf["jobs"]["publish"]["steps"]
    harness = next(s for s in steps if s.get("with", {}).get("path") == "harness")
    assert harness["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    run = next(s for s in steps if "run" in s)
    assert "harness/bin/verify-lazy.sh" in run["run"] and "bin/publish.py" in run["run"]
    assert "runs/bin" not in run["run"]  # never executes anything from the runs branch
    assert "claude/*" in run["run"]  # refuses other branch names
    assert run["env"]["GH_TOKEN"] == "${{ secrets.TAUCETI_PR_TOKEN }}"


# ---- summary -----------------------------------------------------------------------------


def rec(outcome, **phases):
    return {"started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "outcome": outcome,
            "phases_s": phases}


def test_percentile_nearest_rank():
    assert summary.percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 50) == 5
    assert summary.percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 90) == 9
    assert summary.percentile([42], 90) == 42


def test_summary_counts_and_times():
    records = [rec("pr-opened", agent=1800, agent_compiles=360, verify=200) | {"pr": 61600},
               rec("nothing-to-do", preflight=9), rec("failed", verify=50) | {"failed_phase": "verify"},
               {"started_at": "2020-01-01T00:00:00Z", "outcome": "pr-opened", "phases_s": {}}]
    s = summary.summarise(records, datetime(2026, 1, 1, tzinfo=timezone.utc))
    assert s["runs"] == 3  # the 2020 record is outside the window
    assert s["outcomes"]["pr-opened"] == 1 and s["outcomes"]["failed"] == 1
    assert s["phases"]["verify"]["n"] == 2 and s["failed_at"] == {"verify": 1}
    assert s["compile_share_of_agent"] == 0.2 and s["prs_opened"] == [61600]
    assert "Share of agent time spent compiling: 20%" in summary.render(s)


def test_summary_skips_damaged_lines():
    assert len(summary.load(['{"outcome": "fixed"}', "{broken", ""])) == 1


def test_summary_reads_runs_folder(tmp_path, capsys):
    (tmp_path / "runs").mkdir()
    (tmp_path / "runs/2026-12.jsonl").write_text(json.dumps(rec("fixed", publish=20)) + "\n")
    summary.main(["--dir", str(tmp_path), "--json"])
    assert json.loads(capsys.readouterr().out)["outcomes"]["fixed"] == 1


# ---- bootstrap ---------------------------------------------------------------------------


@pytest.fixture
def harness_copy(tmp_path):
    root = tmp_path / "harness"
    shutil.copytree(ROOT, root, ignore=shutil.ignore_patterns(".venv", ".git", "work", "__pycache__", ".pytest_cache"))
    return root


def test_bootstrap_dry_run_changes_nothing(harness_copy, monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError(f"ran a command in a dry run: {a}")
    monkeypatch.setattr(subprocess, "run", boom)
    before = (harness_copy / "config.toml").read_text()
    assert bootstrap.main(["--root", str(harness_copy)]) == 0
    out = capsys.readouterr().out
    assert out.count("would run:") == 6 and "Dry run: nothing was changed" in out
    assert (harness_copy / "config.toml").read_text() == before
    assert not (harness_copy / "work").exists()


def test_set_config_replaces_or_appends(harness_copy):
    assert bootstrap.set_config(harness_copy, "record_runs", True)
    assert re.search(r"^record_runs = true$", (harness_copy / "config.toml").read_text(), re.M)
    assert not bootstrap.set_config(harness_copy, "record_runs", True)  # already so
    assert bootstrap.set_config(harness_copy, "brand_new", "x")
    assert (harness_copy / "config.toml").read_text().endswith('brand_new = "x"\n')


def test_task_spec_names_all_repositories_and_never_forces_live(harness_copy):
    from preflight import load_config
    spec_ = bootstrap.task_spec(load_config(harness_copy / "config.toml"), harness_copy)
    assert len(spec_["repositories"]) == 5 and spec_["cron"] == bootstrap.CRON
    assert "--live`" not in spec_["prompt"].replace("Never add --live", "")


def stub(dirpath, name, body):
    p = dirpath / name
    p.write_text(f"#!/usr/bin/env bash\necho \"{name} $*\" >> \"$STUB_LOG\"\n{body}\n")
    p.chmod(0o755)


def test_bootstrap_live_with_stand_in_gh(harness_copy, tmp_path, monkeypatch):
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "gh.log"
    # gh: logged in as the operator; fork exists; harness repo and releases don't yet.
    stub(stubs, "gh", 'case "$1 $2" in "api user") echo Egly443;; "repo view") [ "$3" = Egly443/tauceti ];; '
                      '"release view") exit 1;; *) exit 0;; esac')
    monkeypatch.setenv("PATH", f"{stubs}:/usr/bin:/bin")
    monkeypatch.setenv("STUB_LOG", str(log))
    subprocess.run(["git", "init", "-q", "-b", "main", str(harness_copy)], check=True)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    for cmd in (["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"],
                ["remote", "add", "origin", str(origin)]):
        subprocess.run(["git", "-C", str(harness_copy), *cmd], check=True, capture_output=True)
    runs = tmp_path / "runs.git"
    subprocess.run(["git", "init", "-q", "--bare", str(runs)], check=True)
    assert bootstrap.main(["--root", str(harness_copy), "--live", "--runs-remote", str(runs)]) == 0
    calls = log.read_text()
    assert "gh repo create Egly443/tauceti-cloud-worker --private" in calls
    assert "gh workflow run mirror.yml -R Egly443/tauceti-cloud-worker" in calls
    text = (harness_copy / "config.toml").read_text()
    assert 'mirror_url = "https://github.com/Egly443/tauceti-cloud-worker/releases/latest/download"' in text
    assert re.search(r"^record_runs = true$", text, re.M) and re.search(r"^publish_live = false$", text, re.M)
    assert subprocess.run(["git", "-C", str(runs), "rev-parse", "runs"], capture_output=True).returncode == 0
    assert json.loads((harness_copy / "work/scheduled-task.json").read_text())["cron"] == bootstrap.CRON


def test_bootstrap_refuses_wrong_login(harness_copy, tmp_path, monkeypatch):
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    stub(stubs, "gh", 'echo someone-else')
    monkeypatch.setenv("PATH", f"{stubs}:/usr/bin:/bin")
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "log"))
    with pytest.raises(SystemExit, match="logged in as someone-else"):
        bootstrap.main(["--root", str(harness_copy), "--live"])


# ---- setup.sh and README -----------------------------------------------------------------


def test_setup_script_never_fails_the_environment_build(tmp_path):
    r = subprocess.run(["bash", "-n", str(ROOT / "setup.sh")])
    assert r.returncode == 0
    text = (ROOT / "setup.sh").read_text()
    assert "timeout 280" in text and text.rstrip().splitlines()[-1].startswith("exit 0")


def test_readme_lists_every_bin_file():
    readme = (ROOT / "README.md").read_text()
    for f in sorted((ROOT / "bin").iterdir()):
        if f.suffix in (".py", ".sh") and f.name != "__init__.py":
            assert f"bin/{f.name}" in readme, f.name
