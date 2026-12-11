#!/bin/bash
# The tables of `qprobe -m list`, created on the observed database q (targets line BENCH_Q_IDX) and on no other database: bench_customers
# (1,000 rows) and bench_items (10,000 rows, 100 per category 0..99, index (category, created_at DESC)); isolation/list-setup.sql.
# Idempotent: tables, index and rows that are there are left alone; then the tables are ANALYZEd and checked (1,000 and 10,000 rows, 100
# categories of 100 rows). A table that is there with other content stops the run (nothing is repaired). run.sh calls this once before it sends.
# It connects as the DDL role of q's database (targets-ddl.tsv, the row of the same database name), through the public endpoint.
# Output: $BENCH_OUT/isolation/q.json (the question, the mode and the row counts) and the same under "isolation" in $BENCH_OUT/header.json
#         when that file exists (meta/header.sh runs earlier and does not know the counts).
# env: BENCH_TARGETS BENCH_OUT, optional BENCH_Q_IDX (0) BENCH_DDL_TARGETS BENCH_SSLMODE BENCH_SSLROOTCERT BENCH_PSQL (psql)
. "$(dirname "$0")/../lib/common.sh"; need BENCH_TARGETS BENCH_OUT
Q=${BENCH_Q_IDX:-0}; PSQL=${BENCH_PSQL:-psql}; H=$BENCH_ROOT/isolation; D=$BENCH_OUT/isolation
db=$(rows 1 100000 | sed -n "$((Q+1))p" | cut -f3); [ -n "$db" ] || die "list-setup: no line $Q in $BENCH_TARGETS"
BENCH_TARGETS=$(ddl_targets); [ -s "$BENCH_TARGETS" ] || die "list-setup: no DDL targets file ($BENCH_TARGETS); run provision/seed-cluster.sh"
row=$(rows 1 100000 | awk -F'\t' -v d="$db" '$3 == d {print; exit}'); [ -n "$row" ] || die "list-setup: database $db is not in $BENCH_TARGETS"
IFS=$'\t' read -r h p d u _ <<<"$row"
PGP=$(mktemp); trap 'rm -f "$PGP"' EXIT; mkpgpass "$PGP"; pgenv "$PGP"
q() { "$PSQL" -X -q -v ON_ERROR_STOP=1 -h "$h" -p "$p" -U "$u" -d "$d" "$@"; }
q -1 -f "$H/list-setup.sql" >/dev/null || die "list-setup: creating the tables on $db failed"
q -c 'ANALYZE bench_customers' -c 'ANALYZE bench_items' || die "list-setup: ANALYZE on $db failed"
got=$(q -At -F ' ' -c "SELECT (SELECT count(*) FROM bench_customers), (SELECT count(*) FROM bench_items), (SELECT count(DISTINCT category) FROM bench_items), (SELECT min(c) FROM (SELECT count(*) c FROM bench_items GROUP BY category) x), (SELECT max(c) FROM (SELECT count(*) c FROM bench_items GROUP BY category) x)") \
  || die "list-setup: reading the tables of $db failed"
[ "$got" = "1000 10000 100 100 100" ] || die "list-setup: $db has other content than list-setup.sql builds (customers items categories min/max per category: $got, want 1000 10000 100 100 100)"
mkdir -p "$D"
python3 -I - "$D/q.json" "$BENCH_OUT/header.json" "$BENCH_ROOT/bin/qprobe" "$got" <<'PY'
import json, os, subprocess, sys
out, hdr, qp, got = sys.argv[1:5]; c, i = (int(x) for x in got.split()[:2])
sql = subprocess.check_output([qp, "-Q", "-m", "list"], text=True).strip()
q = {"mode": "list", "sql": sql, "bench_customers_rows": c, "bench_items_rows": i, "rows_per_category": 100}
json.dump(q, open(out, "w"), indent=1)
if os.path.exists(hdr):
    h = json.load(open(hdr)); h.setdefault("isolation", {})["q"] = q; json.dump(h, open(hdr, "w"), indent=1)
PY
echo "$(nowts) list tables ready on $db: bench_customers 1000 rows, bench_items 10000 rows"
