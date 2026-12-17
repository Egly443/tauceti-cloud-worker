#!/usr/bin/env bash
# Setup script for a configured Claude cloud environment (docs/PROPOSAL.md §4). It runs once when
# the environment is built and its result is snapshotted, so keep it under the 5-minute limit.
# The Default environment has no setup script: there, `bin/run.py begin` runs bin/prepare.sh
# at the start of each run instead.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
checkout=${1:-}
if [ -z "$checkout" ]; then  # scheduled tasks clone their repositories side by side
  for d in "$here/TauCeti" "$here/../TauCeti" "$here/../tauceti"; do [ -d "$d" ] && checkout=$d && break; done
fi
mkdir -p /tmp/tauceti-setup
if [ -n "$checkout" ]; then
  timeout 280 "$here/bin/prepare.sh" --checkout "$checkout" --out /tmp/tauceti-setup || true
else
  echo "setup: no TauCeti checkout found; installing tools only" >&2
  mkdir -p /tmp/tauceti-setup/empty
  timeout 280 "$here/bin/prepare.sh" --checkout /tmp/tauceti-setup/empty --out /tmp/tauceti-setup || true
fi
cat /tmp/tauceti-setup/prepare.json 2>/dev/null || true
exit 0  # never fail the environment build: verify-lazy.sh reports anything still missing
