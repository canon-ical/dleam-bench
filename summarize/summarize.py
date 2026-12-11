#!/usr/bin/env python3
"""Summarize one results directory into summary.json and summary.md (the public files). Standard library only.

usage: summarize.py <results dir> [--suite suite.json] [--verdicts <file>]

summary.json and summary.md carry the numbers, n, errors, the LP values and what each metric measures (method), never a verdict
or the line it is judged against. --verdicts <file> also writes the verdicts, their lines and their basis to <file> (JSON) for
in-house use; the file is refused inside the results directory or under any directory named results (the public tree).

Statistics are nearest-rank percentiles over all samples: n, min, p50, p95, p99, max (milliseconds).
Landing-page rounding (the tables also show the unrounded values):
  COLD START      p50 of the Primary loopback column, rounded up to 1 ms (to 0.1 ms below 10 ms)
  IDLE FOOTPRINT  least-squares slope of the Primary's core (wbxcore) PSS (Pss_Anon + Pss_Shmem) per database (the Standby's is
                  reported alongside), "~0" when |slope| is no more than the slope's spread from the
                  3 reads at each point (not told apart from 0), otherwise the signed slope rounded up to 2 significant digits
                  (-2.084 gives "-2.0"); the slope and its +/- are in summary.md's IDLE table. The front
                  (beam.smp) keeps its client connections open and has another lifecycle than the databases, so its PSS is not in the
                  slope: it is reported apart (its own slope and its median per point). The readings start after the settle time
                  (idle/run.sh, BENCH_IDLE_SETTLE_S)
  ISOLATION P99   per level (isolation/L<n>/: n neighbour databases, each running pgbench at full speed): NOISY p50 / p95 / p99 / n against
                  that level's BASE and against the BASE of all levels together. The landing-page value is the highest
                  level's NOISY p99 / BASE p99 of all levels together, rounded up to 0.1, never below 1.0. A NOISY sample is a probe query
                  that was SENT while the whole load ran (due time sched_ms + lag_us, lined up with the load window in load.json through
                  the probe's wall_ms); queries sent after the load ended are reported apart (ms_after_load) and are not NOISY. A probe
                  that sent fewer queries in the window than were due (rate x seconds, one short allowed at its end) is probe_behind and
                  listed in the level's gaps; a segment with no counted sample is not counted (gaps). A sample with reconnect = 1 (the probe found its connection dropped
                  and reopened it inside the sample's timed span, so its latency includes the reconnect) is counted per segment and per level
                  (reconnects) and stays in every percentile. What drops a segment is on q's side (a q error, no q sample) or a load that
                  was not launched; the neighbours' own errors (clients that aborted, could not connect, were refused, did not report;
                  failed transactions) are counted per segment and level (noise_errors, error lines by kind) and do not drop it
  PG 19 SUITE     100 when every test outside the declared list (※) is ok, otherwise floored to 0.1
Inputs (all optional; a missing input gives an empty column):
  header.json, cold-loopback/round*.csv, cold-vm/round*.csv, edge/cold.csv, idle/mem.tsv, baseline/{read,write}.csv,
  edge/{read,write}.csv, isolation/L<n>/seg-<pair>-<B|N>.csv (+ .p.csv .b.csv .c.csv .load.json), isolation/ramp-<K>.csv, suite.json
"""
import csv, glob, json, os, sys, math, statistics
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgbench_agg import problems as load_problems   # the same judgement isolation/ramp.sh applies to a load.json
from pgbench_agg import launch_problems, noise_errors   # isolation/run.sh: only a load not launched drops a segment; the neighbours' errors are counted


def nearest_rank(xs, p):
    s = sorted(xs)
    return s[max(1, math.ceil(p / 100 * len(s))) - 1] if s else None


def stats(xs):
    if not xs: return {"n": 0}
    return {"n": len(xs), "min": min(xs), "p50": nearest_rank(xs, 50), "p95": nearest_rank(xs, 95), "p99": nearest_rank(xs, 99), "max": max(xs)}


def ceil_to(x, places):
    return Decimal(str(x)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_CEILING)


def lp_cold_ms(ms):
    return str(ceil_to(ms, 0)) if ms >= 10 else str(ceil_to(ms, 1))


def lp_sig2_ceil(x):
    """Two significant digits, rounded toward +infinity; the sign is kept (-2.084 -> "-2.0", 2.01 -> "2.1")."""
    d = Decimal(str(x))
    if d == 0: return "0"
    e = d.adjusted()
    v = d.scaleb(-(e - 1)).to_integral_value(ROUND_CEILING).scaleb(e - 1)
    return str(int(v)) if e >= 1 else str(v)


def lp_ratio(r):
    return str(max(Decimal("1.0"), ceil_to(r, 1)))


def lp_suite(ok, total, all_ok_outside_declared):
    if all_ok_outside_declared and ok == total: return "100"
    return str((Decimal(ok) * 100 / Decimal(total)).quantize(Decimal("0.1"), rounding=ROUND_FLOOR))


def rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def num(v):
    return None if v in ("", None) else float(v)


def reconnects(rs):
    """How many of these qprobe rows are samples that found the connection dropped and reopened it (column reconnect = 1; an older CSV has no column: 0).
    Their lat_us includes the time of the reconnect; they are counted in the percentiles like any other sample, never removed."""
    return sum(1 for r in rs if r.get("reconnect") == "1")


# ---- COLD START
COLD_LIMIT_MS = 10.0   # in-house line (--verdicts only): p50 and p99 both single-digit milliseconds
COLD_METHOD = ("p50 of the Primary loopback column: TCP connect + TLS + SCRAM + SELECT 1 to a database asleep, DNS excluded; "
               "the VM and Edge columns are measured the same way and reported alongside")


def cold_verdict(st, errors):
    """st = stats(ms). pass when p50 and p99 are both below COLD_LIMIT_MS. Any error sample makes the column invalid."""
    if errors or not st.get("n"): return "invalid"
    return "pass" if st["p50"] < COLD_LIMIT_MS and st["p99"] < COLD_LIMIT_MS else "fail"


def cold_column(files):
    """files = probe CSVs (round,kind,seq,db,addr,dns_us,total_us,status,err[,colo])."""
    if not files: return {"status": "none"}
    cold_ok, warm, dns, bad, colos = [], [], [], 0, set()
    for fn in files:
        for r in rows(fn):
            if r.get("colo"): colos.add(r["colo"])
            if r["status"] != "0":
                bad += r["kind"] == "cold"; continue
            ms = int(r["total_us"]) / 1000
            if r["kind"] == "warm": warm.append(ms); continue
            cold_ok.append(ms)
            if num(r.get("dns_us")) is not None: dns.append(int(r["dns_us"]) / 1000)
    out = {"status": "ok" if not bad else "has_errors", "cold_ms": stats(cold_ok), "errors": bad, "dns_ms": stats(dns), "warm_control_ms": stats(warm)}
    if colos: out["colo"] = sorted(colos)
    return out


def cold(d):
    cols = {"loopback": cold_column(sorted(glob.glob(f"{d}/cold-loopback/round[0-9]*.csv"))),
            "vm": cold_column(sorted(glob.glob(f"{d}/cold-vm/round[0-9]*.csv"))),
            "edge": cold_column([f for f in [f"{d}/edge/cold.csv"] if os.path.exists(f)])}
    out = {"columns": cols}
    lb = cols["loopback"]
    out["method"] = COLD_METHOD
    if lb["status"] == "none":
        out.update(status="none", verdict="invalid", gaps=["no Primary loopback column (cold-loopback/round*.csv)"]); return out
    out["status"] = lb["status"]
    out["verdict"] = cold_verdict(lb["cold_ms"], lb["errors"])
    if lb["errors"]: out["gaps"] = [f"{lb['errors']} cold connects of the Primary loopback column ended in an error"]
    out["verdict_basis"] = "Primary loopback: p50 and p99 both below 10 ms. The VM and Edge columns are reported, not judged"
    if lb["cold_ms"].get("n"): out["lp"] = lp_cold_ms(lb["cold_ms"]["p50"])
    return out


# ---- IDLE FOOTPRINT
IDLE_LIMIT_KB_PER_DB = 2.0   # in-house line on the PSS slope (KB per database, --verdicts only)
IDLE_METHOD = ("least-squares slope of the core's (wbxcore) PSS (Pss_Anon + Pss_Shmem) over the N > 0 points (150/300/600), per database, "
               "on the Primary, read after the databases went to sleep and a settle time passed (BENCH_IDLE_SETTLE_S, 300 s by default); "
               "the front (beam.smp) keeps its client connections open and lives on another lifecycle than the databases, so its PSS is "
               "reported apart (slope and median per point), not counted; the Standby's slope and host MemTotal - MemAvailable are reported alongside")
CORE_COLS = ("core_pss_anon_kb", "core_pss_shmem_kb")     # counted: the slope, the LP value and the in-house verdict
FRONT_COLS = ("front_pss_anon_kb", "front_pss_shmem_kb")  # reported apart, never in the slope


def linfit(pts):
    """pts = [(x, y)]. Least-squares slope, intercept and residuals."""
    n = len(pts); mx = sum(x for x, _ in pts) / n; my = sum(y for _, y in pts) / n
    sxx = sum((x - mx) ** 2 for x, _ in pts)
    slope = sum((x - mx) * (y - my) for x, y in pts) / sxx if sxx else 0.0
    ic = my - slope * mx
    return slope, ic, [y - (ic + slope * x) for x, y in pts]


def idle_fit(points, reads=None):
    """points = {N: median KB} for N > 0 (150, 300, 600). Slope in KB per database, intercept in MB.
    reads = {N: [KB of each read]}: the slope's spread from the reads, half the width of the slopes the reads allow
    (each point anywhere between its lowest and highest read): sum over the points of |dN| / Sxx * (max - min) / 2."""
    xs = sorted(n for n in points if n > 0)
    if len(xs) < 2: return None
    slope, ic, res = linfit([(x, points[x]) for x in xs])
    out = {"slope_kb_per_db": slope, "intercept_mb": ic / 1024, "residual_kb": dict(zip(xs, res)), "points": xs}
    if reads is not None:
        mx = sum(xs) / len(xs); sxx = sum((x - mx) ** 2 for x in xs)
        out["slope_spread_kb_per_db"] = sum(abs(x - mx) / sxx * (max(reads[x]) - min(reads[x])) / 2 for x in xs) if sxx else 0.0
        out["reads_per_point"] = {x: len(reads[x]) for x in xs}
    return out


def lp_idle(slope, spread):
    """The LP value of IDLE FOOTPRINT: "~0" when |slope| is no more than the reads' spread of the slope (not told apart from 0),
    else the signed slope to two significant digits (lp_sig2_ceil). No verdict and no in-house line in it (Q21, Q32)."""
    return "~0" if abs(slope) <= spread else lp_sig2_ceil(slope)


def idle_verdict(slopes):
    """slopes = PSS slopes (KB/DB) of the nodes. pass when every |slope| is below IDLE_LIMIT_KB_PER_DB
    (a steep negative slope means the readings are dominated by something other than the databases, so it does not pass)."""
    if not slopes: return "invalid"
    return "pass" if max(abs(x) for x in slopes) < IDLE_LIMIT_KB_PER_DB else "fail"


def idle(d):
    f = f"{d}/idle/mem.tsv"
    if not os.path.exists(f): return {"status": "none", "verdict": "invalid", "method": IDLE_METHOD, "gaps": ["not measured in this run (no idle/mem.tsv)"]}
    with open(f) as fh: rs = list(csv.DictReader(fh, delimiter="\t"))
    pss, front, host = {}, {}, {}
    for r in rs:
        k = (r["role"], int(r["N"]))
        pss.setdefault(k, []).append(sum(int(r[c] or 0) for c in CORE_COLS))
        front.setdefault(k, []).append(sum(int(r[c] or 0) for c in FRONT_COLS))
        host.setdefault(k, []).append(int(r["used_kb"]))
    out = {"status": "ok", "method": IDLE_METHOD, "nodes": {}}; slopes = {}
    for role in sorted({k[0] for k in pss}):
        pr = {n: v for (ro, n), v in pss.items() if ro == role}
        pm = {n: statistics.median(v) for n, v in pr.items()}
        hm = {n: statistics.median(v) for (ro, n), v in host.items() if ro == role}
        fm = {n: statistics.median(v) for (ro, n), v in front.items() if ro == role}
        node = {"pss_median_kb": dict(sorted(pm.items())), "host_used_median_kb": dict(sorted(hm.items())),
                "pss_fit": idle_fit(pm, pr), "host_used_fit": idle_fit(hm),
                "front_pss_median_kb": dict(sorted(fm.items())), "front_pss_fit": idle_fit(fm)}   # beam.smp, apart from the slope
        out["nodes"][role] = node
        if node["pss_fit"]: slopes[role] = node["pss_fit"]["slope_kb_per_db"]
        else: out["status"] = "too_few_points"
    # the verdict and the LP value are the Primary's slope; the Standby's slope and its own verdict are reported alongside
    prim = [slopes["P"]] if "P" in slopes else []
    out["verdict"] = idle_verdict(prim) if out["status"] == "ok" else "invalid"
    out["verdict_basis"] = (f"absolute least-squares slope of the core's (wbxcore) PSS over the N > 0 points (150/300/600) below {IDLE_LIMIT_KB_PER_DB} KB per database "
                            "on the Primary; the front's (beam.smp) PSS, the Standby's slope and host MemTotal - MemAvailable are reported alongside, not judged")
    if "P" not in slopes and out["status"] == "ok": out["verdict_basis"] += "; no Primary (role P) readings"; out["gaps"] = ["no Primary (role P) readings"]
    if out["status"] == "too_few_points": out["gaps"] = ["fewer than 2 points with N > 0 on a node: no slope"]
    if slopes:
        out["slope_worst_kb_per_db"] = max(slopes.values(), key=abs)   # over every node, recorded only
    if "B" in slopes:
        out["slope_standby_kb_per_db"] = slopes["B"]; out["verdict_standby"] = idle_verdict([slopes["B"]])
    fs = {role: n["front_pss_fit"]["slope_kb_per_db"] for role, n in out["nodes"].items() if n["front_pss_fit"]}
    if fs: out["front_slope_kb_per_db"] = fs   # the front's own slope per node, reported apart
    if prim:
        sp = out["nodes"]["P"]["pss_fit"]["slope_spread_kb_per_db"]
        out["slope_primary_kb_per_db"] = prim[0]; out["slope_primary_spread_kb_per_db"] = sp
        out["lp"] = lp_idle(prim[0], sp)
        out["footnote"] = (f"Primary core PSS slope {prim[0]:+.3f} +/- {sp:.3f} KB / DB, the +/- being the spread of the slope that the reads at each point allow "
                           "(half the distance between the lowest and the highest slope); ~0 when the slope is no larger than that spread: not told apart from 0")
    return out


# ---- BASELINE QUERY LATENCY
def latency_file(path):
    if not os.path.exists(path): return {"status": "none"}
    rs = rows(path); bad = [r for r in rs if r["status"] != "0"]
    out = {"status": "ok" if not bad else "has_errors", "ms": stats([int(r["lat_us"]) / 1000 for r in rs if r["status"] == "0"]), "errors": len(bad), "reconnects": reconnects(rs)}
    lag = [int(r["lag_us"]) / 1000 for r in rs if num(r.get("lag_us")) is not None]
    if lag: out["lag_ms_p99"] = nearest_rank(lag, 99)
    return out


def baseline(d):
    return {"tcp": {q: latency_file(f"{d}/baseline/{q}.csv") for q in ("read", "write")},
            "edge": {q: latency_file(f"{d}/edge/{q}.csv") for q in ("read", "write")}}


# ---- ISOLATION P99
def iso_verdict(b_p99s, n_p99s):
    """b_p99s / n_p99s = p99 (ms) of each BASE / NOISY segment. The band is [min, max] of the BASE p99s.
    pass = every NOISY p99 is at or below the top of the band. Fewer than 2 BASE segments: invalid (no band)."""
    if len(b_p99s) < 2 or not n_p99s: return {"verdict": "invalid", "reason": "needs 2 or more BASE segments and 1 or more NOISY segments"}
    lo, hi = min(b_p99s), max(b_p99s)
    out = {"base_band_ms": [lo, hi], "noisy_p99_ms": n_p99s, "noisy_outside": [x for x in n_p99s if x > hi]}
    out["verdict"] = "pass" if not out["noisy_outside"] else "fail"
    return out


def cpu_col(path, key="cpu_pct"):
    if not os.path.exists(path): return []
    return [float(r[key]) for r in rows(path) if r.get(key) not in ("", None)]


def probe_count(rs, win=None):
    """Count a probe's queries by when they were actually SENT (sched_ms + lag_us), not by when they were due.
    rs = qprobe CSV rows. win = (start, end) of the load in epoch ms, or None for the whole probe (a BASE segment).
    Returns {"lo", "hi" (ms from the probe's start), "planned" (queries due in [lo, hi): window seconds x RATE), "sent" (queries sent
    in [lo, hi)), "last_lag_ms" (of the last query due in the window), "behind", "sent_idx", "after_idx" (indices of the rows sent in
    the window / after it)}, or {"reason": ...} when the window cannot be lined up with the probe.
    A probe that keeps its schedule sends a query late by less than one step, so at most one query due at the very end of the window
    is sent just after it: behind means sent < planned - 1."""
    if not rs: return {"reason": "no samples"}
    sched = [int(r["sched_ms"]) for r in rs]; lag = [int(r["lag_us"]) / 1000 for r in rs]
    end = sched[-1] + (sched[1] - sched[0] if len(rs) > 1 else 0); lo, hi = 0, end
    if win is not None:
        if rs[0].get("wall_ms") in (None, ""): return {"reason": "the probe CSV has no wall_ms column (written by an older qprobe)"}
        t0 = int(rs[0]["wall_ms"]) - sched[0]; lo, hi = max(0, win[0] - t0), min(end, win[1] - t0)
    due = [i for i in range(len(rs)) if lo <= sched[i] < hi]
    if not due: return {"reason": "the load window does not overlap the probe"}
    sent = [i for i in range(len(rs)) if lo <= sched[i] + lag[i] < hi]; after = [i for i in range(len(rs)) if sched[i] + lag[i] >= hi]
    return {"lo": lo, "hi": hi, "planned": len(due), "sent": len(sent), "last_lag_ms": lag[due[-1]], "behind": len(sent) < len(due) - 1,
            "sent_idx": sent, "after_idx": after}


def probe_summary(pc):
    """The part of probe_count that goes into summary.json."""
    return {"window_s": (pc["hi"] - pc["lo"]) / 1000, "planned": pc["planned"], "sent": pc["sent"], "last_lag_ms": pc["last_lag_ms"]}


def load_window(x):
    return (x["window_start_ms"], x["window_end_ms"]) if x.get("window_start_ms") is not None and x.get("window_end_ms") is not None else None


def window_s(rs):
    return (int(rs[-1]["sched_ms"]) - int(rs[0]["sched_ms"])) / 1000 + (int(rs[1]["sched_ms"]) - int(rs[0]["sched_ms"])) / 1000 if len(rs) > 1 else None


def ramp_stages(d):
    """The ramp (isolation/ramp.sh): a plain PK read at its own rate, not the question of the levels, so no ratio to the levels' BASE."""
    st = []
    files = [f for f in glob.glob(f"{d}/isolation/ramp-[0-9]*.csv") if os.path.basename(f)[5:-4].isdigit()]
    for fn in sorted(files, key=lambda p: int(os.path.basename(p)[5:-4])):
        K = int(os.path.basename(fn)[5:-4]); rs = rows(fn); errs = [r for r in rs if r["status"] != "0"]
        lj = fn[:-4] + ".load.json"; x = json.load(open(lj)) if os.path.exists(lj) else None
        pc = probe_count(rs, load_window(x)) if x and load_window(x) else None
        keep = [rs[i] for i in pc["sent_idx"]] if pc and "sent_idx" in pc else rs   # no window recorded: every sample, as before
        lat = [int(r["lat_us"]) / 1000 for r in keep if r["status"] == "0"]
        e = {"databases": K, "q_errors": len(errs), "q_ms": stats(lat), "reconnects": reconnects(keep), "window_s": window_s(rs)}
        if pc and "planned" in pc:
            e["probe_count"] = probe_summary(pc)
            if pc["behind"]: e["probe_behind"] = probe_summary(pc)
        elif pc: e["probe_window_problem"] = pc["reason"]
        cs = cpu_col(fn[:-4] + ".p.csv"); e["primary_cpu_pct_mean"] = round(statistics.mean(cs), 1) if cs else None
        if x is not None:
            e.update(load_transactions=x["transactions"], load_failed=x["failed"], load_problems=load_problems(x, K))
            if e["window_s"]: e["load_tps"] = x["transactions"] / e["window_s"]
        st.append(e)
    return st


def iso_level(ld, level):
    """One level (a neighbourhood of `level` loaded databases): the segments of <isolation>/L<level>/. Returns (result, pools, base_ok)
    pools = {"B": [...], "N": [...]} latencies (ms) of the valid segments; base_ok = BASE latencies that may also enter the all-levels BASE
    (valid, and the probe kept its schedule)."""
    segs = sorted(glob.glob(f"{ld}/seg-*-[BN].csv"))
    out = {"databases": level, "segments": {}, "status": "ok"}; pools = {"B": [], "N": []}; base_ok = []
    for fn in segs:
        name = os.path.basename(fn)[4:-4]; kind = name.split("-")[1]
        rs = rows(fn); errs = [r for r in rs if r["status"] != "0"]
        lj = f"{ld}/seg-{name}.load.json"; x = json.load(open(lj)) if os.path.exists(lj) else None
        # which samples count: a BASE segment, all of them (counted against its own length); a NOISY one, those SENT while the load ran
        pc = probe_count(rs, load_window(x) if x and kind == "N" else None) if kind == "B" or (x and load_window(x)) else None
        counted = [rs[i] for i in pc["sent_idx"]] if kind == "N" and pc and "sent_idx" in pc else rs
        lat = [int(r["lat_us"]) / 1000 for r in counted if r["status"] == "0"]
        # valid needs a counted sample: a NOISY segment whose probe sent nothing while the load ran has no p99 to compare
        seg = {"ms": stats(lat), "reconnects": reconnects(counted), "errors": len(errs), "error_sample": [r["err"] for r in errs[:3]], "valid": not errs and len(lat) > 0,
               "lag_ms_p99": nearest_rank([int(r["lag_us"]) / 1000 for r in rs], 99) if rs else None}
        if kind == "N" and pc and "after_idx" in pc:
            seg["ms_after_load"] = stats([int(rs[i]["lat_us"]) / 1000 for i in pc["after_idx"] if rs[i]["status"] == "0"])   # sent after the load ended: reported, not NOISY
        if pc and "planned" in pc:
            seg["probe_count"] = probe_summary(pc)
            if pc["behind"]: seg["probe_behind"] = probe_summary(pc)
        elif kind == "N" and x is not None: seg["probe_window_problem"] = pc["reason"] if pc else "load.json has no load window (written by older tools): cannot tell which samples were sent while the load ran"
        elif kind == "B" and pc: seg["probe_window_problem"] = pc["reason"]
        cs = cpu_col(f"{ld}/seg-{name}.p.csv")
        if cs: seg["primary_cpu_pct_mean"] = round(statistics.mean(cs), 1); seg["primary_cpu_pct_min"] = min(cs)
        cs = cpu_col(f"{ld}/seg-{name}.c.csv")
        if cs: seg["client_cpu_pct_max"] = max(cs)
        ls = cpu_col(f"{ld}/seg-{name}.b.csv", "lag")
        if ls: seg["standby_lag_max"] = max(ls)
        if x is not None:
            seg.update(load_transactions=x["transactions"], load_failed=x["failed"], load_dbs_reported=x["dbs_reported"], load_dbs_started=x.get("dbs_started"),
                       load_problems=launch_problems(x, level), noise_errors=noise_errors(x))
            if x.get("load_seconds"): seg["load_tps"] = x["transactions"] / x["load_seconds"]   # every client runs load_seconds (pgbench -T), the warm-up included
            else:
                w = window_s(rs)
                if w: seg["load_tps"] = x["transactions"] / w
        if kind == "N" and not os.path.exists(lj): seg["load_problems"] = ["no load.json: nothing shows the load ran"]
        out["segments"][name] = seg
        if seg["valid"]:
            pools[kind] += lat
            if kind == "B" and not seg.get("probe_behind") and not seg.get("probe_window_problem"): base_ok += lat
    invalid = [k for k, s in out["segments"].items() if not s["valid"]]
    if invalid: out["status"] = "segments_not_counted"; out["invalid"] = invalid
    notes = [f"{k}: client CPU max {s['client_cpu_pct_max']}% >= 50%" for k, s in out["segments"].items() if s.get("client_cpu_pct_max") is not None and s["client_cpu_pct_max"] >= 50]
    out["notes"] = notes
    nseg = {k: s for k, s in out["segments"].items() if k.endswith("-N") and s["valid"]}
    cpu = [s["primary_cpu_pct_mean"] for s in nseg.values() if s.get("primary_cpu_pct_mean") is not None]
    if cpu: out["primary_cpu_pct_mean_noisy"] = round(statistics.mean(cpu), 1)
    cpu = [s["primary_cpu_pct_mean"] for k, s in out["segments"].items() if k.endswith("-B") and s["valid"] and s.get("primary_cpu_pct_mean") is not None]
    if cpu: out["primary_cpu_pct_mean_base"] = round(statistics.mean(cpu), 1)
    tps = [s["load_tps"] for s in nseg.values() if s.get("load_tps") is not None]
    if tps: out["load_tps_mean"] = statistics.mean(tps)
    out["q_errors"] = sum(s["errors"] for s in out["segments"].values())
    out["reconnects"] = {"base": sum(s["reconnects"] for k, s in out["segments"].items() if k.endswith("-B")),   # the samples of the segments, counted as the percentiles count them
                         "noisy": sum(s["reconnects"] for k, s in out["segments"].items() if k.endswith("-N"))}
    out["load_failed"] = sum(s.get("load_failed") or 0 for k, s in out["segments"].items() if k.endswith("-N"))   # every N segment, as q_errors counts every segment
    if pools["B"]: out["base_ms"] = stats(pools["B"])
    if pools["N"]: out["noisy_ms"] = stats(pools["N"])
    # the neighbours' own errors, every N segment: counted and published, never a reason to drop a segment (the Noise of a host at its limit)
    ne = [s["noise_errors"] for k, s in out["segments"].items() if k.endswith("-N") and s.get("noise_errors")]
    if ne: out["noise_errors"] = {"segments_with_errors": sum(1 for n in ne if n["dbs_not_reported"] or n["failed"] or any(n["error_lines"].values())),
                                  "dbs_not_reported": sum(n["dbs_not_reported"] or 0 for n in ne), "failed": sum(n["failed"] or 0 for n in ne),
                                  "error_lines": {k: sum(n["error_lines"][k] for n in ne) for k in ("connection", "aborted", "other")}}
    # a NOISY segment counts only when its load was launched as asked: otherwise its p99 is a smaller neighbourhood's than the level names
    short = {k: s["load_problems"] for k, s in out["segments"].items() if k.endswith("-N") and s.get("load_problems")}
    why_short = "the load of a NOISY segment was not launched as asked: " + "; ".join(f"seg-{k}: {', '.join(p)}" for k, p in short.items())
    # a probe that did not send what was due in its window (NOISY: the seconds of load x RATE; BASE: its own length) measured
    # the queue behind its single connection, not the Primary; and a window that cannot be lined up cannot be counted
    behind = {k: s["probe_behind"] for k, s in out["segments"].items() if s.get("probe_behind")}
    unlined = {k: s["probe_window_problem"] for k, s in out["segments"].items() if s.get("probe_window_problem")}
    why_behind = "; ".join([f"seg-{k}: probe_behind, sent {b['sent']} of {b['planned']} due in {b['window_s']:g} s, last lag {b['last_lag_ms']:g} ms" for k, b in behind.items()]
                           + [f"seg-{k}: {w}" for k, w in unlined.items()])
    if behind: out["probe_behind"] = behind
    if unlined: out["probe_window_problems"] = unlined
    if short: out["load_incomplete"] = short
    # the public account of what is missing (summary.json "gaps"): counts and causes in neutral words, never a verdict
    nb = sum(1 for k, s in out["segments"].items() if k.endswith("-B") and s["valid"]); nn = len(nseg)
    gaps = [f"seg-{k}: not counted, " + (f"{s['errors']} q errors" if s["errors"] else "no sample sent while the load ran" if k.endswith("-N") else "no sample")
            for k, s in out["segments"].items() if not s["valid"]]
    if nb < 2 or nn < 1: gaps.append(f"n too small: {nb} BASE and {nn} NOISY segments counted; the comparison takes 2 or more BASE and 1 or more NOISY")
    if short: gaps.append(why_short)
    if behind or unlined: gaps.append(why_behind)
    out["gaps"] = gaps
    if pools["B"] and pools["N"]:
        out["ratio_p99"] = out["noisy_ms"]["p99"] / out["base_ms"]["p99"]   # against this level's own BASE; the all-levels BASE is added by isolation()
        v = iso_verdict([s["ms"]["p99"] for k, s in out["segments"].items() if k.endswith("-B") and s["valid"]],
                        [s["ms"]["p99"] for k, s in out["segments"].items() if k.endswith("-N") and s["valid"]])
        if v["verdict"] != "invalid" and (invalid or notes): v = dict(v, verdict="invalid", reason="an invalid segment, or client CPU >= 50% (notes)")
        if short and v["verdict"] != "invalid": v = dict(v, verdict="invalid", reason=why_short)
        if (behind or unlined) and v["verdict"] != "invalid": v = dict(v, verdict="invalid", reason=why_behind)
        out["verdict"] = v["verdict"]; out["verdict_detail"] = v
        out["why"] = [w for w in ((why_short if short else ""), (why_behind if behind or unlined else ""), v.get("reason", "")) if w]
    else: out["verdict"] = "invalid"; out["why"] = ["needs 2 or more BASE segments and 1 or more NOISY segments"] if not segs else ["no valid BASE or NOISY samples"]
    return out, pools, base_ok


ISO_METHOD = ("per level (n busy neighbour databases): the p99 of the NOISY samples (probe queries sent while every neighbour's load ran) "
              "against that level's BASE p99 (neighbours idle) and against the BASE p99 of all levels together. "
              "The largest level (599 neighbours and q, 600 databases on one host) is measured at the capacity limit of one host: in production "
              "the databases are rebalanced continuously across clusters by disk usage and CPU usage, with synchronous replication, so a host "
              "never runs like this; it is the Noise of a whole host at its maximum load. The neighbours' own errors under that load (refused or "
              "failed connections, aborted clients, failed transactions) are counted per segment and reported by kind alongside the latencies; "
              "they do not remove a segment; q's own errors do, and so does a load that was not launched as asked (not the level it names)")


def level_dirs(d):
    """[(databases, path)] of <d>/isolation/L<databases>/, ascending."""
    ls = [(int(os.path.basename(p)[1:]), p) for p in glob.glob(f"{d}/isolation/L[0-9]*") if os.path.isdir(p) and os.path.basename(p)[1:].isdigit()]
    return sorted(ls)


def isolation(d):
    """ISOLATION P99: one result per level (the number of loaded neighbour databases), the BASE of every level pooled, the ramp (if any).
    A level's verdict is iso_verdict over that level's own B and N segments; the whole is invalid when any level is, else fail when any is."""
    lvs = level_dirs(d)
    if not lvs:
        old = glob.glob(f"{d}/isolation/seg-*-[BN].csv")
        if old: return {"status": "old_layout", "verdict": "invalid", "method": ISO_METHOD, "gaps": ["isolation/seg-*.csv is the layout before levels (isolation/L<n>/seg-*): not read"],
                        "verdict_basis": "isolation/seg-*.csv is the layout before levels (isolation/L<n>/seg-*): not read"}
        return {"status": "none", "verdict": "invalid", "method": ISO_METHOD, "gaps": ["not measured in this run (no isolation/L<n>/)"]}
    out = {"status": "ok", "method": ISO_METHOD, "levels": {}}; base_all = []; got = {}
    for n, p in lvs:
        r, pools, base_ok = iso_level(p, n); got[n] = r; base_all += base_ok; out["levels"][str(n)] = r
        if r["status"] != "ok": out["status"] = "segments_not_counted"
    if base_all:
        out["base_ms"] = stats(base_all)
        for r in got.values():
            if r.get("noisy_ms"): r["ratio_p99_all_base"] = r["noisy_ms"]["p99"] / out["base_ms"]["p99"]   # NOISY p99 / the BASE of every level together
    top = got[max(got)]
    if top.get("ratio_p99_all_base") is not None: out["lp"] = lp_ratio(top["ratio_p99_all_base"]); out["lp_level"] = max(got)
    out["method"] = ISO_METHOD + f"; the value is the highest level's (L{max(got)}) NOISY p99 / the BASE p99 of all levels together"
    gaps = [f"L{n}: {g}" for n, r in got.items() for g in r["gaps"]]
    if not base_all: gaps.append("no BASE sample from a probe that kept its schedule: no BASE of all levels")
    if gaps: out["gaps"] = gaps
    vs = {n: r["verdict"] for n, r in got.items()}
    out["verdict"] = "invalid" if "invalid" in vs.values() or not base_all else "fail" if "fail" in vs.values() else "pass"
    out["level_verdicts"] = {str(n): v for n, v in vs.items()}
    why = [f"L{n}: {'; '.join(r['why'])}" for n, r in got.items() if r["verdict"] == "invalid" and r.get("why")]
    out["verdict_basis"] = ("per level: every NOISY segment p99 at or below the highest BASE segment p99 of that level (the BASE run-to-run band); a NOISY sample is a query sent while the load ran; "
                            f"the value is the highest level's (L{max(got)}) NOISY p99 / the BASE p99 of all levels together; levels " +", ".join(f"{n}: {v}" for n, v in vs.items()))
    if why: out["verdict_basis"] += "; " + "; ".join(why)
    rs_ = ramp_stages(d)
    if rs_: out["ramp"] = rs_
    return out


# ---- PG 19 SUITE
def suite(path):
    if not path or not os.path.exists(path): return {"status": "none", "verdict": "-", "method": "pg_regress regression and isolation schedules of PostgreSQL 19 against the bundle"}
    j = json.load(open(path))
    both_ok = j["regress_ok"] == j["regress_total"] and j["isolation_ok"] == j["isolation_total"]
    outside = j.get("regress_all_ok_outside_declared", False) and j.get("isolation_all_ok_outside_declared", False)
    lp = "100" if both_ok or outside else str(((Decimal(j["regress_ok"] + j["isolation_ok"]) * 100) / Decimal(j["regress_total"] + j["isolation_total"])).quantize(Decimal("0.1"), rounding=ROUND_FLOOR))
    return {"status": "ok", "verdict": "-", "method": "pg_regress regression and isolation schedules of PostgreSQL 19 against the bundle", "lp": lp,
            "regress": lp_suite(j["regress_ok"], j["regress_total"], j.get("regress_all_ok_outside_declared", False)),
            "isolation": lp_suite(j["isolation_ok"], j["isolation_total"], j.get("isolation_all_ok_outside_declared", False)),
            "footnote": f"{j['regress_ok']} of {j['regress_total']} regression tests and {j['isolation_ok']} of {j['isolation_total']} isolation tests ok; ※ marks intentionally unsupported features (suite/declared.txt, suite/declared-hunks.txt)"}


# ---- report
def f3(x):
    return "" if x is None else (f"{x:.3f}" if isinstance(x, float) else str(x))


def lat_row(label, q, c):
    m = c.get("ms", {}) if c.get("status") != "none" else {}
    return f"| {label} | {q} | {m.get('n', '')} | {f3(m.get('p50'))} | {f3(m.get('p95'))} | {f3(m.get('p99'))} | {c.get('errors', '')} |"


def noise_cell(el):
    return f"{el['connection']} / {el['aborted']} / {el['other']}" if el else ""


def probe_cell(s):
    c = s.get("probe_count")
    return "" if not c else f"{c['sent']} / {c['planned']}" + (" BEHIND" if s.get("probe_behind") else "")


def report(S):
    h = S["header"]; L = ["# Dleam benchmark summary", ""]
    if h: L += [f"Bundle `{h.get('bundle', '')}`, region `{h.get('region', '')}`, measured {h.get('date_utc', '')}, tools commit `{h.get('bench_tools_commit', '')}`.", ""]
    L += ["## Landing page metrics", "", "| Metric | Value | What is measured |", "|---|---|---|"]
    for key, name, unit in (("cold", "COLD START", "ms"), ("idle", "IDLE FOOTPRINT", "KB / DB"), ("isolation", "ISOLATION P99", "x BASE"), ("suite", "PG 19 SUITE", "% ※")):
        s = S[key]; L.append(f"| {name} | {s.get('lp', '')} {unit if 'lp' in s else ''} | {s.get('method', '')}{'; ' + s['footnote'] if s.get('footnote') else ''} |")
    gaps = [f"{name}: {g}" for key, name in (("cold", "COLD START"), ("idle", "IDLE FOOTPRINT"), ("isolation", "ISOLATION P99")) for g in S[key].get("gaps", [])]
    if gaps: L += ["", "Gaps in the data (not counted, or n too small):", ""] + [f"- {g}" for g in gaps]
    L += ["", "## Baseline query latency (ms, warm connection)", "", "| Route | Query | n | p50 | p95 | p99 | errors |", "|---|---|---|---|---|---|---|"]
    for route, label in (("tcp", "Same-region VM, TCP TLS :5432"), ("edge", "Cloudflare Worker, HTTPS /sql")):
        for q, ql in (("read", "PK point read"), ("write", "Sync write COMMIT")):
            L.append(lat_row(label, ql, S["baseline"][route][q]))
    L += ["", "## COLD START (ms, TCP connect + TLS + SCRAM + SELECT 1; DNS excluded)", "",
          "| Column | n | min | p50 | p95 | p99 | max | errors | warm control p50 |", "|---|---|---|---|---|---|---|---|---|"]
    for k, label in (("loopback", "Primary loopback"), ("vm", "Same-region VM, TCP"), ("edge", "Cloudflare Worker, HTTPS /sql")):
        c = S["cold"]["columns"][k]; m = c.get("cold_ms", {})
        L.append(f"| {label} | {m.get('n', '')} | {f3(m.get('min'))} | {f3(m.get('p50'))} | {f3(m.get('p95'))} | {f3(m.get('p99'))} | {f3(m.get('max'))} | {c.get('errors', '')} | {f3(c.get('warm_control_ms', {}).get('p50'))} |")
    def node_name(role): return 'Primary' if role == 'P' else 'Standby' if role == 'B' else role
    L += ["", "## IDLE FOOTPRINT", "", "Read after the databases went to sleep and a settle time passed. Counted: the core (wbxcore) PSS. The front (beam.smp) "
          "keeps its client connections open and lives on another lifecycle than the databases: its PSS is reported apart below, not counted.", "",
          "| Node | Core PSS slope (KB / DB) | +/- from the reads (KB / DB) | Core PSS intercept (MB) | Host used slope (KB / DB) | Host used intercept (MB) |", "|---|---|---|---|---|---|"]
    for role, n in S["idle"].get("nodes", {}).items():
        p, hf = n.get("pss_fit") or {}, n.get("host_used_fit") or {}
        L.append(f"| {node_name(role)} | {f3(p.get('slope_kb_per_db'))} | {f3(p.get('slope_spread_kb_per_db'))} | {f3(p.get('intercept_mb'))} | {f3(hf.get('slope_kb_per_db'))} | {f3(hf.get('intercept_mb'))} |")
    fnodes = {role: n for role, n in S["idle"].get("nodes", {}).items() if n.get("front_pss_median_kb")}
    if fnodes:
        ns = sorted({int(x) for n in fnodes.values() for x in n["front_pss_median_kb"]})
        L += ["", "Front (beam.smp) PSS, apart:", "", "| Node | Front PSS slope (KB / DB) | " + " | ".join(f"Median at N={x} (MB)" for x in ns) + " |", "|---|---|" + "---|" * len(ns)]
        for role, n in fnodes.items():
            md_ = {int(k): v for k, v in n["front_pss_median_kb"].items()}
            L.append(f"| {node_name(role)} | {f3((n.get('front_pss_fit') or {}).get('slope_kb_per_db'))} | " + " | ".join(f3(md_[x] / 1024) if x in md_ else "" for x in ns) + " |")
    iso = S["isolation"]; lv = iso.get("levels", {})
    def ms3(m, k): return f3((m or {}).get(k))
    if lv:
        L += ["", "## ISOLATION P99: the observed database q against N busy neighbours (ms)", "",
              "Each level: the NOISY samples (queries sent while every neighbour of the level ran) against that level's BASE (neighbours idle) and against the BASE of all levels together.", "",
              "| Neighbours | NOISY n | p50 | p95 | p99 | BASE (level) n | p50 | p95 | p99 | p99 NOISY / BASE (level) | p99 NOISY / BASE (all levels) |", "|---|---|---|---|---|---|---|---|---|---|---|"]
        ab = iso.get("base_ms", {})
        for n, r in lv.items():
            nm, bm = r.get("noisy_ms", {}), r.get("base_ms", {})
            L.append(f"| {n} | {nm.get('n', '')} | {ms3(nm, 'p50')} | {ms3(nm, 'p95')} | {ms3(nm, 'p99')} | {bm.get('n', '')} | {ms3(bm, 'p50')} | {ms3(bm, 'p95')} | {ms3(bm, 'p99')} | {f3(r.get('ratio_p99'))} | {f3(r.get('ratio_p99_all_base'))} |")
        L.append(f"| BASE, all levels | | | | | {ab.get('n', '')} | {ms3(ab, 'p50')} | {ms3(ab, 'p95')} | {ms3(ab, 'p99')} | | |")
        L += ["", "### The load, the probe and the Primary", "",
              "| Neighbours | neighbours' total tx/s | Primary CPU mean % (NOISY) | Primary CPU mean % (BASE) | q errors | q reconnects (NOISY / BASE) | neighbours' failed tx | neighbours not reported | neighbours' error lines (connection / aborted / other) | probe behind | load launch |", "|---|---|---|---|---|---|---|---|---|---|---|"]
        for n, r in lv.items():
            behind = ", ".join(sorted(r.get("probe_behind", {}))) or "no"
            check = "; ".join(f"seg-{k}: {', '.join(p)}" for k, p in r.get("load_incomplete", {}).items()) or "ok"
            ne = r.get("noise_errors") or {}; el = ne.get("error_lines") or {}
            L.append(f"| {n} | {f3(r.get('load_tps_mean'))} | {f3(r.get('primary_cpu_pct_mean_noisy'))} | {f3(r.get('primary_cpu_pct_mean_base'))} | {r['q_errors']} | {r['reconnects']['noisy']} / {r['reconnects']['base']} | {r['load_failed']} | "
                     f"{ne.get('dbs_not_reported', '')} | {noise_cell(el)} | {behind} | {check} |")
        L += ["", "### Segments", "", "The neighbours' columns count the Noise side's own errors (a host at its limit refuses or drops some of them); the q columns (errors, reconnects) are the observed database's.", "",
              "| Neighbours | Segment | n | p50 | p95 | p99 | errors | reconnects | lag p99 | sent / due | after load n | after load p50 | Primary CPU mean % | client CPU max % | background tx | neighbours reported / started | neighbours' error lines (connection / aborted / other) |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for n, r in lv.items():
            for k, s in r["segments"].items():
                m = s["ms"]; ne = s.get("noise_errors") or {}
                rep_ = f"{ne['dbs_reported']} / {ne['dbs_started']}" if ne else ""
                L.append(f"| {n} | {k} | {m.get('n', '')} | {f3(m.get('p50'))} | {f3(m.get('p95'))} | {f3(m.get('p99'))} | {s['errors']} | {s['reconnects']} | {f3(s.get('lag_ms_p99'))} | {probe_cell(s)} | {f3(s.get('ms_after_load', {}).get('n'))} | {f3(s.get('ms_after_load', {}).get('p50'))} | {f3(s.get('primary_cpu_pct_mean'))} | {f3(s.get('client_cpu_pct_max'))} | {f3(s.get('load_transactions'))} | {rep_} | {noise_cell(ne.get('error_lines'))} |")
    else:
        L += ["", "## ISOLATION P99 (ms)", "", f"No levels read ({iso.get('status', '')}){': ' + '; '.join(iso['gaps']) if iso.get('gaps') else ''}"]
    if iso.get("ramp"):
        L += ["", "### Ramp (a PK read at its own rate, not the question of the levels: recorded, not set against their BASE)", "", "| Loaded databases | q p99 (ms) | q reconnects | Primary CPU mean % | background TPS | failed | load check |", "|---|---|---|---|---|---|---|"]
        for e in iso["ramp"]:
            L.append(f"| {e['databases']} | {f3(e['q_ms'].get('p99'))} | {e['reconnects']} | {f3(e.get('primary_cpu_pct_mean'))} | {f3(e.get('load_tps'))} | {f3(e.get('load_failed'))} | {'; '.join(e['load_problems']) if e.get('load_problems') else 'ok' if 'load_problems' in e else ''} |")
    return "\n".join(L) + "\n"


# ---- the public files and the in-house verdicts
VERDICT_KEYS = ("verdict", "verdict_standby", "verdict_basis")              # of a metric
LEVEL_VERDICT_KEYS = ("verdict", "verdict_detail", "why", "notes", "invalid")   # of an ISOLATION level
LINES = {"cold": {"limit_ms": COLD_LIMIT_MS}, "idle": {"limit_kb_per_db": IDLE_LIMIT_KB_PER_DB},
         "isolation": {"band": "every NOISY segment p99 at or below the highest BASE segment p99 of its level; client CPU below 50%"}}


def split(S):
    """S = the whole summary. Returns (public, verdicts): public has no verdict, line or basis (summary.json, summary.md);
    verdicts has them (--verdicts only). A segment's "valid" is public as "counted"."""
    pub = json.loads(json.dumps(S, default=str)); ver = {"header": {k: S["header"].get(k) for k in ("bundle", "date_utc") if k in S["header"]}}
    for key in ("cold", "idle", "isolation", "suite"):
        m = pub[key]; v = ver[key] = {k: m.pop(k) for k in VERDICT_KEYS if k in m}
        v.update(LINES.get(key, {}))
        if key == "isolation":
            if "level_verdicts" in m: v["level_verdicts"] = m.pop("level_verdicts")
            v["levels"] = {}
            for n, r in m.get("levels", {}).items():
                v["levels"][n] = {k: r.pop(k) for k in LEVEL_VERDICT_KEYS if k in r}
                for seg in r["segments"].values(): seg["counted"] = seg.pop("valid")
    return pub, ver


def public_tree(path):
    """True when path is inside a directory named results (the public tree)."""
    p = os.path.realpath(path)
    while p != os.path.dirname(p):
        p = os.path.dirname(p)
        if os.path.basename(p) == "results": return True
    return False


def main(argv):
    if len(argv) < 2: print(__doc__); return 2
    d = argv[1]; sp = argv[argv.index("--suite") + 1] if "--suite" in argv else None
    vp = argv[argv.index("--verdicts") + 1] if "--verdicts" in argv[:-1] else None
    if "--verdicts" in argv and vp is None: print("summarize.py: --verdicts needs a file", file=sys.stderr); return 2
    if vp is not None:
        rd, rv = os.path.realpath(d), os.path.realpath(vp)
        if rv == rd or rv.startswith(rd + os.sep) or public_tree(vp):
            print(f"summarize.py: --verdicts {vp}: inside the results directory or under results/ (the public tree); write it elsewhere", file=sys.stderr); return 2
    hdr = json.load(open(f"{d}/header.json")) if os.path.exists(f"{d}/header.json") else {}
    S = {"header": hdr, "cold": cold(d), "idle": idle(d), "baseline": baseline(d), "isolation": isolation(d), "suite": suite(sp or f"{d}/suite.json")}
    pub, ver = split(S)
    json.dump(pub, open(f"{d}/summary.json", "w"), indent=1, default=str)
    md = report(pub); open(f"{d}/summary.md", "w").write(md); print(md)
    if vp is not None: json.dump(ver, open(vp, "w"), indent=1, default=str)
    return 0


if __name__ == "__main__": sys.exit(main(sys.argv))
