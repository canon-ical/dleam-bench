#!/bin/bash
# ISOLATION P99. The observed database q (targets line BENCH_Q_IDX) is asked a question at BENCH_RATE (0.5) per second in an open loop
# (isolation/qprobe.c; 0.5 = one query every 2 seconds) while the other databases are either idle (BASE) or each running pgbench at full
# speed (NOISY). The question (BENCH_Q_MODE, default list) is a page of a list screen of an ordinary SaaS: 100 rows of one category of a
# 10,000-row table, newest first, joined to a 1,000-row table (isolation/qlist.h; the tables are made on q's database only by
# isolation/list-setup.sh before the first segment); read = one PK read, write = one PK update, as before.
# The neighbourhood is measured at several sizes, one LEVEL each: BENCH_ISO_LEVELS (2 150 300 599) loaded databases, taken from the
# start of targets without q.
# Per level: B (BENCH_SEG_B_S, 300 s, neighbours idle) then N (BENCH_WARM_S, 30 s, of staged load start-up that is not measured, then
# BENCH_SEG_N_S, 600 s), repeated BENCH_PAIRS (3) times: B N B N B N. Primary CPU, client CPU and (BENCH_B_LAG_CMD) standby lag are sampled
# every 5 s. What makes a segment FAILED is on the side of q only: the probe ended non-zero (a q query that errored or was refused, or q
# could not be connected). The load of an N segment must have been launched (load.sh started every database of the level and exited 0;
# otherwise FAILED too: the neighbourhood was not the size it names). The neighbours' own errors (a client that aborted, could not connect
# or was refused, did not report; failed transactions) do not fail the segment: at the largest level the host is at its limit and those
# errors are the Noise measured; they are counted per segment in load.json and on one line of segments.log ("noise: ..."), and the summary
# publishes them by kind. A FAILED segment is written to segments.log, the runner goes on and ends non-zero.
# A level larger than the databases of targets besides q stops the run before anything is sent.
# Output: $BENCH_OUT/isolation/L<level>/seg-<pair>-<B|N>.csv (+ .p.csv .b.csv .c.csv, .load.json for N), load-<pair>.log,
#         $BENCH_OUT/isolation/segments.log, qprobe.err
# Neighbour load: BENCH_LOAD_RATE empty = every client at full speed (the plan's NOISY, the Primary saturated); a number = each client
# held to that many transactions per second (pgbench -R), a neighbourhood whose total fits the Primary. The NOISY numbers count only the
# probe samples sent while the whole load ran (summarize.py); a probe that could not keep its schedule is reported as probe_behind.
# (ramp.sh, the older single-neighbourhood ramp, is replaced by the levels here; it is kept for a recorded look at saturation.)
# env: BENCH_TARGETS BENCH_OUT BENCH_P_SSH BENCH_B_SSH, optional BENCH_ISO_LEVELS BENCH_Q_MODE BENCH_RATE BENCH_PAIRS BENCH_SEG_B_S BENCH_SEG_N_S BENCH_WARM_S
#      BENCH_LOAD_RATE BENCH_LOADER (ssh destination of the load VM; it must have this repository and targets.tsv at the same paths;
#      empty = this machine, for functional checks only) BENCH_NO_B=1 BENCH_SETTLE_S (10)
. "$(dirname "$0")/../lib/common.sh"; need BENCH_TARGETS BENCH_OUT
[ -z "${BENCH_SEG_S:-}" ] || die "BENCH_SEG_S is gone: set BENCH_SEG_B_S (BASE, 300) and BENCH_SEG_N_S (NOISY, 600)"
Q=${BENCH_Q_IDX:-0}; SEG_B=${BENCH_SEG_B_S:-300}; SEG_N=${BENCH_SEG_N_S:-600}; WARM=${BENCH_WARM_S:-30}; PAIRS=${BENCH_PAIRS:-3}
RATE=${BENCH_RATE:-0.5}; LEVELS=${BENCH_ISO_LEVELS:-2 150 300 599}; D=$BENCH_OUT/isolation
# every level must exist in targets before anything is sent: a level beyond the databases besides q would measure a smaller neighbourhood
[[ "$Q" =~ ^[0-9]+$ ]] || die "BENCH_Q_IDX must be a number, got '$Q'"
[ -r "$BENCH_TARGETS" ] || die "targets not readable: $BENCH_TARGETS, nothing sent"
n=$(ntargets); [ "$Q" -lt "$n" ] || die "BENCH_Q_IDX=$Q is not a line of targets ($n databases)"
avail=$((n - 1))
[ -n "${LEVELS//[[:space:]]/}" ] || die "BENCH_ISO_LEVELS is empty, nothing sent"
for lv in $LEVELS; do
  [[ "$lv" =~ ^[1-9][0-9]*$ ]] || die "BENCH_ISO_LEVELS: '$lv' is not a number of databases (>= 1), nothing sent"
  [ "$lv" -le "$avail" ] || die "BENCH_ISO_LEVELS: level $lv is more than the $avail databases of targets besides q (line $Q), nothing sent"
done
MODE=${BENCH_Q_MODE:-list}; case "$MODE" in list|read|write) ;; *) die "BENCH_Q_MODE must be list, read or write, got '$MODE', nothing sent" ;; esac
mkdir -p "$D"
QP=$BENCH_ROOT/bin/qprobe; [ -x "$QP" ] || die "run make first"; H=$BENCH_ROOT/isolation
# the question of q (list): its two tables are made on q's database only, once, before anything is sent (nothing is changed when they are there)
[ "$MODE" != list ] || bash "$H/list-setup.sh" | tee -a "$D/segments.log" || die "the tables of the list question could not be made, nothing sent"
loadenv="BENCH_TARGETS='$BENCH_TARGETS' BENCH_OUT='$BENCH_OUT' BENCH_Q_IDX='$Q' BENCH_LOAD_BATCH='${BENCH_LOAD_BATCH:-32}' BENCH_LOAD_GAP_MS='${BENCH_LOAD_GAP_MS:-100}' BENCH_LOAD_RATE='${BENCH_LOAD_RATE:-}' BENCH_SSLMODE='${BENCH_SSLMODE:-verify-full}' BENCH_SSLROOTCERT='${BENCH_SSLROOTCERT:-}'"
rc=0
for lv in $LEVELS; do
  L=$D/L$lv; mkdir -p "$L"
  for pair in $(seq 1 "$PAIRS"); do
    for kind in B N; do
      seg=$L/seg-$pair-$kind; SEG=$SEG_B; [ "$kind" = N ] && SEG=$SEG_N
      echo "segment L$lv $pair $kind start $(nowts)" | tee -a "$D/segments.log"
      if [ "$kind" = N ]; then
        # pgbench ends by itself (-T); stopping it with a signal would lose its summary
        onhost "${BENCH_LOADER:-}" "$loadenv bash $H/load.sh $((WARM + SEG + 3)) $lv" > "$L/load-$pair.log" 2>&1 & lp=$!
        sleep "$WARM"
      fi
      bash "$H/hostsample.sh" P "$seg.p.csv" "$SEG" & sp=$!; sb=
      [ "${BENCH_NO_B:-0}" = 1 ] || { bash "$H/hostsample.sh" B "$seg.b.csv" "$SEG" & sb=$!; }
      bash "$H/hostsample.sh" C "$seg.c.csv" "$SEG" & sc=$!
      "$QP" -t "$BENCH_TARGETS" -i "$Q" -m "$MODE" -r "$RATE" -d "$SEG" -o "$seg.csv" 2>> "$D/qprobe.err"; r=$?
      echo "segment L$lv $pair $kind qprobe rc=$r $(nowts)" >> "$D/segments.log"
      [ $r = 0 ] || { rc=1; echo "segment L$lv $pair $kind FAILED: q probe exited $r (q errors or no connection, qprobe.err) $(nowts)" | tee -a "$D/segments.log" >&2; }
      wait $sp $sc $sb 2>/dev/null
      if [ "$kind" = N ]; then
        wait $lp 2>/dev/null; lrc=$?
        onhost "${BENCH_LOADER:-}" "$loadenv bash $H/load.sh stop"
        onhost "${BENCH_LOADER:-}" "cat $BENCH_OUT/load/*.out" 2>/dev/null | python3 "$BENCH_ROOT/summarize/pgbench_agg.py" > "$seg.load.json"
        # only a load that was not launched fails the segment; the neighbours' own errors are counted (one "noise:" line), not judged
        if why=$(python3 "$BENCH_ROOT/summarize/pgbench_agg.py" --check-launch "$seg.load.json" "$lv" "$lrc"); then
          echo "segment L$lv $pair N noise: $why $(nowts)" >> "$D/segments.log"
        else rc=1; echo "segment L$lv $pair N FAILED: load not launched: $why $(nowts)" | tee -a "$D/segments.log" >&2; fi
      fi
      sleep "${BENCH_SETTLE_S:-10}"
    done
  done
done
echo "isolation done $(nowts) rc=$rc"; exit $rc
