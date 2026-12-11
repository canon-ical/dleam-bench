#!/bin/bash
# Write targets.tsv for <prefix>0001 .. <prefix><N>: host port dbname user password (TAB separated, file mode 0600), and
# targets-ddl.tsv (BENCH_DDL_TARGETS) with the DDL role dleam_ddl_<db> and its own password.
# usage: make-targets.sh <N> [prefix=bench]      env: BENCH_TARGETS (the file to write), BENCH_HOST (host column for new rows,
#        default "-": seed-cluster.sh fills it with <tenant id>.<BENCH_PG_DOMAIN>), BENCH_PORT (5432)
# Idempotent: rows already in the file keep their host and password (and any extra columns). New rows get a 20-character
# random password. The owner role has the same name as the database. Passwords never leave these files.
. "$(dirname "$0")/../lib/common.sh"; need BENCH_TARGETS
N=${1:?usage: make-targets.sh <N> [prefix]}; P=${2:-bench}
[[ $N =~ ^[0-9]+$ ]] && [ "$N" -ge 1 ] && [ "$N" -le 9999 ] || die "N must be 1..9999"
[[ $P =~ ^[a-z][a-z0-9_]{0,30}$ ]] || die "prefix must match ^[a-z][a-z0-9_]{0,30}$"
python3 -I - "$BENCH_TARGETS" "$(ddl_targets)" "$N" "$P" "${BENCH_HOST:--}" "${BENCH_PORT:-5432}" <<'PY'
import os, secrets, string, sys
main, ddl, n, prefix, host, port = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5], sys.argv[6]
alnum = string.ascii_letters + string.digits
def write(path, user_of):
    old = {}
    if os.path.exists(path):
        for ln in open(path):
            f = ln.rstrip("\n").split("\t")
            if ln.startswith("#") or len(f) < 5: continue
            old[f[2]] = f
    out, kept = [], 0
    for i in range(1, n + 1):
        db = "%s%04d" % (prefix, i)
        if db in old: out.append(old[db]); kept += 1
        else: out.append([host, port, db, user_of(db), "".join(secrets.choice(alnum) for _ in range(20))])
    tmp = path + ".tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        for r in out: f.write("\t".join(r) + "\n")
    os.replace(tmp, path)
    print(f"targets: {len(out)} rows ({kept} kept, {len(out) - kept} new) -> {path}", file=sys.stderr)
write(main, lambda db: db)
write(ddl, lambda db: "dleam_ddl_" + db)
PY
