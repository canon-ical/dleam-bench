#!/usr/bin/env python3
"""Sum pgbench outputs (several databases concatenated on stdin): clients started, clients that printed a summary, transactions
processed, failed transactions, error lines. JSON out.
  dbs_started   clients isolation/load.sh launched (each .out begins with one "bench: client started" line)
  dbs_reported  clients that ran to a summary ("number of transactions actually processed")
  window_start_ms, window_end_ms, load_rate, load_seconds   from the one "bench: load window start_ms=<epoch ms> end_ms=<epoch ms>
                rate=<tps or empty> seconds=<S>" line load.sh writes: the interval (Unix epoch, milliseconds) in which every client runs,
                the per-client rate (null = full speed) and the seconds each client runs (pgbench -T; null when the line has no
                seconds, as older load.sh wrote it). Absent when the line is absent.
usage: pgbench_agg.py                       stdin -> JSON
       pgbench_agg.py --check <load.json> [want [load rc]]
           (isolation/ramp.sh) prints one line per problem and exits 1 when the load did not fully run: the launch problems below,
           fewer clients reported than started, no transaction at all, or a refused connection among the error lines (CONN_FAIL:
           "could not create connection", "FATAL", "connection to server", "Connection refused", "Connection reset", "Connection
           timed out", case-insensitive).
       pgbench_agg.py --check-launch <load.json> [want [load rc]]
           (isolation/run.sh) exits 1 only when the load was not launched: unreadable file, a non-zero load.sh rc, no client
           started, fewer clients started than <want>. The neighbours' own errors (a client that did not report, aborted, could not
           connect or was refused; failed transactions; 0 transactions) do not: they are the Noise of a host at its limit, counted
           (noise_errors) and printed on one line, not a reason to drop the segment.
Error kinds (error_kinds): each pgbench error line is one of connection (CONN_FAIL), aborted ("aborted"), other."""
import re, sys, json

CONN_FAIL = re.compile(r"could not create connection|FATAL|connection to server|Connection (refused|reset|timed out)", re.I)


def aggregate(lines):
    t = f = n = s = 0; errs = {}; win = {}
    for ln in lines:
        m = re.match(r"bench: load window start_ms=(\d+) end_ms=(\d+) rate=(\S*)(?: seconds=(\d+))?\s*$", ln)
        if m: win = {"window_start_ms": int(m.group(1)), "window_end_ms": int(m.group(2)), "load_rate": float(m.group(3)) if m.group(3) else None,
                     "load_seconds": int(m.group(4)) if m.group(4) else None}
        if ln.strip() == "bench: client started": s += 1
        m = re.match(r"number of transactions actually processed: (\d+)", ln)
        if m: t += int(m.group(1)); n += 1
        m = re.match(r"number of failed transactions: (\d+)", ln)
        if m: f += int(m.group(1))
        if "pgbench:" in ln and ("error" in ln or "fatal" in ln or "Connection" in ln):
            k = re.sub(r"\d+", "N", ln.strip())[:120]; errs[k] = errs.get(k, 0) + 1
    return {"dbs_started": s, "dbs_reported": n, "transactions": t, "failed": f, "error_lines": errs, **win}


def error_kind(line):
    return "connection" if CONN_FAIL.search(line) else "aborted" if "abort" in line.lower() else "other"


def error_kinds(x):
    """The neighbours' pgbench error lines of a load.json, counted by kind (connection, aborted, other). No line text: it names hosts."""
    k = {"connection": 0, "aborted": 0, "other": 0}
    for ln, c in (x.get("error_lines") or {}).items(): k[error_kind(ln)] += c
    return k


def launch_problems(x, want=None, rc=0):
    """Why the load was not launched as asked (empty list = it was). x is a load.json; want = clients asked for; rc = load.sh's exit code."""
    p = []
    if rc: p.append(f"load.sh exited {rc}")
    st = x.get("dbs_started")   # absent in files written before dbs_started existed: those checks are skipped
    if st == 0 and not want: p.append("no client started")
    if st is not None and want is not None and st < want: p.append(f"started {st} of {want} clients")
    return p


def noise_errors(x):
    """The neighbours' own errors (the Noise side): what ran, what did not report, failed transactions and error lines by kind."""
    st = x.get("dbs_started"); rep = x.get("dbs_reported", 0)
    return {"dbs_started": st, "dbs_reported": rep, "dbs_not_reported": max(0, st - rep) if st is not None else None,
            "transactions": x.get("transactions", 0), "failed": x.get("failed", 0), "error_lines": error_kinds(x)}


def noise_problems(x):
    """The neighbours' own errors in words (empty list = none)."""
    p = []; st = x.get("dbs_started")
    if st is not None and x.get("dbs_reported", 0) < st: p.append(f"{x.get('dbs_reported', 0)} of {st} clients reported")
    if not x.get("transactions"): p.append("0 transactions")
    bad = error_kinds(x)["connection"]
    if bad: p.append(f"{bad} connection failure lines")
    return p


def problems(x, want=None, rc=0):
    """Why a load did not fully run (empty list = it did): the launch and the neighbours' own errors (isolation/ramp.sh)."""
    return launch_problems(x, want, rc) + noise_problems(x)


def noise_line(x):
    """One line of the neighbours' errors for segments.log: reported / started, transactions, failed, error lines by kind."""
    n = noise_errors(x); e = n["error_lines"]
    return (f"neighbours {n['dbs_reported']} of {n['dbs_started']} reported, {n['transactions']} transactions, {n['failed']} failed, "
            f"error lines: connection {e['connection']}, aborted {e['aborted']}, other {e['other']}")


def main(argv):
    if len(argv) > 1 and argv[1] in ("--check", "--check-launch"):
        try: x = json.load(open(argv[2]))
        except Exception as e: print(f"{argv[2]}: unreadable ({e.__class__.__name__})"); return 1
        want = int(argv[3]) if len(argv) > 3 and argv[3] else None; rc = int(argv[4]) if len(argv) > 4 and argv[4] else 0
        p = problems(x, want, rc) if argv[1] == "--check" else launch_problems(x, want, rc)
        if p: print("; ".join(p)); return 1
        if argv[1] == "--check-launch": print(noise_line(x))
        return 0
    json.dump(aggregate(sys.stdin), sys.stdout)
    return 0


if __name__ == "__main__": sys.exit(main(sys.argv))
