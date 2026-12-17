#!/usr/bin/env python3
"""Build the closure-only cache mirror (PROPOSAL §4.1). Runs in mirror.yml on a GitHub runner.

Two subcommands, used in this order by the workflow:

  mirror-build.py roots --checkout TauCeti
      Print the Mathlib source files the area's import closure needs, for
      `lake exe cache get <files>` (which fetches those files and their own imports only).
      The closure is computed from import headers: start at every module under the area's
      `area_paths`, follow TauCeti imports, collect the Mathlib modules they import.

  mirror-build.py modules --checkout TauCeti
      Print the area's TauCeti modules, for `lake build`, which downloads the artifacts of
      their TauCeti dependencies from the cache service (and so collects the closure).

  mirror-build.py pack --lake-cache DIR --mathlib-cache DIR --revision-map FILE --rev SHA
                       --toolchain NAME --out DIR [--bundle-mb 1500]
      Pack the closure into release files: tar bundles of at most --bundle-mb (GitHub allows at
      most 1,000 files per release, each under 2 GiB) plus manifest.json (version 2, the format
      mirror-fetch.py reads). TauCeti artifacts come from DIR/artifacts/*.ltar, which is where
      Lake put the ones the area's build downloaded; Mathlib's from its cache folder.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

IMPORT_RE = re.compile(r"^\s*(?:public\s+|meta\s+|private\s+)*import\s+(?:all\s+)?([A-Za-z0-9_.«»']+)", re.M)
HEADER_END = re.compile(r"^\s*(?:namespace|section|open|universe|variable|theorem|lemma|def|@\[|set_option|noncomputable|instance|abbrev|structure|class)\b", re.M)
MAX_ASSETS = 1000


# ---- import closure ----------------------------------------------------------------------


def imports_of(text: str) -> list[str]:
    """Modules imported in a Lean file's header (before the first command)."""
    text = re.sub(r"/-.*?-/", "", text, flags=re.S)  # block comments and docstrings
    text = re.sub(r"--[^\n]*", "", text)
    m = HEADER_END.search(text)
    return IMPORT_RE.findall(text[:m.start()] if m else text)


def module_of(checkout: Path, path: Path) -> str:
    return ".".join(path.relative_to(checkout).with_suffix("").parts)


def area_modules(checkout: Path, area_paths: list[str]) -> list[str]:
    mods = set()
    for spec in area_paths:
        p = checkout / spec
        files = [p] if p.is_file() else sorted(p.rglob("*.lean")) if p.is_dir() else []
        mods.update(module_of(checkout, f) for f in files)
    return sorted(mods)


def closure(checkout: Path, start: list[str]) -> tuple[set[str], set[str]]:
    """(TauCeti modules reached, Mathlib modules imported directly by them)."""
    seen, mathlib, todo = set(), set(), list(start)
    while todo:
        mod = todo.pop()
        if mod in seen:
            continue
        seen.add(mod)
        f = checkout / (mod.replace(".", "/") + ".lean")
        if not f.exists():
            continue
        for imp in imports_of(f.read_text(errors="replace")):
            if imp == "Mathlib" or imp.startswith("Mathlib."):
                mathlib.add(imp)
            elif imp.startswith("TauCeti.") or imp == "TauCeti":
                todo.append(imp)
    return seen, mathlib


def mathlib_roots(checkout: Path, area_paths: list[str]) -> list[str]:
    _, mathlib = closure(checkout, area_modules(checkout, area_paths))
    return sorted(m.replace(".", "/") + ".lean" for m in mathlib)


# ---- packing -----------------------------------------------------------------------------


def mangle(toolchain: str) -> str:
    """Lake's toolchain2Dir: '/' -> '--', ':' -> '---'."""
    name = toolchain.strip()
    if ":" not in name and "/" not in name:
        name = "leanprover/lean4:" + name
    return name.replace("/", "--").replace(":", "---")


def sources(lake_cache: Path, mathlib_cache: Path | None, revision_map: Path, rev: str,
            toolchain: str, repo: str = "TauCetiProject/TauCeti") -> list[tuple[Path, str]]:
    """(file on disk, path in the mirror layout) for everything the mirror carries."""
    out = [(revision_map, f"revisions/{repo}/tc/{mangle(toolchain)}/{rev}.jsonl")]
    for f in sorted((lake_cache / "artifacts").glob("*.ltar")):
        out.append((f, f"artifacts/{repo}/{f.stem}.art"))
    if mathlib_cache is not None:
        for f in sorted(mathlib_cache.glob("*.ltar")):
            out.append((f, f"mathlib/{f.name}"))
    return out


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def pack(items: list[tuple[Path, str]], out: Path, rev: str, toolchain: str,
         bundle_bytes: int = 1500 * 2**20) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    files, bundles = [], []
    current, size, index = None, 0, 0

    def close():
        nonlocal current
        if current is not None:
            name = Path(current.name).name
            current.close()
            p = out / name
            bundles.append({"asset": name, "sha256": sha256_of(p), "size": p.stat().st_size})
            current = None

    for src, layout in items:
        n = src.stat().st_size
        if n > bundle_bytes:
            raise ValueError(f"{src}: {n} bytes is larger than one bundle")
        if current is None or size + n > bundle_bytes:
            close()
            current = tarfile.open(out / f"bundle-{index:03d}.tar", "w", format=tarfile.PAX_FORMAT)
            index, size = index + 1, 0
        info = current.gettarinfo(str(src), arcname=layout)
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        info.mtime = 0
        with open(src, "rb") as f:
            current.addfile(info, f)
        size += n
        files.append({"path": layout, "bundle": f"bundle-{index - 1:03d}.tar", "sha256": sha256_of(src), "size": n})
    close()
    if len(bundles) + 1 > MAX_ASSETS:
        raise ValueError(f"{len(bundles)} bundles exceed GitHub's {MAX_ASSETS}-file release limit")
    manifest = {"version": 2, "rev": rev, "toolchain": toolchain, "bundles": bundles, "files": files}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return manifest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("roots")
    r.add_argument("--checkout", type=Path, required=True)
    md = sub.add_parser("modules")
    md.add_argument("--checkout", type=Path, required=True)
    p = sub.add_parser("pack")
    p.add_argument("--lake-cache", type=Path, required=True)
    p.add_argument("--mathlib-cache", type=Path)
    p.add_argument("--revision-map", type=Path, required=True)
    p.add_argument("--rev", required=True)
    p.add_argument("--toolchain", required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--bundle-mb", type=int, default=1500)
    args = ap.parse_args(argv)
    if args.cmd in ("roots", "modules"):
        from preflight import load_config
        paths = load_config().get("area_paths") or ["TauCeti"]
        found = mathlib_roots(args.checkout, paths) if args.cmd == "roots" else area_modules(args.checkout, paths)
        for item in found:
            print(item)
        return 0
    m = pack(sources(args.lake_cache, args.mathlib_cache, args.revision_map, args.rev, args.toolchain),
             args.out, args.rev, args.toolchain, args.bundle_mb * 2**20)
    total = sum(b["size"] for b in m["bundles"])
    print(json.dumps({"files": len(m["files"]), "bundles": len(m["bundles"]), "bytes": total}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
