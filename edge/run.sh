#!/bin/bash
# Calls the measuring Worker (edge/worker.js) and writes edge CSVs: $BENCH_OUT/edge/{cold,read,write}.csv, one row per sample.
#   cold : EDGE_COLD_CHUNKS calls (default 4) x EDGE_COLD_PER distinct databases (default 50) = 200 samples, one SELECT 1 each.
#          Before every call every database of the targets is checked asleep (wait_asleep from lib/common.sh, via BENCH_STATS_CMD).
#   read / write : EDGE_WARMUP (default 200, as baseline/run.sh) discarded queries (all must succeed, else run.sh stops), then EDGE_READ_N / EDGE_WRITE_N (default 1000) timed queries, serial,
#          against one database (row EDGE_OBS_IDX of the targets file, 0-based like qprobe -i; default 0).
# env: EDGE_URL (the Worker's .../bench URL)  BENCH_TOKEN (Bearer secret)  BENCH_TARGETS (targets.tsv: host port db user password [url])  BENCH_OUT
#      optional: EDGE_MODES ("cold read write")  EDGE_URL_TEMPLATE (default https://{host}/sql; a 6th column in targets.tsv overrides it)
#               EDGE_SEED (100)  BENCH_SKIP_ASLEEP=1 (skip the asleep check; for dry runs)  BENCH_ASLEEP_LIMIT (900)
# CSV columns follow the other tools' CSVs, plus colo (the Cloudflare data center that ran the Worker):
#   cold : round,kind,seq,db,addr,dns_us,total_us,status,err,colo      (round = call number; addr and dns_us are empty: the Worker cannot split them out)
#   read/write : seq,sched_ms,lat_us,lag_us,status,err,colo             (sched_ms and lag_us are empty: closed loop, concurrency 1)
#   status: 0 = HTTP 200, else the HTTP status, -1 = fetch threw. Timer resolution inside Workers is about 1 ms.
. "$(dirname "$0")/../lib/common.sh"; need EDGE_URL BENCH_TOKEN BENCH_TARGETS BENCH_OUT
D=$BENCH_OUT/edge; mkdir -p "$D"; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; chmod 700 "$T"
# the token and the passwords go through files, never through argv
printf 'header = "Authorization: Bearer %s"\n' "$BENCH_TOKEN" > "$T/curl.cfg"
call() { # $1 = request body file, $2 = response file
  curl -sS -A "$BENCH_UA" -K "$T/curl.cfg" -H 'Content-Type: application/json' --max-time "${EDGE_CALL_TIMEOUT:-900}" -o "$2" -w '%{http_code}' --data-binary @"$1" "$EDGE_URL"
}
# make_body <mode> <count> <rows...>: rows = indices into targets (0-based) -> $T/body.json
make_body() { python3 -I - "$1" "$2" "$BENCH_TARGETS" "${EDGE_URL_TEMPLATE:-https://{host}/sql}" "${@:5}" > "$T/body.json" <<'PY'
import csv, json, sys
mode, count, path, tmpl, idx = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], [int(i) for i in sys.argv[5:]]
rows = [r for r in csv.reader(open(path), delimiter="\t") if r and not r[0].startswith("#") and len(r) >= 5]
t = [{"url": (rows[i][5] if len(rows[i]) > 5 and rows[i][5] else tmpl.replace("{host}", rows[i][0])),
      "db": rows[i][2], "user": rows[i][3], "password": rows[i][4]} for i in idx]
print(json.dumps({"mode": mode, "count": count, "targets": t}))
PY
}
# to_csv <kind> <round> <out.csv> <first seq> <db names file>: response $T/res.json -> rows appended
to_csv() { python3 -I - "$@" "$T/res.json" <<'PY'
import csv, json, sys
kind, rnd, out, seq0, names, res = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5], sys.argv[6]
r = json.load(open(res)); dbs = open(names).read().split()
assert len(r["lat_ms"]) == len(r["status"]) == len(r["err"]) == r["n"], "response arrays differ in length"
colo = r.get("colo") or ""
with open(out, "a", newline="") as f:
    w = csv.writer(f, lineterminator="\n")
    if f.tell() == 0: w.writerow(["round", "kind", "seq", "db", "addr", "dns_us", "total_us", "status", "err", "colo"] if kind == "cold" else ["seq", "sched_ms", "lat_us", "lag_us", "status", "err", "colo"])
    for i, (ms, st, e) in enumerate(zip(r["lat_ms"], r["status"], r["err"])):
        us = round(ms * 1000)
        w.writerow([rnd, "cold", seq0 + i, dbs[i % len(dbs)], "", "", us, st, e, colo] if kind == "cold" else [seq0 + i, "", us, "", st, e, colo])
PY
}
nrows() { python3 -I -c 'import csv,sys; print(sum(1 for r in csv.reader(open(sys.argv[1], newline=""), delimiter="\t") if r and not r[0].startswith("#") and len(r) >= 5))' "$BENCH_TARGETS"; }
run_call() { # $1 = label for the saved raw reply
  code=$(call "$T/body.json" "$T/res.json") || die "curl failed ($1)"
  cp "$T/res.json" "$D/raw-$1.json"; [ "$code" = 200 ] || die "worker answered HTTP $code ($1): $(head -c 200 "$T/res.json")"
}
TOTAL=$(nrows); [ "$TOTAL" -ge 1 ] || die "no rows in $BENCH_TARGETS"
for mode in ${EDGE_MODES:-cold read write}; do
  case $mode in
  cold)
    per=${EDGE_COLD_PER:-50}; chunks=${EDGE_COLD_CHUNKS:-4}; [ $((per*chunks)) -le "$TOTAL" ] || die "cold needs $((per*chunks)) databases, targets has $TOTAL"
    order=$(python3 -I -c 'import random,sys; l=list(range(int(sys.argv[1]))); random.Random(int(sys.argv[2])).shuffle(l); print(*l[:int(sys.argv[3])])' "$TOTAL" "${EDGE_SEED:-100}" $((per*chunks)))
    rm -f "$D/cold.csv"; read -ra ord <<<"$order"
    for k in $(seq 1 "$chunks"); do
      if [ "${BENCH_SKIP_ASLEEP:-0}" != 1 ]; then wait_asleep "" "${BENCH_ASLEEP_LIMIT:-900}" | tee -a "$D/asleep.log" || die "cannot confirm the databases of the targets are asleep (call $k); no samples taken"; fi
      sel=("${ord[@]:$(((k-1)*per)):per}"); make_body cold "$per" x x "${sel[@]}" || die "cannot build the request"
      echo "cold call $k $(nowts)" >> "$D/calls.log"; run_call "cold-$k"
      python3 -I -c 'import csv,sys; r=[x for x in csv.reader(open(sys.argv[1]),delimiter="\t") if x and not x[0].startswith("#") and len(x)>=5]; print(*[r[int(i)][2] for i in sys.argv[2:]])' "$BENCH_TARGETS" "${sel[@]}" > "$T/names"
      to_csv cold "$k" "$D/cold.csv" $(((k-1)*per)) "$T/names"
    done ;;
  read|write)
    n=$([ "$mode" = read ] && echo "${EDGE_READ_N:-1000}" || echo "${EDGE_WRITE_N:-1000}"); obs=${EDGE_OBS_IDX:-0}
    [ "$obs" -lt "$TOTAL" ] || die "EDGE_OBS_IDX $obs is outside targets ($TOTAL rows)"
    rm -f "$D/$mode.csv"
    make_body "$mode" "${EDGE_WARMUP:-200}" x x "$obs" || die "cannot build the request"; echo "$mode warmup $(nowts)" >> "$D/calls.log"; run_call "$mode-warmup"
    # a failed warm-up query (wrong URL, password, header, refused route) would fail the same way in the timed run: stop here
    python3 -I -c 'import json,sys; s=json.load(open(sys.argv[1]))["status"]; b=[x for x in s if x != 0]; b and sys.exit("%d of %d warm-up queries failed, statuses %s" % (len(b), len(s), sorted(set(b))))' "$T/res.json" \
      || die "$mode warm-up failed; no timed samples taken"
    make_body "$mode" "$n" x x "$obs" || die "cannot build the request"; echo "$mode run $(nowts)" >> "$D/calls.log"; run_call "$mode"
    echo x > "$T/names"; to_csv "$mode" 1 "$D/$mode.csv" 0 "$T/names" ;;
  *) die "unknown mode $mode (cold, read, write)" ;;
  esac
done
echo "edge done $(nowts)"
