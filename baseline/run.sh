#!/bin/bash
# BASELINE QUERY LATENCY on one warm connection to the observed database (targets line BENCH_Q_IDX, 0-based).
#   PK point read:          SELECT abalance FROM pgbench_accounts WHERE aid = $1
#   sync write (COMMIT):    UPDATE pgbench_accounts SET abalance = abalance + 1 WHERE aid = $1  (autocommit; the reply comes after
#                           the synchronous standby has flushed the WAL)
# Each: BENCH_WARMUP (200) queries back to back, not recorded, then an open loop of BENCH_RATE (50) queries/s for
# BENCH_BASELINE_S (60) s = 3,000 samples (isolation/qprobe.c).
# Output: $BENCH_OUT/baseline/read.csv and write.csv
# env: BENCH_TARGETS BENCH_OUT, optional BENCH_Q_IDX (0) BENCH_WARMUP BENCH_RATE BENCH_BASELINE_S
. "$(dirname "$0")/../lib/common.sh"; need BENCH_TARGETS BENCH_OUT
D=$BENCH_OUT/baseline; mkdir -p "$D"; QP=$BENCH_ROOT/bin/qprobe; [ -x "$QP" ] || die "run make first"
rc=0
for m in read write; do
  echo "$m start $(nowts)" >> "$D/runs.log"
  "$QP" -t "$BENCH_TARGETS" -i "${BENCH_Q_IDX:-0}" -m "$m" -w "${BENCH_WARMUP:-200}" -r "${BENCH_RATE:-50}" -d "${BENCH_BASELINE_S:-60}" \
    -o "$D/$m.csv" 2>> "$D/qprobe.err" || rc=1
  echo "$m end $(nowts)" >> "$D/runs.log"
done
echo "baseline done $(nowts) rc=$rc"; exit $rc
