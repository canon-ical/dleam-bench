#!/bin/bash
# One memory reading of the Primary and the Sync Standby, repeated K times G seconds apart.
#   used_kb   host-wide MemTotal - MemAvailable (/proc/meminfo)
#   core_*    sum over wbxcore processes of Pss_Anon / Pss_Shmem (/proc/<pid>/smaps_rollup)
#   front_*   the same for the front proxy (beam.smp)
# usage: mem.sh <label> <N databases> [K=3] [G=15]      env: BENCH_OUT BENCH_P_SSH BENCH_B_SSH (empty = this machine),
#        optional BENCH_NO_B=1 (Primary only) BENCH_CORE_PROC (wbxcore) BENCH_FRONT_PROC (beam.smp) BENCH_MEM_SUDO ("sudo -n")
# Appends to $BENCH_OUT/idle/mem.tsv: label N role read ts used_kb core_pss_anon_kb core_pss_shmem_kb front_pss_anon_kb front_pss_shmem_kb
. "$(dirname "$0")/../lib/common.sh"; need BENCH_OUT; L=${1:?label}; N=${2:?N}; K=${3:-3}; G=${4:-15}
mkdir -p "$BENCH_OUT/idle"; F=$BENCH_OUT/idle/mem.tsv
[ -s "$F" ] || printf 'label\tN\trole\tread\tts\tused_kb\tcore_pss_anon_kb\tcore_pss_shmem_kb\tfront_pss_anon_kb\tfront_pss_shmem_kb\n' > "$F"
CP=${BENCH_CORE_PROC:-wbxcore}; FP=${BENCH_FRONT_PROC:-beam.smp}
# smaps_rollup of another user's process needs root; the script runs under BENCH_MEM_SUDO on the node
READ='awk "/^MemTotal/{t=\$2}/^MemAvailable/{a=\$2}END{print t-a}" /proc/meminfo
sm() { local s=0 a=0 p x y; for p in $(pgrep -x "$1"); do read x y < <(awk "/^Pss_Anon:/{a=\$2}/^Pss_Shmem:/{s=\$2}END{print a+0, s+0}" /proc/$p/smaps_rollup 2>/dev/null); a=$((a+${x:-0})); s=$((s+${y:-0})); done; echo "$a $s"; }
sm '"$CP"'
sm '"$FP"
B64=$(printf '%s' "$READ" | base64 -w0)
for k in $(seq 1 "$K"); do
  for role in P B; do
    [ "$role" = B ] && [ "${BENCH_NO_B:-0}" = 1 ] && continue
    var=BENCH_${role}_SSH
    o=$(onhost "${!var:-}" "echo $B64 | base64 -d | ${BENCH_MEM_SUDO-sudo -n} bash") || { echo "read failed on $role" >&2; continue; }
    used=$(sed -n 1p <<<"$o"); read -r ca cs < <(sed -n 2p <<<"$o"); read -r fa fs < <(sed -n 3p <<<"$o")
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$L" "$N" "$role" "$k" "$(nowts)" "$used" "$ca" "$cs" "$fa" "$fs" >> "$F"
  done
  [ "$k" -lt "$K" ] && sleep "$G"
done
echo "mem $L N=$N done"
