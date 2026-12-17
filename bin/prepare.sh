#!/usr/bin/env bash
# Prepare a run's machine in the background while the agent plans (PROPOSAL §5.1 item 2):
# tools, the checkout's Lean toolchain, and Mathlib's cache, from the real hosts or the mirror.
# Each step is independent: one failing doesn't stop the others, and verify-lazy.sh reports
# what is still missing as verify-broken.
#
# Usage: prepare.sh --checkout DIR [--out DIR] [--mark FILE]
#   Writes OUT/prepare.json, then creates MARK (even after failures) so waiters can go on.
#
# Environment: MIRROR_URL (release download URL; empty = no mirror), MIRROR_DIR (default
#   OUT/mirror), WORKER_REF (TauCetiWorker git ref, default main), CACHE_PROBE_URL.
set -uo pipefail

checkout=. out=. mark=
while [ $# -gt 0 ]; do
  case "$1" in
    --checkout) checkout=$2; shift 2 ;;
    --out) out=$2; shift 2 ;;
    --mark) mark=$2; shift 2 ;;
    *) echo "prepare: unknown argument $1" >&2; exit 2 ;;
  esac
done
out=$(cd "$out" && pwd)
here=$(cd "$(dirname "$0")" && pwd)
MIRROR_DIR=${MIRROR_DIR:-$out/mirror}
start=$(date +%s)
declare -A status

finish() {
  for k in "${!status[@]}"; do printf '%s=%s\n' "$k" "${status[$k]}"; done > "$out/prepare.status"
  python3 -c '
import json, sys
d = dict(line.rstrip("\n").split("=", 1) for line in open(sys.argv[1]) if "=" in line)
d["seconds"] = int(sys.argv[3])
json.dump(d, open(sys.argv[2], "w"), indent=2, sort_keys=True)' "$out/prepare.status" "$out/prepare.json" "$(( $(date +%s) - start ))"
  rm -f "$out/prepare.status"
  [ -n "$mark" ] && touch "$mark"
}
trap finish EXIT
step() { echo "prepare: $*" >&2; }

# 1. Tools. Present in a set-up environment's snapshot; installed per run in the Default one.
if command -v elan >/dev/null; then status[elan]=present
else
  step "installing elan"
  if curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh | sh -s -- -y --default-toolchain none >/dev/null 2>&1; then
    export PATH="$HOME/.elan/bin:$PATH"; status[elan]=installed
  else status[elan]=failed; fi
fi
if command -v uv >/dev/null; then status[uv]=present
else
  step "installing uv"
  if python3 -m pip install --user -q uv >/dev/null 2>&1; then export PATH="$HOME/.local/bin:$PATH"; status[uv]=installed
  else status[uv]=failed; fi
fi
if command -v tauceti >/dev/null; then status[tauceti]=present
elif command -v uv >/dev/null; then
  step "installing TauCetiWorker"
  if uv tool install -q "git+https://github.com/TauCetiProject/TauCetiWorker@${WORKER_REF:-main}" >/dev/null 2>&1; then status[tauceti]=installed
  else status[tauceti]=failed; fi
else status[tauceti]=failed; fi

# 2. The checkout's toolchain, before anything times a Lean probe.
if [ ! -f "$checkout/lean-toolchain" ]; then status[toolchain]=failed
elif ! command -v elan >/dev/null; then status[toolchain]=failed
else
  tc=$(cat "$checkout/lean-toolchain")
  if elan toolchain list 2>/dev/null | grep -qF "${tc#leanprover/lean4:}"; then status[toolchain]=cached
  elif elan toolchain install "$tc" >/dev/null 2>&1; then status[toolchain]=installed
  else status[toolchain]=failed; fi
fi

# 3. Where caches come from: the real hosts if this environment allows them, else the mirror.
if curl -s -o /dev/null -m 10 -f -r 0-0 "${CACHE_PROBE_URL:-https://cache.taucetiproject.org/artifacts/TauCetiProject/TauCeti/04bdf865d8b37d3d.art}"; then
  status[cache_source]=direct
elif [ -n "${MIRROR_URL:-}" ]; then
  status[cache_source]=mirror
  step "fetching the cache mirror"
  if python3 "$here/mirror-fetch.py" --base "$MIRROR_URL" --into "$MIRROR_DIR" --mathlib "$HOME/.cache/mathlib" > "$out/mirror-fetch.json"; then
    status[mirror]=ok
  else status[mirror]=failed; fi
else
  status[cache_source]=none   # no cache reachable: the build will compile from source
fi

# 4. Mathlib's build, unpacked into this run's checkout.
if [ -d "$checkout/.lake/packages/mathlib/.lake/build" ]; then status[mathlib]=present
elif [ "${status[cache_source]}" = none ] || [ "${status[toolchain]}" = failed ]; then status[mathlib]=skipped
else
  step "unpacking Mathlib's cache"
  if (cd "$checkout" && lake exe cache get >/dev/null 2>&1); then status[mathlib]=unpacked
  else status[mathlib]=failed; fi
fi
