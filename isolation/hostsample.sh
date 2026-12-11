#!/bin/bash
# CPU utilisation of a node every G seconds (from /proc/stat), and optionally the standby lag.
# usage: hostsample.sh <role> <out.csv> <seconds> [G=5]     role P | B (via BENCH_P_SSH / BENCH_B_SSH) | C (this client, local)
#   BENCH_<role>_LAG_CMD, when set, is run on that node every sample; its last output line goes to the lag column (unit: as printed).
# CSV: ts,cpu_pct,lag
. "$(dirname "$0")/../lib/common.sh"; R=${1:?role}; O=${2:?out}; S=${3:?seconds}; G=${4:-5}
var=BENCH_${R}_SSH; H=${!var:-}; [ "$R" = C ] && H=""
lv=BENCH_${R}_LAG_CMD; LC_=${!lv:-}
echo "ts,cpu_pct,lag" > "$O"; end=$(( $(date +%s) + S ))
cpu() { onhost "$H" "head -1 /proc/stat"; }
prev=$(cpu)
while [ "$(date +%s)" -lt "$end" ]; do
  sleep "$G"; cur=$(cpu)
  p=$(python3 -c 'import sys
a=sys.argv[1].split()[1:];b=sys.argv[2].split()[1:]
A=list(map(int,a));B=list(map(int,b));dt=sum(B)-sum(A);idle=(B[3]+B[4])-(A[3]+A[4])
print(round(100*(dt-idle)/dt,1) if dt>0 else "")' "$prev" "$cur")
  lag=""; [ -n "$LC_" ] && lag=$(onhost "$H" "$LC_" 2>/dev/null | tail -1)
  echo "$(nowts),$p,$lag" >> "$O"; prev=$cur
done
