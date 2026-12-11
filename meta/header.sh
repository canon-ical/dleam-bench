#!/bin/bash
# Run header ($BENCH_OUT/header.json): bundle name and digest, sha256 of wbxcore and guest.wasm as found on the Primary,
# node kernels, client kernel, libpq and pgbench versions, and the commit of these tools.
# env: BENCH_OUT BENCH_BUNDLE (bundle name), optional BENCH_BUNDLE_DIGEST, BENCH_WBXCORE_PATH and BENCH_GUEST_PATH (paths on the
#      Primary, read through BENCH_P_SSH), BENCH_P_TYPE BENCH_B_TYPE BENCH_W_TYPE BENCH_REGION (free text, copied as is),
#      BENCH_LOAD_RATE (the ISOLATION neighbours' per-client transactions per second, empty = full speed; recorded as isolation.load_rate)
#      (isolation/list-setup.sh adds isolation.q, the list question and its table row counts, when ISOLATION starts)
. "$(dirname "$0")/../lib/common.sh"; need BENCH_OUT BENCH_BUNDLE; mkdir -p "$BENCH_OUT"
sha() { [ -n "${1:-}" ] && onhost "${BENCH_P_SSH:-}" "sha256sum '$1' 2>/dev/null" | awk '{print $1}' || true; }
export H_CORE=$(sha "${BENCH_WBXCORE_PATH:-}") H_GUEST=$(sha "${BENCH_GUEST_PATH:-}")
export H_PKERN=$(onhost "${BENCH_P_SSH:-}" 'uname -r' 2>/dev/null || true)
export H_BKERN=$([ "${BENCH_NO_B:-0}" = 1 ] || onhost "${BENCH_B_SSH:-}" 'uname -r' 2>/dev/null || true)
python3 -I - "$BENCH_OUT/header.json" "$BENCH_ROOT" <<'PY'
import json, os, subprocess, sys, datetime
def sh(*c):
    try: return subprocess.check_output(c, text=True, stderr=subprocess.DEVNULL).strip()
    except Exception: return ""
e = os.environ.get
h = {"date_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
     "bundle": e("BENCH_BUNDLE", ""), "bundle_digest": e("BENCH_BUNDLE_DIGEST", ""),
     "wbxcore_sha256": e("H_CORE", ""), "guest_wasm_sha256": e("H_GUEST", ""),
     "bench_tools_commit": sh("git", "-C", sys.argv[2], "rev-parse", "HEAD") or e("BENCH_TOOLS_COMMIT", ""),
     "region": e("BENCH_REGION", ""), "primary_type": e("BENCH_P_TYPE", ""), "standby_type": e("BENCH_B_TYPE", ""),
     "witness_type": e("BENCH_W_TYPE", ""), "primary_kernel": e("H_PKERN", ""), "standby_kernel": e("H_BKERN", ""),
     "isolation": {"load_rate": e("BENCH_LOAD_RATE", "") or None},
     "client_kernel": sh("uname", "-r"), "libpq": sh("pg_config", "--version"), "pgbench": sh("pgbench", "--version")}
json.dump(h, open(sys.argv[1], "w"), indent=1); print(json.dumps(h, indent=1))
PY
