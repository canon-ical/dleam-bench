// Stateless Cloudflare Worker that times a database's HTTPS `/sql` endpoint (Neon-compatible) from the edge.
// POST /bench, `Authorization: Bearer <BENCH_TOKEN>` (a Worker secret). No Durable Object, R2 or KV.
// Body: {"mode": "cold"|"read"|"write", "count": N,
//        "targets": [{"url": "https://<host>/sql", "db": "...", "user": "...", "password": "..."}]}
// Runs N queries strictly one after another (concurrency 1); sample i goes to targets[i % targets.length].
//   cold  : SELECT 1                                                  (the caller makes sure the database is asleep)
//   read  : SELECT abalance FROM pgbench_accounts WHERE aid = $1      (random aid in 1..100000)
//   write : UPDATE pgbench_accounts SET abalance = abalance + 1 WHERE aid = $1
// Reply: {"mode", "n", "colo", "lat_ms": [...], "status": [...], "err": [...]}, three arrays of length N.
//   status: 0 = HTTP 200, otherwise the HTTP status, or -1 when fetch() threw (err holds the message).
// Timing is performance.now() around fetch() plus reading the whole body. Workers' clock only moves on I/O.
const MAX_COUNT = 1000; // stays inside the subrequest limit of one invocation
const QUERIES = {
  cold: () => ["SELECT 1", []],
  read: () => ["SELECT abalance FROM pgbench_accounts WHERE aid = $1", [1 + Math.floor(Math.random() * 100000)]],
  write: () => ["UPDATE pgbench_accounts SET abalance = abalance + 1 WHERE aid = $1", [1 + Math.floor(Math.random() * 100000)]],
};

const reply = (obj, status = 200) => new Response(JSON.stringify(obj), { status, headers: { "content-type": "application/json" } });

function authorized(request, env) {
  const m = /^Bearer (.+)$/.exec(request.headers.get("authorization") ?? "");
  if (!m || !env.BENCH_TOKEN) return false; // no secret configured = nobody gets in
  const a = new TextEncoder().encode(m[1]), b = new TextEncoder().encode(env.BENCH_TOKEN);
  if (a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a[i] ^ b[i];
  return d === 0;
}

function validTarget(t) {
  if (!t || typeof t !== "object" || ![t.url, t.db, t.user, t.password].every((s) => typeof s === "string" && s !== "")) return false;
  try { return ["http:", "https:"].includes(new URL(t.url).protocol); } catch { return false; }
}

async function sample(t, mode) {
  const [query, params] = QUERIES[mode]();
  const cs = `postgres://${encodeURIComponent(t.user)}:${encodeURIComponent(t.password)}@${new URL(t.url).host}/${encodeURIComponent(t.db)}`;
  const t0 = performance.now();
  try {
    const res = await fetch(t.url, { // the headers @neondatabase/serverless sends; endpoints refuse a request without raw text output
      method: "POST", redirect: "manual",
      headers: { "content-type": "application/json", "neon-connection-string": cs, "neon-raw-text-output": "true", "neon-array-mode": "true" },
      body: JSON.stringify({ query, params }),
    });
    await res.arrayBuffer();
    return { ms: performance.now() - t0, status: res.status === 200 ? 0 : res.status, err: "" };
  } catch (e) {
    return { ms: performance.now() - t0, status: -1, err: String(e?.message ?? e).replaceAll(t.password, "***").slice(0, 120) };
  }
}

export default {
  async fetch(request, env) {
    if (new URL(request.url).pathname !== "/bench") return reply({ error: "not found" }, 404);
    if (request.method !== "POST") return reply({ error: "method not allowed" }, 405);
    if (!authorized(request, env)) return reply({ error: "unauthorized" }, 401);
    let b;
    try { b = await request.json(); } catch { return reply({ error: "body must be JSON" }, 400); }
    if (!b || !Object.hasOwn(QUERIES, b.mode)) return reply({ error: "mode must be cold, read or write" }, 400);
    if (!Number.isInteger(b.count) || b.count < 1 || b.count > MAX_COUNT) return reply({ error: `count must be an integer in 1..${MAX_COUNT}` }, 400);
    if (!Array.isArray(b.targets) || b.targets.length < 1 || !b.targets.every(validTarget)) return reply({ error: "targets must be a non-empty list of {url, db, user, password}" }, 400);
    const lat_ms = [], status = [], err = [];
    for (let i = 0; i < b.count; i++) { // strictly serial: the next query starts after the previous one answered
      const s = await sample(b.targets[i % b.targets.length], b.mode);
      lat_ms.push(Math.round(s.ms * 1000) / 1000); status.push(s.status); err.push(s.err);
    }
    return reply({ mode: b.mode, n: b.count, colo: request.cf?.colo ?? null, lat_ms, status, err });
  },
};
