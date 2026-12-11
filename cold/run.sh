#!/bin/bash
# COLD START. Before every round, every database of the targets must be asleep (wait_asleep: its tenant line in the sweep statistics
# shows state=Swept active=0; the service's own databases are not counted).
# Each round connects to every database once, one at a time, in a seeded random order (cold/probe.c).
#   BENCH_COLD_PLACE=loopback  run this script on the Primary itself; set BENCH_HOSTADDR=127.0.0.1 so the client connects to the
#                              local endpoint while still checking the certificate of the real host name. 3 rounds; round 1 also
#                              takes a warm control sample of every database BENCH_CONTROL_S (10) s after its cold sample.
#                              Output: $BENCH_OUT/cold-loopback/round<i>.csv
#   BENCH_COLD_PLACE=vm        run on the same-region client VM. 1 round, no control. Output: $BENCH_OUT/cold-vm/round<i>.csv
# env: BENCH_TARGETS BENCH_OUT (+ lib/common.sh), optional BENCH_ROUNDS BENCH_CONTROL_S BENCH_ASLEEP_LIMIT (900)
. "$(dirname "$0")/../lib/common.sh"; need BENCH_TARGETS BENCH_OUT BENCH_COLD_PLACE
case $BENCH_COLD_PLACE in
  loopback) R=${BENCH_ROUNDS:-3}; C=${BENCH_CONTROL_S:-10};;
  vm) R=${BENCH_ROUNDS:-1}; C=0;;
  *) die "BENCH_COLD_PLACE must be loopback or vm";;
esac
D=$BENCH_OUT/cold-$BENCH_COLD_PLACE; mkdir -p "$D"; PROBE=$BENCH_ROOT/bin/probe; [ -x "$PROBE" ] || die "run make first"
echo "place=$BENCH_COLD_PLACE hostaddr=${BENCH_HOSTADDR:-dns} rounds=$R control_s=$C" > "$D/place.txt"
rc=0
for i in $(seq 1 "$R"); do
  rm -f "$D/round$i.csv"
  wait_asleep | tee -a "$D/asleep.log" || die "databases are not asleep before round $i; no samples taken"
  echo "round $i start $(nowts)" >> "$D/rounds.log"
  "$PROBE" -t "$BENCH_TARGETS" -o "$D/round$i.csv" -r "$i" -s "$((100+i))" -c "$([ "$i" = 1 ] && echo "$C" || echo 0)" 2>> "$D/probe.err"
  r=$?; [ $r = 0 ] || rc=1; echo "round $i end $(nowts) rc=$r" >> "$D/rounds.log"
done
echo "cold $BENCH_COLD_PLACE done $(nowts) rc=$rc"; exit $rc
