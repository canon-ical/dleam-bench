#!/bin/bash
# IDLE FOOTPRINT (doubles as the data load of all databases).
#   N=0: read memory (P and B) BENCH_READS times, BENCH_READ_GAP s apart, before any table exists (wait_asleep 0 first: no database
#   of the targets is counted at N=0, and the service's own databases are never counted, so on a current core it passes)
#   then for each point N in BENCH_POINTS (150 300 600): pgbench -i -s 1 for databases prev+1..N (provision/pgbench-init.sh),
#   wait until the Sync Standby has applied everything the Primary flushed (wait_b_ready in lib/common.sh; BENCH_NO_B=1 skips it
#   when there is no standby), wait until databases 1..N of the targets are asleep (wait_asleep: their tenant lines in the sweep
#   statistics show state=Swept active=0; the service's own databases are not counted), then read memory again.
#   Settle: at every point (N=0 too) the reading starts BENCH_IDLE_SETTLE_S (300) s after the asleep check passed, not at once. Just
#   after the databases went to sleep the core is still tidying up after them (the 30 s trims of the sweeper, the pools of asleep
#   databases folded after 60 s, the lifetime of the connection ports); the idle footprint is what stays after that. Right before
#   the reading the asleep check runs again (one reading of the statistics): a database that woke up during the settle dies the run.
# env: BENCH_TARGETS BENCH_OUT (+ the env of lib/common.sh and idle/mem.sh), optional BENCH_POINTS BENCH_READS (3) BENCH_READ_GAP (15)
#      BENCH_IDLE_SETTLE_S (300)
. "$(dirname "$0")/../lib/common.sh"; need BENCH_TARGETS BENCH_OUT
H=$BENCH_ROOT/idle; K=${BENCH_READS:-3}; G=${BENCH_READ_GAP:-15}; prev=0; D=$BENCH_OUT/idle; mkdir -p "$D"
SETTLE=${BENCH_IDLE_SETTLE_S:-300}; [[ $SETTLE =~ ^[0-9]+$ ]] || die "BENCH_IDLE_SETTLE_S must be a whole number of seconds"
# settle <N>: wait SETTLE s after the asleep check, then check once more (limit 0: one reading) that databases 1..N are still asleep
settle() {
  echo "$(nowts) settle ${SETTLE}s before the reading (N=$1)" | tee -a "$D/asleep.log"
  sleep "$SETTLE"
  wait_asleep "$1" 0 | tee -a "$D/asleep.log" || die "databases did not stay asleep through the ${SETTLE}s settle (N=$1)"
}
wait_asleep 0 | tee -a "$D/asleep.log" || die "the asleep check failed before the zero reading"
settle 0
bash "$H/mem.sh" zero 0 "$K" "$G" || die "memory reading failed (N=0)"
for N in ${BENCH_POINTS:-150 300 600}; do
  bash "$BENCH_ROOT/provision/pgbench-init.sh" $((prev+1)) "$N" || die "pgbench-init $((prev+1))..$N failed"
  wait_b_ready | tee -a "$D/asleep.log" || die "standby did not catch up (N=$N)"
  wait_asleep "$N" | tee -a "$D/asleep.log" || die "databases did not go to sleep (N=$N)"
  settle "$N"
  bash "$H/mem.sh" loaded "$N" "$K" "$G" || die "memory reading failed (N=$N)"; prev=$N
done
echo "idle done $(nowts)"
