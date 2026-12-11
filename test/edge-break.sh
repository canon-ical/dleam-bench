#!/usr/bin/env bash
# Mutation check: break edge/ in one place at a time and see that test/edge-run.mjs fails in the group that should catch it.
# Copies edge/ and lib/ to a temp dir, replaces one string, runs test/edge-run.mjs against the copy.
#   bash test/edge-break.sh [regex on mutant names]      env: EDGE_WRANGLER (wrangler binary, required), EDGE_BREAK_DIR (work dir)
# Output: `KILLED <name>` when the run exits non-zero and every wanted group has an NG line, else `MISSED <name>`; exit 1 on any MISSED/NOMATCH.
set -uo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$here/.." && pwd)
only=${1:-.}
work=${EDGE_BREAK_DIR:-${TMPDIR:-/tmp}/edge-break-$(id -u)}
export EDGE_WRANGLER=${EDGE_WRANGLER:?EDGE_WRANGLER (wrangler binary) is required; test/edge-box.sh sets it}

# name@@file (under edge/)@@original string (must occur exactly once)@@replacement@@groups that must fail (comma separated)
mutants=(
  'B-a-no-auth-check@@worker.js@@    if (!authorized(request, env)) return reply({ error: "unauthorized" }, 401);@@@@auth'
  'B-b-any-bearer-accepted@@worker.js@@  return d === 0;@@  return true;@@auth'
  'B-c-off-by-one@@worker.js@@for (let i = 0; i < b.count; i++)@@for (let i = 0; i <= b.count; i++)@@shape,query'
  'B-d-no-colo@@worker.js@@colo: request.cf?.colo ?? null, @@@@shape'
  'B-e-concurrent-pair@@worker.js@@const s = await sample(b.targets[i % b.targets.length], b.mode);@@const s = await Promise.all([sample(b.targets[i % b.targets.length], b.mode), sample(b.targets[i % b.targets.length], b.mode)]).then((x) => x[0]);@@serial'
  'B-f-write-sends-read@@worker.js@@["UPDATE pgbench_accounts SET abalance = abalance + 1 WHERE aid = $1"@@["SELECT abalance FROM pgbench_accounts WHERE aid = $1"@@query'
  'B-g-no-connection-string@@worker.js@@"neon-connection-string": cs@@"x-ignored": cs@@query'
  'B-l-no-raw-text-header@@worker.js@@"neon-raw-text-output": "true", @@@@query,shape'
  'B-h-error-status-hidden@@worker.js@@status: res.status === 200 ? 0 : res.status@@status: 0@@err'
  'B-i-no-count-cap@@worker.js@@b.count < 1 || b.count > MAX_COUNT)@@b.count < 1)@@input'
  'B-j-run-ignores-asleep-check@@run.sh@@then wait_asleep "" "${BENCH_ASLEEP_LIMIT:-900}" | tee -a "$D/asleep.log" || die "cannot@@then true | tee -a "$D/asleep.log" || die "cannot@@run'
  'B-k-run-ignores-obs-idx@@run.sh@@make_body "$mode" "$n" x x "$obs"@@make_body "$mode" "$n" x x 0@@run'
  'B-m-run-ignores-warmup-failures@@run.sh@@      || die "$mode warm-up failed; no timed samples taken"@@      || true@@run'
)

fail=0
for m in "${mutants[@]}"; do
  name=${m%%@@*}; rest=${m#*@@}; file=${rest%%@@*}; rest=${rest#*@@}; from=${rest%%@@*}; rest=${rest#*@@}; to=${rest%%@@*}; want=${rest#*@@}
  [[ $name =~ $only ]] || continue
  t=$work/$name; rm -rf "$t"; mkdir -p "$t"
  cp -r "$repo/edge" "$t/edge"; rm -rf "$t/edge/.wrangler"; cp -r "$repo/lib" "$t/lib"
  n=$(FROM="$from" python3 -I -c 'import os,sys; print(open(sys.argv[1]).read().count(os.environ["FROM"]))' "$t/edge/$file")
  if [[ $n != 1 ]]; then echo "NOMATCH $name (the original string occurs $n times in $file)"; fail=1; continue; fi
  FROM="$from" TO="$to" python3 -I -c 'import os,sys; p=sys.argv[1]; s=open(p).read(); open(p,"w").write(s.replace(os.environ["FROM"], os.environ["TO"], 1))' "$t/edge/$file"
  EDGE_TREE=$t/edge node "$here/edge-run.mjs" > "$t/run.txt" 2>&1; rc=$?
  missed=()
  for g in ${want//,/ }; do grep -qE "^NG $g:" "$t/run.txt" || missed+=("$g"); done
  if [[ $rc != 0 && ${#missed[@]} == 0 ]]; then
    echo "KILLED  $name (rc $rc, NG lines: $(grep -cE '^NG ' "$t/run.txt"), wanted groups: $want) $(tail -n 1 "$t/run.txt")"
  else
    echo "MISSED  $name (rc $rc, groups without NG: ${missed[*]:-none}) $(tail -n 1 "$t/run.txt")"; fail=1
  fi
done
exit $fail
