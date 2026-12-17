#!/usr/bin/env bash
# Lazy verification of a TauCeti change (PROPOSAL §3.3.1): Mathlib from cache, only the changed
# modules and their importers built, the source and axiom guards, lint on touched modules. The
# full library build is left to TauCeti's CI.
#
# Usage: verify-lazy.sh [--checkout DIR] [--out DIR] [--selftest]
#   --selftest   the preflight self-test: a seconds-long probe of the entry point and its flags,
#                the toolchain, the cache service and Mathlib's cache. It deliberately does not
#                run `tauceti verify`, which reads every source file in the library (guiding
#                principle 1, PROPOSAL §2.1).
#
# Environment:
#   CACHE_SOURCE     direct | mirror | auto (default: what prepare.sh found, else auto)
#   MIRROR_DIR       folder rebuilt by mirror-fetch.py (mirror mode)
#   PREPARE_MARK     file prepare.sh creates when done; waited for up to PREPARE_WAIT seconds
#   VERIFY_TIMEOUT   seconds for `tauceti verify` (default 2400)
#   TAUCETI          the TauCetiWorker command (default: tauceti)
#
# Exit codes: 0 verified; 1 the candidate failed a check; 2 the harness could not verify
# (missing tool, cache, timeout, crash): recorded as verify-broken, never as a candidate failure.
set -euo pipefail

checkout=. out=. selftest=0
while [ $# -gt 0 ]; do
  case "$1" in
    --checkout) checkout=$2; shift 2 ;;
    --out) out=$2; shift 2 ;;
    --selftest) selftest=1; shift ;;
    *) echo "verify-lazy: unknown argument $1" >&2; exit 2 ;;
  esac
done
out=$(cd "$out" && pwd)
here=$(cd "$(dirname "$0")" && pwd)
TAUCETI=${TAUCETI:-tauceti}
VERIFY_TIMEOUT=${VERIFY_TIMEOUT:-2400}
broken() { echo "verify-lazy: BROKEN: $*" >&2; echo "{\"status\": \"broken\", \"reason\": \"$*\"}" > "$out/verify.json"; exit 2; }

cd "$checkout"
[ -f lean-toolchain ] || broken "no lean-toolchain in $checkout"

# 1. Wait for the background prepare step, if one is running.
if [ -n "${PREPARE_MARK:-}" ]; then
  waited=0
  while [ ! -e "$PREPARE_MARK" ] && [ "$waited" -lt "${PREPARE_WAIT:-1800}" ]; do sleep 5; waited=$((waited + 5)); done
  [ -e "$PREPARE_MARK" ] || broken "prepare.sh did not finish within ${PREPARE_WAIT:-1800}s"
  echo "prepare_wait $waited" > "$out/verify.timing"
fi

# 2. The base: the merge-base with upstream main, never the fork's own main (stale forks).
remote=upstream
git remote get-url upstream >/dev/null 2>&1 || remote=origin
git fetch -q "$remote" main || broken "cannot fetch $remote main"
if [ "$selftest" = 1 ]; then base=$(git rev-parse HEAD); else base=$(git merge-base HEAD "$remote/main"); fi

# 3. Toolchain first, so the verifier's timed `lake env lean --version` probe never downloads.
command -v elan >/dev/null || broken "elan is not installed"
command -v "$TAUCETI" >/dev/null || broken "$TAUCETI is not installed"
tc=$(cat lean-toolchain)
# `elan toolchain install` exits 1 when the toolchain is already installed, so check first.
if ! elan toolchain list 2>/dev/null | grep -qF "${tc#leanprover/lean4:}"; then
  elan toolchain install "$tc" >/dev/null 2>&1 || broken "toolchain $tc did not install"
fi

# 4. Where TauCeti's cache comes from.
source_=${CACHE_SOURCE:-}
if [ -z "$source_" ] && [ -f "$out/prepare.json" ]; then
  source_=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("cache_source",""))' "$out/prepare.json")
fi
if [ -z "$source_" ] || [ "$source_" = auto ]; then
  if curl -s -o /dev/null -m 10 -f -r 0-0 "${CACHE_PROBE_URL:-https://cache.taucetiproject.org/artifacts/TauCetiProject/TauCeti/04bdf865d8b37d3d.art}"; then
    source_=direct
  else
    source_=mirror
  fi
fi

server_pid=
cleanup() { [ -n "$server_pid" ] && kill "$server_pid" 2>/dev/null || true; [ -n "${tmp:-}" ] && rm -rf "$tmp"; }
trap cleanup EXIT
tmp=$(mktemp -d)

case "$source_" in
  direct)
    art=https://cache.taucetiproject.org/artifacts rev=https://cache.taucetiproject.org/revisions
    [ -d .lake/packages/mathlib/.lake/build ] || lake exe cache get >/dev/null 2>&1 || broken "Mathlib cache did not install"
    ;;
  mirror)
    [ -n "${MIRROR_DIR:-}" ] && [ -d "$MIRROR_DIR" ] || broken "mirror mode needs MIRROR_DIR (run mirror-fetch.py first)"
    [ -d .lake/packages/mathlib/.lake/build ] || lake exe cache get >/dev/null 2>&1 || broken "Mathlib cache did not install from the mirror's files"
    # Lake rejects file:// endpoints (curl reports status 0), so serve the folder on localhost.
    port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
    python3 -m http.server "$port" --bind 127.0.0.1 --directory "$MIRROR_DIR" >/dev/null 2>&1 &
    server_pid=$!
    for _ in $(seq 50); do curl -s -o /dev/null "http://127.0.0.1:$port/" && break; sleep 0.1; done
    art="http://127.0.0.1:$port/artifacts" rev="http://127.0.0.1:$port/revisions"
    ;;
  *) broken "unknown CACHE_SOURCE $source_" ;;
esac

# 5. The `tauceti-public` service lazy mode fetches TauCeti's cache map from.
cat > "$tmp/lake.toml" <<EOT
[[cache.service]]
name = "tauceti-public"
kind = "s3"
artifactEndpoint = "$art"
revisionEndpoint = "$rev"
EOT
export LAKE_CONFIG="$tmp/lake.toml"

# 5b. Self-test: probe each thing a real verification depends on, without reading the library.
if [ "$selftest" = 1 ]; then
  fail() { printf '{"status": "failure", "phases": {"probe": {"status": "failure", "reason": "%s"}}}\n' "$1" > "$out/verify.json"; }
  help=$("$TAUCETI" verify --help 2>&1) || true
  for flag in --lazy-build --base --json; do
    case "$help" in *"$flag"*) ;; *) fail "tauceti verify has no $flag"; broken "tauceti verify has no $flag flag" ;; esac
  done
  lake env lean --version >/dev/null 2>&1 || { fail "lake env lean failed"; broken "lake env lean --version failed"; }
  [ -d .lake/packages/mathlib/.lake/build ] || { fail "no Mathlib build"; broken "Mathlib's cache is not installed"; }
  curl -s -o /dev/null -m 15 -f -r 0-0 "$art/TauCetiProject/TauCeti/${CACHE_PROBE_HASH:-04bdf865d8b37d3d}.art" \
    || [ "$source_" = mirror ] || { fail "cache service unreachable"; broken "cache service $art did not answer"; }
  printf '{"status": "success", "phases": {"probe": {"status": "success"}}}\n' > "$out/verify.json"
  python3 "$here/verify_result.py" "$out/verify.json" "$source_" "$base" "$(git rev-parse HEAD)"
  exit $?
fi

# 6. Verify. The public entry point: `tauceti-local-checks` exists only inside worker rounds.
set +e
start=$(date +%s)
timeout "$VERIFY_TIMEOUT" "$TAUCETI" verify --lazy-build --base "$base" --json > "$out/verify.json" 2> "$out/verify.log"
rc=$?
set -e
echo "verify $(( $(date +%s) - start ))" >> "$out/verify.timing"
[ "$rc" = 124 ] && broken "tauceti verify timed out after ${VERIFY_TIMEOUT}s"

# 7. Read the result. Anything but a parsable result is the harness's problem, not the candidate's.
python3 "$here/verify_result.py" "$out/verify.json" "$source_" "$base" "$(git rev-parse HEAD)"
