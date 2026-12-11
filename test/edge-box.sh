#!/usr/bin/env bash
# Runs the edge tests on a throwaway Linux machine (not on a workstation). The machine only needs bash, python3 and Node >= 22 (Node is installed if missing).
#   copy the repository to the machine and run:  make edge-test   (or bash test/edge-box.sh; EDGE_BOX_STEPS=run runs the tests only, =break the mutation check only)
# Steps: install the pinned wrangler (WRANGLER_VERSION, from the Makefile; it brings workerd) outside the repository, test/edge-run.mjs,
# test/edge-break.sh. Output goes to ~/edge-out. Nothing is deployed and
# nothing talks to Cloudflare: Workers run in a local workerd against a fake /sql server started by the test.
set -uo pipefail
R=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd); O=$HOME/edge-out; rm -rf "$O"; mkdir -p "$O"
log() { echo "[edge-box] $*" | tee -a "$O/log.txt"; }
if ! node -v 2>/dev/null | grep -qE '^v(2[2-9]|[3-9][0-9])\.'; then
  curl -fsSL https://deb.nodesource.com/setup_24.x 2>>"$O/apt.txt" | sudo -E bash - >>"$O/apt.txt" 2>&1 && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nodejs >>"$O/apt.txt" 2>&1
fi
log "node $(node -v) python $(python3 --version)"
V=${WRANGLER_VERSION:-$(make -s -C "$R" wrangler-version)}; [[ $V =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { log "no wrangler version ($V)"; exit 1; }
npm install --prefix "$O/wrangler" --no-save --no-audit --no-fund "wrangler@$V" > "$O/npm.txt" 2>&1; log "npm install wrangler@$V rc=$?"
export EDGE_WRANGLER=$O/wrangler/node_modules/.bin/wrangler; "$EDGE_WRANGLER" --version >> "$O/npm.txt" 2>&1 || { log "wrangler did not install"; exit 1; }
steps=${EDGE_BOX_STEPS:-run,break}   # EDGE_BOX_STEPS=run runs the tests only
[[ ",$steps," == *,run,* ]] && { node "$R/test/edge-run.mjs" > "$O/run.txt" 2>&1; log "run rc=$? $(tail -n 1 "$O/run.txt")"; }
[[ ",$steps," == *,break,* ]] && { bash "$R/test/edge-break.sh" > "$O/break.txt" 2>&1; log "break rc=$? $(grep -cE '^KILLED' "$O/break.txt") KILLED, $(grep -cE '^(MISSED|NOMATCH)' "$O/break.txt") MISSED/NOMATCH"; }
log done
