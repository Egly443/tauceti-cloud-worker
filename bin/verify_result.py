#!/usr/bin/env python3
"""Summarise `tauceti verify --json` output for verify-lazy.sh and publish.py.

Usage: verify_result.py verify.json SOURCE BASE HEAD
Prints one line per phase, rewrites verify.json with a small summary block added under
"harness", and exits 0 (success), 1 (a phase failed: the candidate's problem) or 2 (no usable
result: the harness's problem, recorded as verify-broken).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def summarise(result: dict) -> tuple[int, dict]:
    status = result.get("status")
    phases = {name: (p or {}).get("status", "?") for name, p in (result.get("phases") or {}).items()}
    if status == "success":
        return 0, phases
    if status in ("failure", "failed") or any(v in ("failure", "failed") for v in phases.values()):
        return 1, phases
    return 2, phases


def main(argv=None) -> int:
    path, source, base, head = (list(argv or sys.argv[1:]) + [""])[:4]
    f = Path(path)
    try:
        result = json.loads(f.read_text())
        if not isinstance(result, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as e:
        f.write_text(json.dumps({"status": "broken", "reason": f"no usable result: {e}"}))
        print("verify-lazy: BROKEN: tauceti verify produced no usable result (see verify.log)", file=sys.stderr)
        return 2
    code, phases = summarise(result)
    result["harness"] = {"mode": "lazy", "cache_source": source, "base": base, "head": head,
                         "phases": phases, "outcome": ["verified", "candidate-failed", "broken"][code]}
    f.write_text(json.dumps(result, sort_keys=True))
    for name, status in phases.items():
        print(f"  {name}: {status}")
    print(f"verify-lazy: {result['harness']['outcome']} (status {result.get('status')!r}, base {base[:12]})")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
