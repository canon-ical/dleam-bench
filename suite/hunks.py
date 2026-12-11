#!/usr/bin/env python3
# Declared hunks: decide which differences of the core's pg_regress output are covered by the declarations (suite/declared-hunks.txt).
# Called by suite/compare.sh. Copied from the core repository's ci/regress at dleam-core 493b20ec (host and guest identical to the
# bundle core d86d8300; it differs from it only in ci/regress and the core's experiment scripts); only text was translated.
#   usage: python3 -I hunks.py <declared-hunks.txt> <suite> <core .diffs>
#   output (stdout, one line per test, TAB separated):
#     ok<TAB><test><TAB><declared hunks>                     every hunk of the test is declared -> the comparison counts it as ok
#     out<TAB><test><TAB><declared hunks><TAB><other hunks>   the test has declarations but at least one hunk is outside -> stays not ok
#   Tests without declaration lines print nothing (the plain comparison stands).
#   usage: python3 -I hunks.py summary <declared-hunks.txt> <declared.txt> <regress .diffs> <isolation .diffs>
#     prints a markdown table of tests and hunks per item.
# File format (one per line; '#' lines and blank lines are skipped):
#   @item <item name>              binds the following lines to that item (one of ITEMS). Lines outside an item are ignored.
#   <suite>:<test> <key>           root declaration. The key is a substring of any line in the hunk (the leading ' ', '-' or '+'
#                                  removed; compared literally, not as a regular expression; line numbers are not used).
#                                  Keys joined with ` && ` must all be in the same hunk (e.g. the failing statement and its ERROR).
#   <suite>:<test> > <key>         continuation: allows one later hunk of the same test after a hunk matched by the previous root
#                                  (follow-on differences of a failed statement). Without a matching root it does not apply.
#   A hunk is declared when it matches a root or a usable continuation. The suite prefix (regress: or isolation:) is required.
# The .diffs format is pg_regress's regression.diffs (per test `diff -U3 <expected> <results>/<test>.out`, hunks start with `@@`).
import os
import sys

# the declared items of the published results (one to one)
ITEMS = ("parallel query", "CREATE DATABASE and other databases", "tablespaces", "server configuration and files", "plan limits",
         "one DDL at a time per database")
SUITES = ("regress", "isolation")
# a hunk containing a plan-limit ERROR is declared only by a "plan limits" declaration (a broad key of another item in the same
# hunk must not hide a plan-limit failure)
PLAN_ITEM = "plan limits"
PLAN_MARKS = ('statement WAL size exceeds "dleam.statement_wal_limit"', "canceling statement due to statement CPU time limit", "too many connections for database")


def warn(msg):
    print(f"hunks.py: {msg}", file=sys.stderr)


class Decl:
    def __init__(self, item, line, parts, parent):
        self.item, self.line, self.parts, self.parent = item, line, parts, parent

    def hit(self, hunk):
        return all(any(p in l for l in hunk) for p in self.parts)


def load_decl(path, suite):
    """test name -> list of Decl (file order)"""
    decls = {}
    item = None
    try:
        f = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return decls
    with f:
        for line in f:
            line = line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if line.startswith("@item"):
                item = line[len("@item"):].strip()
                if item not in ITEMS:
                    warn(f"unknown item {item!r}; lines are ignored until the next @item")
                    item = None
                continue
            head, _, key = line.partition(" ")
            if "\t" in head:
                head, _, rest = head.partition("\t")
                key = rest + (" " + key if key else "")
            key = key.strip(" \t")
            if ":" not in head or not key:
                continue
            s, _, name = head.partition(":")
            if s != suite:
                continue
            if item is None:
                warn(f"declaration outside any @item is ignored: {line}")
                continue
            follow = key.startswith("> ")
            if follow:
                key = key[2:]
            parts = [p.strip(" \t") for p in key.split(" && ")]
            parts = [p for p in parts if p]
            if not parts:
                continue
            parent = None
            if follow:
                roots = [d for d in decls.get(name, []) if d.parent is None]
                if not roots:
                    warn(f"continuation without a root declaration is ignored: {line}")
                    continue
                parent = roots[-1]
            decls.setdefault(name, []).append(Decl(item, line, parts, parent))
    return decls


def judge(hunks, decls):
    """the Decl matching each hunk (None = outside the declarations)"""
    roots_hit, used, res = set(), set(), []
    for h in hunks:
        plan = any(m in l for l in h for m in PLAN_MARKS)
        cand = [d for d in decls if d.parent is None and d.hit(h)]
        roots_hit.update(cand)
        # a hunk matching keys of two items counts for the declaration with more `&&` parts (more specific); ties go to file order
        got = max((d for d in cand if not plan or d.item == PLAN_ITEM), key=lambda d: len(d.parts), default=None)
        if got is None:
            for d in decls:
                if (not plan or d.item == PLAN_ITEM) and d.parent is not None and d.parent in roots_hit and d not in used and d.hit(h):
                    used.add(d)
                    got = d
                    break
        res.append(got)
    return res


def load_hunks(path):
    """test name -> list of hunks (each a list of lines)"""
    tests = {}
    cur = None
    hunk = None
    try:
        f = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return tests
    with f:
        for line in f:
            line = line.rstrip("\n")
            if line.startswith("diff "):
                res = line.split()[-1]
                cur = os.path.basename(res)
                if cur.endswith(".out"):
                    cur = cur[:-4]
                tests.setdefault(cur, [])
                hunk = None
                continue
            if cur is None:
                continue
            if line.startswith("--- ") or line.startswith("+++ "):
                if hunk is None:
                    continue
            if line.startswith("@@"):
                hunk = []
                tests[cur].append(hunk)
                continue
            if hunk is not None:
                hunk.append(line[1:] if line[:1] in (" ", "-", "+") else line)
    return tests


def whole_decl(path):
    """(suite, test name, item) of each whole-test declaration (declared.txt); the item is the [item] tag in the reason"""
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            head, _, why = line.strip().partition(" ")
            s, name = head.split(":", 1) if ":" in head else ("", head)
            item = next((i for i in ITEMS if f"[{i}]" in why), None)
            if item is None:
                warn(f"whole-test declaration without an [item] tag: {head}")
            for suite in ([s] if s else SUITES):
                out.append((suite, name, item))
    return out


def summary(hpath, dpath, diffs):
    tests = {i: {s: set() for s in SUITES} for i in ITEMS}   # item -> suite -> tests
    count = {i: {s: 0 for s in SUITES} for i in ITEMS}       # item -> suite -> hunks
    whole = {i: 0 for i in ITEMS}                            # item -> hunks of whole-test declarations
    unused, outside, mixed = [], [], []
    for suite in SUITES:
        hunks = load_hunks(diffs[suite])
        decls = load_decl(hpath, suite)
        skip = set()
        for s, name, item in whole_decl(dpath):
            if s != suite or not hunks.get(name):
                continue
            skip.add(name)
            if item:
                tests[item][suite].add(name)
                count[item][suite] += len(hunks[name])
                whole[item] += len(hunks[name])
        for name, ds in sorted(decls.items()):
            if name in skip:
                continue
            res = judge(hunks.get(name, []), ds)
            for h in hunks.get(name, []):
                items = [i for i in ITEMS if any(d.parent is None and d.item == i and d.hit(h) for d in ds)]
                if len(items) > 1:
                    mixed.append(f"{suite}:{name} ({', '.join(items)})")
            for d in res:
                if d is not None:
                    tests[d.item][suite].add(name)
                    count[d.item][suite] += 1
            if any(d is None for d in res):
                outside.append(f"{suite}:{name} ({sum(d is None for d in res)} hunks)")
            unused += [d.line for d in ds if not any(d.hit(h) for h in hunks.get(name, []))]
    print("| \u203b item | regression tests | regression hunks | isolation tests | isolation hunks | of which whole-test hunks |")
    print("|---|---|---|---|---|---|")
    for i in ITEMS:
        print(f"| {i} | {len(tests[i]['regress'])} | {count[i]['regress']} | {len(tests[i]['isolation'])} | {count[i]['isolation']} | {whole[i]} |")
    tr = {s: set().union(*(tests[i][s] for i in ITEMS)) for s in SUITES}
    print(f"| total (tests counted once) | {len(tr['regress'])} | {sum(count[i]['regress'] for i in ITEMS)} | {len(tr['isolation'])} | {sum(count[i]['isolation'] for i in ITEMS)} | {sum(whole.values())} |")
    print("\n## Tests per item\n")
    for i in ITEMS:
        print(f"- **{i}**: regression {' '.join(sorted(tests[i]['regress'])) or 'none'} / isolation {' '.join(sorted(tests[i]['isolation'])) or 'none'}")
    print(f"\n## Hunks matching keys of two items (counted once in the table)\n\n{chr(10).join('- ' + x for x in mixed) or 'none'}")
    print(f"\n## Hunks outside the declarations, in tests that have declarations\n\n{chr(10).join('- ' + x for x in outside) or 'none'}")
    print(f"\n## Declaration lines that matched no hunk in this run\n\n{chr(10).join('- `' + x + '`' for x in unused) or 'none'}")


def main():
    if len(sys.argv) == 6 and sys.argv[1] == "summary":
        summary(sys.argv[2], sys.argv[3], {"regress": sys.argv[4], "isolation": sys.argv[5]})
        return 0
    if len(sys.argv) != 4:
        print("usage: hunks.py <declared-hunks.txt> <suite> <core .diffs> | hunks.py summary <declared-hunks.txt> <declared.txt> <regress.diffs> <isolation.diffs>", file=sys.stderr)
        return 2
    decl = load_decl(sys.argv[1], sys.argv[2])
    if not decl:
        return 0
    tests = load_hunks(sys.argv[3])
    for name, ds in sorted(decl.items()):
        hunks = tests.get(name)
        if not hunks:
            continue  # no difference (ok) or not in the .diffs: the plain comparison stands
        res = judge(hunks, ds)
        inside = sum(d is not None for d in res)
        outside = len(hunks) - inside
        if outside == 0:
            print(f"ok\t{name}\t{inside}")
        else:
            print(f"out\t{name}\t{inside}\t{outside}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
