#!/bin/bash
# Background load for ISOLATION: one pgbench client per database (standard TPC-B-like transaction, -n, simple protocol,
# one connection, closed loop at full speed, or at BENCH_LOAD_RATE transactions per second per client when it is set: pgbench -R)
# on every database except the observed one (targets line BENCH_Q_IDX).
# Clients start in batches of BENCH_LOAD_BATCH (32) every BENCH_LOAD_GAP_MS (100) ms so the endpoint never sees a burst of
# hundreds of TLS handshakes at once.
# BENCH_LOAD_RATE empty (the default) = full speed, one client saturating its share of the Primary; a number = each client is held to
# that many transactions per second (open loop, pgbench -R), so the neighbours' total is rate x clients and can be sized to fit the Primary.
# usage: load.sh <seconds> [max databases]       load.sh stop
# It starts nothing and exits non-zero when targets cannot be read, or has no database besides q, or fewer than [max databases]
# (one line: how many were asked for, how many there are). A load that is not all there must never look like a run.
# Output: $BENCH_OUT/load/<db>.out (pgbench output, after one "bench: client started" line, which summarize/pgbench_agg.py counts as
# dbs_started), $BENCH_OUT/load/_window.out (one "bench: load window" line: epoch ms when the last client was started and when the
# first one ends, the interval in which every client runs, the rate, and the seconds each client runs; pgbench_agg.py puts it in load.json so the summary can tell
# which probe samples were sent while the load ran) and $BENCH_OUT/load/pids; no password file is left behind. Runs on the load VM (BENCH_LOADER in run.sh).
. "$(dirname "$0")/../lib/common.sh"; need BENCH_TARGETS BENCH_OUT
D=$BENCH_OUT/load
if [ "${1:-}" = stop ]; then
  [ -f "$D/pids" ] || exit 0
  xargs -r kill -INT < "$D/pids" 2>/dev/null; sleep 2; xargs -r kill -KILL < "$D/pids" 2>/dev/null; exit 0
fi
S=${1:?usage: load.sh <seconds> [max]}; LIM=${2:--1}; Q=${BENCH_Q_IDX:-0}; BATCH=${BENCH_LOAD_BATCH:-32}; GAP=${BENCH_LOAD_GAP_MS:-100}; RATE=${BENCH_LOAD_RATE:-}
# a refusal leaves no output of an earlier run behind either: the runner aggregates $D/*.out
mkdir -p "$D"; rm -f "$D/pids" "$D"/*.out
[[ -z "$RATE" || "$RATE" =~ ^[0-9]+(\.[0-9]+)?$ ]] && awk -v r="${RATE:-1}" 'BEGIN{exit !(r > 0)}' || die "load: BENCH_LOAD_RATE must be a positive number or empty, got '$RATE', none started"
[ -r "$BENCH_TARGETS" ] || die "load: targets not readable: $BENCH_TARGETS, none started"
pick() { grep -v '^#' "$BENCH_TARGETS" | grep . | awk -F'\t' -v q="$Q" -v lim="$1" '(NR-1)!=q && (lim<0 || c++<lim) {print $1"\t"$2"\t"$3"\t"$4}'; }
avail=$(pick -1 | grep -c .); want=$LIM; [ "$want" -lt 0 ] && want=$avail
{ [ "$want" -ge 1 ] && [ "$avail" -ge "$want" ]; } || die "load: wanted $want clients, targets has $avail databases besides q (line $Q), none started"
LIST=$(pick "$LIM")
# the password file lives only while the clients run (pgbench reads it when it connects); it is removed on every exit path
PGP=$D/.pgpass; trap 'rm -f "$PGP"' EXIT; mkpgpass "$PGP"; pgenv "$PGP"
ulimit -n 65536 2>/dev/null || ulimit -n 4096 2>/dev/null
n=0; t_first=$(date +%s%3N)
while IFS=$'\t' read -r h p d u; do
  echo "bench: client started" > "$D/$d.out"
  pgbench -n -c 1 -j 1 ${RATE:+-R "$RATE"} -T "$S" -h "$h" -p "$p" -U "$u" "$d" >> "$D/$d.out" 2>&1 &
  echo $! >> "$D/pids"; n=$((n+1))
  [ $((n % BATCH)) = 0 ] && sleep "$(awk -v g="$GAP" 'BEGIN{printf "%.3f", g/1000}')"
done <<< "$LIST"
echo "bench: load window start_ms=$(date +%s%3N) end_ms=$((t_first + S * 1000)) rate=$RATE seconds=$S" > "$D/_window.out"
echo "$(nowts) load started: $n pgbench clients, batch $BATCH every ${GAP}ms"
wait
echo "$(nowts) load finished"
