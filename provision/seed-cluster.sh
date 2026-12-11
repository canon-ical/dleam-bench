#!/bin/bash
# Step 2: create the benchmark databases on the Primary and write targets.tsv. Creation only; no tables (pgbench-init.sh fills them).
# For each of <prefix>0001 .. <prefix><N> (default bench0001 .. bench0600):
#   1. name + 20-character random password in targets.tsv (provision/make-targets.sh)
#   2. route registration (when BENCH_ROUTE_URL is set): POST /v1/reserve {database, role, owner} to the routing table.
#      The returned tenant id gives the client host name <tenant id>.<BENCH_PG_DOMAIN>, which is written to targets.tsv, and,
#      when BENCH_EDGE_ZONE is set, the HTTPS endpoint https://<tenant id>.<BENCH_EDGE_ZONE>/sql in the 6th column (edge/run.sh).
#      The HTTPS host is not derived from the TCP host: the edge accepts only <tenant id>.<zone>
#   3. on the Primary, the same steps as the service's own provisioning of a database:
#      - through the node's admin socket: `create <db> id=<uuid>` (skipped when the database exists)
#      - the owner role and the DDL role dleam_ddl_<db> (LOGIN, SCRAM-SHA-256 verifiers computed here; passwords are never sent;
#        the DDL role is a member of the owner and runs as the owner, so the tables it creates belong to the owner), with the
#        service's per-role statement_timeout (owner 10s, DDL role 85s), and the admin role made a member of the owner
#      - `plan <db> frame.plan=<plan>` (skipped when the plan is already set)
#      - the per-database cost views: the node's tenant-cost.sql with the node's du.env values, run as the admin role
#   4. read `list` back and check every database exists with the plan, and check the roles and the cost views
# Running it again converges to the same state: existing databases, reservations, passwords and plans are kept.
#
# usage: seed-cluster.sh [N=600] [prefix=bench]
# env:  BENCH_TARGETS and BENCH_DDL_TARGETS (written)  BENCH_PLAN (paid)  BENCH_PAR (8, parallel owner-role sessions on the node)
#       BENCH_P_SSH (ssh destination of the Primary, empty = this machine)  BENCH_P_SUDO ("sudo -n"; the node part runs as root)
#       BENCH_ADMIN_SOCK (/run/dleam/admin.sock)  BENCH_ADMIN_OS_USER (dleam-ops)  BENCH_NODE_PSQL (psql)
#       BENCH_ADMIN_CONNINFO ("host=/run/dleam-core port=7432 user=dleam_admin", the core's Unix socket on a cluster node;
#       peer authentication as BENCH_ADMIN_OS_USER)
#       BENCH_COST_SQL (/opt/dleam-infra/cost/tenant-cost.sql)  BENCH_DU_ENV (/opt/dleam-infra/du.env): files on the node
#   route registration: BENCH_ROUTE_URL  BENCH_ROUTE_KEY_FILE (file holding the bearer key)  BENCH_ROUTE_CLUSTER (owner cluster name)
#                       BENCH_PG_DOMAIN (client host = <tenant id>.<domain>)  BENCH_EDGE_ZONE (optional, e.g. dleam.io)
#   without route registration: BENCH_HOST (the host column of every row)
. "$(dirname "$0")/../lib/common.sh"; need BENCH_TARGETS
N=${1:-600}; PFX=${2:-bench}; PLAN=${BENCH_PLAN:-paid}
[[ $PLAN =~ ^[a-z][a-z0-9_]{0,31}$ ]] || die "BENCH_PLAN must be a plan name"
if [ -n "${BENCH_ROUTE_URL:-}" ]; then need BENCH_ROUTE_KEY_FILE BENCH_ROUTE_CLUSTER BENCH_PG_DOMAIN; [ -r "$BENCH_ROUTE_KEY_FILE" ] || die "cannot read BENCH_ROUTE_KEY_FILE"
else need BENCH_HOST; fi
bash "$BENCH_ROOT/provision/make-targets.sh" "$N" "$PFX" || die "make-targets failed"
LOG=${BENCH_OUT:+$BENCH_OUT/provision}; LOG=${LOG:-$(dirname "$BENCH_TARGETS")}; mkdir -p "$LOG"

# 2. route registration (contract order: reserve the name first, then create on the node)
if [ -n "${BENCH_ROUTE_URL:-}" ]; then
  python3 -I - "$BENCH_TARGETS" "$N" "$BENCH_ROUTE_URL" "$BENCH_ROUTE_KEY_FILE" "$BENCH_ROUTE_CLUSTER" "$BENCH_PG_DOMAIN" "$(ddl_targets)" "${BENCH_EDGE_ZONE:-}" <<'PY' || die "route registration failed"
import json, os, sys, urllib.request, urllib.error
path, n, url, keyf, cluster, dom, ddlpath = sys.argv[1], int(sys.argv[2]), sys.argv[3].rstrip("/"), sys.argv[4], sys.argv[5], sys.argv[6], sys.argv[7]
zone = sys.argv[8]
key = open(keyf).read().strip()
rows = [l.rstrip("\n").split("\t") for l in open(path) if l.strip() and not l.startswith("#")]
fresh = 0
for r in rows[:n]:
    body = json.dumps({"database": r[2], "role": r[3], "owner": cluster}).encode()
    req = urllib.request.Request(url + "/v1/reserve", data=body, method="POST",
                                 headers={"authorization": "Bearer " + key, "content-type": "application/json", "user-agent": os.environ["BENCH_UA"]})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp: code, j = resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        sys.exit(f"reserve {r[2]}: HTTP {e.code} {e.read()[:300]!r}")
    if code not in (200, 201): sys.exit(f"reserve {r[2]}: HTTP {code}")
    fresh += code == 201
    tid = j["tenant"]["tenant_id"]; r[0] = tid + "." + dom
    if zone: r[5:] = ["https://%s.%s/sql" % (tid, zone)]
def save(p, rs):
    tmp = p + ".tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        for r in rs: f.write("\t".join(r) + "\n")
    os.replace(tmp, p)
save(path, rows)
host = {r[2]: r[0] for r in rows}
drows = [l.rstrip("\n").split("\t") for l in open(ddlpath) if l.strip() and not l.startswith("#")]
for r in drows: r[0] = host.get(r[2], r[0])
save(ddlpath, drows)
print(f"route: {min(n, len(rows))} names reserved ({fresh} new)", file=sys.stderr)
PY
fi

# 3. node part: JSON lines {db, role, verifier} on stdin of a root python on the Primary
NODE_PY=$(cat <<'PY'
import concurrent.futures, json, socket, subprocess, sys, uuid
sock, osuser, conninfo, psql, plan, par, cost_sql, du_env = sys.argv[1:9]
OWNER_TIMEOUT, DDL_TIMEOUT, ADMIN_TIMEOUT = "10s", "85s", "120s"
# the admin session first resets what a database owner could have set as session defaults (as the service's worker does)
GUARD = ("SET ROLE NONE; SET search_path = pg_catalog, pg_temp; SET statement_timeout = '%s'; SET lock_timeout = '%s';"
         " SET default_transaction_read_only = off; SET default_transaction_isolation = 'read committed';"
         " SET idle_in_transaction_session_timeout = 0; SET standard_conforming_strings = on; SET transaction_timeout = 0;"
         " SET idle_session_timeout = 0;\n" % (ADMIN_TIMEOUT, ADMIN_TIMEOUT))
du = {}
for line in open(du_env):
    k, _, v = line.strip().partition("=")
    if k in ("DLEAM_DU_PAGES", "DLEAM_DU_WAL_BYTES", "DLEAM_DU_FPI_BYTES"): du[k] = v
if len(du) != 3 or not all(v.isdigit() and 0 < len(v) <= 9 and v[0] != "0" for v in du.values()): sys.exit("du.env: three positive integers expected")
open(cost_sql).close()
def adm(cmd):
    s = socket.socket(socket.AF_UNIX); s.settimeout(960); s.connect(sock); s.sendall((cmd + "\n").encode()); b = b""
    while not b.endswith(b"\n"):
        c = s.recv(65536)
        if not c: break
        b += c
    s.close(); return json.loads(b.decode() or "{}")
def listing():
    l = adm("list")
    if not l.get("ok"): sys.exit("list: " + json.dumps(l)[:300])
    return {t["db"]: t for t in l.get("tenants", [])}
SQL = """DO $b$
DECLARE r text := '{role}'; v text := '{ver}'; d text := '{ddl}'; dv text := '{dver}';
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = r) THEN
    EXECUTE format('ALTER ROLE %I LOGIN PASSWORD %L', r, v);
  ELSIF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'dleam_owner') THEN
    EXECUTE format('ALTER ROLE dleam_owner RENAME TO %I', r);
    EXECUTE format('ALTER ROLE %I LOGIN PASSWORD %L', r, v);
  ELSE
    EXECUTE format('CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', r, v);
  END IF;
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = d) THEN
    EXECUTE format('ALTER ROLE %I LOGIN PASSWORD %L', d, dv);
  ELSE
    EXECUTE format('CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT', d, dv);
  END IF;
  EXECUTE format('ALTER ROLE %I SET statement_timeout = %L', r, '{owner_to}');
  EXECUTE format('GRANT %I TO %I WITH INHERIT TRUE, SET TRUE', r, d);
  EXECUTE format('ALTER ROLE %I SET role = %L', d, r);
  EXECUTE format('ALTER ROLE %I SET statement_timeout = %L', d, '{ddl_to}');
  EXECUTE format('GRANT %I TO dleam_admin WITH INHERIT TRUE, SET TRUE', r);
END $b$;
"""
items = [json.loads(l) for l in sys.stdin if l.strip()]
have = listing(); made = 0
for it in items:
    if it["db"] not in have:
        r = adm("create %s id=%s" % (it["db"], uuid.uuid4()))
        if not r.get("ok"): sys.exit("create %s: %s" % (it["db"], json.dumps(r)[:300]))
        made += 1
def asadmin(db, args, stdin=None):
    return subprocess.run(["runuser", "-u", osuser, "--", psql, "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", "%s dbname=%s" % (conninfo, db)] + args,
                          input=stdin, text=True, capture_output=True, timeout=300, **({} if stdin is not None else {"stdin": subprocess.DEVNULL}))
def role(it):
    p = asadmin(it["db"], [], GUARD + SQL.format(role=it["role"], ver=it["verifier"], ddl=it["ddl_role"], dver=it["ddl_verifier"],
                                                 owner_to=OWNER_TIMEOUT, ddl_to=DDL_TIMEOUT))
    return it["db"], p.returncode, p.stderr.strip()[-300:]
# cost views: refuse when schema dleam or extensions belongs to (or lets CREATE to) a role that is neither superuser nor the admin
# role, or when pg_stat_statements sits in another schema; then run tenant-cost.sql (idempotent) as the service does
COST_CHECK = """SELECT coalesce((SELECT n.nspname FROM pg_catalog.pg_extension e JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
  WHERE e.extname = 'pg_stat_statements' AND n.nspname <> 'extensions'), '') || coalesce((SELECT string_agg(n.nspname, ',')
  FROM pg_catalog.pg_namespace n JOIN pg_catalog.pg_roles o ON o.oid = n.nspowner WHERE n.nspname IN ('dleam', 'extensions')
   AND (NOT (o.rolsuper OR o.rolname = 'dleam_admin') OR EXISTS (SELECT 1 FROM pg_catalog.aclexplode(n.nspacl) a
        LEFT JOIN pg_catalog.pg_roles r ON r.oid = a.grantee WHERE a.privilege_type = 'CREATE'
         AND (a.grantee = 0 OR NOT (r.rolsuper OR r.rolname = 'dleam_admin'))))), '')"""
def cost(it):
    p = asadmin(it["db"], ["-At", "-c", GUARD + COST_CHECK])
    if p.returncode != 0: return it["db"], p.returncode, p.stderr.strip()[-300:]
    if p.stdout.strip(): return it["db"], 1, "schema not owned by the service: " + p.stdout.strip()[:200]
    p = asadmin(it["db"], ["-v", "du_pages=" + du["DLEAM_DU_PAGES"], "-v", "du_wal=" + du["DLEAM_DU_WAL_BYTES"], "-v", "du_fpi=" + du["DLEAM_DU_FPI_BYTES"],
                           "-v", "pgss_closed=off", "-c", GUARD + "SET client_min_messages = warning", "-f", cost_sql])
    return it["db"], p.returncode, p.stderr.strip()[-300:]
CHECK = """SELECT (SELECT array_to_string(rolconfig, ',') FROM pg_catalog.pg_roles WHERE rolname = '{role}') || ' | ' ||
  (SELECT array_to_string(rolconfig, ',') FROM pg_catalog.pg_roles WHERE rolname = '{ddl}') || ' | ' ||
  pg_catalog.pg_has_role('dleam_admin', '{role}', 'MEMBER')::text || ' ' || pg_catalog.pg_has_role('dleam_admin', '{role}', 'SET')::text || ' | ' ||
  (pg_catalog.to_regclass('dleam.query_cost') IS NOT NULL)::text"""
def check(it):
    p = asadmin(it["db"], ["-At", "-c", GUARD + CHECK.format(role=it["role"], ddl=it["ddl_role"])])
    want = "statement_timeout=%s | role=%s,statement_timeout=%s | true true | true" % (OWNER_TIMEOUT, it["role"], DDL_TIMEOUT)
    got = p.stdout.strip()
    return it["db"], 0 if p.returncode == 0 and got == want else 1, (p.stderr.strip() or got)[-300:]
with concurrent.futures.ThreadPoolExecutor(int(par)) as ex:
    bad = [x for x in ex.map(role, items) if x[1] != 0]
if bad: sys.exit("owner role failed on %d databases, first: %s" % (len(bad), bad[0]))
have = listing(); planned = 0
for it in items:
    if (have[it["db"]].get("plan") or {}).get("frame.plan") != plan:
        r = adm("plan %s frame.plan=%s" % (it["db"], plan))
        if not r.get("ok"): sys.exit("plan %s: %s" % (it["db"], json.dumps(r)[:300]))
        planned += 1
with concurrent.futures.ThreadPoolExecutor(int(par)) as ex:
    bad = [x for x in ex.map(cost, items) if x[1] != 0]
if bad: sys.exit("cost views failed on %d databases, first: %s" % (len(bad), bad[0]))
have = listing()
miss = [it["db"] for it in items if it["db"] not in have or (have[it["db"]].get("plan") or {}).get("frame.plan") != plan]
with concurrent.futures.ThreadPoolExecutor(int(par)) as ex:
    off = [x for x in ex.map(check, items) if x[1] != 0]
print(json.dumps({"databases": len(items), "created": made, "plan_applied": planned, "not_ready": miss[:20],
                  "roles_or_views_differ": [x[0] for x in off][:20], "first_difference": off[0][2] if off else "", "tenants_on_node": len(have)}))
sys.exit(1 if miss or off else 0)
PY
)
B64=$(printf '%s' "$NODE_PY" | base64 -w0)
python3 -I - "$BENCH_TARGETS" "$N" "$(ddl_targets)" <<'PY' | onhost "${BENCH_P_SSH:-}" "${BENCH_P_SUDO-sudo -n} python3 -I -c \"import base64;exec(base64.b64decode('$B64'))\" '${BENCH_ADMIN_SOCK:-/run/dleam/admin.sock}' '${BENCH_ADMIN_OS_USER:-dleam-ops}' '${BENCH_ADMIN_CONNINFO:-host=/run/dleam-core port=7432 user=dleam_admin}' '${BENCH_NODE_PSQL:-psql}' '$PLAN' '${BENCH_PAR:-8}' '${BENCH_COST_SQL:-/opt/dleam-infra/cost/tenant-cost.sql}' '${BENCH_DU_ENV:-/opt/dleam-infra/du.env}'" | tee "$LOG/seed.json"
import base64, hashlib, hmac, json, os, sys
path, n, ddlpath = sys.argv[1], int(sys.argv[2]), sys.argv[3]
b64 = lambda b: base64.b64encode(b).decode()
def verifier(pw, it=4096):
    salt = os.urandom(16); salted = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, it)
    ck = hmac.new(salted, b"Client Key", "sha256").digest(); sk = hmac.new(salted, b"Server Key", "sha256").digest()
    return "SCRAM-SHA-256$%d:%s$%s:%s" % (it, b64(salt), b64(hashlib.sha256(ck).digest()), b64(sk))
rows = [l.rstrip("\n").split("\t") for l in open(path) if l.strip() and not l.startswith("#")][:n]
ddl = {r[2]: r for r in (l.rstrip("\n").split("\t") for l in open(ddlpath) if l.strip() and not l.startswith("#"))}
for r in rows:
    d = ddl[r[2]]
    print(json.dumps({"db": r[2], "role": r[3], "verifier": verifier(r[4]), "ddl_role": d[3], "ddl_verifier": verifier(d[4])}))
PY
ps=("${PIPESTATUS[@]}")
[ "${ps[0]}" = 0 ] || die "verifier generation failed (rc=${ps[0]}); the node part saw only part of the list"
[ "${ps[1]}" = 0 ] || die "node part failed (rc=${ps[1]})"
echo "seed done $(nowts): $(ntargets) targets in $BENCH_TARGETS"
