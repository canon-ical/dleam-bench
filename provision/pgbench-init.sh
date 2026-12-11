#!/bin/bash
# Load the standard pgbench schema (pgbench -i -s 1: 100,000 pgbench_accounts rows, about 15 MB per database) into targets
# from..to (1-based, inclusive), BENCH_PAR (default 16) databases at a time, through the public endpoint (TLS, SCRAM), as the DDL
# role dleam_ddl_<db> of targets-ddl.tsv (the front runs DDL only on that role's sessions; the tables belong to the owner role).
# usage: pgbench-init.sh <from> <to>      env: BENCH_TARGETS BENCH_OUT, optional BENCH_PAR (16) BENCH_SSLMODE BENCH_SSLROOTCERT
# Writes $BENCH_OUT/provision/pgbench-init-<from>-<to>.log ("ok <db>" / "FAIL <db> <last line>") and exits 1 if any database failed.
. "$(dirname "$0")/../lib/common.sh"; need BENCH_TARGETS BENCH_OUT
A=${1:?usage: pgbench-init.sh <from> <to>}; Z=${2:?usage: pgbench-init.sh <from> <to>}
[[ $A =~ ^[0-9]+$ && $Z =~ ^[0-9]+$ ]] && [ "$A" -ge 1 ] && [ "$Z" -ge "$A" ] || die "from..to must be 1 <= from <= to"
BENCH_TARGETS=$(ddl_targets); [ -s "$BENCH_TARGETS" ] || die "no DDL targets file ($BENCH_TARGETS); run provision/seed-cluster.sh"
D=$BENCH_OUT/provision; mkdir -p "$D"; L=$D/pgbench-init-$A-$Z.log; : > "$L"
PGP=$(mktemp); mkpgpass "$PGP"; trap 'rm -f "$PGP"' EXIT; pgenv "$PGP"
rows "$A" "$Z" | cut -f1-4 | xargs -d '\n' -P "${BENCH_PAR:-16}" -I{} bash -c '
  IFS=$'"'\t'"' read -r h p d u <<<"$1"
  if o=$(pgbench -i -s 1 -q -h "$h" -p "$p" -U "$u" "$d" 2>&1); then echo "ok $d"; else echo "FAIL $d $(grep -m1 -iE "error|fatal" <<<"$o" || tail -1 <<<"$o")"; fi' _ {} >> "$L"
ok=$(grep -c '^ok ' "$L"); bad=$(grep -c '^FAIL ' "$L"); want=$((Z-A+1))
echo "pgbench-init $A..$Z: ok=$ok fail=$bad of $want"
[ "$bad" = 0 ] && [ "$ok" = "$want" ] || { grep '^FAIL ' "$L" | head -3 >&2; exit 1; }
