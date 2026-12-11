#!/bin/bash
# Compare the PG 19 suite results of stock PostgreSQL and of the core (Step 4; this repository only checks published outputs, it
# does not run the suite). Logic copied from the core repository's ci/regress at dleam-core 493b20ec (host and guest identical
# to the bundle core d86d8300; it differs from it only in ci/regress and the core's experiment scripts).
# usage: suite/compare.sh <stock dir> <core dir>
#   each dir holds regress.tsv and isolation.tsv (TAB separated: <test> <ok|not ok>); the core dir also holds regress.diffs and
#   isolation.diffs (pg_regress regression.diffs).
# prints, per suite:
#   regress    of the tests outside the declared list (suite/declared.txt), the share whose core status equals stock; the tests that
#              differ and the tests missing on the core
#   isolation  of the tests that pass on stock (no parallel workers) and are not declared, the share that pass on the core
# A not-ok core test whose diff hunks are all declared in suite/declared-hunks.txt counts as ok (suite/hunks.py).
#   env DECL (declared.txt) HUNKS (declared-hunks.txt): alternative declaration files
set -uo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
A=${1:-}; B=${2:-}
[ -d "$A" ] && [ -d "$B" ] || { echo "usage: compare.sh <stock dir> <core dir>" >&2; exit 2; }
HUNKS=${HUNKS:-$HERE/declared-hunks.txt}; DECLF=${DECL:-$HERE/declared.txt}
for suite in regress isolation; do
  fa=$A/$suite.tsv; fb=$B/$suite.tsv
  if [ ! -f "$fa" ] || [ ! -f "$fb" ]; then echo "== $suite: no results (stock: $fa / core: $fb)"; continue; fi
  label=$suite; [ $suite = isolation ] && label="isolation (stock without parallel workers)"
  hk=$(python3 -I "$HERE/hunks.py" "$HUNKS" $suite "$B/$suite.diffs" | tr '\t\n' ' ;')
  awk -F'\t' -v suite=$suite -v label="$label" -v declfile="$DECLF" -v dname="$(basename "$DECLF")" -v hk="$hk" -v hname="$(basename "$HUNKS")" '
    BEGIN {
      nh=split(hk, hl, ";")
      for (i=1;i<=nh;i++) { if (hl[i]=="") continue; split(hl[i], hw, " "); if (hw[1]=="ok") hok[hw[2]]=hw[3]; else if (hw[1]=="out") hout[hw[2]]=hw[3] "/" hw[4] }
      while ((getline line < declfile) > 0) {
        if (line ~ /^[ \t]*(#|$)/) continue
        split(line, w, /[ \t]+/); t=w[1]; s=""
        if (t ~ /:/) { s=t; sub(/:.*/, "", s); sub(/^[^:]*:/, "", t) }
        if (s == "" || s == suite) { why=line; sub(/^[^ \t]+[ \t]*/, "", why); decl[t]=why; dpref[t]=s }
      }
    }
    FNR==1 { fi++ }
    /^#/ || NF<2 { next }
    fi==1 { a[$1]=$2; order[++n]=$1; next }
    fi==2 { b[$1]=$2; if ($2=="not ok" && ($1 in hok)) { b[$1]="ok"; hlist=hlist sprintf("  ok by declared hunks %s: %d declared hunks\n", $1, hok[$1]) } else if ($2=="not ok" && ($1 in hout)) { split(hout[$1], ho, "/"); hlist=hlist sprintf("  undeclared hunks remain %s: %d declared, %d undeclared -> not ok\n", $1, ho[1], ho[2]) } }
    END {
      na=0; aok=0; bok=0; nb=0
      for (i=1;i<=n;i++) { t=order[i]; na++; if (a[t]=="ok") aok++ }
      for (t in b) { nb++; if (b[t]=="ok") bok++ }
      nd=0; den=0; same=0; naok=0; naok_bok=0; dok=0; dok_bok=0
      for (i=1;i<=n;i++) {
        t=order[i]; st=(t in b)?b[t]:"missing"
        if (a[t]=="ok") { naok++; if (st=="ok") naok_bok++ }
        if (!(t in decl) && a[t]=="ok") { dok++; if (st=="ok") dok_bok++; else dfail=dfail " " t }
        if (t in decl) { nd++; dlist=dlist sprintf("  declared %s: %s -> %s (%s)\n", t, a[t], st, decl[t]); continue }
        den++
        if (st==a[t]) same++; else diff=diff sprintf("  %s: stock=%s core=%s\n", t, a[t], st)
      }
      for (t in decl) if (dpref[t]==suite && !(t in a)) stray=stray " " t
      printf "== %s ==\nstock: %d tests (ok %d) / core: %d tests (ok %d)\n", label, na, aok, nb, bok
      printf "declared tests: %d (outside the declarations: %d)\n", nd, den
      if (suite=="regress") printf "same status as stock, declared tests (%s, %d) excluded: %d / %d = %.1f%%\n", dname, nd, same, den, (den? 100*same/den : 0)
      else {
        printf "ok on the core among tests ok on stock, declared tests (%s, %d) excluded: %d / %d = %.1f%% (all tests: %d / %d)\n", dname, nd, dok_bok, dok, (dok? 100*dok_bok/dok : 0), naok_bok, naok
        printf "undeclared tests that fail on the core (ok on stock):%s\n", (dfail != "" ? dfail : " none")
        printf "undeclared tests whose status differs from stock: %d\n", den-same
      }
      if (diff != "") printf "status differs from stock (undeclared):\n%s", diff; else printf "status differs from stock (undeclared): none\n"
      if (dlist != "") printf "declared tests:\n%s", dlist
      if (hlist != "") printf "declared hunks (%s):\n%s", hname, hlist
      if (stray != "") printf "in %s but not in the stock results:%s\n", dname, stray
    }' "$fa" "$fb"
done
exit 0
