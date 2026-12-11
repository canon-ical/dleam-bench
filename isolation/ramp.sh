#!/bin/bash
# ISOLATION ramp (recorded, not part of the verdict; the levels of isolation/run.sh replace it as the way to measure the size of the
# neighbourhood, this stays for a recorded look at where throughput saturates; its probe is the plain PK read at BENCH_RATE, default
# 50, not run.sh's question, so the summary does not set its latencies against run.sh's BASE): raise the number of loaded databases step by step
# (BENCH_RAMP, default 50 100 200 400 599; BENCH_RAMP_S, default 45 s per step) and record, per step, the observed database's
# latency at BENCH_RATE (50) reads/s, the Primary CPU and the background transactions. Shows where throughput saturates.
# A step whose load did not fully run (fewer than K clients started or reported, load.sh non-zero, 0 transactions, a refused
# connection) is written to segments.log as FAILED; the ramp goes on with the next step and ends non-zero.
# Output: $BENCH_OUT/isolation/ramp-<K>.csv (probe), ramp-<K>.p.csv (Primary CPU), ramp-<K>.load.json (transactions)
# env: as isolation/run.sh, except that BENCH_RATE defaults to 50 here (run.sh: 0.5)
. "$(dirname "$0")/../lib/common.sh"; need BENCH_TARGETS BENCH_OUT
Q=${BENCH_Q_IDX:-0}; S=${BENCH_RAMP_S:-45}; D=$BENCH_OUT/isolation; mkdir -p "$D"; H=$BENCH_ROOT/isolation
QP=$BENCH_ROOT/bin/qprobe; [ -x "$QP" ] || die "run make first"
BATCH=${BENCH_LOAD_BATCH:-32}; GAP=${BENCH_LOAD_GAP_MS:-100}
loadenv="BENCH_TARGETS='$BENCH_TARGETS' BENCH_OUT='$BENCH_OUT' BENCH_Q_IDX='$Q' BENCH_LOAD_BATCH='$BATCH' BENCH_LOAD_GAP_MS='$GAP' BENCH_LOAD_RATE='${BENCH_LOAD_RATE:-}' BENCH_SSLMODE='${BENCH_SSLMODE:-verify-full}' BENCH_SSLROOTCERT='${BENCH_SSLROOTCERT:-}'"
rc=0
for K in ${BENCH_RAMP:-50 100 200 400 599}; do
  up=$(( (K + BATCH - 1) / BATCH * GAP / 1000 + 1 )); seg=$D/ramp-$K
  echo "ramp $K start $(nowts)" | tee -a "$D/segments.log"
  onhost "${BENCH_LOADER:-}" "$loadenv bash $H/load.sh $((S + up + 5)) $K" > "$D/ramp-load-$K.log" 2>&1 & lp=$!
  sleep "$up"
  bash "$H/hostsample.sh" P "$seg.p.csv" "$S" & sp=$!
  "$QP" -t "$BENCH_TARGETS" -i "$Q" -m read -r "${BENCH_RATE:-50}" -d "$S" -o "$seg.csv" 2>> "$D/qprobe.err" || rc=1
  wait $sp 2>/dev/null; wait $lp 2>/dev/null; lrc=$?
  onhost "${BENCH_LOADER:-}" "$loadenv bash $H/load.sh stop"
  onhost "${BENCH_LOADER:-}" "cat $BENCH_OUT/load/*.out" 2>/dev/null | python3 "$BENCH_ROOT/summarize/pgbench_agg.py" > "$seg.load.json"
  why=$(python3 "$BENCH_ROOT/summarize/pgbench_agg.py" --check "$seg.load.json" "$K" "$lrc") \
    || { rc=1; echo "ramp $K FAILED: $why $(nowts)" | tee -a "$D/segments.log" >&2; }
  sleep "${BENCH_SETTLE_S:-5}"
done
echo "ramp done $(nowts) rc=$rc"; exit $rc
