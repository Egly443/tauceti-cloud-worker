"""The harness's only GitHub client: REST, GET-only unless explicitly allowed to write.

Three modes:
  live     anonymous HTTPS requests to api.github.com (no token is ever sent)
  record   like live, and saves each response under tests/fixtures/
  replay   answers from tests/fixtures/ only; never touches the network

Writes (POST, PATCH, PUT, DELETE) raise WriteRefused unless the client was built with
allow_writes=True. In dry_run mode an allowed write is recorded in `planned` instead of sent.
Only an allowed, non-dry-run write in live mode sends a token (GH_TOKEN); reads never do.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
TOKEN_VARS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")


class WriteRefused(RuntimeError):
    """A write was attempted by a client that is not allowed to write."""


class FixtureMissing(LookupError):
    """Replay mode was asked for a response that was never recorded."""


def fixture_name(method: str, url: str) -> str:
    """A stable, readable file name for one request."""
    parsed = urllib.parse.urlsplit(url)
    query = urllib.parse.urlencode(sorted(urllib.parse.parse_qsl(parsed.query)))
    key = f"{method.upper()} {parsed.netloc}{parsed.path}?{query}"
    slug = re.sub(r"[^A-Za-z0-9]+", "_", f"{parsed.netloc}{parsed.path}").strip("_")[-80:]
    digest = hashlib.sha256(key.encode()).hexdigest()[:10]
    return f"{method.lower()}_{slug}_{digest}.json"


@dataclass
class GitHub:
    mode: str = "replay"
    allow_writes: bool = False
    dry_run: bool = True
    fixtures: Path = FIXTURES
    planned: list = field(default_factory=list)
    requests_made: int = 0

    def __post_init__(self):
        if self.mode not in ("live", "record", "replay"):
            raise ValueError(f"unknown mode {self.mode!r}")

    # ---- reads -------------------------------------------------------------------------

    def get(self, path: str, **params) -> object:
        """GET a REST path such as `/repos/o/r/pulls/1`; returns parsed JSON."""
        url = f"{API}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return json.loads(self._fetch("GET", url, accept="application/vnd.github+json"))

    def raw(self, repo: str, ref: str, path: str) -> str:
        """A file's text from raw.githubusercontent.com (not counted against the API limit)."""
        return self._fetch("GET", f"{RAW}/{repo}/{ref}/{path}", accept="text/plain")

    # ---- writes ------------------------------------------------------------------------

    def write(self, method: str, path: str, body: dict | None = None) -> object:
        method = method.upper()
        if method == "GET":
            raise ValueError("use get() for reads")
        if not self.allow_writes:
            raise WriteRefused(f"{method} {path}: this client is read-only")
        self.planned.append({"method": method, "path": path, "body": body})
        if self.dry_run:
            return {"dry_run": True}
        if self.mode != "live":
            raise WriteRefused(f"{method} {path}: writes are only sent in live mode")
        return json.loads(self._send(method, f"{API}{path}", body) or "null")

    def _send(self, method: str, url: str, body: dict | None) -> str:
        """The one place a token is used: an allowed, non-dry-run write in live mode."""
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if not token:
            raise WriteRefused(f"{method} {url}: no GH_TOKEN for a live write")
        request = urllib.request.Request(url, method=method, data=json.dumps(body or {}).encode(), headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "tauceti-cloud-worker",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read().decode()

    # ---- transport ---------------------------------------------------------------------

    def _fetch(self, method: str, url: str, accept: str) -> str:
        name = fixture_name(method, url)
        if self.mode == "replay":
            path = self.fixtures / name
            if not path.exists():
                raise FixtureMissing(f"{method} {url} (expected {path.name})")
            return json.loads(path.read_text())["body"]
        request = urllib.request.Request(url, method=method, headers={
            "Accept": accept,
            "User-Agent": "tauceti-cloud-worker",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        assert "Authorization" not in request.headers  # anonymous by construction
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode()
        self.requests_made += 1
        if self.mode == "record":
            self.fixtures.mkdir(parents=True, exist_ok=True)
            (self.fixtures / name).write_text(json.dumps({"url": url, "body": text}, indent=1))
        return text


def scrub_credentials() -> None:
    """Remove GitHub tokens from this process's environment (used by live runs and tests)."""
    for var in TOKEN_VARS:
        os.environ.pop(var, None)
