#!/usr/bin/env python3
"""Fetch the closure-only cache mirror (PROPOSAL §4.1) into a local folder.

The mirror is a GitHub release of flat-named files plus `manifest.json`. GitHub release files
can't contain slashes, so Lake can't read the release as a cache service directly. This script
downloads the files and rebuilds the layout of cache.taucetiproject.org under --into:

    artifacts/TauCetiProject/TauCeti/<hash>.art
    revisions/TauCetiProject/TauCeti/tc/<toolchain>/<rev>.jsonl

verify-lazy.sh then serves that folder on 127.0.0.1 and points Lake's `tauceti-public` service at
it. (Lake rejects file:// URLs: curl reports status 0 for them.) Lake checks every downloaded
artifact's content hash itself; this script also checks each file's SHA-256 against the manifest.

Mathlib's own cache files (manifest "mathlib" entries) go to --mathlib (normally ~/.cache/mathlib),
where `lake exe cache get` finds them without downloading.

manifest.json:
    {"version": 1, "rev": "<sha>", "toolchain": "leanprover/lean4:v4.37.0",
     "files":   [{"asset": "<flat name>", "path": "artifacts/...", "sha256": "...", "size": N}, ...],
     "mathlib": [{"asset": "<flat name>", "name": "<file>.ltar", "sha256": "...", "size": N}, ...]}

Exit codes: 0 all files present and checked; 1 some files failed; 2 manifest unusable.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

USER_AGENT = "tauceti-cloud-worker"
TIMEOUT = 120


class ManifestError(ValueError):
    pass


def safe_relpath(path: str, allowed_tops: tuple[str, ...]) -> PurePosixPath:
    """A manifest path, refused if it could escape the target folder."""
    p = PurePosixPath(path)
    if p.is_absolute() or not p.parts or any(part in ("", ".", "..") for part in p.parts) \
            or "\\" in path or p.parts[0] not in allowed_tops:
        raise ManifestError(f"unsafe path in manifest: {path!r}")
    return p


def safe_name(name: str) -> str:
    if not name or "/" in name or "\\" in name or name in (".", "..") or name.startswith("."):
        raise ManifestError(f"unsafe file name in manifest: {name!r}")
    return name


def load_manifest(data: bytes) -> dict:
    try:
        m = json.loads(data)
    except json.JSONDecodeError as e:
        raise ManifestError(f"manifest is not JSON: {e}") from e
    if not isinstance(m, dict) or m.get("version") != 1:
        raise ManifestError("manifest version must be 1")
    for key in ("files", "mathlib"):
        m.setdefault(key, [])
        for entry in m[key]:
            if not {"asset", "sha256"} <= set(entry):
                raise ManifestError(f"{key} entry missing asset or sha256: {entry}")
            safe_name(entry["asset"])
            if key == "files":
                safe_relpath(entry.get("path", ""), ("artifacts", "revisions"))
            else:
                safe_name(entry.get("name", ""))
    return m


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read()


def fetch_one(base: str, asset: str, dest: Path, sha256: str, fetch=get) -> str:
    """Returns 'present', 'fetched', or raises."""
    if dest.exists() and sha256_of(dest) == sha256:
        return "present"
    data = fetch(f"{base.rstrip('/')}/{asset}")
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError(f"{asset}: SHA-256 mismatch")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    return "fetched"


def run(base: str, into: Path, mathlib_dir: Path | None, jobs: int = 8, fetch=get) -> dict:
    manifest = load_manifest(fetch(f"{base.rstrip('/')}/manifest.json"))
    work = [(e, into / safe_relpath(e["path"], ("artifacts", "revisions"))) for e in manifest["files"]]
    if mathlib_dir is not None:
        work += [(e, mathlib_dir / safe_name(e["name"])) for e in manifest["mathlib"]]
    counts = {"present": 0, "fetched": 0, "failed": 0}
    failures = []

    def task(item):
        entry, dest = item
        try:
            return fetch_one(base, entry["asset"], dest, entry["sha256"], fetch)
        except Exception as e:  # noqa: BLE001 - reported per file
            failures.append(f"{entry['asset']}: {e}")
            return "failed"

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for result in pool.map(task, work):
            counts[result] += 1
    return {"rev": manifest.get("rev"), "toolchain": manifest.get("toolchain"), **counts,
            "failures": sorted(failures)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", required=True, help="release download URL, e.g. https://github.com/O/R/releases/download/TAG")
    ap.add_argument("--into", type=Path, required=True, help="folder to rebuild the cache layout in")
    ap.add_argument("--mathlib", type=Path, help="also fetch Mathlib's cache files into this folder")
    ap.add_argument("--jobs", type=int, default=8)
    args = ap.parse_args(argv)
    try:
        result = run(args.base, args.into, args.mathlib, args.jobs)
    except ManifestError as e:
        print(f"mirror-fetch: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"mirror-fetch: cannot read the manifest: {e}", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
