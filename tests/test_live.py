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
