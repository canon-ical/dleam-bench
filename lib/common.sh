# Shared shell helpers. Every script sources this file: `. "$(dirname "$0")/../lib/common.sh"`.
# Endpoints, keys and passwords come from the environment and from targets.tsv (git-ignored). Nothing secret lives in this repo.
#
#   BENCH_TARGETS    targets.tsv: one database per line, TAB separated: host port dbname user password [edge_url]
#                    ('#' lines and blank lines are skipped). user is the database owner role (data connections)
#   BENCH_DDL_TARGETS the same for the DDL role dleam_ddl_<db> (default: targets-ddl.tsv next to targets.tsv). The front
#                    opens DDL (pgbench -i) only on sessions of that role; the owner role's sessions are data connections
#   BENCH_OUT        results directory of one run (results/<YYYY-MM-DD>-<bundle>)
#   BENCH_P_SSH      ssh destination of the Primary node ("user@host", may carry extra ssh options). Empty = this machine
#   BENCH_B_SSH      ssh destination of the Sync Standby node. Empty = this machine
#   BENCH_STATS_CMD  optional: a command that prints the whole sweep statistics file (the `total` line and one
#                    `tenant <db> state= active=` line per database). Default: read BENCH_SWEEP_STATS (default
#                    /run/dleam/sweep-stats.txt) on the Primary through BENCH_P_SSH, the whole file in one ssh call
set -uo pipefail
# The one place of the tools' version. Every HTTP request the shell runners send carries User-Agent: dleam-bench/<version>
# (the routing table sits behind Cloudflare, which refuses the default Python-urllib agent with 403, error code 1010).
# The Worker's own requests to /sql (edge/worker.js) are not changed: they carry the driver's headers only.
BENCH_VERSION=1; export BENCH_UA="dleam-bench/$BENCH_VERSION"
BENCH_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
die() { echo "bench: $*" >&2; exit 1; }
need() { local v; for v in "$@"; do [ -n "${!v:-}" ] || die "env $v is required"; done; }
# onhost <ssh dest or empty> <command string>: run one command string on a node (locally when the destination is empty)
onhost() { local h=$1; shift; if [ -z "$h" ]; then bash -c "$*"; else ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 $h "$*"; fi; }
nowts() { date -u +%FT%TZ; }
ntargets() { grep -v '^#' "$BENCH_TARGETS" | grep -c .; }
stats_text() {
  if [ -n "${BENCH_STATS_CMD:-}" ]; then bash -c "$BENCH_STATS_CMD"
  else onhost "${BENCH_P_SSH:-}" "cat '${BENCH_SWEEP_STATS:-/run/dleam/sweep-stats.txt}'"; fi
}
# asleep_verdict <want>: reads the sweep statistics file on stdin, prints one line "ok ..." or "no ...".
#   The verdict counts only the first <want> databases of targets (3rd column): each must have a `tenant <db>` line with
#   state=Swept and active=0; a database without a line counts as awake. Tenant lines of databases not in targets (the service's
#   own databases, e.g. the metering database, which stays awake) are not counted; their names and states are written after
#   "not counted:". Rows of targets after the first <want> are neither counted nor listed.
#   A file without any tenant line (an older core) falls back to the total line: swept_now >= want and active_now == 0.
asleep_verdict() {
  local want=$1
  awk -v want="$want" '
    phase != 2 { if ($0 ~ /^#/ || $0 == "") next; n++; split($0, c, "\t"); all[c[3]] = 1; if (n <= want) { tgt[c[3]] = 1; nt++ } next }
    $1 == "total" { total = $0; next }
    $1 == "tenant" {
      ten++; st = "?"; ac = "?"
      for (i = 3; i <= NF; i++) { if ($i ~ /^state=/) st = substr($i, 7); else if ($i ~ /^active=/) ac = substr($i, 8) }
      state[$2] = st; act[$2] = ac; if (!($2 in seen)) { seen[$2] = 1; order[++no] = $2 }
    }
    END {
      if (nt < want) { printf "no only %d databases in targets, want=%d\n", nt, want; exit }
      if (!ten) {
        s = ""; a = ""
        if (match(total, /swept_now=[0-9]+/)) s = substr(total, RSTART + 10, RLENGTH - 10)
        if (match(total, /active_now=[0-9]+/)) a = substr(total, RSTART + 11, RLENGTH - 11)
        printf "%s no tenant lines, total line: %s\n", (s != "" && a != "" && s + 0 >= want && a + 0 == 0) ? "ok" : "no", total; exit
      }
      bad = 0; miss = 0; list = ""
      for (d in tgt) {
        if (!(d in state)) { miss++; if (bad + miss <= 10) list = list " " d "=missing"; continue }
        if (state[d] != "Swept" || act[d] != "0") { bad++; if (bad + miss <= 10) list = list " " d "=" state[d] "/active=" act[d] }
      }
      other = ""; for (k = 1; k <= no; k++) { d = order[k]; if (!(d in all)) other = other " " d "=" state[d] "/active=" act[d] }
      printf "%s targets asleep %d/%d (awake %d, no line %d)%s; not counted:%s\n", (bad + miss) ? "no" : "ok", nt - bad - miss, nt, bad, miss,
        (bad + miss) ? ";" list : "", other == "" ? " none" : other
    }' "$BENCH_TARGETS" phase=2 -
}
# wait_asleep [want] [limit_s]: poll the sweep statistics until the first <want> databases of targets are asleep (asleep_verdict).
#   want defaults to the number of targets; 0 checks nothing of targets and passes (the service's own databases are not counted).
#   Never waits for a fixed time; it reads the statistics, every BENCH_POLL_S (5) s, up to limit_s (BENCH_ASLEEP_LIMIT, 900).
#   Both the ok line and the NOT reached line (the last reading: which databases were awake) go to stdout, so the runners'
#   `| tee -a asleep.log` keeps them in asleep.log.
wait_asleep() {
  need BENCH_TARGETS
  local want=${1:-} lim=${2:-${BENCH_ASLEEP_LIMIT:-900}} w=0 v=
  [ -n "$want" ] || want=$(ntargets)
  while :; do
    v=$(stats_text 2>/dev/null | asleep_verdict "$want")
    if [[ $v == ok* ]]; then echo "$(nowts) asleep ok want=$want: ${v#ok }"; return 0; fi
    [[ $v == "no only "* ]] && break   # fewer targets than want: waiting cannot help
    [ $w -ge "$lim" ] && break
    sleep "${BENCH_POLL_S:-5}"; w=$((w+${BENCH_POLL_S:-5}))
  done
  echo "$(nowts) asleep NOT reached after ${w}s (limit ${lim}s) want=$want: last=${v#no }"; return 1
}
# ctl_line <ssh dest or empty> <socket> <command>: one answer line of the core's control socket on that node (as root, BENCH_P_SUDO)
CTL_PY=$(printf '%s\n' 'import socket,sys' 's=socket.socket(socket.AF_UNIX);s.settimeout(30);s.connect(sys.argv[1]);s.sendall((sys.argv[2]+"\n").encode());b=b""' \
  'while not b.endswith(b"\n"):' '  c=s.recv(65536)' '  if not c: break' '  b+=c' 'print(b.decode().strip())' | base64 -w0)
ctl_line() { onhost "$1" "${BENCH_P_SUDO-sudo -n} python3 -I -c \"\$(echo $CTL_PY | base64 -d)\" '$2' '$3'"; }
hexfld() { grep -oE "(^| )$2=0x[0-9a-f]+" <<<"$1" | head -1 | cut -d= -f2; }
# wait_b_ready: the Sync Standby has applied everything the Primary has flushed (Step 3-1 checks it before every IDLE reading).
#   Default: the core's control socket (`role`) on both nodes: the Primary's flushed= is read once, then the Standby is polled until
#   its applied= reaches it. Sockets BENCH_P_CTL_SOCK / BENCH_B_CTL_SOCK (default /run/dleam/ctl.sock), through BENCH_P_SSH /
#   BENCH_B_SSH as root. BENCH_B_READY_CMD, when set, replaces the default: a command that exits 0 once the standby caught up.
#   BENCH_NO_B=1 (a setup without a standby) skips the check. Limit BENCH_ASLEEP_LIMIT (900 s).
wait_b_ready() {
  [ "${BENCH_NO_B:-0}" = 1 ] && { echo "$(nowts) standby check skipped (BENCH_NO_B=1)"; return 0; }
  local lim=${BENCH_ASLEEP_LIMIT:-900} w=0 p b want got
  if [ -n "${BENCH_B_READY_CMD:-}" ]; then
    while [ $w -le "$lim" ]; do bash -c "$BENCH_B_READY_CMD" >/dev/null 2>&1 && { echo "$(nowts) standby caught up (BENCH_B_READY_CMD)"; return 0; }; sleep 2; w=$((w+2)); done
    echo "$(nowts) standby did NOT catch up in ${lim}s (BENCH_B_READY_CMD)" >&2; return 1
  fi
  p=$(ctl_line "${BENCH_P_SSH:-}" "${BENCH_P_CTL_SOCK:-/run/dleam/ctl.sock}" role 2>&1)
  want=$(hexfld "$p" flushed)
  [[ $p == role=primary* && -n $want ]] || { echo "$(nowts) cannot read the Primary's flushed position (role): ${p:0:200}" >&2; return 1; }
  while [ $w -le "$lim" ]; do
    b=$(ctl_line "${BENCH_B_SSH:-}" "${BENCH_B_CTL_SOCK:-/run/dleam/ctl.sock}" role 2>&1); got=$(hexfld "$b" applied)
    if [[ $b == role=standby* && -n $got ]] && [ $((got)) -ge $((want)) ]; then echo "$(nowts) standby caught up: applied=$got >= primary flushed=$want"; return 0; fi
    sleep 2; w=$((w+2))
  done
  echo "$(nowts) standby did NOT catch up in ${lim}s: primary flushed=$want, standby: ${b:0:200}" >&2; return 1
}
# mkpgpass <file>: write a .pgpass from targets, so psql and pgbench never see a password on the command line
mkpgpass() { ( umask 077; awk -F'\t' '!/^#/ && NF>=5 {print $1":"$2":"$3":"$4":"$5}' "$BENCH_TARGETS" > "$1" ); }
# pgenv <pgpass file>: libpq environment for psql and pgbench (TLS verify-full by default)
pgenv() {
  export PGPASSFILE=$1 PGSSLMODE=${BENCH_SSLMODE:-verify-full} PGCONNECT_TIMEOUT=${BENCH_CONNECT_TIMEOUT:-60}
  if [ -n "${BENCH_SSLROOTCERT:-}" ]; then export PGSSLROOTCERT=$BENCH_SSLROOTCERT; else unset PGSSLROOTCERT; fi
  if [ -n "${BENCH_HOSTADDR:-}" ]; then export PGHOSTADDR=$BENCH_HOSTADDR; else unset PGHOSTADDR; fi
}
ddl_targets() { echo "${BENCH_DDL_TARGETS:-${BENCH_TARGETS%.tsv}-ddl.tsv}"; }
# rows <from> <to>: targets lines from..to (1-based, inclusive), comments removed
rows() { grep -v '^#' "$BENCH_TARGETS" | grep . | sed -n "${1},${2}p"; }
