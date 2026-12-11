#!/usr/bin/env python3
"""Unit tests: percentiles, rounding, verdicts (in-house, --verdicts), the public summary without them, the IDLE PSS slope (core only, the front apart), the IDLE settle of idle/run.sh, a synthetic results directory end to end, the suite
declarations, the standby catch-up check, the asleep check of the targets, the load runner's password file, the route registration's User-Agent, the wrangler pin, and a scan of the public tree for
private names. Run with `make test` or `python3 test/test_summarize.py`."""
import csv, glob, hashlib, http.server, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time, unittest
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "summarize"))
import summarize as S


class Rounding(unittest.TestCase):
    def test_nearest_rank(self):
        xs = list(range(1, 101))
        self.assertEqual(S.nearest_rank(xs, 50), 50); self.assertEqual(S.nearest_rank(xs, 95), 95)
        self.assertEqual(S.nearest_rank(xs, 99), 99); self.assertEqual(S.nearest_rank(xs, 100), 100)
        self.assertEqual(S.nearest_rank([5], 99), 5); self.assertIsNone(S.nearest_rank([], 50))
    def test_nearest_rank_unsorted(self):
        self.assertEqual(S.nearest_rank([9, 1, 5, 3, 7], 50), 5)
    def test_stats_fields(self):
        self.assertEqual(set(S.stats([1.0, 2.0])), {"n", "min", "p50", "p95", "p99", "max"}); self.assertEqual(S.stats([]), {"n": 0})
    def test_cold(self):
        self.assertEqual(S.lp_cold_ms(12.01), "13"); self.assertEqual(S.lp_cold_ms(12.0), "12")
        self.assertEqual(S.lp_cold_ms(3.21), "3.3"); self.assertEqual(S.lp_cold_ms(9.99), "10.0")
    def test_sig2(self):
        self.assertEqual(S.lp_sig2_ceil(312), "320"); self.assertEqual(S.lp_sig2_ceil(37.2), "38")
        self.assertEqual(S.lp_sig2_ceil(320), "320"); self.assertEqual(S.lp_sig2_ceil(0), "0"); self.assertEqual(S.lp_sig2_ceil(2.01), "2.1")
        self.assertEqual(S.lp_sig2_ceil(-2.084), "-2.0"); self.assertEqual(S.lp_sig2_ceil(-312), "-310")   # the sign is kept, rounded toward plus (Q32)
    def test_lp_idle_negative_slope_keeps_its_sign(self):   # Q32: -2.084 KB/DB outside the reads' spread is "-2.0", never "2.1"
        self.assertEqual(S.lp_idle(-2.084, 0.0), "-2.0"); self.assertEqual(S.lp_idle(-2.084, 1.0), "-2.0")
    def test_lp_idle_zero_slope(self):
        self.assertEqual(S.lp_idle(0.0, 0.0), "~0"); self.assertEqual(S.lp_idle(0.0, 0.3), "~0")
    def test_lp_idle_within_the_spread(self):   # a slope no larger than its spread from the reads is not told apart from 0, either sign
        self.assertEqual(S.lp_idle(0.5, 0.952), "~0"); self.assertEqual(S.lp_idle(-2.084, 2.5), "~0"); self.assertEqual(S.lp_idle(0.5, 0.5), "~0")
        self.assertEqual(S.lp_idle(0.5, 0.0), "0.5"); self.assertEqual(S.lp_idle(2.01, 2.0), "2.1")
    def test_idle_fit_spread_from_the_reads(self):   # sum |dN| / Sxx * (max - min) / 2: 150/300/600 -> 500 / 105000 per KB of half range
        f = S.idle_fit({150: 100, 300: 175, 600: 325}, {150: [0, 100, 200], 300: [75, 175, 275], 600: [225, 325, 425]})
        self.assertAlmostEqual(f["slope_kb_per_db"], 0.5, places=9); self.assertAlmostEqual(f["slope_spread_kb_per_db"], 100 * 500 / 105000, places=9)
        self.assertEqual(f["reads_per_point"], {150: 3, 300: 3, 600: 3})
        self.assertNotIn("slope_spread_kb_per_db", S.idle_fit({150: 1, 300: 2, 600: 3}))
    def test_ratio(self):
        self.assertEqual(S.lp_ratio(1.34), "1.4"); self.assertEqual(S.lp_ratio(0.8), "1.0")
        self.assertEqual(S.lp_ratio(1.4), "1.4"); self.assertEqual(S.lp_ratio(1.401), "1.5")
    def test_suite(self):
        self.assertEqual(S.lp_suite(241, 241, True), "100"); self.assertEqual(S.lp_suite(240, 241, True), "99.5")
        self.assertEqual(S.lp_suite(9995, 10000, False), "99.9")


class Verdicts(unittest.TestCase):
    def test_cold_pass(self): self.assertEqual(S.cold_verdict(S.stats([3.0] * 99 + [9.9]), 0), "pass")
    def test_cold_fail_p99(self): self.assertEqual(S.cold_verdict(S.stats([3.0] * 90 + [12.0] * 10), 0), "fail")
    def test_cold_fail_p50(self): self.assertEqual(S.cold_verdict(S.stats([11.0] * 100), 0), "fail")
    def test_cold_boundary(self): self.assertEqual(S.cold_verdict(S.stats([10.0] * 100), 0), "fail")
    def test_cold_errors_invalid(self): self.assertEqual(S.cold_verdict(S.stats([3.0] * 100), 1), "invalid")
    def test_iso_pass(self): self.assertEqual(S.iso_verdict([1.0, 1.2, 1.1], [1.1, 1.2, 1.05])["verdict"], "pass")
    def test_iso_pass_better(self): self.assertEqual(S.iso_verdict([1.0, 1.2], [0.9])["verdict"], "pass")
    def test_iso_fail(self):
        r = S.iso_verdict([1.0, 1.2, 1.1], [1.1, 1.9, 1.1]); self.assertEqual(r["verdict"], "fail"); self.assertEqual(r["noisy_outside"], [1.9])
    def test_iso_invalid_one_base(self): self.assertEqual(S.iso_verdict([1.0], [1.0])["verdict"], "invalid")


class IdleSlope(unittest.TestCase):
    """The IDLE verdict uses the least-squares slope of process PSS; host memory is reported, not judged."""
    def test_exact_line(self):
        f = S.idle_fit({0: 1, 150: 1000 + 150 * 3, 300: 1000 + 300 * 3, 600: 1000 + 600 * 3})
        self.assertAlmostEqual(f["slope_kb_per_db"], 3.0, places=9); self.assertAlmostEqual(f["intercept_mb"], 1000 / 1024, places=9)
        self.assertEqual(f["points"], [150, 300, 600])   # the N = 0 reading is not a fit point
    def test_flat_with_fixed_carryover(self):
        f = S.idle_fit({150: 22000, 300: 22000, 600: 22000})
        self.assertEqual(f["slope_kb_per_db"], 0.0); self.assertAlmostEqual(f["intercept_mb"], 22000 / 1024)
    def test_least_squares_not_endpoints(self):   # slope from all three points, not from the two ends
        f = S.idle_fit({150: 0, 300: 300, 600: 0})
        self.assertAlmostEqual(f["slope_kb_per_db"], -0.142857142857, places=9)
    def test_too_few_points(self): self.assertIsNone(S.idle_fit({0: 1, 600: 2}))
    def test_verdict(self):
        self.assertEqual(S.idle_verdict([0.5, 1.9]), "pass"); self.assertEqual(S.idle_verdict([0.5, 2.0]), "fail"); self.assertEqual(S.idle_verdict([]), "invalid")
        self.assertEqual(S.idle_verdict([-1.5, 0.2]), "pass"); self.assertEqual(S.idle_verdict([-7904.0]), "fail")   # magnitude, not sign


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True); open(path, "w").write(text)


VDIR = tempfile.mkdtemp(prefix="verdicts-")   # the in-house verdicts go outside every results directory


def summarize_run(d, script=None, verdicts=True):
    """summarize.py over d. Returns (summary.json, summary.md, the --verdicts file or None). verdicts=False for a script that predates --verdicts."""
    vp = os.path.join(VDIR, f"{abs(hash(d))}.json") if verdicts else None
    subprocess.run([sys.executable, script or os.path.join(ROOT, "summarize", "summarize.py"), d] + (["--verdicts", vp] if vp else []), check=True, capture_output=True)
    return json.load(open(f"{d}/summary.json")), open(f"{d}/summary.md").read(), (json.load(open(vp)) if vp else None)


def merged(pub, ver):
    """The public summary with the in-house verdicts laid back over it (the shape summary.json had before Q21), for the assertions on verdicts."""
    out = json.loads(json.dumps(pub))
    def lay(a, b):
        for k, v in b.items():
            if isinstance(v, dict) and isinstance(a.get(k), dict): lay(a[k], v)
            else: a[k] = v
    if ver: lay(out, ver)
    return out


def full(d, script=None):
    """summary.json with the verdicts laid over it, and summary.md."""
    pub, md, ver = summarize_run(d, script); return merged(pub, ver), md


PRE_Q32_REV = "ef9a2d7"   # the last revision whose IDLE LP value drops the slope's sign (-2.084 KB/DB printed as "2.1") and prints "0" below the in-house line (Q32)
PRE_Q26_REV = "8cce4aa"   # the last revision whose IDLE slope is wbxcore + beam.smp PSS and whose idle/run.sh reads at once after the asleep check (Q26)
PRE_Q23_REV = "1875a34"   # the last revision whose isolation/run.sh fails an N segment on a neighbour's own error (Q23)
PRE_Q21_REV = "e63139c"   # the last revision whose summary.json / summary.md carry the verdicts (the broken build for the scan)
OLD_REV = "add5512"   # the last revision whose summary counts every probe sample, whenever it was sent (the negative control)
WALL0 = 1_800_000_000_000   # a probe's t0 on the wall clock (epoch ms)
WINDOW = {"window_start_ms": WALL0 - 500, "window_end_ms": WALL0 + 60_000, "load_rate": None}   # the load ran from before the probe to after it


class EndToEnd(unittest.TestCase):
    """A synthetic results directory through summarize.py: every metric and column appears in summary.json and summary.md."""
    def build(self, with_edge, standby_kb_per_db=0.5, front_kb_per_db=0, script=None, primary_kb_per_db=0.5, read_step_kb=0):
        return full(self.make(tempfile.mkdtemp(), with_edge, standby_kb_per_db, front_kb_per_db, primary_kb_per_db, read_step_kb), script)

    def make(self, d, with_edge, standby_kb_per_db=0.5, front_kb_per_db=0, primary_kb_per_db=0.5, read_step_kb=0):
        ph = "round,kind,seq,db,addr,dns_us,total_us,status,err\n"; qh = "seq,sched_ms,lat_us,lag_us,status,err\n"
        write(f"{d}/cold-loopback/round1.csv", ph + "".join(f"1,cold,{i},db,127.0.0.1,0,{3000 + i},0,\n" for i in range(100)) + "".join(f"1,warm,{i},db,127.0.0.1,0,{1000 + i},0,\n" for i in range(100)))
        write(f"{d}/cold-vm/round1.csv", ph + "".join(f"1,cold,{i},db,192.0.2.1,500,{30000 + i},0,\n" for i in range(100)))
        rows_ = ["label\tN\trole\tread\tts\tused_kb\tcore_pss_anon_kb\tcore_pss_shmem_kb\tfront_pss_anon_kb\tfront_pss_shmem_kb"]
        for n in (0, 150, 300, 600):
            for role in ("P", "B"):
                core = 20000 + round(n * primary_kb_per_db) if role == "P" else 20000 + int(n * standby_kb_per_db)
                step = read_step_kb if role == "P" else 0   # the Primary's 3 reads at a point: core, core + step, core + 2 step (median core + step)
                front = 30000 + int(n * front_kb_per_db)
                rows_ += [f"x\t{n}\t{role}\t{k}\tt\t{1000000 + n * 50 + k}\t{core + k * step}\t100\t{front}\t0" for k in range(3)]   # core PSS 0.5 KB/DB (Standby: standby_kb_per_db), front front_kb_per_db, host 50 KB/DB
        write(f"{d}/idle/mem.tsv", "\n".join(rows_) + "\n")
        for q in ("read", "write"): write(f"{d}/baseline/{q}.csv", qh + "".join(f"{i},{i * 20},{1000 + i},5,0,\n" for i in range(300)))
        for lv in (2, 5):   # two levels: 2 and 5 loaded neighbours
            for seg, base in (("1-B", 1000), ("1-N", 1100), ("2-B", 1100), ("2-N", 1000)):
                write(f"{d}/isolation/L{lv}/seg-{seg}.csv", qh.strip() + ",wall_ms\n" + "".join(f"{i},{i * 20},{base + i % 10},0,0,,{WALL0 + i * 20}\n" for i in range(200)))
                write(f"{d}/isolation/L{lv}/seg-{seg}.p.csv", "ts,cpu_pct,lag\nt,95.0,\n")
            write(f"{d}/isolation/L{lv}/seg-1-N.load.json", json.dumps({"dbs_started": lv, "dbs_reported": lv, "transactions": 400, "failed": 0, "error_lines": {}, **WINDOW}))
            write(f"{d}/isolation/L{lv}/seg-2-N.load.json", json.dumps({"dbs_started": lv, "dbs_reported": lv, "transactions": 380, "failed": 0, "error_lines": {}, **WINDOW}))
        for k in (2, 5):
            write(f"{d}/isolation/ramp-{k}.csv", qh + "".join(f"{i},{i * 20},{1000 + k},0,0,\n" for i in range(50)))
            write(f"{d}/isolation/ramp-{k}.p.csv", "ts,cpu_pct,lag\nt,50.0,\n")
        write(f"{d}/suite.json", json.dumps({"regress_ok": 241, "regress_total": 243, "isolation_ok": 139, "isolation_total": 139,
                                             "regress_all_ok_outside_declared": True, "isolation_all_ok_outside_declared": True}))
        if with_edge:
            write(f"{d}/edge/cold.csv", ph.strip() + ",colo\n" + "".join(f"1,cold,{i},db,,,{40000 + i},0,,NRT\n" for i in range(20)))
            for q in ("read", "write"): write(f"{d}/edge/{q}.csv", qh.strip() + ",colo\n" + "".join(f"{i},,{20000 + i},,0,,NRT\n" for i in range(20)))
        return d

    def test_public_summary_has_no_verdict(self):   # summary.json / summary.md: numbers, n, errors, method and LP, never a verdict or a line
        d = self.make(tempfile.mkdtemp(), True); pub, md, ver = summarize_run(d)
        self.assertEqual(verdict_violations("summary.md", md) + verdict_violations("summary.json", json.dumps(pub)), [], md)
        for k in ("cold", "idle", "isolation", "suite"):
            self.assertFalse({"verdict", "verdict_basis", "verdict_standby", "level_verdicts"} & set(pub[k]), k); self.assertIn("method", pub[k])
        self.assertEqual((pub["cold"]["lp"], pub["idle"]["lp"], pub["isolation"]["lp"], pub["suite"]["lp"]), ("3.1", "0.5", "1.0", "100"))   # fill_lp.py reads lp
        for lv in pub["isolation"]["levels"].values():
            self.assertFalse({"verdict", "verdict_detail", "why", "notes", "invalid"} & set(lv)); self.assertTrue(all("counted" in s and "valid" not in s for s in lv["segments"].values()))
        self.assertIn("| Metric | Value | What is measured |", md); self.assertIn("| COLD START | 3.1 ms |", md)
        iso_row = next(ln for ln in md.splitlines() if ln.startswith("| ISOLATION P99 |"))   # Q23: what the top level is, in What is measured
        for part in ("600 databases on one host) is measured at the capacity limit of one host", "rebalanced continuously across clusters by disk usage and CPU usage",
                     "synchronous replication", "the Noise of a whole host at its maximum load", "neighbours' own errors", "counted per segment and reported by kind"):
            self.assertIn(part, iso_row)
        # the in-house file: verdicts, lines and basis
        self.assertEqual((ver["cold"]["verdict"], ver["idle"]["verdict"], ver["isolation"]["verdict"]), ("pass", "pass", "pass"))
        self.assertEqual((ver["cold"]["limit_ms"], ver["idle"]["limit_kb_per_db"]), (10.0, 2.0)); self.assertIn("below 10 ms", ver["cold"]["verdict_basis"])
        self.assertEqual(ver["isolation"]["level_verdicts"], {"2": "pass", "5": "pass"})

    def test_without_the_flag_no_verdicts_file(self):
        d = self.make(tempfile.mkdtemp(), False); before = set(os.listdir(VDIR))
        subprocess.run([sys.executable, os.path.join(ROOT, "summarize", "summarize.py"), d], check=True, capture_output=True)
        self.assertEqual(set(os.listdir(VDIR)), before); self.assertEqual(sorted(f for f in os.listdir(d) if f.startswith("summary")), ["summary.json", "summary.md"])

    def test_verdicts_refused_in_the_public_tree(self):
        with tempfile.TemporaryDirectory() as t:
            d = self.make(os.path.join(t, "results", "run"), False)
            for vp in (os.path.join(d, "v.json"), os.path.join(t, "results", "v.json"), os.path.join(t, "results", "x", "v.json")):
                r = subprocess.run([sys.executable, os.path.join(ROOT, "summarize", "summarize.py"), d, "--verdicts", vp], capture_output=True, text=True)
                self.assertEqual(r.returncode, 2, vp); self.assertIn("public tree", r.stderr); self.assertFalse(os.path.exists(vp))
                self.assertFalse(os.path.exists(os.path.join(d, "summary.json")))   # refused before anything is written
        d = self.make(tempfile.mkdtemp(), False)   # a run outside results/: the run directory itself, and the flag without a file
        for extra in (["--verdicts", d], ["--verdicts"]):
            r = subprocess.run([sys.executable, os.path.join(ROOT, "summarize", "summarize.py"), d] + extra, capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, extra); self.assertNotIn("Traceback", r.stderr); self.assertFalse(os.path.exists(os.path.join(d, "summary.json")), extra)

    def test_isolation_short_of_data_is_a_gap_in_neutral_words(self):   # one BASE segment: no comparison; public says n too small, not a verdict
        d = self.make(tempfile.mkdtemp(), False)
        for f in glob.glob(f"{d}/isolation/L*/seg-2-B*"): os.remove(f)
        pub, md, ver = summarize_run(d)
        self.assertEqual(ver["isolation"]["verdict"], "invalid")
        self.assertIn("L5: n too small: 1 BASE and 2 NOISY segments counted; the comparison takes 2 or more BASE and 1 or more NOISY", pub["isolation"]["gaps"])
        self.assertIn("Gaps in the data", md); self.assertEqual(verdict_violations("summary.md", md) + verdict_violations("summary.json", json.dumps(pub)), [])

    def test_all_metrics(self):
        j, md = self.build(True)
        self.assertEqual(j["cold"]["verdict"], "pass"); self.assertEqual(j["cold"]["columns"]["loopback"]["warm_control_ms"]["n"], 100)
        self.assertEqual(j["cold"]["columns"]["vm"]["cold_ms"]["n"], 100); self.assertEqual(j["cold"]["columns"]["edge"]["colo"], ["NRT"])
        self.assertAlmostEqual(j["idle"]["nodes"]["P"]["pss_fit"]["slope_kb_per_db"], 0.5, places=6)
        self.assertAlmostEqual(j["idle"]["nodes"]["B"]["host_used_fit"]["slope_kb_per_db"], 50.0, places=6)
        self.assertEqual(j["idle"]["verdict"], "pass"); self.assertEqual(j["idle"]["lp"], "0.5")   # the reads agree: 0.5 is told apart from 0
        self.assertAlmostEqual(j["idle"]["slope_primary_kb_per_db"], 0.5, places=6); self.assertEqual(j["idle"]["verdict_standby"], "pass")
        self.assertIn("on the Primary", j["idle"]["verdict_basis"])
        self.assertEqual(j["baseline"]["tcp"]["write"]["ms"]["n"], 300); self.assertEqual(j["baseline"]["edge"]["read"]["ms"]["n"], 20)
        self.assertEqual(j["isolation"]["verdict"], "pass"); self.assertEqual([e["databases"] for e in j["isolation"]["ramp"]], [2, 5])
        self.assertEqual(sorted(j["isolation"]["levels"], key=int), ["2", "5"]); self.assertEqual(j["isolation"]["level_verdicts"], {"2": "pass", "5": "pass"})
        self.assertEqual(j["isolation"]["base_ms"]["n"], 800)   # the BASE of both levels together
        self.assertEqual(j["isolation"]["lp_level"], 5); self.assertIn("(L5)", j["isolation"]["verdict_basis"])
        self.assertNotIn("ratio_to_base_p99", j["isolation"]["ramp"][0])   # the ramp's PK read is not the levels' question: no ratio to their BASE
        self.assertEqual(j["suite"]["lp"], "100")
        for word in ("COLD START", "IDLE FOOTPRINT", "ISOLATION P99", "PG 19 SUITE", "PK point read", "Sync write COMMIT", "Cloudflare Worker", "Primary loopback", "Ramp", "Neighbours", "BASE, all levels"):
            self.assertIn(word, md)

    def test_idle_primary_decides(self):   # only the Standby grows a lot: the verdict and the LP value follow the Primary, the Standby is kept beside it
        j, md = self.build(False, standby_kb_per_db=9.0); i = j["idle"]
        self.assertEqual(i["verdict"], "pass"); self.assertEqual(i["lp"], "0.5"); self.assertAlmostEqual(i["slope_primary_kb_per_db"], 0.5, places=6)
        self.assertAlmostEqual(i["slope_standby_kb_per_db"], 9.0, places=6); self.assertEqual(i["verdict_standby"], "fail")
        self.assertAlmostEqual(i["nodes"]["B"]["pss_fit"]["slope_kb_per_db"], 9.0, places=6)
        self.assertIn("| Standby | 9.000 |", md)

    def test_idle_counts_the_core_only(self):   # the front grows 40 KB/DB: the slope, the LP value and the verdict are the core's alone (Q26)
        j, md = self.build(False, front_kb_per_db=40.0); i = j["idle"]
        self.assertAlmostEqual(i["slope_primary_kb_per_db"], 0.5, places=6); self.assertEqual(i["lp"], "0.5"); self.assertEqual(i["verdict"], "pass")
        self.assertAlmostEqual(i["nodes"]["P"]["pss_fit"]["slope_kb_per_db"], 0.5, places=6)
        self.assertEqual(i["nodes"]["P"]["pss_median_kb"]["150"], 20000 + 75 + 100)   # core anon + shmem, no front
        self.assertNotIn("beam.smp PSS (Pss_Anon", i["method"]); self.assertIn("wbxcore", i["method"])

    def test_idle_front_is_reported_apart(self):   # the front's own slope and its median per point, beside the core's, in summary.json and summary.md
        j, md = self.build(False, front_kb_per_db=40.0); i = j["idle"]
        for role in ("P", "B"):
            self.assertAlmostEqual(i["nodes"][role]["front_pss_fit"]["slope_kb_per_db"], 40.0, places=6)
            self.assertAlmostEqual(i["front_slope_kb_per_db"][role], 40.0, places=6)
            self.assertEqual(i["nodes"][role]["front_pss_median_kb"], {"0": 30000, "150": 36000, "300": 42000, "600": 54000})
        self.assertIn("Front (beam.smp) PSS, apart", md); self.assertIn("| Primary | 40.000 | 29.297 | 35.156 | 41.016 | 52.734 |", md)
        self.assertIn("| Primary | 0.500 |", md)   # the core's row

    def test_idle_core_only_fails_on_the_pre_q26_build(self):   # the build before Q26 adds the front into the slope: 40.5 KB/DB, not 0.5
        with tempfile.TemporaryDirectory() as t:
            old = os.path.join(t, "summarize"); os.makedirs(old)
            for f in ("summarize.py", "pgbench_agg.py"):
                with open(os.path.join(old, f), "w") as h: h.write(subprocess.run(["git", "-C", ROOT, "show", f"{PRE_Q26_REV}:summarize/{f}"], check=True, capture_output=True, text=True).stdout)
            j, _ = self.build(False, front_kb_per_db=40.0, script=os.path.join(old, "summarize.py"))
            self.assertAlmostEqual(j["idle"]["slope_primary_kb_per_db"], 40.5, places=6); self.assertNotIn("front_slope_kb_per_db", j["idle"])

    def test_idle_negative_slope_keeps_its_sign(self):   # Q32: the core shrinks 2.1 KB/DB and the reads agree: the LP value is "-2.1", the table the signed slope and its +/-
        j, md = self.build(False, primary_kb_per_db=-2.1); i = j["idle"]
        self.assertEqual(i["lp"], "-2.1"); self.assertAlmostEqual(i["slope_primary_kb_per_db"], -2.1, places=6); self.assertEqual(i["slope_primary_spread_kb_per_db"], 0.0)
        self.assertIn("| IDLE FOOTPRINT | -2.1 KB / DB |", md); self.assertIn("Primary core PSS slope -2.100 +/- 0.000 KB / DB", md)
        self.assertIn("| Primary | -2.100 | 0.000 |", md)

    def test_idle_zero_slope_is_about_zero(self):   # a flat core: "~0", never a bare "0" from the in-house line
        j, md = self.build(False, primary_kb_per_db=0); i = j["idle"]
        self.assertAlmostEqual(i["slope_primary_kb_per_db"], 0.0, places=9); self.assertEqual(i["lp"], "~0"); self.assertIn("| IDLE FOOTPRINT | ~0 KB / DB |", md)

    def test_idle_positive_slope_within_the_spread_is_about_zero(self):   # 0.5 KB/DB, the 3 reads 400 KB apart at each point: +/- 0.952 covers it
        j, md = self.build(False, read_step_kb=200); i = j["idle"]
        self.assertAlmostEqual(i["slope_primary_kb_per_db"], 0.5, places=6); self.assertAlmostEqual(i["slope_primary_spread_kb_per_db"], 200 * 500 / 105000, places=9)
        self.assertEqual(i["lp"], "~0"); self.assertIn("| IDLE FOOTPRINT | ~0 KB / DB |", md); self.assertIn("| Primary | 0.500 | 0.952 |", md)
        self.assertIn("+0.500 +/- 0.952 KB / DB", md); self.assertEqual(verdict_violations("summary.md", md), [])

    def test_idle_sign_lost_on_the_pre_q32_build(self):   # the negative control: the build before Q32 prints -2.1 KB/DB as "2.1"
        with tempfile.TemporaryDirectory() as t:
            old = os.path.join(t, "summarize"); os.makedirs(old)
            for f in ("summarize.py", "pgbench_agg.py"):
                with open(os.path.join(old, f), "w") as h: h.write(subprocess.run(["git", "-C", ROOT, "show", f"{PRE_Q32_REV}:summarize/{f}"], check=True, capture_output=True, text=True).stdout)
            j, _ = self.build(False, primary_kb_per_db=-2.1, script=os.path.join(old, "summarize.py"))
            self.assertAlmostEqual(j["idle"]["slope_primary_kb_per_db"], -2.1, places=6); self.assertEqual(j["idle"]["lp"], "2.1")

    def test_edge_missing_gives_empty_column(self):
        j, md = self.build(False)
        self.assertEqual(j["cold"]["columns"]["edge"]["status"], "none"); self.assertEqual(j["baseline"]["edge"]["read"]["status"], "none")
        self.assertIn("| Cloudflare Worker, HTTPS /sql | PK point read |  |", md)


# ---- public tree scan: private names, addresses and non-English text must not be published
# Private words are kept only as truncated sha256 hashes of lower-case tokens, so this file does not publish them either.
PRIVATE_TOKENS = {"61a40d5a7ff2a11e", "f1fcab9f8eabc002", "9312ca5ff44e763e", "e84e0d792d8cc3a6", "6aca32fad394906e", "ae9e85dd1237f575",
                  "548bcf3e89779bf0", "9031ad13cdc840f0", "575ca9d4069e3ad5", "57de4cf40144bdf7", "49f756463ad9dcfb", "7a4e79b4c3c40e09",
                  "ec6f049478046f72", "ebea50f152ce67de", "03e34f40c142624d", "ebbfb53547b778a1", "d3e461704d069866", "d996b264d93325eb"}
ALLOWED_IPV4 = re.compile(r"^(127\.|0\.0\.0\.0$|192\.0\.2\.|198\.51\.100\.|203\.0\.113\.)")


def violations(name, text, tokens=PRIVATE_TOKENS):
    out = []
    for i, ln in enumerate(text.splitlines(), 1):
        if re.search(r"[^\x00-\x7f\u203b]", ln): out.append(f"{name}:{i}: non-ASCII text")
        for ip in re.findall(r"(?<![\d.])\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}(?![\d.])", ln):
            if not ALLOWED_IPV4.match(ip): out.append(f"{name}:{i}: IPv4 address {ip}")
        if re.search(r"\b20\d\d-\d\d-\d\d_\d\d\b", ln): out.append(f"{name}:{i}: internal work-item id")
        if re.search(r"[\w.+-]+@[\w-]+(\.[\w-]+)*\.[A-Za-z]{2,}\b", ln) and "@example." not in ln: out.append(f"{name}:{i}: e-mail address")
        for t in set(re.findall(r"[a-z0-9]+", ln.lower())):
            if hashlib.sha256(t.encode()).hexdigest()[:16] in tokens: out.append(f"{name}:{i}: private name")
    return out


# ---- the verdicts are the in-house shipping line: no verdict word and no line value may reach results/ (summary.json, summary.md)
# The raw output of the PG 19 suite (results/<run>/suite/: pg_regress's own "ok" / "failed" per test, and the comparison of those
# outcomes) is the measurement itself and is not scanned for words.
VERDICT_WORDS = re.compile(r"verdict|\b(pass|passes|fail|invalid|thresholds?|judged?)\b", re.I)
LINE_VALUES = re.compile(r"\b(below|under|above|at or below|at most|less than|within)\s+(the\s+)?(\d[\d.]*\s*(ms|KB|%)|highest|top)|\bband\b|>=\s*50\s*%", re.I)


def verdict_violations(name, text):
    out = []
    for i, ln in enumerate(text.splitlines(), 1):
        if VERDICT_WORDS.search(ln): out.append(f"{name}:{i}: verdict word ({VERDICT_WORDS.search(ln).group(0)})")
        if LINE_VALUES.search(ln): out.append(f"{name}:{i}: line value ({LINE_VALUES.search(ln).group(0)})")
    return out


def results_files(files):
    """The files under results/ that the verdict scan reads: everything but the suite's raw output (results/<run>/suite/)."""
    return [f for f in files if f.startswith("results/") and "/suite/" not in f]


def public_files():
    try:
        fs = subprocess.run(["git", "-C", ROOT, "ls-files", "--cached", "--others", "--exclude-standard"], check=True, capture_output=True, text=True).stdout.split()
    except Exception:   # not a git checkout: walk the tree, skipping what .gitignore keeps out of the repository
        fs = []
        for a, ds, fl in os.walk(ROOT):
            ds[:] = [d for d in ds if d not in (".git", "bin", "build", "__pycache__")]
            fs += [os.path.relpath(os.path.join(a, f), ROOT) for f in fl if not f.endswith((".pyc", ".tmp", ".pgpass")) and not f.startswith("targets")]
    return [f for f in fs if os.path.isfile(os.path.join(ROOT, f))]


sys.path.insert(0, os.path.join(ROOT, "suite"))
import hunks as H


def hunks_of(text):
    with tempfile.NamedTemporaryFile("w", suffix=".diffs", delete=False) as f: f.write(text)
    try: return H.load_hunks(f.name)
    finally: os.unlink(f.name)


def diff_of(test, lines):   # one pg_regress-style diff with one hunk
    return f"diff -U3 /e/{test}.out /r/{test}.out\n--- /e/{test}.out\n+++ /r/{test}.out\n@@ -1,3 +1,3 @@\n" + "".join(l + "\n" for l in lines)


class SuiteDeclarations(unittest.TestCase):
    DECL = os.path.join(ROOT, "suite", "declared-hunks.txt")

    def judge(self, suite, test, lines):
        return H.judge(hunks_of(diff_of(test, lines))[test], H.load_decl(self.DECL, suite).get(test, []))

    def test_every_item_is_known(self):   # an unknown @item silently drops its lines, so a mistranslated name must fail here
        items = [l.split(" ", 1)[1].strip() for l in open(self.DECL, encoding="utf-8") if l.startswith("@item ")]
        self.assertEqual(sorted(set(items)), sorted(H.ITEMS))

    def test_wal_key_does_not_depend_on_the_limit(self):   # 20 MB (paid, 5 s of bandwidth) and any other value match the same key
        for v in ("20000000", "5000000", "4000000"):
            r = self.judge("regress", "gin", [' insert into gin_test_tbl select array[1, 2, g]',
                                              f'+ERROR:  statement WAL size exceeds "dleam.statement_wal_limit" ({v} bytes)'])
            self.assertIsNotNone(r[0], v); self.assertEqual(r[0].item, "plan limits")

    def test_other_statement_hitting_the_limit_stays_outside(self):
        r = self.judge("regress", "gin", [' insert into other_table select 1', '+ERROR:  statement WAL size exceeds "dleam.statement_wal_limit" (20000000 bytes)'])
        self.assertIsNone(r[0])

    def test_same_database_ddl_item(self):
        r = self.judge("isolation", "multiple-cic", ["+step s2i: <... completed>", "+ERROR:  canceling statement: waiting for the cluster's DDL lane"])
        self.assertIsNotNone(r[0]); self.assertEqual(r[0].item, "one DDL at a time per database")
        self.assertIsNone(self.judge("isolation", "multiple-cic", ["+ERROR:  something else"])[0])

    def chain_judge(self, name):   # judge a small diff kept under test/suite-diffs/ (the core's own files are not in this repository)
        d = H.load_hunks(os.path.join(ROOT, "test", "suite-diffs", name))
        return H.judge(d["intra-grant-inplace-db"], H.load_decl(self.DECL, "isolation")["intra-grant-inplace-db"])

    def test_chain_in_two_lines_is_declared(self):   # the two lines of the chain (admin command, then application name) are in one hunk
        r = self.chain_judge("chain-split.diffs")
        self.assertEqual(len(r), 1); self.assertIsNotNone(r[0]); self.assertEqual(r[0].item, "one DDL at a time per database")

    def test_connection_closed_alone_stays_outside(self):   # `server closed the connection unexpectedly` without the admin command is a real failure
        self.assertEqual(self.chain_judge("chain-closed.diffs"), [None])

    def lane_judge(self, name, test="insert-conflict-do-update-4"):   # judge a lane-refusal diff under test/suite-diffs/ against the given test's declarations
        d = H.load_hunks(os.path.join(ROOT, "test", "suite-diffs", name))
        return H.judge(d["insert-conflict-do-update-4"], H.load_decl(self.DECL, "isolation").get(test, []))

    def test_setup_refused_by_busy_lane_stays_outside(self):   # the lane refusal came from the suite runner's watchdog cleanup racing the next test; fixed in the runner, not declared
        self.assertEqual(self.lane_judge("lane-busy.diffs"), [None])
        self.assertEqual(self.lane_judge("lane-busy.diffs", "insert-conflict-do-update-3"), [None])

    def test_readme_lists_the_items(self):   # the README's declared list and hunks.py's ITEMS are the same, in the same order
        text = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
        sec = text.split("## ※ Declared unsupported features", 1)[1].split("\n## ", 1)[0]
        got = [re.sub(r"[`*]", "", m).strip().lower() for m in re.findall(r"^\d+\. \*\*(.+?)\*\*", sec, re.M)]
        self.assertEqual(got, [i.lower() for i in H.ITEMS])


class FakeCtl:   # a core control socket answering `role` with the next line of a list (the last one repeats)
    def __init__(self, path, answers):
        self.path, self.answers, self.asked = path, list(answers), 0
        self.s = socket.socket(socket.AF_UNIX); self.s.bind(path); self.s.listen(8)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try: c, _ = self.s.accept()
            except OSError: return
            with c:
                if c.recv(100).strip() == b"role":
                    a = self.answers[min(self.asked, len(self.answers) - 1)]; self.asked += 1
                    c.sendall(a.encode() + b"\n")


class StandbyCatchUp(unittest.TestCase):
    def run_wait(self, p_lines, b_lines, **env):
        with tempfile.TemporaryDirectory() as d:
            p, b = FakeCtl(os.path.join(d, "p.sock"), p_lines), FakeCtl(os.path.join(d, "b.sock"), b_lines)
            e = dict(os.environ, BENCH_P_SSH="", BENCH_B_SSH="", BENCH_P_SUDO="", BENCH_P_CTL_SOCK=p.path, BENCH_B_CTL_SOCK=b.path,
                     BENCH_ASLEEP_LIMIT="2", **env)
            for k in ("BENCH_B_READY_CMD", "BENCH_NO_B"): e.pop(k, None) if k not in env else None
            r = subprocess.run(["bash", "-c", '. lib/common.sh; wait_b_ready'], cwd=ROOT, env=e, capture_output=True, text=True, timeout=60)
            return r.returncode, b.asked, r.stdout + r.stderr

    P = "role=primary gen=1 sysid=00 insert=0x3000 written=0x3000 flushed=0x3000 receiving=false applied=- x=1"
    def B(self, applied): return f"role=standby gen=1 sysid=00 insert=0x3000 written=0x3000 flushed=0x3000 receiving=true applied={applied} replay_workers=1"

    def test_waits_until_applied_reaches_flushed(self):
        rc, asked, out = self.run_wait([self.P], [self.B("0x1000"), self.B("0x3000")])
        self.assertEqual(rc, 0, out); self.assertEqual(asked, 2, out)

    def test_behind_standby_fails(self):
        rc, asked, out = self.run_wait([self.P], [self.B("0x2fff")])
        self.assertNotEqual(rc, 0, out)

    def test_not_a_primary_fails(self):
        rc, asked, out = self.run_wait([self.P.replace("role=primary", "role=standby")], [self.B("0x9000")])
        self.assertNotEqual(rc, 0, out); self.assertEqual(asked, 0, out)

    def test_standby_without_replay_fails(self):
        rc, asked, out = self.run_wait([self.P], [self.B("-")])
        self.assertNotEqual(rc, 0, out)

    def test_no_standby_skips(self):
        rc, asked, out = self.run_wait([self.P], [self.B("0x0")], BENCH_NO_B="1")
        self.assertEqual(rc, 0, out); self.assertEqual(asked, 0, out)

    def test_own_command_replaces_the_default(self):
        rc, asked, out = self.run_wait([self.P], [self.B("0x0")], BENCH_B_READY_CMD="true")
        self.assertEqual((rc, asked), (0, 0), out)
        rc, asked, out = self.run_wait([self.P], [self.B("0x9000")], BENCH_B_READY_CMD="false")
        self.assertNotEqual(rc, 0, out)


class AsleepTargets(unittest.TestCase):
    """wait_asleep judges the targets' databases by their tenant lines; the service's own databases (awake) are not counted."""
    N = 4
    def stats(self, bench=None, drop=None, tenants=True):
        bench = bench or {}
        lines = [f"total sweeps=1846 swept_now={self.N + 1} active_now=2 wakes=12"]
        if tenants:
            lines += ["tenant dleam_meter state=Awake active=2 sweeps=0", "tenant probe state=Awake active=1 sweeps=0",
                      "tenant dleam_ledger state=Swept active=0 sweeps=9"]
            for i in range(1, self.N + 1):
                db = f"bench{i:04d}"
                if db == drop: continue
                st, ac = bench.get(db, ("Swept", 0))
                lines.append(f"tenant {db} state={st} active={ac} sweeps=4")
        lines.append(f"rows {len(lines) + 1}")
        return "\n".join(lines) + "\n"

    def run_wait(self, text, want="", stdout_only=False):
        with tempfile.TemporaryDirectory() as d:
            t, f = os.path.join(d, "targets.tsv"), os.path.join(d, "sweep-stats.txt")
            with open(t, "w") as h:
                h.write("# host port db user password\n")
                for i in range(1, self.N + 1): h.write(f"h{i}.test\t5432\tbench{i:04d}\tbench{i:04d}\tpw\n")
            with open(f, "w") as h: h.write(text)
            # limit 0: exactly one reading; the verdict comes from the file, never from the clock
            e = dict(os.environ, BENCH_TARGETS=t, BENCH_STATS_CMD=f"cat '{f}'", BENCH_ASLEEP_LIMIT="0", BENCH_POLL_S="1")
            r = subprocess.run(["bash", "-c", f'. lib/common.sh; wait_asleep "{want}"'], cwd=ROOT, env=e, capture_output=True, text=True, timeout=60)
            return r.returncode, r.stdout if stdout_only else r.stdout + r.stderr

    def test_all_bench_swept_passes_with_service_databases_awake(self):
        rc, out = self.run_wait(self.stats())
        self.assertEqual(rc, 0, out)
        for x in ("asleep ok", "4/4", "dleam_meter=Awake/active=2", "probe=Awake/active=1", "dleam_ledger=Swept/active=0"): self.assertIn(x, out)

    def test_one_bench_awake_fails(self):
        rc, out = self.run_wait(self.stats(bench={"bench0003": ("Awake", 1)}))
        self.assertNotEqual(rc, 0, out); self.assertIn("bench0003=Awake/active=1", out)

    def test_failure_line_is_on_stdout(self):   # the runners keep stdout in asleep.log (| tee -a): the last reading must be there
        rc, out = self.run_wait(self.stats(bench={"bench0003": ("Awake", 1)}), stdout_only=True)
        self.assertNotEqual(rc, 0, out)
        for x in ("asleep NOT reached", "bench0003=Awake/active=1", "dleam_meter=Awake/active=2"): self.assertIn(x, out)

    def test_one_bench_swept_but_active_fails(self):
        rc, out = self.run_wait(self.stats(bench={"bench0002": ("Swept", 1)}))
        self.assertNotEqual(rc, 0, out); self.assertIn("bench0002=Swept/active=1", out)

    def test_bench_without_a_line_fails(self):
        rc, out = self.run_wait(self.stats(drop="bench0004"))
        self.assertNotEqual(rc, 0, out); self.assertIn("bench0004=missing", out)

    def test_want_counts_the_first_rows_of_targets(self):
        text = self.stats(bench={"bench0004": ("Awake", 1)})
        rc, out = self.run_wait(text, "3")
        self.assertEqual(rc, 0, out); self.assertNotIn("bench0004", out)   # rows after want are not listed as not counted
        self.assertNotEqual(self.run_wait(text, "4")[0], 0)

    def test_zero_passes_with_service_databases_awake(self):
        rc, out = self.run_wait(self.stats(bench={f"bench{i:04d}": ("Awake", 1) for i in range(1, self.N + 1)}), "0")
        self.assertEqual(rc, 0, out)

    def test_more_than_targets_fails(self):
        self.assertNotEqual(self.run_wait(self.stats(), "5")[0], 0)

    def test_no_tenant_lines_falls_back_to_the_total_line(self):
        ok = f"total sweeps=10 swept_now={self.N} active_now=0\nrows 2\n"
        self.assertEqual(self.run_wait(ok)[0], 0)
        self.assertNotEqual(self.run_wait(ok.replace("active_now=0", "active_now=1"))[0], 0)
        self.assertNotEqual(self.run_wait(ok.replace(f"swept_now={self.N}", f"swept_now={self.N - 1}"))[0], 0)
        self.assertNotEqual(self.run_wait("")[0], 0)


class IdleSettle(unittest.TestCase):
    """idle/run.sh waits BENCH_IDLE_SETTLE_S (300) s after the asleep check at every point (N=0 too), checks the sleep once more,
    then reads; a database that woke up during the settle dies the run before the reading (Q26). mem.sh, pgbench-init.sh, sleep
    and the sweep statistics are fakes that write what they were called with to one file."""
    def run_idle(self, settle=None, awake_at=None):
        with tempfile.TemporaryDirectory() as d:
            for sub in ("lib", "idle", "provision", "fakebin"): os.makedirs(os.path.join(d, sub))
            shutil.copy(os.path.join(ROOT, "lib", "common.sh"), os.path.join(d, "lib")); shutil.copy(os.path.join(ROOT, "idle", "run.sh"), os.path.join(d, "idle"))
            calls, t = os.path.join(d, "calls"), os.path.join(d, "targets.tsv")
            with open(t, "w") as h: h.write("".join(f"h\t5432\tbench{i:04d}\tu\tpw\n" for i in range(1, 5)))
            # the statistics: every database asleep, except bench0001 awake from the awake_at-th reading on
            stats = ('n=$(( $(grep -c "^stats" "$FAKE_CALLS") + 1 )); echo stats >> "$FAKE_CALLS"; echo "total sweeps=1"\n'
                     'for i in 1 2 3 4; do st=Swept; [ -n "${FAKE_AWAKE_AT:-}" ] && [ "$n" -ge "$FAKE_AWAKE_AT" ] && [ $i = 1 ] && st=Awake; echo "tenant bench000$i state=$st active=0"; done\n')
            for path, text in (("idle/mem.sh", 'echo "mem $2" >> "$FAKE_CALLS"\n'), ("provision/pgbench-init.sh", 'echo "init $1 $2" >> "$FAKE_CALLS"\n'),
                               ("fakebin/sleep", '#!/bin/bash\necho "sleep $1" >> "$FAKE_CALLS"\n'), ("stats.sh", stats)):
                with open(os.path.join(d, path), "w") as h: h.write(text)
                os.chmod(os.path.join(d, path), 0o755)
            e = {k: v for k, v in os.environ.items() if not k.startswith("BENCH_")}
            e.update(PATH=os.path.join(d, "fakebin") + ":" + os.environ["PATH"], BENCH_TARGETS=t, BENCH_OUT=os.path.join(d, "out"), BENCH_NO_B="1",
                     BENCH_POINTS="2 4", BENCH_STATS_CMD=f"bash '{d}/stats.sh'", FAKE_CALLS=calls)
            if settle is not None: e["BENCH_IDLE_SETTLE_S"] = settle
            if awake_at is not None: e["FAKE_AWAKE_AT"] = str(awake_at)
            r = subprocess.run(["bash", os.path.join(d, "idle", "run.sh")], env=e, capture_output=True, text=True, timeout=60)
            def rd(f):
                if not os.path.exists(f): return ""
                with open(f) as h: return h.read()
            return r.returncode, r.stdout + r.stderr, rd(calls).split("\n")[:-1], rd(os.path.join(d, "out", "idle", "asleep.log"))

    def test_settle_env_is_passed_to_the_run(self):   # every point: asleep check, sleep BENCH_IDLE_SETTLE_S, asleep check again, then the reading
        rc, out, calls, log = self.run_idle(settle="7")
        self.assertEqual(rc, 0, out)
        self.assertEqual(calls, ["stats", "sleep 7", "stats", "mem 0", "init 1 2", "stats", "sleep 7", "stats", "mem 2", "init 3 4", "stats", "sleep 7", "stats", "mem 4"])
        self.assertEqual(log.count("settle 7s before the reading"), 3)

    def test_settle_defaults_to_300(self):
        rc, out, calls, _ = self.run_idle()
        self.assertEqual(rc, 0, out); self.assertEqual([c for c in calls if c.startswith("sleep")], ["sleep 300"] * 3)

    def test_woke_up_during_the_settle_dies_before_the_reading(self):   # the 4th reading (the check after the N=2 settle) sees bench0001 awake
        rc, out, calls, log = self.run_idle(settle="7", awake_at=4)
        self.assertNotEqual(rc, 0, out); self.assertIn("did not stay asleep through the 7s settle (N=2)", out)
        self.assertNotIn("mem 2", calls); self.assertEqual(calls[-1], "stats"); self.assertIn("bench0001=Awake/active=0", log)

    def test_settle_must_be_seconds(self):
        rc, out, calls, _ = self.run_idle(settle="5m")
        self.assertNotEqual(rc, 0, out); self.assertIn("BENCH_IDLE_SETTLE_S", out); self.assertEqual(calls, [])


class LoadPasswordFile(unittest.TestCase):
    def test_load_removes_its_pgpass(self):   # a fake pgbench records whether the password file was there while it ran
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "bin"))
            fake = os.path.join(d, "bin", "pgbench")
            with open(fake, "w") as f: f.write('#!/bin/bash\n[ -s "$PGPASSFILE" ] && echo seen >> "' + d + '/seen"\necho "number of transactions actually processed: 1"\n')
            os.chmod(fake, 0o755)
            t = os.path.join(d, "targets.tsv")
            with open(t, "w") as f: f.write("".join(f"h\t5432\tdb{i}\tu{i}\tpw{i}\n" for i in range(4)))
            e = dict(os.environ, PATH=os.path.join(d, "bin") + ":" + os.environ["PATH"], BENCH_TARGETS=t, BENCH_OUT=os.path.join(d, "out"))
            r = subprocess.run(["bash", "isolation/load.sh", "1"], cwd=ROOT, env=e, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(open(os.path.join(d, "seen")).read().split(), ["seen"] * 3)   # 3 clients (row 0 is the observed db)
            self.assertFalse(os.path.exists(os.path.join(d, "out", "load", ".pgpass")))


class LoadGuard(unittest.TestCase):
    """A load that is not all there must fail the runners and must not pass the verdict. The runners, load.sh and pgbench_agg.py are
    copied to a temporary tree with a fake pgbench (and a fake qprobe and CPU sampler: only the load is under test).
    A client that cannot connect prints what pgbench prints and exits 1; a client that runs prints its summary."""
    FAKE_PGBENCH = ('#!/bin/bash\nfor a; do db=$a; done\n'
                    'if [ "$db" = "${FAKE_BAD_DB:-}" ]; then echo "pgbench: error: connection to server at \\"h\\" (127.0.0.1), port 5432 failed: FATAL:  too many connections" >&2; exit 1; fi\n'
                    'echo "number of transactions actually processed: 7"; echo "number of failed transactions: 0 (0.000%)"\n')
    # 150 queries due 20 ms apart (3 s), all sent on time; wall_ms is their due time on the wall clock
    FAKE_QPROBE = ('#!/bin/bash\necho "qprobe $*" >> "${FAKE_CALLS:-/dev/null}"\nwhile [ $# -gt 0 ]; do [ "$1" = -o ] && o=$2; shift; done\nw=$(date +%s%3N)\n'
                   'echo "seq,sched_ms,lat_us,lag_us,status,err,wall_ms" > "$o"; for i in $(seq 0 149); do echo "$i,$((i*20)),1000,0,0,,$((w+i*20))" >> "$o"; done\n'
                   # FAKE_Q_ERR=1: q itself is refused on one query (status 3) and the probe ends 1, as qprobe does on any q error
                   'if [ "${FAKE_Q_ERR:-}" = 1 ]; then echo "150,3000,0,0,3,refused,$((w+3000))" >> "$o"; exit 1; fi\n')

    def targets(self, d, rows, name="targets.tsv"):
        t = os.path.join(d, name)
        with open(t, "w") as f: f.write("".join(f"h\t5432\tdb{i}\tu{i}\tpw{i}\n" for i in range(rows)))
        return t

    def tree(self, d, rows=4):
        for sub in ("lib", "isolation", "summarize", "bin", "fakebin"): os.makedirs(os.path.join(d, sub), exist_ok=True)
        for sub in ("lib", "isolation", "summarize"):
            for f in os.listdir(os.path.join(ROOT, sub)):
                if f.endswith((".sh", ".py")): shutil.copy(os.path.join(ROOT, sub, f), os.path.join(d, sub))
        for path, text in (("bin/qprobe", self.FAKE_QPROBE), ("fakebin/pgbench", self.FAKE_PGBENCH), ("isolation/hostsample.sh", '#!/bin/bash\necho "ts,cpu_pct,lag" > "$2"\n'),
                           ("isolation/list-setup.sh", '#!/bin/bash\necho "list-setup" >> "${FAKE_CALLS:-/dev/null}"\necho "list tables ready (fake)"\n')):
            with open(os.path.join(d, path), "w") as f: f.write(text)
            os.chmod(os.path.join(d, path), 0o755)
        return self.targets(d, rows)

    def env(self, d, targets, **kw):
        return dict(os.environ, PATH=os.path.join(d, "fakebin") + ":" + os.environ["PATH"], BENCH_TARGETS=targets, BENCH_OUT=os.path.join(d, "out"),
                    BENCH_SETTLE_S="0", BENCH_LOAD_GAP_MS="1", **kw)

    def sh(self, d, script, args, targets, **kw):
        return subprocess.run(["bash", os.path.join(d, script)] + args, env=self.env(d, targets, **kw), capture_output=True, text=True, timeout=120)

    def test_load_refuses_a_load_that_is_not_all_there(self):
        with tempfile.TemporaryDirectory() as d:
            t = self.tree(d)
            for label, targets, args in (("missing targets", os.path.join(d, "none.tsv"), ["1"]), ("only q", self.targets(d, 1, "q.tsv"), ["1"]), ("5 asked, 3 there", t, ["1", "5"])):
                r = self.sh(d, "isolation/load.sh", args, targets)
                self.assertNotEqual(r.returncode, 0, label + r.stdout + r.stderr)
                self.assertNotIn("load started", r.stdout, label)
                self.assertEqual(os.listdir(os.path.join(d, "out", "load")), [], label)   # no client, and nothing left over from an earlier run
            self.assertIn("wanted 5 clients, targets has 3", r.stderr)
            r = self.sh(d, "isolation/load.sh", ["1"], t); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("load started: 3 pgbench clients", r.stdout)

    def scenario(self, d, kind, bad=None, rows=4, **extra):
        """kind 'run' (isolation/run.sh, 2 pairs) or 'ramp' (isolation/ramp.sh, one step of 3). Returns (rc, segments.log, summary.json or None)."""
        t = self.tree(d, rows)
        if bad == "no-launch":   # a load.sh that starts nothing and ends 1 (as when the load VM cannot be reached); its stop still works
            with open(os.path.join(d, "isolation", "load.sh"), "w") as f: f.write('#!/bin/bash\n[ "$1" = stop ] && exit 0\necho "load: none started" >&2; exit 1\n')
        if bad == "no-targets": t = os.path.join(d, "none.tsv")   # (ramp only)
        kw = dict(BENCH_PAIRS="2", BENCH_SEG_B_S="1", BENCH_SEG_N_S="1", BENCH_WARM_S="0", BENCH_NO_B="1", BENCH_RAMP="3", BENCH_RAMP_S="1", BENCH_ISO_LEVELS="3", **extra)
        if bad and bad.startswith("db"): kw["FAKE_BAD_DB"] = bad
        r = self.sh(d, "isolation/run.sh" if kind == "run" else "isolation/ramp.sh", [], t, **kw)
        log = open(os.path.join(d, "out", "isolation", "segments.log")).read()
        sj = None
        if kind == "run":
            sj = full(os.path.join(d, "out"), os.path.join(d, "summarize", "summarize.py"))[0]["isolation"]
        return r.returncode, log, sj

    def test_run_with_the_whole_load_passes(self):
        with tempfile.TemporaryDirectory() as d:
            rc, log, iso = self.scenario(d, "run")
            self.assertEqual(rc, 0, log); self.assertNotIn("FAILED", log)
            x = json.load(open(os.path.join(d, "out", "isolation", "L3", "seg-1-N.load.json")))
            self.assertEqual((x["dbs_started"], x["dbs_reported"], x["transactions"]), (3, 3, 21))
            self.assertEqual(iso["verdict"], "pass", iso.get("verdict_detail"))

    def test_run_with_a_neighbour_that_could_not_connect_is_counted_and_its_errors_are_published(self):   # Q23: the Noise side's errors are counted, not judged
        with tempfile.TemporaryDirectory() as d:
            rc, log, iso = self.scenario(d, "run", bad="db2")
            self.assertEqual(rc, 0, log); self.assertNotIn("FAILED", log)   # q answered every query: nothing on q's side
            self.assertIn("segment L3 1 N noise: neighbours 2 of 3 reported, 14 transactions, 0 failed, error lines: connection 1, aborted 0, other 0", log)
            self.assertIn("segment L3 2 N noise: neighbours 2 of 3 reported", log)
            x = json.load(open(os.path.join(d, "out", "isolation", "L3", "seg-1-N.load.json")))
            self.assertEqual((x["dbs_started"], x["dbs_reported"]), (3, 2))
            self.assertEqual(iso["verdict"], "pass", iso.get("verdict_basis"))   # in-house: the neighbours' errors are not in the verdict
            pub, md, ver = summarize_run(os.path.join(d, "out"), os.path.join(d, "summarize", "summarize.py")); lv = pub["isolation"]["levels"]["3"]
            seg = lv["segments"]["1-N"]
            self.assertTrue(seg["counted"]); self.assertEqual(seg["load_problems"], [])
            self.assertEqual(seg["noise_errors"], {"dbs_started": 3, "dbs_reported": 2, "dbs_not_reported": 1, "transactions": 14, "failed": 0,
                                                   "error_lines": {"connection": 1, "aborted": 0, "other": 0}})
            self.assertEqual(lv["noise_errors"], {"segments_with_errors": 2, "dbs_not_reported": 2, "failed": 0, "error_lines": {"connection": 2, "aborted": 0, "other": 0}})
            self.assertFalse(pub["isolation"].get("gaps"), pub["isolation"].get("gaps"))   # not a gap: the segment is counted
            self.assertIn("| 3 | 1-N |", md); self.assertIn("| 2 / 3 | 1 / 0 / 0 |", md); self.assertIn("| 2 | 2 / 0 / 0 | no | ok |", md)
            self.assertNotIn("127.0.0.1", md + json.dumps(pub))   # the error lines name hosts: only their kinds and counts are published
            self.assertEqual(verdict_violations("summary.md", md) + verdict_violations("summary.json", json.dumps(pub)), [])

    def test_run_with_a_q_query_refused_fails_and_is_not_a_pass(self):   # Q23: q's own refusal still drops the segment and enters the verdict
        with tempfile.TemporaryDirectory() as d:
            rc, log, iso = self.scenario(d, "run", FAKE_Q_ERR="1")
            self.assertNotEqual(rc, 0, log)
            for seg in ("1 B", "1 N", "2 B", "2 N"): self.assertIn(f"segment L3 {seg} FAILED: q probe exited 1", log)
            self.assertEqual(iso["verdict"], "invalid"); self.assertEqual(iso["levels"]["3"]["q_errors"], 4)
            self.assertIn("seg-1-N: not counted, 1 q errors", iso["levels"]["3"]["gaps"])

    def test_run_with_a_load_not_launched_fails_and_is_not_a_pass(self):   # a neighbourhood that was never started is not the level it names
        with tempfile.TemporaryDirectory() as d:
            rc, log, iso = self.scenario(d, "run", bad="no-launch")
            self.assertNotEqual(rc, 0, log); self.assertIn("segment L3 1 N FAILED: load not launched: load.sh exited 1", log)
            self.assertEqual(iso["verdict"], "invalid"); self.assertIn("started 0 of 3 clients", iso["verdict_basis"])

    def test_check_launch_counts_the_neighbours_errors_and_check_still_refuses_them(self):   # pgbench_agg.py: run.sh uses --check-launch, ramp.sh --check
        x = {"dbs_started": 599, "dbs_reported": 545, "transactions": 1000, "failed": 3,
             "error_lines": {"pgbench: error: connection to server at \"h\" (N.N.N.N), port N failed: FATAL:  too many connections": 50,
                             "pgbench: error: client N aborted in command N (SQL) of script N; perhaps the backend died while processing": 4,
                             "pgbench: error: Run was aborted; the above results are incomplete.": 4, "pgbench: error: something else": 1}}
        with tempfile.TemporaryDirectory() as d:
            lj = os.path.join(d, "load.json"); json.dump(x, open(lj, "w")); agg = os.path.join(ROOT, "summarize", "pgbench_agg.py")
            r = subprocess.run([sys.executable, agg, "--check-launch", lj, "599", "0"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertEqual(r.stdout.strip(), "neighbours 545 of 599 reported, 1000 transactions, 3 failed, error lines: connection 50, aborted 8, other 1")
            r = subprocess.run([sys.executable, agg, "--check", lj, "599", "0"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1); self.assertEqual(r.stdout.strip(), "545 of 599 clients reported; 50 connection failure lines")
            for want, rc, why in (("599", "1", "load.sh exited 1"), ("600", "0", "started 599 of 600 clients")):
                r = subprocess.run([sys.executable, agg, "--check-launch", lj, want, rc], capture_output=True, text=True)
                self.assertEqual(r.returncode, 1); self.assertEqual(r.stdout.strip(), why)
            r = subprocess.run([sys.executable, agg, "--check-launch", os.path.join(d, "none.json"), "599", "0"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1); self.assertIn("unreadable", r.stdout)

    def test_the_runner_before_q23_fails_a_segment_on_a_neighbours_error(self):   # the negative control: run.sh and pgbench_agg.py of the base revision
        with tempfile.TemporaryDirectory() as d:
            t = self.tree(d)
            for f in ("isolation/run.sh", "summarize/pgbench_agg.py"):
                src = subprocess.run(["git", "show", f"{PRE_Q23_REV}:{f}"], cwd=ROOT, capture_output=True, text=True)
                if src.returncode: self.skipTest("the old revision is not in this checkout")
                open(os.path.join(d, f), "w").write(src.stdout)
            r = self.sh(d, "isolation/run.sh", [], t, BENCH_PAIRS="1", BENCH_SEG_B_S="1", BENCH_SEG_N_S="1", BENCH_WARM_S="0", BENCH_NO_B="1", BENCH_ISO_LEVELS="3", FAKE_BAD_DB="db2")
            log = open(os.path.join(d, "out", "isolation", "segments.log")).read()
            self.assertNotEqual(r.returncode, 0); self.assertIn("segment L3 1 N FAILED: 2 of 3 clients reported", log)

    def test_run_without_readable_targets_sends_nothing(self):   # the 14:32 case at the runner: no targets.tsv, nothing may look like a run (load.sh's own refusal is in test_load_refuses...)
        with tempfile.TemporaryDirectory() as d:
            t = self.tree(d); r = self.sh(d, "isolation/run.sh", [], os.path.join(d, "none.tsv"), BENCH_PAIRS="2", BENCH_SEG_B_S="1", BENCH_SEG_N_S="1", BENCH_WARM_S="0", BENCH_NO_B="1")
            self.assertNotEqual(r.returncode, 0); self.assertIn("targets", r.stderr); self.assertFalse(os.path.exists(os.path.join(d, "out", "isolation", "segments.log")))

    def test_ramp_goes_on_but_ends_non_zero(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.scenario(d, "ramp")[0], 0)
        for bad in ("db2", "no-targets"):
            with tempfile.TemporaryDirectory() as d:
                rc, log, _ = self.scenario(d, "ramp", bad=bad)
                self.assertNotEqual(rc, 0, bad + log); self.assertIn("ramp 3 FAILED", log)


class ProbeWindow(unittest.TestCase):
    """ISOLATION counts a NOISY sample by when the probe SENT it (sched_ms + lag_us), against the window in which the load ran.
    The probe is one connection; when a query takes longer than the schedule step, the rest of the schedule is sent late, after
    the load has ended, and those queries are quiet-neighbourhood queries. Results directories are built from fake CSVs."""
    STEP = 20      # ms between due times (RATE 50)
    ROWS = 300     # 6 s of probe
    LOAD_END = 3000   # ms after the probe's t0: the load ran for the first 3 s

    def csv(self, sent_at):
        """sent_at(i) -> ms after t0 at which query i was sent; a query takes 8 ms, except one sent while the probe is backed up and
        the load is still running (it waits behind the one before it): 1200 ms."""
        out = ["seq,sched_ms,lat_us,lag_us,status,err,wall_ms"]
        for i in range(self.ROWS):
            sched = i * self.STEP; sent = max(sched, sent_at(i)); lat_ms = 1200 if sent > sched + self.STEP and sent < self.LOAD_END else 8
            out.append(f"{i},{sched},{lat_ms * 1000},{(sent - sched) * 1000},0,,{WALL0 + sched}")
        return "\n".join(out) + "\n"

    def on_time(self, i): return i * self.STEP

    def piled_up(self, i):   # the first queries take 1.2 s each; everything else is sent in a burst after the load ended
        return i * 1200 if i < 3 else self.LOAD_END + 600 + (i - 3) * 2

    def build(self, noisy_sent_at, base_sent_at=None, load_window=None, flat=False):
        """Level 5 (5 loaded neighbours). flat = the layout before levels (isolation/seg-*), for the summary of the revision before this one."""
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d); iso = f"{d}/isolation" if flat else f"{d}/isolation/L5"
        for seg in ("1-B", "1-N", "2-B", "2-N"):
            sent = noisy_sent_at if seg.endswith("N") else (base_sent_at or self.on_time)
            write(f"{iso}/seg-{seg}.csv", self.csv(sent))
        win = load_window if load_window is not None else {"window_start_ms": WALL0, "window_end_ms": WALL0 + self.LOAD_END, "load_rate": None}
        for seg in ("1-N", "2-N"):
            write(f"{iso}/seg-{seg}.load.json", json.dumps({"dbs_started": 5, "dbs_reported": 5, "transactions": 400, "failed": 0, "error_lines": {}, **win}))
        return d

    def summarize(self, d, script=None):
        pub, _, ver = summarize_run(d, script, verdicts=script is None)   # the old revision has no --verdicts: its summary.json still carries them
        iso = merged(pub, ver)["isolation"]
        return iso["levels"]["5"] | {"verdict_basis": iso["verdict_basis"], "overall": iso["verdict"]} if "levels" in iso else iso

    def test_queries_sent_after_the_load_are_not_noisy_and_the_verdict_is_not_pass(self):   # (a)
        iso = self.summarize(self.build(self.piled_up))
        seg = iso["segments"]["1-N"]
        self.assertEqual(seg["ms"]["n"], 3); self.assertEqual(seg["ms"]["p50"], 1200.0)     # only what was sent while the load ran
        self.assertEqual(seg["ms_after_load"]["n"], self.ROWS - 3); self.assertEqual(seg["ms_after_load"]["p50"], 8.0)   # reported apart
        self.assertEqual(iso["noisy_ms"]["n"], 6); self.assertNotEqual(iso["overall"], "pass")
        self.assertEqual(seg["probe_behind"]["planned"], 150); self.assertEqual(seg["probe_behind"]["sent"], 3)
        self.assertGreater(seg["probe_behind"]["last_lag_ms"], 0)
        self.assertNotEqual(iso["verdict"], "pass"); self.assertIn("probe_behind", iso["verdict_basis"]); self.assertIn("sent 3 of 150", iso["verdict_basis"])

    def test_the_old_count_passes_that_run(self):   # the negative control: the summary before this change pools every sample and says pass
        with tempfile.TemporaryDirectory() as old:
            for f in ("summarize.py", "pgbench_agg.py"):
                src = subprocess.run(["git", "show", f"{OLD_REV}:summarize/{f}"], cwd=ROOT, capture_output=True, text=True)
                if src.returncode: self.skipTest("the old revision is not in this checkout")
                open(os.path.join(old, f), "w").write(src.stdout)
            d = self.build(self.piled_up, flat=True)   # the old summary reads the layout before levels
            for seg in ("1-N", "2-N"): os.remove(f"{d}/isolation/seg-{seg}.load.json")   # as the old tools wrote it: no window in the file
            for seg in ("1-N", "2-N"): write(f"{d}/isolation/seg-{seg}.load.json", json.dumps({"dbs_started": 5, "dbs_reported": 5, "transactions": 400, "failed": 0, "error_lines": {}}))
            self.assertEqual(self.summarize(d, os.path.join(old, "summarize.py"))["verdict"], "pass")

    def test_a_probe_that_kept_its_schedule_passes(self):   # (b)
        iso = self.summarize(self.build(self.on_time))
        seg = iso["segments"]["1-N"]
        self.assertNotIn("probe_behind", seg); self.assertEqual((seg["probe_count"]["planned"], seg["probe_count"]["sent"]), (150, 150))
        self.assertEqual(seg["ms"]["n"], 150); self.assertEqual(seg["ms_after_load"]["n"], 150)   # due in the first 3 s = in the load; the rest is after it
        self.assertEqual(iso["verdict"], "pass", iso.get("verdict_detail"))

    def test_a_small_lag_at_the_edge_of_the_window_is_not_behind(self):
        iso = self.summarize(self.build(lambda i: i * self.STEP + 5))   # every query 5 ms late: the last one due in the window lands just after it
        self.assertNotIn("probe_behind", iso["segments"]["1-N"]); self.assertEqual(iso["verdict"], "pass", iso.get("verdict_detail"))

    def test_a_base_segment_that_fell_behind_is_not_a_pass_either(self):
        iso = self.summarize(self.build(self.on_time, base_sent_at=lambda i: i * self.STEP * 3))   # sent at a third of the speed it was due
        self.assertIn("probe_behind", iso["segments"]["1-B"]); self.assertNotEqual(iso["verdict"], "pass")

    def test_a_load_json_without_a_window_is_not_a_pass(self):
        iso = self.summarize(self.build(self.on_time, load_window={}))
        self.assertIn("probe_window_problem", iso["segments"]["1-N"]); self.assertNotEqual(iso["verdict"], "pass")

    def test_a_noisy_segment_that_sent_nothing_in_the_window_is_invalid(self):
        # 1-N sent its first query before the load window opened and the rest only after it closed: no NOISY sample, no p99.
        # 2-N kept its schedule, so the NOISY pool is not empty and the verdict is computed (this once raised KeyError 'p99')
        d = self.build(lambda i: 0 if i == 0 else self.LOAD_END + 500 + i * 2,
                       load_window={"window_start_ms": WALL0 + 1000, "window_end_ms": WALL0 + self.LOAD_END, "load_rate": None})
        write(f"{d}/isolation/L5/seg-2-N.csv", self.csv(self.on_time))
        iso = self.summarize(d)
        seg = iso["segments"]["1-N"]
        self.assertEqual(seg["ms"]["n"], 0); self.assertFalse(seg["counted"]); self.assertIn("1-N", iso["invalid"])
        self.assertIn("seg-1-N: not counted, no sample sent while the load ran", iso["gaps"])
        self.assertIn("probe_behind", seg); self.assertNotEqual(iso["verdict"], "pass")

    def test_the_window_comes_from_load_sh_through_pgbench_agg(self):
        out = subprocess.run([sys.executable, os.path.join(ROOT, "summarize", "pgbench_agg.py")], capture_output=True, text=True,
                             input="bench: client started\nbench: load window start_ms=1800000000100 end_ms=1800000004000 rate=25\nnumber of transactions actually processed: 7\n").stdout
        x = json.loads(out); self.assertEqual((x["window_start_ms"], x["window_end_ms"], x["load_rate"], x["load_seconds"]), (1800000000100, 1800000004000, 25.0, None))   # a line without seconds (older load.sh)
        x = json.loads(subprocess.run([sys.executable, os.path.join(ROOT, "summarize", "pgbench_agg.py")], capture_output=True, text=True,
                                      input="bench: load window start_ms=1 end_ms=2 rate= seconds=633\n").stdout)
        self.assertEqual((x["load_rate"], x["load_seconds"]), (None, 633))
        x = json.loads(subprocess.run([sys.executable, os.path.join(ROOT, "summarize", "pgbench_agg.py")], capture_output=True, text=True,
                                      input="bench: load window start_ms=1 end_ms=2 rate=\n").stdout)
        self.assertIsNone(x["load_rate"])


class LoadRate(unittest.TestCase):
    """BENCH_LOAD_RATE is passed to every pgbench as -R; unset it is not passed (full speed)."""
    def run_load(self, rate):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "bin")); fake = os.path.join(d, "bin", "pgbench")
            with open(fake, "w") as f: f.write('#!/bin/bash\necho "$*" >> "' + d + '/args"\necho "number of transactions actually processed: 1"\n')
            os.chmod(fake, 0o755)
            t = os.path.join(d, "targets.tsv")
            with open(t, "w") as f: f.write("".join(f"h\t5432\tdb{i}\tu{i}\tpw{i}\n" for i in range(4)))
            e = dict(os.environ, PATH=os.path.join(d, "bin") + ":" + os.environ["PATH"], BENCH_TARGETS=t, BENCH_OUT=os.path.join(d, "out"))
            e.pop("BENCH_LOAD_RATE", None)
            if rate is not None: e["BENCH_LOAD_RATE"] = rate
            before = int(time.time() * 1000)
            r = subprocess.run(["bash", "isolation/load.sh", "1"], cwd=ROOT, env=e, capture_output=True, text=True, timeout=60)
            after = int(time.time() * 1000) + 1
            args = open(os.path.join(d, "args")).read().splitlines() if os.path.exists(os.path.join(d, "args")) else []
            agg = subprocess.run([sys.executable, "summarize/pgbench_agg.py"], cwd=ROOT, capture_output=True, text=True,
                                 input="".join(open(os.path.join(d, "out", "load", f)).read() for f in sorted(os.listdir(os.path.join(d, "out", "load"))) if f.endswith(".out"))).stdout
            return r, args, json.loads(agg), (before, after)

    def test_the_rate_is_passed_as_dash_R(self):   # (c)
        r, args, x, (before, after) = self.run_load("25")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr); self.assertEqual(len(args), 3)
        self.assertTrue(all(re.search(r"(^| )-R 25( |$)", a) for a in args), args); self.assertEqual(x["load_rate"], 25.0)
        # the window is read off the clock while load.sh ran (start) and is the first start plus the 1 s of -T (end): bracketed, not timed
        self.assertTrue(before <= x["window_start_ms"] <= after, (before, x, after))
        self.assertTrue(before + 1000 <= x["window_end_ms"] <= after + 1000, (before, x, after))

    def test_without_a_rate_there_is_no_dash_R(self):
        for unset in (None, ""):
            r, args, x, _ = self.run_load(unset)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr); self.assertEqual(len(args), 3)
            self.assertFalse(any(re.search(r"(^| )-R\b", a) for a in args), args); self.assertIsNone(x["load_rate"])

    def test_a_rate_that_is_not_a_positive_number_starts_nothing(self):
        for bad in ("abc", "0", "-5", "1e3"):
            r, args, _, _ = self.run_load(bad)
            self.assertNotEqual(r.returncode, 0, bad); self.assertEqual(args, [], bad); self.assertIn("BENCH_LOAD_RATE", r.stderr)

    def test_the_rate_reaches_load_json_through_the_runner(self):
        with tempfile.TemporaryDirectory() as d:
            t = LoadGuard().tree(d)
            g = LoadGuard(); r = g.sh(d, "isolation/run.sh", [], t, BENCH_PAIRS="1", BENCH_SEG_B_S="1", BENCH_SEG_N_S="1", BENCH_WARM_S="0", BENCH_NO_B="1", BENCH_LOAD_RATE="25", BENCH_ISO_LEVELS="3")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(json.load(open(os.path.join(d, "out", "isolation", "L3", "seg-1-N.load.json")))["load_rate"], 25.0)


LIST_SQL = ("SELECT i.id, i.title, i.amount, i.status, i.created_at, c.name, c.plan FROM bench_items i JOIN bench_customers c ON c.id = i.customer_id "
            "WHERE i.category = $1 ORDER BY i.created_at DESC LIMIT 100")
OLD_QPROBE_REV = "ef5bc20"   # the last revision whose qprobe takes only a whole number of queries per second (the negative control)


def pg_bin():
    """Directory of a PostgreSQL with initdb, pg_ctl and psql (the newest in /usr/lib/postgresql), or None."""
    c = sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"), key=lambda p: int(p.split("/")[-3]) if p.split("/")[-3].isdigit() else 0)
    return os.path.dirname(c[-1]) if c else None


def build_qprobe(src, out):
    """Compile a qprobe.c (with ../lib/bench.h next to its directory) against libpq. Skips the test when this machine cannot."""
    cc = shutil.which("cc") or shutil.which("gcc"); pc = shutil.which("pg_config")
    if not cc or not pc: raise unittest.SkipTest("no C compiler or pg_config")
    inc = subprocess.run([pc, "--includedir"], capture_output=True, text=True).stdout.strip(); lib = subprocess.run([pc, "--libdir"], capture_output=True, text=True).stdout.strip()
    r = subprocess.run([cc, "-O2", "-Wall", "-Wno-unused-function", f"-I{inc}", "-o", out, src, f"-L{lib}", f"-Wl,-rpath,{lib}", "-lpq", "-lm"], capture_output=True, text=True)
    if r.returncode: raise unittest.SkipTest("qprobe does not build here: " + r.stderr[:200])
    return out


class IsolationLevels(unittest.TestCase):
    """B2e: the probe takes a fraction of a query per second; ISOLATION runs one neighbourhood size (level) after the other, writes
    one directory per level and one table row per level. A fake pgbench, qprobe, hostsample and list setup stand in (LoadGuard)."""
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d)
        self.g = LoadGuard(); self.t = self.g.tree(self.d, 4)   # q + 3 databases to load
        self.calls = os.path.join(self.d, "calls")

    def run_iso(self, levels, **kw):
        kw = dict(dict(BENCH_PAIRS="2", BENCH_SEG_B_S="1", BENCH_SEG_N_S="1", BENCH_WARM_S="0", BENCH_NO_B="1", FAKE_CALLS=self.calls), **kw)
        return self.g.sh(self.d, "isolation/run.sh", [], self.t, BENCH_ISO_LEVELS=levels, **kw)

    def called(self): return open(self.calls).read().splitlines() if os.path.exists(self.calls) else []

    def test_a_fraction_of_a_query_per_second_is_a_schedule_two_seconds_apart(self):   # (a)
        with tempfile.TemporaryDirectory() as t:
            q = build_qprobe(os.path.join(ROOT, "isolation", "qprobe.c"), os.path.join(t, "qprobe"))
            r = subprocess.run([q, "-S", "-r", "0.5", "-d", "10"], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout.split()), (0, ["0,0", "1,2000", "2,4000", "3,6000", "4,8000"]), r.stderr)
            r = subprocess.run([q, "-S", "-r", "50", "-d", "1"], capture_output=True, text=True)   # a whole rate is the schedule it was
            self.assertEqual((r.stdout.split()[:3], len(r.stdout.split())), (["0,0", "1,20", "2,40"], 50))
            r = subprocess.run([q, "-S", "-r", "0", "-d", "10"], capture_output=True, text=True); self.assertEqual(r.returncode, 2)
            r = subprocess.run([q, "-S", "-r", "x", "-d", "10"], capture_output=True, text=True); self.assertEqual(r.returncode, 2)
            r = subprocess.run([q, "-t", "/nonexistent.tsv", "-i", "0", "-o", os.path.join(t, "o.csv"), "-d", "10", "-r", "0.5"], capture_output=True, text=True)
            self.assertNotIn("usage", r.stderr)   # the rate is accepted; it stops at the targets file, not at its arguments

    def test_the_qprobe_before_this_change_cannot_take_a_fraction(self):   # (a), the negative control
        with tempfile.TemporaryDirectory() as t:
            for sub in ("isolation", "lib"): os.makedirs(os.path.join(t, sub))
            shutil.copy(os.path.join(ROOT, "lib", "bench.h"), os.path.join(t, "lib"))
            src = subprocess.run(["git", "show", f"{OLD_QPROBE_REV}:isolation/qprobe.c"], cwd=ROOT, capture_output=True, text=True)
            if src.returncode: self.skipTest("the old revision is not in this checkout")
            open(os.path.join(t, "isolation", "qprobe.c"), "w").write(src.stdout)
            q = build_qprobe(os.path.join(t, "isolation", "qprobe.c"), os.path.join(t, "qprobe"))
            r = subprocess.run([q, "-t", "/nonexistent.tsv", "-i", "0", "-o", os.path.join(t, "o.csv"), "-d", "10", "-r", "0.5"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2); self.assertIn("usage", r.stderr)   # 0.5 is cut to 0

    def test_the_levels_get_their_own_load_directory_and_table_row(self):   # (b)
        r = self.run_iso("2 3"); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for lv in (2, 3):
            for pair in (1, 2):
                for kind in "BN": self.assertTrue(os.path.exists(os.path.join(self.d, "out", "isolation", f"L{lv}", f"seg-{pair}-{kind}.csv")), (lv, pair, kind))
            x = json.load(open(os.path.join(self.d, "out", "isolation", f"L{lv}", "seg-1-N.load.json"))); self.assertEqual((x["dbs_started"], x["dbs_reported"]), (lv, lv))
            self.assertIn(f"load started: {lv} pgbench clients", open(os.path.join(self.d, "out", "isolation", f"L{lv}", "load-1.log")).read())
        log = open(os.path.join(self.d, "out", "isolation", "segments.log")).read()
        for w in ("segment L2 1 N start", "segment L3 2 B start", "segment L3 1 N qprobe rc=0"): self.assertIn(w, log)
        self.assertNotIn("FAILED", log)
        j, md = full(os.path.join(self.d, "out"), os.path.join(self.d, "summarize", "summarize.py")); j = j["isolation"]
        self.assertEqual(sorted(j["levels"], key=int), ["2", "3"]); self.assertEqual(j["verdict"], "pass", j["verdict_basis"])
        self.assertTrue(0 < j["levels"]["2"]["noisy_ms"]["n"] <= 300); self.assertEqual(j["base_ms"]["n"], 600)   # 4 B segments of 150; the NOISY count depends on when the fake load started
        self.assertIn("Neighbours", md); self.assertTrue(re.search(r"^\| 2 \| \d+ \|", md, re.M) and re.search(r"^\| 3 \| \d+ \|", md, re.M), md)

    def test_the_probe_runs_at_half_a_query_per_second_and_asks_the_list_question(self):
        self.assertEqual(self.run_iso("2", BENCH_PAIRS="1").returncode, 0)
        qs = [c for c in self.called() if c.startswith("qprobe")]; self.assertEqual(len(qs), 2)
        for c in qs: self.assertTrue(re.search(r"-m list -r 0\.5 -d 1 ", c), c)
        self.assertEqual(self.called().count("list-setup"), 1); self.assertEqual(self.called()[0], "list-setup")   # once, before the first query
        os.remove(self.calls)
        self.assertEqual(self.run_iso("2", BENCH_PAIRS="1", BENCH_RATE="2", BENCH_Q_MODE="read").returncode, 0)
        self.assertNotIn("list-setup", self.called()); self.assertTrue(all("-m read -r 2 " in c for c in self.called()), self.called())

    def test_a_level_beyond_targets_stops_before_anything_is_sent(self):   # (c)
        for levels in ("2 5", "4", "0", "2 x", "  "):
            r = self.run_iso(levels); self.assertNotEqual(r.returncode, 0, levels + r.stdout)
            self.assertEqual(self.called(), [], levels); self.assertFalse(os.path.exists(os.path.join(self.d, "out", "load")), levels)
            self.assertFalse(os.path.exists(os.path.join(self.d, "out", "isolation", "L2")), levels)
        self.assertIn("level 5 is more than the 3 databases", self.run_iso("2 5").stderr)

    def test_the_old_segment_length_name_is_refused(self):
        r = self.run_iso("2", BENCH_SEG_S="120"); self.assertNotEqual(r.returncode, 0); self.assertIn("BENCH_SEG_B_S", r.stderr); self.assertEqual(self.called(), [])

    def test_a_level_that_loaded_fewer_databases_than_it_names_is_not_a_pass(self):
        self.assertEqual(self.run_iso("3").returncode, 0)
        lj = os.path.join(self.d, "out", "isolation", "L3", "seg-1-N.load.json"); x = json.load(open(lj)); x["dbs_started"] = 2; x["dbs_reported"] = 2; json.dump(x, open(lj, "w"))
        pub, _, ver = summarize_run(os.path.join(self.d, "out"), os.path.join(self.d, "summarize", "summarize.py")); j = merged(pub, ver)["isolation"]
        self.assertEqual(j["verdict"], "invalid"); self.assertIn("started 2 of 3 clients", j["verdict_basis"])
        self.assertTrue(any("started 2 of 3 clients" in g for g in pub["isolation"]["gaps"]), pub["isolation"].get("gaps"))   # public: the gap, in neutral words


class ListQuestion(unittest.TestCase):
    """B2e: the question of q is a page of a list screen. The statement and the row check are fixed without libpq; the tables are made
    idempotently on q's database only; a plain PostgreSQL, when this machine has one, answers the real statement."""
    def read(self, *p): return open(os.path.join(ROOT, *p)).read()

    def test_the_statement_and_the_row_check_are_fixed(self):   # (d)
        with tempfile.TemporaryDirectory() as t:
            c = os.path.join(t, "t.c")
            open(c, "w").write('#include "qlist.h"\n#include <stdio.h>\nint main(void) { printf("%s", QPROBE_LIST_SQL);\n'
                               ' return !(list_rows_ok(100) && !list_rows_ok(99) && !list_rows_ok(101) && !list_rows_ok(0) && QPROBE_LIST_CATEGORIES == 100); }\n')
            cc = shutil.which("cc") or shutil.which("gcc")
            if not cc: self.skipTest("no C compiler")
            self.assertEqual(subprocess.run([cc, "-I" + os.path.join(ROOT, "isolation"), "-o", os.path.join(t, "t"), c], capture_output=True).returncode, 0)
            r = subprocess.run([os.path.join(t, "t")], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout), (0, LIST_SQL))
            q = build_qprobe(os.path.join(ROOT, "isolation", "qprobe.c"), os.path.join(t, "qprobe"))   # and qprobe itself says the same, list is the default
            self.assertEqual(subprocess.run([q, "-Q"], capture_output=True, text=True).stdout.strip(), LIST_SQL)
            self.assertEqual(subprocess.run([q, "-Q", "-m", "list"], capture_output=True, text=True).stdout.strip(), LIST_SQL)
            self.assertIn("pgbench_accounts", subprocess.run([q, "-Q", "-m", "read"], capture_output=True, text=True).stdout)
            self.assertNotEqual(subprocess.run([q, "-Q", "-m", "nope"], capture_output=True, text=True).returncode, 0)

    def test_the_setup_statements_are_idempotent_and_the_content_is_fixed(self):
        sql = self.read("isolation", "list-setup.sql"); code = re.sub(r"--[^\n]*", "", sql)
        for w in ("CREATE TABLE IF NOT EXISTS bench_customers", "CREATE TABLE IF NOT EXISTS bench_items", "CREATE INDEX IF NOT EXISTS bench_items_category_created_at ON bench_items (category, created_at DESC)",
                  "generate_series(1, 1000)", "generate_series(1, 10000)", "(g - 1) % 100"): self.assertIn(w, code)
        self.assertEqual(len(re.findall(r"INSERT INTO", code)), 2); self.assertEqual(len(re.findall(r"WHERE NOT EXISTS", code)), 2)   # an insert only into an empty table
        self.assertEqual(len(re.findall(r"CREATE (TABLE|INDEX)", code)), len(re.findall(r"CREATE (TABLE|INDEX) IF NOT EXISTS", code)))
        for w in ("random", "now()", "clock_timestamp", "current_timestamp", "uuid", "setseed"): self.assertNotIn(w, code.lower(), w)   # a formula of the row number: the same rows every time
        self.assertTrue(all("bench_" in x for x in re.findall(r"(?:CREATE TABLE IF NOT EXISTS|INSERT INTO|REFERENCES)\s+(\S+)", code)))   # only its own tables

    def test_the_setup_script_touches_q_database_only(self):
        with tempfile.TemporaryDirectory() as t:
            tree = os.path.join(t, "tree")
            for sub in ("lib", "isolation"): shutil.copytree(os.path.join(ROOT, sub), os.path.join(tree, sub))
            os.makedirs(os.path.join(tree, "bin")); build_qprobe(os.path.join(tree, "isolation", "qprobe.c"), os.path.join(tree, "bin", "qprobe"))
            for name in ("targets.tsv", "targets-ddl.tsv"):
                with open(os.path.join(t, name), "w") as f: f.write("".join(f"h\t5432\tdb{i}\t{'ddl_' if 'ddl' in name else ''}u{i}\tpw{i}\n" for i in range(4)))
            fake = os.path.join(t, "psql"); log = os.path.join(t, "psql.log")
            open(fake, "w").write('#!/bin/bash\necho "$*" >> "' + log + '"\nfor a; do [ "$a" = -At ] && echo "1000 10000 100 100 100"; done\nexit 0\n'); os.chmod(fake, 0o755)
            out = os.path.join(t, "out"); os.makedirs(out); json.dump({"bundle": "x", "isolation": {"load_rate": None}}, open(os.path.join(out, "header.json"), "w"))
            e = dict(os.environ, BENCH_TARGETS=os.path.join(t, "targets.tsv"), BENCH_OUT=out, BENCH_PSQL=fake, BENCH_Q_IDX="2")
            r = subprocess.run(["bash", os.path.join(tree, "isolation", "list-setup.sh")], env=e, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            calls = open(log).read().splitlines(); self.assertGreaterEqual(len(calls), 3)
            self.assertTrue(all(re.search(r"-U ddl_u2 -d db2( |$)", c) for c in calls), calls)   # the DDL role of q's database, no other database
            q = json.load(open(os.path.join(out, "isolation", "q.json"))); h = json.load(open(os.path.join(out, "header.json")))
            self.assertEqual((q["sql"], q["bench_items_rows"], q["bench_customers_rows"]), (LIST_SQL, 10000, 1000)); self.assertEqual(h["isolation"]["q"], q); self.assertEqual(h["bundle"], "x")
            open(fake, "w").write('#!/bin/bash\nfor a; do [ "$a" = -At ] && echo "1000 9999 100 99 100"; done\nexit 0\n')   # a table that is there with other content stops the run
            r = subprocess.run(["bash", os.path.join(tree, "isolation", "list-setup.sh")], env=e, capture_output=True, text=True, timeout=60)
            self.assertNotEqual(r.returncode, 0); self.assertIn("other content", r.stderr)

    def test_a_plain_postgres_builds_the_tables_twice_and_answers_the_statement(self):
        b = pg_bin()
        if not b: self.skipTest("no PostgreSQL server binaries on this machine")
        with tempfile.TemporaryDirectory() as t:
            tree = os.path.join(t, "tree")
            for sub in ("lib", "isolation"): shutil.copytree(os.path.join(ROOT, sub), os.path.join(tree, sub))
            os.makedirs(os.path.join(tree, "bin")); qp = build_qprobe(os.path.join(tree, "isolation", "qprobe.c"), os.path.join(tree, "bin", "qprobe"))
            data = os.path.join(t, "pg"); sk = socket.socket(); sk.bind(("127.0.0.1", 0)); port = sk.getsockname()[1]; sk.close()
            subprocess.run([os.path.join(b, "initdb"), "-D", data, "-A", "trust", "--no-locale", "-E", "UTF8"], check=True, capture_output=True)
            subprocess.run([os.path.join(b, "pg_ctl"), "-D", data, "-o", f"-p {port} -k {t} -c listen_addresses=127.0.0.1", "-l", os.path.join(t, "pg.log"), "-w", "start"], check=True, capture_output=True)
            self.addCleanup(lambda: subprocess.run([os.path.join(b, "pg_ctl"), "-D", data, "-m", "immediate", "stop"], capture_output=True))
            user = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
            for name in ("targets.tsv", "targets-ddl.tsv"):
                with open(os.path.join(t, name), "w") as f: f.write(f"bench.local\t{port}\tpostgres\t{user}\tx\n")
            out = os.path.join(t, "out"); os.makedirs(out)
            e = dict(os.environ, BENCH_TARGETS=os.path.join(t, "targets.tsv"), BENCH_OUT=out, BENCH_PSQL=os.path.join(b, "psql"), BENCH_HOSTADDR="127.0.0.1", BENCH_SSLMODE="disable")
            def setup(): return subprocess.run(["bash", os.path.join(tree, "isolation", "list-setup.sh")], env=e, capture_output=True, text=True, timeout=120)
            def sq(q): return subprocess.run([os.path.join(b, "psql"), "-X", "-At", "-h", "127.0.0.1", "-p", str(port), "-U", user, "postgres", "-c", q], capture_output=True, text=True, check=True).stdout.strip()
            for _ in range(2):   # the second run finds everything there and changes nothing
                r = setup(); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(sq("select (select count(*) from bench_customers), (select count(*) from bench_items), (select count(distinct category) from bench_items)"), "1000|10000|100")
            self.assertEqual(sq("select count(*) from bench_items where id in (1, 10000) and category in (0, 99)"), "2")
            fp = sq("select md5(string_agg(i::text, '|' order by id)) from bench_items i")
            qcsv = os.path.join(t, "q.csv"); r = subprocess.run([qp, "-t", e["BENCH_TARGETS"], "-i", "0", "-d", "4", "-r", "5", "-o", qcsv], capture_output=True, text=True, env=e)
            self.assertEqual(r.returncode, 0, r.stderr); rs = list(csv.DictReader(open(qcsv))); self.assertEqual(len(rs), 20); self.assertEqual({x["status"] for x in rs}, {"0"})
            self.assertEqual(sq("select md5(string_agg(i::text, '|' order by id)) from bench_items i"), fp)   # the probe changed nothing
            sq("delete from bench_items where id <= 100")   # every category now has 99 rows: a page is not 100 rows
            r = subprocess.run([qp, "-t", e["BENCH_TARGETS"], "-i", "0", "-d", "2", "-r", "5", "-o", qcsv], capture_output=True, text=True, env=e)
            self.assertNotEqual(r.returncode, 0); self.assertEqual({x["status"] for x in csv.DictReader(open(qcsv))}, {"1"}); self.assertIn("wrong number of rows", open(qcsv).read())
            r = setup(); self.assertNotEqual(r.returncode, 0); self.assertIn("other content", r.stderr)


class UserAgent(unittest.TestCase):
    """The route registration sends User-Agent: dleam-bench/<version>; the fake receiver records what arrives. A copy of the script
    with the header removed is the negative control: it must send the Python default, so the check below can tell the two apart."""
    def agents(self, strip):
        seen = []
        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("content-length", 0))); seen.append(self.headers.get("user-agent"))
                out = json.dumps({"tenant": {"tenant_id": "t%d" % len(seen)}}).encode()
                self.send_response(201); self.send_header("content-length", str(len(out))); self.end_headers(); self.wfile.write(out)
            def log_message(self, *a): pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                for sub in ("lib", "provision"): os.mkdir(os.path.join(d, sub))
                shutil.copy(os.path.join(ROOT, "lib", "common.sh"), os.path.join(d, "lib"))
                shutil.copy(os.path.join(ROOT, "provision", "make-targets.sh"), os.path.join(d, "provision"))
                text = open(os.path.join(ROOT, "provision", "seed-cluster.sh")).read()
                if strip:
                    text = text.replace(', "user-agent": os.environ["BENCH_UA"]', "")
                    self.assertNotIn("user-agent", text)
                open(os.path.join(d, "provision", "seed-cluster.sh"), "w").write(text)
                open(os.path.join(d, "key"), "w").write("k\n")
                e = dict(os.environ, BENCH_TARGETS=os.path.join(d, "targets.tsv"), BENCH_DDL_TARGETS=os.path.join(d, "targets-ddl.tsv"),   # never the caller's file
                         BENCH_OUT=d, BENCH_HOST="-", BENCH_ROUTE_URL=f"http://127.0.0.1:{srv.server_port}",
                         BENCH_ROUTE_KEY_FILE=os.path.join(d, "key"), BENCH_ROUTE_CLUSTER="c", BENCH_PG_DOMAIN="pg.test", BENCH_P_SSH="", BENCH_P_SUDO="false")
                r = subprocess.run(["bash", os.path.join(d, "provision", "seed-cluster.sh"), "3"], env=e, capture_output=True, text=True, timeout=60)
                self.assertIn("route: 3 names reserved", r.stderr, r.stdout + r.stderr)   # the node part after it fails on purpose (BENCH_P_SUDO=false)
        finally: srv.shutdown()
        return seen

    def test_route_registration_sends_the_user_agent(self):
        ver = re.search(r"^BENCH_VERSION=(\S+?);", open(os.path.join(ROOT, "lib", "common.sh")).read(), re.M).group(1)
        self.assertEqual(self.agents(strip=False), [f"dleam-bench/{ver}"] * 3)

    def test_without_the_header_the_default_agent_goes_out(self):   # the check above fails on this copy
        got = self.agents(strip=True)
        self.assertEqual(len(got), 3); self.assertTrue(all(a.startswith("Python-urllib") for a in got), got)
        self.assertFalse(any(a.startswith("dleam-bench/") for a in got))


class WranglerPin(unittest.TestCase):
    def test_one_version(self):   # the Makefile pins wrangler; README uses the same version; no package files under edge/
        mk = re.search(r"^WRANGLER_VERSION := (\S+)$", open(os.path.join(ROOT, "Makefile")).read(), re.M).group(1)
        uses = set(re.findall(r"wrangler@([0-9][\w.-]*)", open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()))
        self.assertEqual(uses, {mk})
        self.assertFalse([f for f in os.listdir(os.path.join(ROOT, "edge")) if f.startswith("package")])


class PublicTree(unittest.TestCase):
    def test_scanner_catches(self):   # negative controls: each rule fires on a planted line (built at run time so this file stays clean)
        self.assertTrue(violations("x", "host " + ".".join(["10", "1", "2", "3"])))
        self.assertTrue(violations("x", chr(0x3042)))
        self.assertTrue(violations("x", "see 2099-01-02" + "_03"))
        self.assertTrue(violations("x", "mail someone" + "@corp.test"))
        self.assertTrue(violations("x", "the Plantedword here", {hashlib.sha256(b"plantedword").hexdigest()[:16]}))
        self.assertFalse(violations("x", "127.0.0.1 192.0.2.7 " + chr(0x203b) + " declared"))
        self.assertFalse(violations("x", "npx wrangler" + "@4.121.0 deploy"))   # a pinned package version is not an address

    def test_verdict_scanner_catches(self):   # negative controls, built at run time so this file stays clean
        for planted in ("| COLD START | 9 ms | " + "pass" + " |", '"' + "verdict" + '": "x"', "status " + "invalid", "the " + "threshold",
                        "p50 and p99 both " + "below 10 ms", "at or below the highest BASE", "the run-to-run " + "band", "client CPU >" + "= 50%", "100 % " + "PASS"):
            self.assertTrue(verdict_violations("x", planted), planted)
        self.assertFalse(verdict_violations("x", "| 1 | 2 / 1 | 0 failed tx | load_failed | probe_behind | not counted, n too small | 88 ms |"))

    def test_results_carry_no_verdict(self):
        fs = results_files(public_files()); self.assertTrue([f for f in fs if f.endswith("summary.md")], fs)
        bad = []
        for f in fs:
            try: bad += verdict_violations(f, open(os.path.join(ROOT, f), encoding="utf-8").read())
            except UnicodeDecodeError: pass   # binary: the private-name scan above reports it
        self.assertEqual(bad, [], "\n" + "\n".join(bad[:40]))

    def test_the_summary_before_q21_is_caught(self):   # the broken build: the summarizer of the base revision writes verdicts into results/
        src = subprocess.run(["git", "show", f"{PRE_Q21_REV}:summarize/summarize.py"], cwd=ROOT, capture_output=True, text=True)
        if src.returncode: self.skipTest("the old revision is not in this checkout")
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(os.path.join(t, "summarize")); open(os.path.join(t, "summarize", "summarize.py"), "w").write(src.stdout)
            shutil.copy(os.path.join(ROOT, "summarize", "pgbench_agg.py"), os.path.join(t, "summarize"))
            d = EndToEnd().make(os.path.join(t, "results", "run"), True)
            subprocess.run([sys.executable, os.path.join(t, "summarize", "summarize.py"), d], check=True, capture_output=True)
            bad = [v for f in ("summary.md", "summary.json") for v in verdict_violations(f, open(os.path.join(d, f)).read())]
            self.assertTrue(any("verdict word" in v for v in bad) and any("line value" in v for v in bad), bad)
            pub, md, ver = summarize_run(d)   # the same run through this revision: clean, and the verdicts are only in the in-house file
            self.assertEqual(verdict_violations("summary.md", md) + verdict_violations("summary.json", json.dumps(pub)), [])
            self.assertEqual(ver["cold"]["verdict"], "pass")

    def test_tree_is_clean(self):
        bad = []
        for f in public_files():
            try: text = open(os.path.join(ROOT, f), encoding="utf-8").read()
            except UnicodeDecodeError: bad.append(f"{f}: not UTF-8 text"); continue
            bad += violations(f, text)
        self.assertEqual(bad, [], "\n" + "\n".join(bad[:40]))


class ReconnectSample(unittest.TestCase):
    """B2f: a probe that finds its connection dropped reopens it, and the time of the reopen is part of that sample's lat_us (it used to be
    cut off: the clock was read again after the reopen). The timing is isolation/qsample.h, tested with a clock that moves only when
    something takes time (test/qsample_test.c: no libpq, no sleep). The summary counts the samples marked reconnect, and keeps them."""
    def run_cases(self, header_dir=None):
        cc = shutil.which("cc") or shutil.which("gcc")
        if not cc: self.skipTest("no C compiler")
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(f"{t}/isolation"); os.makedirs(f"{t}/test")
            shutil.copy(os.path.join(ROOT, "test", "qsample_test.c"), f"{t}/test")
            h = open(os.path.join(ROOT, "isolation", "qsample.h")).read()
            if header_dir == "old":   # the order of the clock reads of the qprobe before this change: s is read again after the reopen
                m = "int failed = op->reopen(op->ctx);"; self.assertIn(m, h); h = h.replace(m, m + " s = op->now(op->ctx);")
            write(f"{t}/isolation/qsample.h", h)
            r = subprocess.run([cc, "-Wall", "-Wextra", "-o", f"{t}/qs", f"{t}/test/qsample_test.c"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = subprocess.run([f"{t}/qs"], capture_output=True, text=True, check=True).stdout
        return {l.split()[0]: [int(x) for x in l.split()[1:5]] + [l.split()[5:]] for l in out.splitlines()}   # name -> lat, lag, status, reconnect, [reopens=, queries=]

    def test_the_lat_of_a_sample_that_reconnected_includes_the_reconnect(self):
        c = self.run_cases()
        self.assertEqual(c["live"][:4], [2000, 1000, 0, 0])                    # no reconnect: the query alone
        self.assertEqual(c["reconnect_ok"][:4], [3002000, 1000, 0, 1])         # 3 s of reopen + 2 ms of query, status 0, marked
        self.assertEqual(c["reconnect_ok"][4], ["reopens=1", "queries=1"])
        self.assertEqual(c["reconnect_failed"][:4], [3000000, 1000, 3, 1])     # could not reopen: status 3, the time spent trying is the latency, no query
        self.assertEqual(c["reconnect_failed"][4], ["reopens=1", "queries=0"])
        self.assertEqual(c["reconnect_then_wrong"][:4], [3002000, 1000, 1, 1])   # the query after the reopen returned the wrong result: status 1, still marked
        self.assertEqual(c["live_wrong"][:4], [2000, 1000, 1, 0])

    def test_the_order_before_this_change_cuts_the_reconnect_off(self):   # the negative control: the same cases against the old order of clock reads
        c = self.run_cases("old")
        self.assertEqual(c["reconnect_ok"][0], 2000)   # the reconnect is not in lat_us any more: the figure the old probe wrote
        self.assertNotEqual(c["reconnect_ok"][0], 3002000)   # so the test above fails on it
        self.assertEqual(c["reconnect_failed"][0], 0)   # a failed reconnect had a latency of 0

    def test_qprobe_writes_the_reconnect_column_and_uses_the_function(self):
        src = open(os.path.join(ROOT, "isolation", "qprobe.c")).read()
        self.assertIn("seq,sched_ms,lat_us,lag_us,status,err,wall_ms,reconnect", src); self.assertIn("qsample_run(", src)
        self.assertIn("qsample.h", open(os.path.join(ROOT, "Makefile")).read())

    def csv(self, reconnect_at, col=True):
        out = ["seq,sched_ms,lat_us,lag_us,status,err,wall_ms" + (",reconnect" if col else "")]
        for i in range(20):
            rc = i in reconnect_at; lat = 3_000_000 if rc else 8000
            out.append(f"{i},{i * 2000},{lat},0,0,,{WALL0 + i * 2000}" + (f",{int(rc)}" if col else ""))
        return "\n".join(out) + "\n"

    def build(self, col=True):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d); iso = f"{d}/isolation/L5"
        for seg, rc in (("1-B", ()), ("1-N", (3, 7)), ("2-B", (5,)), ("2-N", ())): write(f"{iso}/seg-{seg}.csv", self.csv(rc, col))
        win = {"window_start_ms": WALL0 - 500, "window_end_ms": WALL0 + 60_000, "load_rate": None}
        for seg in ("1-N", "2-N"):
            write(f"{iso}/seg-{seg}.load.json", json.dumps({"dbs_started": 5, "dbs_reported": 5, "transactions": 400, "failed": 0, "error_lines": {}, **win}))
        j, md = full(d); return j["isolation"]["levels"]["5"], md

    def test_the_summary_counts_the_reconnect_samples_and_keeps_them_in_the_percentiles(self):
        lv, md = self.build()
        self.assertEqual({k: s["reconnects"] for k, s in lv["segments"].items()}, {"1-B": 0, "1-N": 2, "2-B": 1, "2-N": 0})
        self.assertEqual(lv["reconnects"], {"base": 1, "noisy": 2})
        self.assertEqual(lv["segments"]["1-N"]["ms"]["n"], 20)             # not removed
        self.assertEqual(lv["segments"]["1-N"]["ms"]["p99"], 3000.0)       # the reconnect's 3 s is the segment's p99
        self.assertEqual(lv["noisy_ms"]["n"], 40); self.assertEqual(lv["noisy_ms"]["p99"], 3000.0); self.assertEqual(lv["base_ms"]["n"], 40)
        self.assertIn("q reconnects (NOISY / BASE)", md); self.assertTrue(re.search(r"\| 5 \|[^\n]*\| 0 \| 2 / 1 \|", md), md)

    def test_a_csv_without_the_column_has_no_reconnects(self):   # an older qprobe's files are read as before
        lv, _ = self.build(col=False)
        self.assertEqual(lv["reconnects"], {"base": 0, "noisy": 0}); self.assertEqual(lv["noisy_ms"]["n"], 40)


if __name__ == "__main__": unittest.main()
