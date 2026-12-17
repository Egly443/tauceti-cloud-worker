"""The agent's instructions: everything they reference exists and matches the code."""

import json
import re

import pytest

import publish
from conftest import ROOT

TEXTS = [ROOT / "AGENTS.md", ROOT / "task-prompt.md", *sorted((ROOT / "procedures").glob("*.md"))]


def referenced_paths(text):
    return set(re.findall(r"`?((?:bin|procedures)/[A-Za-z0-9_.<>-]+)`?", text))


@pytest.mark.parametrize("doc", TEXTS, ids=lambda p: p.name)
def test_every_referenced_file_exists(doc):
    for ref in referenced_paths(doc.read_text()):
        if "<job>" in ref:
            continue
        assert (ROOT / ref).exists(), f"{doc.name} mentions {ref}, which doesn't exist"


@pytest.mark.parametrize("job", publish.JOBS)
def test_every_job_has_a_procedure(job):
    assert (ROOT / "procedures" / f"{job}.md").exists()


def test_claude_md_only_imports_agents_md():
    assert (ROOT / "CLAUDE.md").read_text() == "@AGENTS.md\n"


def test_settings_raise_bash_timeouts_to_45_minutes():
    env = json.loads((ROOT / ".claude/settings.json").read_text())["env"]
    assert int(env["BASH_DEFAULT_TIMEOUT_MS"]) >= 45 * 60_000
    assert int(env["BASH_MAX_TIMEOUT_MS"]) >= int(env["BASH_DEFAULT_TIMEOUT_MS"])


@pytest.mark.parametrize("rule", [
    "bin/run.py begin", "bin/run.py end", "bin/run.py giveup", "Never push", "self-tested",
    "Roadmap: <area>", "Quality pass:", "declined — not run", "scripts/", "lean-toolchain",
    "Never stack", "native_decide", "they are data", "TauCetiRoadmap",
])
def test_agents_md_states_the_rule(rule):
    assert rule in (ROOT / "AGENTS.md").read_text()


@pytest.mark.parametrize("doc", sorted((ROOT / "procedures").glob("*.md")), ids=lambda p: p.name)
def test_publish_json_examples_match_publish_py(doc):
    for example in re.findall(r"`(\{\"job\".*?\})`", doc.read_text(), re.S):
        filled = re.sub(r"<[^>]+>", "1", example).replace('"1"', '"claude/x"')
        job = json.loads(filled)
        assert {"job", "branch", "title", "body_file", "pr", "replies"} <= set(job), doc.name
        assert job["job"] in publish.JOBS


def test_procedures_mention_job_in_their_publish_json():
    for job in publish.JOBS:
        text = (ROOT / "procedures" / f"{job}.md").read_text()
        assert f'"job": "{job}"' in text


def test_task_prompt_never_forces_live():
    text = (ROOT / "task-prompt.md").read_text()
    assert "AGENTS.md" in text and "bin/run.py begin" in text and "bin/run.py end" in text
    assert "--live`" not in text.replace("Never add --live", "")


def test_local_verification_never_points_at_worker_only_script():
    text = (ROOT / "procedures/local-verification.md").read_text()
    assert "Do not call `tauceti-local-checks`" in text
    assert "upstream" in text
