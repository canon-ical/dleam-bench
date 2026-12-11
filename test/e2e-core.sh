#!/bin/bash
# End-to-end functional check of Step 2 to Step 4 on one disposable Linux machine (the numbers are not benchmark results).
# Starts one core with SCRAM authentication and a test TLS front (test/tlsfront.py, self-signed CA, host name bench.test), then runs
# the same scripts as a real run with small sizes:
#   make -> provision/seed-cluster.sh (twice: the second run must create nothing) -> meta/header.sh -> idle/run.sh (which runs
#   provision/pgbench-init.sh) -> cold/run.sh (loopback and vm) -> baseline/run.sh -> isolation/ramp.sh -> isolation/run.sh
#   -> summarize/summarize.py
# Pass = every step exits 0, every CSV has sample rows, and summary.json / summary.md contain every metric. No latency or count
# thresholds are asserted.
# env (required): E2E_CORE_BIN (wbxcore) E2E_GUEST (guest.wasm) E2E_TEMPLATE (template data directory of the same build)
#                 E2E_COST_SQL E2E_DU_ENV (the service's cost-view SQL and its values, as installed on a cluster node; the seed runs them)
# env (optional): E2E_N (6 databases) E2E_OUT ($HOME/bench-e2e-out) E2E_PGBIN (/usr/lib/postgresql/19/bin)
#                 E2E_CORE_PORT (5612) E2E_TLS_PORT (5701)
# Needs: passwordless sudo (an OS user dleam-ops is created for the admin peer), python3, openssl, PostgreSQL 19 client and libpq-dev.
set -uo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
: "${E2E_CORE_BIN:?}" "${E2E_GUEST:?}" "${E2E_TEMPLATE:?}" "${E2E_COST_SQL:?}" "${E2E_DU_ENV:?}"
N=${E2E_N:-6}; OUT=${E2E_OUT:-$HOME/bench-e2e-out}; PGBIN=${E2E_PGBIN:-/usr/lib/postgresql/19/bin}
CP=${E2E_CORE_PORT:-5612}; TP=${E2E_TLS_PORT:-5701}; DD=$OUT/core; SOCK=/tmp/bench-e2e-sock; SW=$OUT/sweep-stats.txt
FAILS=0
step() { local name=$1; shift; echo "--- $name"; "$@"; local rc=$?; echo "--- $name rc=$rc"; [ $rc = 0 ] || FAILS=$((FAILS+1)); return $rc; }
check() { if eval "$2"; then echo "check ok: $1"; else echo "check FAILED: $1"; FAILS=$((FAILS+1)); fi; }
stop_all() {
  [ -f "$OUT/core.pid" ] && kill "$(cat "$OUT/core.pid")" 2>/dev/null
  [ -f "$OUT/tls.pid" ] && kill "$(cat "$OUT/tls.pid")" 2>/dev/null
  sleep 1
}
[ -d "$OUT" ] && stop_all
rm -rf "$OUT" "$SOCK"; mkdir -p "$OUT" "$SOCK"; chmod 0777 "$SOCK"; exec > >(tee "$OUT/e2e.log") 2>&1
echo "== e2e start $(date -u +%FT%TZ) N=$N"
export PATH=$PGBIN:$PATH
dpkg -s libpq-dev >/dev/null 2>&1 || sudo -n apt-get install -y -qq libpq-dev >/dev/null 2>&1 || echo "libpq-dev could not be installed"
id dleam-ops >/dev/null 2>&1 || sudo -n useradd -M -s /usr/sbin/nologin dleam-ops
( cd "$REPO" && make clean >/dev/null && make 2>&1 | tail -3 ) || exit 1
pg_config --version; pgbench --version

# core: SCRAM, enforcement on, short sweep so the test does not wait long
cp -a "$E2E_TEMPLATE" "$DD"; : > "$OUT/tenants.txt"; touch "$OUT/enforce.on"
( env WBX_AUTH=scram-sha-256 WBX_QUIET=1 WBX_MAX_CONNECTIONS=400 WBX_TENANTS="$OUT/tenants.txt" WBX_ENFORCE_FILE="$OUT/enforce.on" \
    WBX_SOCKET_DIR="$SOCK" WBX_ADMIN_SOCKET="$SOCK/admin.sock" WBX_ADMIN_OS_USER=dleam-ops \
    WBX_SWEEP_IDLE_MS=5000 WBX_REUSE_IDLE_S=1 WBX_SWEEP_STATS="$SW" \
    setsid "$E2E_CORE_BIN" "$E2E_GUEST" "$DD" "$CP" > "$OUT/core.log" 2>&1 & echo $! > "$OUT/core.pid" )
n=0; until [ -S "$SOCK/admin.sock" ] && (echo > /dev/tcp/127.0.0.1/$CP) 2>/dev/null; do sleep 0.3; n=$((n+1)); [ $n -gt 600 ] && { echo "core did not start"; tail -5 "$OUT/core.log"; exit 1; }; done
echo "core up"

# test TLS front: self-signed CA, server certificate for bench.test; a second CA for the negative check
T=$OUT/tls; mkdir -p "$T"
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$T/ca.key" -out "$T/ca.pem" -days 1 -subj "/CN=bench-e2e-ca" >/dev/null 2>&1
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$T/ca2.key" -out "$T/ca2.pem" -days 1 -subj "/CN=other-ca" >/dev/null 2>&1
openssl req -newkey rsa:2048 -nodes -keyout "$T/srv.key" -out "$T/srv.csr" -subj "/CN=bench.test" >/dev/null 2>&1
printf 'subjectAltName=DNS:bench.test\n' > "$T/san.cnf"
openssl x509 -req -in "$T/srv.csr" -CA "$T/ca.pem" -CAkey "$T/ca.key" -CAcreateserial -out "$T/srv.pem" -days 1 -extfile "$T/san.cnf" >/dev/null 2>&1
grep -q ' bench.test$' /etc/hosts || echo "127.0.0.1 bench.test" | sudo -n tee -a /etc/hosts >/dev/null
# sessions of the DDL role get the DDL lane, as on the production TCP endpoint; all others are data connections
( setsid python3 "$REPO/test/tlsfront.py" "$TP" "$CP" "$T/srv.pem" "$T/srv.key" dleam_ddl_ > "$OUT/tlsfront.log" 2>&1 & echo $! > "$OUT/tls.pid" )
n=0; until (echo > /dev/tcp/127.0.0.1/$TP) 2>/dev/null; do sleep 0.2; n=$((n+1)); [ $n -gt 100 ] && { echo "tls front did not start"; exit 1; }; done

R=$OUT/results
export BENCH_TARGETS=$OUT/targets.tsv BENCH_OUT=$R BENCH_SSLMODE=verify-full BENCH_SSLROOTCERT=$T/ca.pem
export BENCH_STATS_CMD="cat '$SW'" BENCH_NO_B=1 BENCH_FRONT_PROC=python3 BENCH_ASLEEP_LIMIT=180 BENCH_POLL_S=1
export BENCH_HOST=bench.test BENCH_PORT=$TP BENCH_ADMIN_SOCK=$SOCK/admin.sock BENCH_ADMIN_CONNINFO="host=$SOCK port=$CP user=dleam_admin"
# the cost-view files go where the admin OS user can read them (on a node they are under /opt/dleam-infra)
CD=/tmp/bench-e2e-cost; rm -rf "$CD"; install -d -m 755 "$CD"; install -m 644 "$E2E_COST_SQL" "$CD/tenant-cost.sql"; install -m 644 "$E2E_DU_ENV" "$CD/du.env"
export BENCH_NODE_PSQL=$PGBIN/psql BENCH_P_SUDO="sudo -n" BENCH_PAR=4 BENCH_COST_SQL=$CD/tenant-cost.sql BENCH_DU_ENV=$CD/du.env
export BENCH_BUNDLE=e2e-not-a-bundle BENCH_WBXCORE_PATH=$E2E_CORE_BIN BENCH_GUEST_PATH=$E2E_GUEST BENCH_REGION=e2e BENCH_P_TYPE=e2e
mkdir -p "$R"

# Step 2
step "seed (first run)" bash "$REPO/provision/seed-cluster.sh" "$N"
check "seed created every database" "grep -q '\"created\": $N' '$R/provision/seed.json'"
step "seed (second run)" bash "$REPO/provision/seed-cluster.sh" "$N"
check "second seed created nothing and every database has the plan" "grep -q '\"created\": 0' '$R/provision/seed.json' && grep -q '\"not_ready\": \[\]' '$R/provision/seed.json'"
check "seed found the service's role settings, admin membership and cost views on every database" "grep -q '\"roles_or_views_differ\": \[\]' '$R/provision/seed.json'"
check "targets has N rows with 20-character passwords" "[ \$(awk -F'\t' 'length(\$5)==20' '$BENCH_TARGETS' | wc -l) = $N ]"
check "DDL targets has N dleam_ddl_ rows with 20-character passwords" "[ \$(awk -F'\t' 'length(\$5)==20 && \$4 ~ /^dleam_ddl_/' '$OUT/targets-ddl.tsv' | wc -l) = $N ]"
echo "--- negative: the owner role (a data connection) cannot run DDL"
H1=$(head -1 "$BENCH_TARGETS" | cut -f3)
check "owner role session refuses CREATE TABLE with the DDL-connection error" "PGPASSWORD=\$(head -1 '$BENCH_TARGETS' | cut -f5) PGSSLMODE=verify-full PGSSLROOTCERT='$T/ca.pem' psql -X -q -h bench.test -p $TP -U \$H1 -d \$H1 -c 'create table e2e_t(i int)' > '$OUT/owner-ddl.txt' 2>&1; grep -q DDL '$OUT/owner-ddl.txt'"
Hd=$(head -1 "$OUT/targets-ddl.tsv" | cut -f4)
check "owner session gets statement_timeout 10s through the endpoint" "[ \"\$(PGPASSWORD=\$(head -1 '$BENCH_TARGETS' | cut -f5) PGSSLMODE=verify-full PGSSLROOTCERT='$T/ca.pem' psql -X -At -h bench.test -p $TP -U \$H1 -d \$H1 -c 'show statement_timeout')\" = 10s ]"
check "DDL role session gets statement_timeout 85s and runs as the owner" "[ \"\$(PGPASSWORD=\$(head -1 '$OUT/targets-ddl.tsv' | cut -f5) PGSSLMODE=verify-full PGSSLROOTCERT='$T/ca.pem' psql -X -At -h bench.test -p $TP -U \$Hd -d \$H1 -c 'select current_setting(\$\$statement_timeout\$\$) || \$\$ \$\$ || current_user')\" = \"85s \$H1\" ]"
step "header" bash "$REPO/meta/header.sh"
echo "--- negative: a wrong root certificate fails verify-full"
head -1 "$BENCH_TARGETS" > "$OUT/t1.tsv"
BENCH_SSLROOTCERT=$T/ca2.pem "$REPO/bin/probe" -t "$OUT/t1.tsv" -o "$OUT/neg.csv" -n 1 2>/dev/null
check "probe with the wrong CA records status 1" "tail -1 '$OUT/neg.csv' | cut -d, -f8 | grep -qx 1"

# Step 3
step "idle (loads the data)" env BENCH_POINTS="2 4 $N" BENCH_READS=2 BENCH_READ_GAP=1 bash "$REPO/idle/run.sh"
step "cold loopback" env BENCH_COLD_PLACE=loopback BENCH_HOSTADDR=127.0.0.1 BENCH_ROUNDS=2 BENCH_CONTROL_S=2 bash "$REPO/cold/run.sh"
step "cold vm" env BENCH_COLD_PLACE=vm bash "$REPO/cold/run.sh"
step "baseline" env BENCH_BASELINE_S=3 BENCH_WARMUP=20 bash "$REPO/baseline/run.sh"
step "isolation ramp" env BENCH_RAMP="2 $((N-1))" BENCH_RAMP_S=4 BENCH_SETTLE_S=1 bash "$REPO/isolation/ramp.sh"
step "isolation" env BENCH_ISO_LEVELS="2 $((N-1))" BENCH_SEG_B_S=4 BENCH_SEG_N_S=4 BENCH_WARM_S=2 BENCH_PAIRS=2 BENCH_RATE=2 BENCH_SETTLE_S=1 bash "$REPO/isolation/run.sh"

# Step 4
step "summarize" python3 "$REPO/summarize/summarize.py" "$R" > "$OUT/summarize.out"
for f in "$R"/provision/pgbench-init-*.log; do check "$(basename "$f") all ok" "! grep -q '^FAIL' '$f'"; done
for f in "$R"/cold-loopback/round1.csv "$R"/cold-loopback/round2.csv "$R"/cold-vm/round1.csv "$R"/baseline/read.csv "$R"/baseline/write.csv \
         "$R"/isolation/L2/seg-1-B.csv "$R"/isolation/L2/seg-1-N.csv "$R"/isolation/L2/seg-2-B.csv "$R"/isolation/L2/seg-2-N.csv "$R"/isolation/L$((N-1))/seg-2-N.csv "$R"/isolation/ramp-2.csv; do
  check "$(basename "$(dirname "$f")")/$(basename "$f") has sample rows" "[ \$(tail -n +2 '$f' | wc -l) -gt 0 ]"
done
check "cold round 1 has warm control rows" "grep -q ',warm,' '$R/cold-loopback/round1.csv'"
check "the load runner left no password file" "[ -d '$R/load' ] && [ ! -e '$R/load/.pgpass' ]"
check "the list question's tables are on q's database, with the rows the setup builds" "grep -q '\"bench_items_rows\": 10000' '$R/isolation/q.json'"
check "idle has readings at every point" "[ \$(cut -f2 '$R/idle/mem.tsv' | tail -n +2 | sort -u | wc -l) = 4 ]"
check "noisy segments ran background load" "python3 -c 'import json,sys; sys.exit(0 if json.load(open(\"$R/isolation/L2/seg-1-N.load.json\"))[\"dbs_reported\"] > 0 else 1)'"
check "summary.json has every metric" "python3 -c 'import json,sys; j=json.load(open(\"$R/summary.json\")); sys.exit(0 if all(k in j for k in (\"cold\",\"idle\",\"baseline\",\"isolation\",\"suite\")) and \"lp\" in j[\"cold\"] and \"lp\" in j[\"idle\"] and \"lp\" in j[\"isolation\"] else 1)'"
for w in "COLD START" "IDLE FOOTPRINT" "ISOLATION P99" "Neighbours" "PG 19 SUITE" "PK point read" "Sync write COMMIT" "Primary loopback" "Same-region VM, TCP" "Ramp"; do
  check "summary.md has '$w'" "grep -q '$w' '$R/summary.md'"
done
head -12 "$R/summary.md"
stop_all
echo "== e2e end $(date -u +%FT%TZ) failures=$FAILS"
[ "$FAILS" = 0 ]
