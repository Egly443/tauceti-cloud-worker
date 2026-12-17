#!/usr/bin/env python3
"""Fetch the closure-only cache mirror (PROPOSAL §4.1) into a local folder.

The mirror is a GitHub release. GitHub allows at most 1,000 files per release, each under 2 GiB,
and no slashes in file names, so the cache files travel inside tar bundles (`bundle-000.tar`, …),
described by `manifest.json`. This script downloads the bundles and rebuilds the layout of
cache.taucetiproject.org under --into:

    artifacts/TauCetiProject/TauCeti/<hash>.art
    revisions/TauCetiProject/TauCeti/tc/<toolchain>/<rev>.jsonl

verify-lazy.sh then serves that folder on 127.0.0.1 as Lake's `tauceti-public` service (Lake
rejects file:// URLs). Lake checks each artifact's content hash itself; this script also checks
every bundle's and every file's SHA-256 against the manifest, extracts only the regular files the
manifest names, and refuses any path that could escape the target folder.

Mathlib's own cache files (layout `mathlib/<file>.ltar`) go to --mathlib (normally
~/.cache/mathlib), where `lake exe cache get` finds them without downloading.

manifest.json (version 2):
    {"version": 2, "rev": "<sha>", "toolchain": "leanprover/lean4:v4.37.0",
     "bundles": [{"asset": "bundle-000.tar", "sha256": "...", "size": N}, ...],
     "files":   [{"path": "artifacts/...", "bundle": "bundle-000.tar", "sha256": "...", "size": N}, ...]}

Exit codes: 0 all files present and checked; 1 some files failed; 2 manifest unusable.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
import tarfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

USER_AGENT = "tauceti-cloud-worker"
TIMEOUT = 600
TOPS = ("artifacts", "revisions", "mathlib")


class ManifestError(ValueError):
    pass


def safe_relpath(path: str, allowed_tops: tuple[str, ...] = TOPS) -> PurePosixPath:
    """A manifest path, refused if it could escape the target folder."""
    p = PurePosixPath(path)
    if p.is_absolute() or not p.parts or any(part in ("", ".", "..") for part in p.parts) \
            or "\\" in path or p.parts[0] not in allowed_tops or len(p.parts) < 2:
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
    if not isinstance(m, dict) or m.get("version") != 2:
        raise ManifestError("manifest version must be 2")
    bundles = {}
    for b in m.get("bundles", []):
        if not {"asset", "sha256"} <= set(b):
            raise ManifestError(f"bundle entry missing asset or sha256: {b}")
        bundles[safe_name(b["asset"])] = b
    for f in m.get("files", []):
        if not {"path", "bundle", "sha256"} <= set(f):
            raise ManifestError(f"file entry missing path, bundle or sha256: {f}")
        safe_relpath(f["path"])
        if f["bundle"] not in bundles:
            raise ManifestError(f"{f['path']}: unknown bundle {f['bundle']!r}")
    m["bundles"] = bundles
    m.setdefault("files", [])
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


def destination(path: str, into: Path, mathlib_dir: Path | None) -> Path | None:
    p = safe_relpath(path)
    if p.parts[0] == "mathlib":
        return None if mathlib_dir is None else mathlib_dir / safe_name(p.name)
    return into / p


def fetch_bundle(base: str, bundle: dict, entries: list[dict], into: Path, mathlib_dir: Path | None,
                 fetch=get) -> tuple[int, int, list[str]]:
    """Returns (present, fetched, failures) for one bundle's files."""
    wanted = {e["path"]: (e, destination(e["path"], into, mathlib_dir)) for e in entries}
    wanted = {k: v for k, v in wanted.items() if v[1] is not None}
    present = {k for k, (e, dest) in wanted.items() if dest.exists() and sha256_of(dest) == e["sha256"]}
    todo = {k: v for k, v in wanted.items() if k not in present}
    if not todo:
        return len(present), 0, []
    try:
        data = fetch(f"{base.rstrip('/')}/{bundle['asset']}")
    except OSError as e:
        return len(present), 0, [f"{bundle['asset']}: {e}"]
    if hashlib.sha256(data).hexdigest() != bundle["sha256"]:
        return len(present), 0, [f"{bundle['asset']}: SHA-256 mismatch"]
    fetched, failures = 0, []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        for member in tar.getmembers():
            if member.name not in todo:
                continue  # extract only what the manifest names
            entry, dest = todo.pop(member.name)
            if not member.isreg():
                failures.append(f"{member.name}: not a regular file")
                continue
            content = tar.extractfile(member).read()
            if hashlib.sha256(content).hexdigest() != entry["sha256"]:
                failures.append(f"{member.name}: SHA-256 mismatch")
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".part")
            tmp.write_bytes(content)
            os.replace(tmp, dest)
            fetched += 1
    failures += [f"{path}: missing from {bundle['asset']}" for path in todo]
    return len(present), fetched, failures


def run(base: str, into: Path, mathlib_dir: Path | None, jobs: int = 4, fetch=get) -> dict:
    manifest = load_manifest(fetch(f"{base.rstrip('/')}/manifest.json"))
    by_bundle: dict[str, list] = {}
    for f in manifest["files"]:
        by_bundle.setdefault(f["bundle"], []).append(f)
    counts = {"present": 0, "fetched": 0, "failed": 0}
    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        results = pool.map(lambda name: fetch_bundle(base, manifest["bundles"][name], by_bundle[name],
                                                     into, mathlib_dir, fetch), sorted(by_bundle))
        for present, fetched, fails in results:
            counts["present"] += present
            counts["fetched"] += fetched
            failures += fails
    counts["failed"] = len(failures)
    return {"rev": manifest.get("rev"), "toolchain": manifest.get("toolchain"), **counts,
            "failures": sorted(failures)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", required=True, help="release download URL, e.g. https://github.com/O/R/releases/download/TAG")
    ap.add_argument("--into", type=Path, required=True, help="folder to rebuild the cache layout in")
    ap.add_argument("--mathlib", type=Path, help="also put Mathlib's cache files in this folder")
    ap.add_argument("--jobs", type=int, default=4)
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
