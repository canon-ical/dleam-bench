// Tests for edge/worker.js and edge/run.sh. The Worker runs in a local workerd (`wrangler dev --local`); the database's
// `/sql` endpoint is a small fake HTTP server started inside this test. Nothing here talks to Cloudflare.
//   EDGE_WRANGLER=<wrangler binary> node test/edge-run.mjs     (test/edge-box.sh installs the pinned wrangler and sets it)
//   env: EDGE_TREE (dir holding worker.js, wrangler.toml and run.sh; default edge/; run.sh needs ../lib next to it)
// Output: one line per check, `OK <group>: ...` or `NG <group>: ...`; exit code 1 if any NG. Groups: auth shape query serial err input run.
// No check depends on a latency value or a sleep: only on counts, orders, statuses and which requests reached the fake.
import http from "node:http";
import net from "node:net";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const edgeDir = path.resolve(here, "../edge");
const tree = process.env.EDGE_TREE ?? edgeDir;
const wrangler = process.env.EDGE_WRANGLER;
if (!wrangler) { console.log("NG setup: EDGE_WRANGLER is not set (test/edge-box.sh installs the pinned wrangler)"); process.exit(1); }
const TOKEN = "test-token-" + Math.random().toString(36).slice(2);
const results = [];
const check = (group, ok, msg) => { results.push(ok); console.log(`${ok ? "OK" : "NG"} ${group}: ${msg}`); };

// ports: 8xxx, taken inside the test
async function freePort(taken) {
  for (;;) {
    const p = 8000 + Math.floor(Math.random() * 1000);
    if (taken.has(p)) continue;
    const ok = await new Promise((res) => { const s = net.createServer(); s.once("error", () => res(false)); s.listen(p, "127.0.0.1", () => s.close(() => res(true))); });
    if (ok) { taken.add(p); return p; }
  }
}

// fake /sql: records every request; answers 200 after a short pause so that overlapping requests would be visible.
// Like the real endpoint, it answers 400 to a request without `Neon-Raw-Text-Output: true`.
const seen = []; let inflight = 0, maxInflight = 0;
const fake = http.createServer((req, res) => {
  let body = ""; req.on("data", (c) => (body += c));
  req.on("end", () => {
    inflight++; maxInflight = Math.max(maxInflight, inflight);
    let j = null; try { j = JSON.parse(body); } catch { /* recorded as null */ }
    seen.push({ method: req.method, url: req.url, headers: req.headers, body: j });
    setTimeout(() => {
      inflight--;
      const bad = req.url.startsWith("/bad/"), raw = req.headers["neon-raw-text-output"] === "true";
      res.writeHead(bad ? 503 : raw ? 200 : 400, { "content-type": "application/json" });
      res.end(bad ? '{"message":"unavailable"}' : raw ? '{"rows":[],"fields":[]}' : '{"message":"send Neon-Raw-Text-Output: true"}');
    }, 15);
  });
});

const ports = new Set(), P = {};
const ws = { proc: null };
async function startWorker() {
  P.fake = await freePort(ports); P.worker = await freePort(ports); P.inspector = await freePort(ports); P.dead = await freePort(ports);
  await new Promise((r) => fake.listen(P.fake, "127.0.0.1", r));
  const state = fs.mkdtempSync(path.join(os.tmpdir(), "edge-test-"));
  ws.proc = spawn(wrangler, ["dev", "--local", "--ip", "127.0.0.1", "--port", String(P.worker), "--inspector-port", String(P.inspector), "--var", `BENCH_TOKEN:${TOKEN}`, "--persist-to", state],
    { cwd: tree, detached: true, stdio: ["ignore", "pipe", "pipe"], env: { ...process.env, CI: "1", WRANGLER_SEND_METRICS: "false", NO_COLOR: "1" } });
  let log = ""; ws.proc.stdout.on("data", (d) => (log += d)); ws.proc.stderr.on("data", (d) => (log += d));
  ws.exited = new Promise((r) => ws.proc.once("exit", r)); ws.dead = false; ws.exited.then(() => (ws.dead = true));
  const deadline = Date.now() + 90_000;
  while (Date.now() < deadline && !ws.dead) {   // readiness poll: any HTTP answer from the Worker will do
    try { await fetch(`http://127.0.0.1:${P.worker}/ready`); return; } catch { await new Promise((r) => setTimeout(r, 250)); }
  }
  console.log(log.slice(-3000)); throw new Error("wrangler dev did not come up");
}
async function stopAll() {
  fake.close(); fake.closeAllConnections?.();
  if (ws.proc && !ws.dead) { try { process.kill(-ws.proc.pid, "SIGTERM"); } catch { /* gone */ } await Promise.race([ws.exited, new Promise((r) => setTimeout(r, 5000))]); }
  if (ws.proc && !ws.dead) { try { process.kill(-ws.proc.pid, "SIGKILL"); } catch { /* gone */ } await ws.exited; }
}

const url = (p = "/bench") => `http://127.0.0.1:${P.worker}${p}`;
const tgt = (db, prefix = "") => ({ url: `http://127.0.0.1:${P.fake}${prefix}/sql`, db, user: "bench", password: `pw/${db}:@x` });
async function post(body, headers = { authorization: `Bearer ${TOKEN}` }, p = "/bench") {
  const r = await fetch(url(p), { method: "POST", headers: { "content-type": "application/json", ...headers }, body: typeof body === "string" ? body : JSON.stringify(body) });
  const text = await r.text(); let j = null; try { j = JSON.parse(text); } catch { /* not JSON */ }
  return { status: r.status, text, j };
}
const mark = () => seen.length;
const since = (m) => seen.slice(m);
const SQL = { cold: "SELECT 1", read: "SELECT abalance FROM pgbench_accounts WHERE aid = $1", write: "UPDATE pgbench_accounts SET abalance = abalance + 1 WHERE aid = $1" };

async function main() {
  await startWorker();
  const T3 = [tgt("d1"), tgt("d2"), tgt("d3")];

  // auth: nothing reaches the database without the right Bearer token
  { const m = mark(); const body = { mode: "read", count: 2, targets: [T3[0]] };
    const cases = [["no header", {}], ["wrong token", { authorization: "Bearer nope" }], ["token plus suffix", { authorization: `Bearer ${TOKEN}x` }], ["same length, last char changed", { authorization: `Bearer ${TOKEN.slice(0, -1)}${TOKEN.endsWith("a") ? "b" : "a"}` }], ["token prefix", { authorization: `Bearer ${TOKEN.slice(0, -1)}` }], ["Basic scheme", { authorization: `Basic ${TOKEN}` }], ["bare token", { authorization: TOKEN }], ["empty bearer", { authorization: "Bearer " }]];
    for (const [name, h] of cases) { const r = await post(body, h); check("auth", r.status === 401, `${name} -> ${r.status} (want 401)`); }
    check("auth", since(m).length === 0, `${since(m).length} requests reached the fake while unauthorized (want 0)`);
    const ok = await post(body); check("auth", ok.status === 200, `right token -> ${ok.status} (want 200)`); }

  // shape + query + serial, per mode
  for (const [mode, count, targets] of [["cold", 6, T3], ["read", 7, [T3[0]]], ["write", 5, [T3[1]]]]) {
    const m = mark(); maxInflight = 0;
    const r = await post({ mode, count, targets }); const j = r.j ?? {}; const s = since(m);
    check("shape", r.status === 200, `${mode}: HTTP ${r.status} (want 200)`);
    check("shape", ["lat_ms", "status", "err"].every((k) => Array.isArray(j[k]) && j[k].length === count), `${mode}: lat_ms/status/err lengths ${["lat_ms", "status", "err"].map((k) => j[k]?.length)} (want ${count} each)`);
    check("shape", j.n === count && j.mode === mode, `${mode}: n=${j.n} mode=${j.mode}`);
    check("shape", "colo" in j && (j.colo === null || typeof j.colo === "string"), `${mode}: colo field present (${JSON.stringify(j.colo)})`);
    check("shape", (j.lat_ms ?? []).every((x) => typeof x === "number" && x >= 0) && (j.status ?? []).every((x) => x === 0), `${mode}: latencies are numbers >= 0, all statuses 0`);
    check("query", s.length === count && s.every((q) => q.method === "POST"), `${mode}: fake saw ${s.length} POSTs (want ${count})`);
    check("query", s.every((q) => q.body?.query === SQL[mode]), `${mode}: every query is ${JSON.stringify(SQL[mode])}`);
    if (mode !== "cold") check("query", s.every((q) => Number.isInteger(q.body?.params?.[0]) && q.body.params[0] >= 1 && q.body.params[0] <= 100000 && q.body.params.length === 1), `${mode}: one integer param aid in 1..100000`);
    else check("query", s.every((q) => Array.isArray(q.body?.params) && q.body.params.length === 0), `cold: no params`);
    const want = s.map((_, i) => targets[i % targets.length].db);
    const got = s.map((q) => decodeURIComponent((q.headers["neon-connection-string"] ?? "").split("/").pop()));
    check("query", JSON.stringify(want) === JSON.stringify(got), `${mode}: targets visited in order ${got.join(",")} (want ${want.join(",")})`);
    check("query", s.every((q) => q.headers["neon-raw-text-output"] === "true" && q.headers["neon-array-mode"] === "true"), `${mode}: every request carries the driver's Neon-Raw-Text-Output: true and Neon-Array-Mode: true`);
    check("query", s.every((q, i) => q.headers["neon-connection-string"] === `postgres://bench:${encodeURIComponent(targets[i % targets.length].password)}@127.0.0.1:${P.fake}/${targets[i % targets.length].db}`), `${mode}: Neon-Connection-String is postgres://user:password@host/db with percent-encoding`);
    check("serial", maxInflight === 1, `${mode}: at most ${maxInflight} request in flight at once (want 1)`);
    check("err", !r.text.includes("pw/"), `${mode}: no password in the reply`);
  }

  // err: a 503, a closed port; each sample keeps its slot, the call itself still succeeds
  { const dead = { url: `http://127.0.0.1:${P.dead}/sql`, db: "dead", user: "bench", password: "pw/dead:@x" };
    const r = await post({ mode: "read", count: 6, targets: [tgt("ok"), tgt("b", "/bad"), dead] }); const j = r.j ?? {};
    check("err", r.status === 200 && JSON.stringify(j.status) === JSON.stringify([0, 503, -1, 0, 503, -1]), `statuses ${JSON.stringify(j.status)} (want [0,503,-1,0,503,-1])`);
    check("err", j.err?.length === 6 && j.err[2] !== "" && j.err[0] === "", `err strings: only the failed fetch has one (${JSON.stringify(j.err)})`);
    check("err", j.lat_ms?.length === 6 && !r.text.includes("pw/"), `lat_ms keeps ${j.lat_ms?.length} slots; no password in the reply`); }

  // input: bad requests are refused and never reach the database
  { const m = mark(); const g = { mode: "read", count: 2, targets: [T3[0]] };
    const bad = [["unknown mode", { ...g, mode: "idle" }], ["count 0", { ...g, count: 0 }], ["count above the cap", { ...g, count: 1001 }], ["count as string", { ...g, count: "2" }], ["count fractional", { ...g, count: 1.5 }], ["no targets", { ...g, targets: [] }],
      ["target without password", { ...g, targets: [{ url: T3[0].url, db: "d", user: "u" }] }], ["ftp url", { ...g, targets: [{ ...T3[0], url: "ftp://x/sql" }] }], ["not JSON", "{nope"]];
    for (const [name, b] of bad) { const r = await post(b); check("input", r.status === 400, `${name} -> ${r.status} (want 400)`); }
    const g405 = await fetch(url(), { headers: { authorization: `Bearer ${TOKEN}` } }); check("input", g405.status === 405, `GET /bench -> ${g405.status} (want 405)`);
    const g404 = await post(g, undefined, "/other"); check("input", g404.status === 404, `POST /other -> ${g404.status} (want 404)`);
    check("input", since(m).length === 0, `${since(m).length} requests reached the fake from bad input (want 0)`); }

  // run: edge/run.sh end to end against the local Worker
  { const d = fs.mkdtempSync(path.join(os.tmpdir(), "edge-run-")); const tsv = path.join(d, "targets.tsv");
    fs.writeFileSync(tsv, Array.from({ length: 6 }, (_, i) => `127.0.0.1\t5432\tdb${i + 1}\tbench\tpw${i + 1}\n`).join(""));
    const env = { ...process.env, EDGE_URL: url(), BENCH_TOKEN: TOKEN, BENCH_TARGETS: tsv, BENCH_OUT: path.join(d, "out"), EDGE_URL_TEMPLATE: `http://{host}:${P.fake}/sql`, EDGE_COLD_PER: "3", EDGE_COLD_CHUNKS: "2", EDGE_READ_N: "4", EDGE_WRITE_N: "5", EDGE_WARMUP: "2", EDGE_OBS_IDX: "1", BENCH_SKIP_ASLEEP: "1" };
    // async on purpose: the fake /sql server lives in this process, so the event loop must stay free while run.sh runs
    const sh = (e) => new Promise((res) => { const c = spawn("bash", [path.join(tree, "run.sh")], { env: e }); let o = ""; c.stdout.on("data", (x) => (o += x)); c.stderr.on("data", (x) => (o += x)); c.on("exit", (code) => res({ status: code, stdout: o, stderr: "" })); });
    const csv = (n) => fs.readFileSync(path.join(d, "out/edge", n), "utf8").trim().split("\n").map((l) => l.split(","));
    const m = mark(); const r = await sh(env);
    check("run", r.status === 0 && /edge done/.test(r.stdout), `run.sh exit ${r.status}: ${(r.stdout + r.stderr).trim().split("\n").slice(-2).join(" | ")}`);
    if (r.status === 0) {
      const c = csv("cold.csv"), rd = csv("read.csv"), wr = csv("write.csv"), s = since(m);
      check("run", c[0].join() === "round,kind,seq,db,addr,dns_us,total_us,status,err,colo" && c.length === 7, `cold.csv header and ${c.length - 1} rows (want 6)`);
      check("run", new Set(c.slice(1).map((x) => x[3])).size === 6 && c.slice(1).every((x) => x[7] === "0"), `cold.csv: 6 distinct databases, all status 0`);
      check("run", rd[0].join() === "seq,sched_ms,lat_us,lag_us,status,err,colo" && rd.length === 5 && wr.length === 6, `read.csv ${rd.length - 1} rows (want 4), write.csv ${wr.length - 1} rows (want 5)`);
      check("run", [...rd.slice(1), ...wr.slice(1)].every((x) => x[4] === "0" && x[2] !== ""), `read/write rows: status 0 and lat_us filled`);
      const cnt = (q) => s.filter((x) => x.body?.query === SQL[q]).length;
      check("run", cnt("cold") === 6 && cnt("read") === 6 && cnt("write") === 7, `fake saw cold ${cnt("cold")}, read ${cnt("read")} (4 + 2 warmup), write ${cnt("write")} (5 + 2 warmup)`);
      check("run", s.filter((x) => x.body?.query !== SQL.cold).every((x) => x.headers["neon-connection-string"].endsWith("/db2")), `read/write only touch the observation database (EDGE_OBS_IDX=1 -> db2)`);
    }
    const w = await sh({ ...env, BENCH_TOKEN: "wrong", BENCH_OUT: path.join(d, "out2") }); check("run", w.status !== 0, `run.sh with a wrong token exits ${w.status} (want non-zero)`);
    const m2 = mark(); const a = await sh({ ...env, BENCH_SKIP_ASLEEP: "0", EDGE_MODES: "cold", BENCH_OUT: path.join(d, "out3"), BENCH_ASLEEP_LIMIT: "0", BENCH_STATS_CMD: "echo total swept_now=5 active_now=1" });
    check("run", a.status !== 0 && since(m2).length === 0, `cluster not asleep -> run.sh exits ${a.status} (want non-zero) with ${since(m2).length} requests sent (want 0)`);
    const a2 = await sh({ ...env, BENCH_SKIP_ASLEEP: "0", EDGE_MODES: "cold", BENCH_OUT: path.join(d, "out4"), BENCH_STATS_CMD: "echo total swept_now=6 active_now=0" });
    check("run", a2.status === 0, `cluster asleep (swept_now=6 active_now=0) -> run.sh exit ${a2.status} (want 0)`);
    const m3 = mark(); const wf = await sh({ ...env, EDGE_MODES: "read", BENCH_OUT: path.join(d, "out5"), EDGE_URL_TEMPLATE: `http://{host}:${P.fake}/bad/sql` });
    check("run", wf.status !== 0 && since(m3).length === 2 && !fs.existsSync(path.join(d, "out5/edge/read.csv")), `warm-up answered 503 -> run.sh exits ${wf.status} (want non-zero) after ${since(m3).length} requests (want only the 2 warm-up queries), read.csv ${fs.existsSync(path.join(d, "out5/edge/read.csv")) ? "written" : "absent"} (want absent)`);
    fs.rmSync(d, { recursive: true, force: true }); }
}

let crashed = null;
try { await main(); } catch (e) { crashed = e; check("setup", false, String(e?.stack ?? e)); } finally { await stopAll(); }
const ng = results.filter((x) => !x).length;
console.log(`edge tests: ${results.length - ng} ok, ${ng} NG`);
process.exit(ng || crashed ? 1 : 0);
