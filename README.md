# dleam-bench

Reproducible benchmarks of [Dleam](https://dleam.io), a serverless PostgreSQL service that packs hundreds of independent
PostgreSQL 19 databases onto one small node and replicates every commit synchronously to a second cloud.

Everything needed to repeat the measurements is here: the C probes (libpq, no garbage collector on the measuring path), the
shell runners, the stateless Cloudflare Worker used for the HTTPS column, the summarizer, and the raw results of each published
run under `results/`. License: Apache-2.0 (`LICENSE`). PostgreSQL test outputs under `results/*/suite/` are PostgreSQL License
(`suite/NOTICE.postgresql`).

## Results

`results/<YYYY-MM-DD>-<bundle>/summary.md` holds the numbers of one run; `summary.json` holds every statistic and
`header.json` the exact build (bundle name and digest, sha256 of `wbxcore` and `guest.wasm` on the node).

| Metric | Value | Definition |
|---|---|---|
| COLD START | _ms_ (p50) | swept-out database: TCP connect, TLS 1.3 `verify-full`, SCRAM-SHA-256, `SELECT 1` row; DNS excluded |
| IDLE FOOTPRINT | _KB / DB_ | least-squares slope of the core's resident memory (PSS) per added database, read 5 minutes after every database went back to sleep; the front proxy keeps client connections open on another lifecycle, so its memory is reported apart, not counted |
| ISOLATION P99 | _x BASE_ | p99 of one quiet database (a list page every 2 seconds) with 599 neighbours running flat out, divided by its p99 with idle neighbours; also measured with 2, 150 and 300 neighbours. 600 databases is the capacity limit of one host: in production the databases are rebalanced continuously across clusters by disk usage and CPU usage, with synchronous replication, so a host never runs like this; it is the Noise of a whole host at its maximum load. The neighbours' own errors under that load are counted and reported alongside |
| PG 19 SUITE | _% ※_ (tests ok) | upstream PostgreSQL 19.0 `pg_regress` (243) and `isolation` (139) in customer mode |

Baseline query latency (warm connection, ms):

| Route | Query | n | p50 | p95 | p99 |
|---|---|---|---|---|---|
| Same-region VM, TCP TLS :5432 | PK point read | 3,000 | | | |
| Same-region VM, TCP TLS :5432 | Sync write `COMMIT` | 3,000 | | | |
| Cloudflare Worker, HTTPS `/sql` | PK point read | 1,000 | | | |
| Cloudflare Worker, HTTPS `/sql` | Sync write `COMMIT` | 1,000 | | | |

COLD START is published in three columns: Primary loopback (no network round trip; the landing-page value), a same-region VM
over TCP, and a Cloudflare Worker over HTTPS `/sql`. Each column lists n, min, p50, p95, p99 and max, plus a warm reconnect
control 10 seconds after each cold sample. Waking a Free-plan database that was archived after 30 days without use is a
different mechanism and is not measured here.

## Conditions

### Cluster

One production-standard Tier `M` cluster in Tokyo, with no benchmark-specific settings and no other tenants:

| Node | Machine | Role |
|---|---|---|
| Primary `P` | OCI `VM.Standard.E4.Flex`, 1 OCPU (1 physical core, 2 vCPU), 4 GB RAM, 250 GB block volume (10 VPU), `ap-tokyo-1` | serves all 600 databases |
| Sync Standby `B` | AWS Lightsail `medium_3_0`, 4 GB RAM, 80 GB, `ap-northeast-1` | `synchronous_standby_names = 'ANY 1 (B)'` over WireGuard |
| Witness `W` | AWS Lightsail `small_3_0`, 2 GB RAM, 80 GB, `ap-northeast-1`, another AZ | failover monitor |

- **Not asynchronous, not single node.** Every write (the Sync Write baseline and the 599 noisy pgbench clients) returns only
  after its WAL is durable on the standby in a second cloud (`synchronous_commit = on`, RPO 0).
- **A small machine, many databases.** 600 independent PostgreSQL databases on one physical core and 4 GB of RAM; the data
  (about 9 GB) is more than twice the RAM.
- **Tiers.** The first cluster of a new region starts as Tier `S` (1 OCPU, 2 GB). Tier `M` (1 OCPU, 4 GB,
  `WBX_MAX_CONNECTIONS = 648`) is the dense 600-database tier measured here. The cluster costs about USD 74 per month.

### Databases and data

- 600 databases `bench0001` to `bench0600`, each with its own owner role and a 20-character random password (SCRAM-SHA-256),
  all on the `paid` plan (WAL 4 MB/s, 1,000 ms CPU per statement, 20 MB WAL per statement, 512 MB memory). The paid limits are
  wider than Free, so the noisy neighbours produce the most load: the hardest isolation case.
- Every database is provisioned the way the service provisions a customer database: the owner role with the service's
  `statement_timeout` (10 s; the DDL role 85 s), the node's admin role as a member of the owner, the plan, and the per-database
  cost views of the node (`provision/seed-cluster.sh`). Not reproduced: the service console's own record of the database
  (there is no console account behind the benchmark databases).
- Standard `pgbench -i -s 1` in every database: 100,000 `pgbench_accounts` rows, about 15 MB per database, 60 million rows and
  about 9 GB in total. Every metric uses this schema, so the data can be rebuilt with stock `pgbench`.

### Clients

| Client | Protocol | Measures |
|---|---|---|
| Primary loopback (`bin/probe` on `P`) | TCP TLS :5432, `verify-full`, SCRAM | COLD START, no network |
| VM-Probe, AWS `ap-northeast-1`, 2 vCPU | TCP TLS `<id>.tyo.pg.dleam.io:5432` | COLD START (VM column), BASELINE, the observed database of ISOLATION |
| VM-Load, AWS `ap-northeast-1`, 4 vCPU | TCP TLS :5432 | IDLE data load, the 599 pgbench clients of ISOLATION |
| Cloudflare Worker (`edge/worker.js`), Tokyo PoP | HTTPS `POST /sql` | COLD START (Edge column), BASELINE (Edge) |

The probes are C programs on libpq. DNS is resolved before the timed span and recorded separately; the connection uses the
resolved address (`hostaddr`) and checks the certificate against the host name. Probe and load run on different VMs, so client
CPU contention cannot inflate the p99; the client CPU of every segment is sampled and reported (`client CPU max %`).

### Protocol (about 4 hours)

| Step | Metric | Protocol | Samples |
|---|---|---|---|
| 1 | IDLE FOOTPRINT (also loads the data) | at 0 databases: wait 300 s (the settle time, `BENCH_IDLE_SETTLE_S`), check the asleep state again, read memory 3 times, 15 s apart; then load databases 1-150, 151-300 and 301-600 with `pgbench -i -s 1` (16 in parallel), wait until the standby caught up and the sweep statistics show databases 1..N asleep (`state=Swept active=0`), wait the settle time, check that databases 1..N are still asleep (one that woke up stops the run), read memory 3 times. Primary and Standby | 4 points x 3 readings |
| 2 | COLD START | before every round, all 600 databases asleep (each `state=Swept active=0` in the sweep statistics); one database at a time in a seeded random order. Loopback 3 rounds (round 1 with the warm control); VM 1 round; Edge 200 databases (4 calls of 50) | 1,800 + 600 control / 600 / 200 |
| 3 | BASELINE | 200 warm-up queries, then an open loop of 50 queries/s for 60 s per query type | 3,000 + 3,000 TCP, 1,000 + 1,000 Edge |
| 4 | ISOLATION P99 | levels of 2, 150, 300 and 599 loaded neighbour databases (`BENCH_ISO_LEVELS`), one after the other. Per level: `B` (300 s, neighbours idle) and `N` (30 s staged start-up, then 600 s with that many pgbench TPC-B clients at full speed), `B N B N B N`. The observed database answers one list page (below) every 2 seconds in an open loop | per level 450 BASE + 900 NOISY (1,800 + 3,600 over the four levels) |

Metric definitions:

- **COLD START**: client time from TCP connect to the `SELECT 1` row on a database with no WASM instance and no pooled connection
  (confirmed by the sweep statistics before each round). Every sample is kept (`cold-*/round*.csv`).
- **Asleep check**: the runners read the whole sweep statistics file (`/run/dleam/sweep-stats.txt`, one `tenant <db>` line per
  database) and require every measured database of `targets.tsv` to show `state=Swept active=0`; a database without a line counts
  as awake. The service's own databases on every cluster (e.g. metering, which stays awake) are not measured databases and are
  not counted; their names and states are written to `asleep.log`. A core whose file has no `tenant` lines falls back to the
  `total` line (`swept_now >= N, active_now == 0`).
- **IDLE FOOTPRINT**: what is measured is the PostgreSQL side, the core (`wbxcore`): per node, the medians of
  `Pss_Anon + Pss_Shmem` of the `wbxcore` processes (`/proc/<pid>/smaps_rollup`) at 150, 300 and 600 databases, fitted with a
  least-squares line. The slope is the marginal RAM per database; the intercept (MB) is the fixed arena that does not grow with
  the number of databases. The service's own databases are in every reading by the same amount (in the intercept, not in the
  slope). The readings are taken after a settle time: once the databases are asleep, the runner waits 300 s
  (`BENCH_IDLE_SETTLE_S`) so that what the core does just after a database goes to sleep (periodic trims, folding the
  connection pools of asleep databases, the lifetime of the connection ports) is over, checks that the databases are still asleep,
  and then reads. The front proxy (`beam.smp`) keeps the client connections open and its lifecycle is not the one of the
  databases' queries, so its PSS is not in the slope: it is reported apart (its own slope and its median at every point). Host-wide
  `MemTotal - MemAvailable` is fitted the same way and reported next to it (it includes the kernel page cache). The
  landing-page value is the Primary's core PSS slope; the Standby's slope is measured the same way and reported next to it.
- **ISOLATION P99**: observed database `q` (one TCP connection, prepared statement) is asked one question every 2 seconds
  (`BENCH_RATE` 0.5 per second, a fixed schedule; a heavy tenant of a serverless database). The question (`qprobe -m list`, the
  default; `read` and `write` remain) is a page of a list screen of an ordinary SaaS: `SELECT i.id, i.title, i.amount, i.status,
  i.created_at, c.name, c.plan FROM bench_items i JOIN bench_customers c ON c.id = i.customer_id WHERE i.category = $1 ORDER BY
  i.created_at DESC LIMIT 100`, `category` uniform in 0..99 (100 rows each, so a page is 100 rows; any other count is an error
  sample). The tables are made once before the first segment by `isolation/list-setup.sh`, on `q`'s database only, as its DDL role,
  and only when they are not there: `bench_customers` (1,000 rows) and `bench_items` (10,000 rows, index `(category, created_at
  DESC)`; every value is a formula of the row number, so the rows are the same on every run); the question, the mode and the row
  counts are written to `isolation/q.json` and to `header.json` (`isolation.q`). The neighbours are `L` databases of targets
  (the first `L` besides `q`), each with one pgbench TPC-B client at full speed, for `L` in 2, 150, 300 and 599
  (`BENCH_ISO_LEVELS`; 599 = every database besides `q`; a level beyond what targets has stops the run before anything is sent).
  Every level has its own `B` and `N` segments (`isolation/L<L>/seg-<pair>-<B|N>.csv`) and its own row in the summary: NOISY and
  BASE n, p50, p95 and p99, the ratio p99 NOISY / p99 BASE of that level and against the BASE of all levels together (the neighbours
  are idle in every `B`, so all `B` segments are one population), the neighbours' total transactions per second, Primary CPU,
  `q` errors, `q` reconnects, the neighbours' failed transactions, `probe_behind` and any gap in the load. What a level is missing (a segment not counted, fewer than 2 BASE or no NOISY
  segment with samples, a load that was not all there, a probe behind its schedule) is listed under `gaps` in `summary.json`
  and under "Gaps in the data" in `summary.md`. The landing-page value is the highest level's NOISY p99 /
  the BASE p99 of all levels (below 1.0 is shown as 1.0). A query that could not be sent on time is sent as soon as possible and
  its delay is kept in `lag_us`, never removed. When the probe finds its connection dropped it reopens it inside that query's timed
  span: `lat_us` runs from the moment the query was sent (due time + `lag_us`) to its result, so the time of the reconnect is in
  the latency, and the CSV marks the sample `reconnect = 1` (last column; `status` stays 0 when the query then returned the right
  rows, and is 3 when the connection could not be reopened). The summary counts the `reconnect` samples per segment and per level
  (NOISY and BASE), and they stay in the p50, p95 and p99 like any other sample. What removes a segment is on `q`'s side: a `q`
  query that errored or was refused, or `q` that could not be connected (the probe ends non-zero; the runner writes the segment
  `FAILED` to `segments.log`, goes on and exits non-zero; the summary lists it under `gaps`). An `N` segment's load must also have
  been launched (every database of the level started, `load.sh` exited 0); a neighbourhood that was not started is not the level
  it names and is handled the same way. The neighbours' own errors do not remove a segment: 600 databases (599 neighbours and `q`)
  is the capacity limit of one host, measured on purpose. In production the databases are rebalanced continuously across clusters
  by disk usage and CPU usage, with synchronous replication, so a host never runs like this; the top level is the Noise of a whole
  host at its maximum load, and at that load the host refuses or drops some neighbour clients. Those errors are counted per
  segment and per level (`noise_errors` in `summary.json`, one `noise:` line per `N` segment in `segments.log`): neighbours that
  reported out of those started, their transactions and failed transactions, and their pgbench error lines by kind (connection,
  aborted, other; the lines themselves name hosts and are not published). Primary CPU, client CPU and standby lag are sampled
  every 5 s; the background transactions per segment come
  from the pgbench summaries.
  The NOISY samples are the queries sent while the whole load ran (sent time = `sched_ms + lag_us`, lined up with the load window
  in `load.json` through the probe's `wall_ms`, so the probe and load VMs' clocks must agree: NTP); queries sent after it ended
  are listed apart, not NOISY. A segment whose probe sent fewer than were due in that window (seconds x RATE, one short allowed
  at its end) is `probe_behind` and is listed under `gaps`. `BENCH_LOAD_RATE` (empty = full speed, the plan's NOISY) holds each neighbour
  client to that many transactions per second (`pgbench -R`), recorded in `load.json` and `header.json` (`isolation.load_rate`).
  `isolation/ramp.sh` (one run with 50, 100, 200, 400 and 599 loaded databases, a plain PK read at 50 per second) is kept for a
  recorded look at where throughput saturates; the levels of `run.sh` replace it as the measurement of the neighbourhood's size.
- **BASELINE**: `SELECT abalance FROM pgbench_accounts WHERE aid = $1` and
  `UPDATE pgbench_accounts SET abalance = abalance + 1 WHERE aid = $1` (autocommit, so the reply waits for the synchronous
  standby flush).
- **PG 19 SUITE**: upstream PostgreSQL 19.0 `pg_regress` and `isolation`, in customer mode (enforcement on, `frame.plan=paid`,
  statement WAL limit of 5 seconds of bandwidth = 20 MB, one DDL at a time per database). Percentiles are not involved; see
  below for the declared items.

All percentiles are nearest-rank over all samples. Rounding for the landing page: COLD START p50 rounded up to 1 ms (0.1 ms
under 10 ms); IDLE FOOTPRINT the Primary's slope with its sign, rounded up (toward plus) to 2 significant digits, or `~0` when
|slope| is no more than its spread from the readings (the slopes that the 3 readings at each point allow: half the distance
between the lowest and the highest; summary.md lists the slope and this +/- per node), as it is not told apart from 0 there;
ISOLATION rounded up to 0.1; SUITE 100 when every test outside the declarations is ok, otherwise floored to 0.1.

## ※ Declared unsupported features

The suite score excludes only these intentionally unsupported features (the items of `ITEMS` in `suite/hunks.py`, one to one). Every `.diffs` file of the run is published under
`results/*/suite/`, and the declarations are machine-checked hunk by hunk (`suite/declared-hunks.txt`, `suite/hunks.py`):

1. **Parallel query**: the parallel-worker settings cannot be changed; plans have no `Gather` nodes.
2. **`CREATE DATABASE` and other databases**: a tenant is one database and sees no other database.
3. **Tablespaces**: tenants cannot create tablespaces.
4. **Server configuration and files**: superuser-only server files (`pg_hba.conf`, `pg_ident.conf`, the WAL and data directory)
   are not exposed to tenants.
5. **Plan limits**: statements of the suite that exceed the paid plan's per-statement WAL or CPU limit, or its connection limit.
6. **One DDL at a time per database**: the front gives a database one DDL connection at a time, so tests that run DDL from two
   sessions of the same database at once wait for the DDL lane and are cancelled.

`suite/declared.txt` lists whole tests, `suite/declared-hunks.txt` lists differences inside tests, `suite/compare.sh <stock dir>
<core dir>` recomputes the comparison from the published `regress.tsv` / `isolation.tsv` / `*.diffs`.

## Reproducing

### Prerequisites

- A Tier `M` cluster as above, dedicated to the run, with root access over ssh to the Primary (and to the Standby for memory
  readings and the catch-up check). The node exposes its admin socket at `/run/dleam/admin.sock`, its control socket at
  `/run/dleam/ctl.sock`, its sweep statistics at `/run/dleam/sweep-stats.txt`, and the cost-view SQL the service installs in
  every database at `/opt/dleam-infra/cost/tenant-cost.sql` (with `/opt/dleam-infra/du.env`).
- Two Linux VMs in the same region (VM-Probe, VM-Load) with `postgresql-client-19`, `libpq-dev`, `make`, a C compiler and
  python3. Clone this repository at the same path on both and on the Primary, and run `make` (builds `bin/probe` and
  `bin/qprobe`). `make test` runs the unit tests.
- For the Edge column: a Cloudflare account to deploy `edge/worker.js` (see `edge/`).

### Environment

Endpoints and secrets are passed only through the environment and two git-ignored files (mode 0600, TAB separated
`host port dbname user password [sql_url]`): `targets.tsv` holds the owner role of each database (data connections; the optional
6th column is the HTTPS `/sql` URL used by `edge/run.sh`), `targets-ddl.tsv` holds the DDL role `dleam_ddl_<db>`. The front runs
DDL only on sessions of the DDL role, so `provision/pgbench-init.sh` loads the schema through it; the DDL role is a member of the
owner and runs as the owner, so the tables belong to the owner. Both files are written by `provision/seed-cluster.sh`.

| Variable | Meaning |
|---|---|
| `BENCH_TARGETS` | path of `targets.tsv` (written by `provision/seed-cluster.sh`) |
| `BENCH_DDL_TARGETS` | path of the DDL-role file (default `targets-ddl.tsv` next to `targets.tsv`) |
| `BENCH_OUT` | results directory, e.g. `results/2027-01-01-<bundle>` |
| `BENCH_P_SSH`, `BENCH_B_SSH` | ssh destinations of the Primary and the Standby (empty = this machine) |
| `BENCH_P_SUDO` | how the node part of the seed runs as root (default `sudo -n`) |
| `BENCH_ROUTE_URL`, `BENCH_ROUTE_KEY_FILE`, `BENCH_ROUTE_CLUSTER`, `BENCH_PG_DOMAIN` | routing table endpoint, a file with its bearer key, the owner cluster name, and the client domain (host = `<tenant id>.<domain>`, e.g. `tyo.pg.dleam.io`) |
| `BENCH_EDGE_ZONE` | optional: HTTPS zone of the edge; seed writes `https://<tenant id>.<zone>/sql` into the 6th column (the HTTPS host is not derived from the TCP host) |
| `BENCH_SSLROOTCERT` | CA file for `verify-full` (`system` for the OS store) |
| `BENCH_HOSTADDR` | fixed address that skips DNS (`127.0.0.1` for the loopback column) |
| `BENCH_LOADER` | ssh destination of VM-Load, used by the ISOLATION runners on VM-Probe |
| `BENCH_P_CTL_SOCK`, `BENCH_B_CTL_SOCK` | the core's control socket on each node (default `/run/dleam/ctl.sock`); IDLE reads `role` on both to wait until the standby applied what the Primary flushed |
| `BENCH_B_READY_CMD` | optional: replaces that standby check with your own command (exit 0 = caught up) |
| `BENCH_IDLE_SETTLE_S` | IDLE: seconds to wait after the databases went to sleep before memory is read, at every point including 0 (default `300`) |
| `BENCH_NO_B` | `1` only for a setup without a standby (skips the standby memory readings and the catch-up check) |
| `BENCH_STATS_CMD`, `BENCH_SWEEP_STATS` | optional: a command that prints the whole sweep statistics file, read for the asleep check (default: the file `BENCH_SWEEP_STATS`, `/run/dleam/sweep-stats.txt`, on the Primary in one ssh call) |
| `BENCH_ISO_LEVELS` | ISOLATION: the numbers of loaded neighbour databases, one level after the other (default `2 150 300 599`); the largest may be at most the databases of targets besides `q` |
| `BENCH_PAIRS`, `BENCH_SEG_B_S`, `BENCH_SEG_N_S`, `BENCH_WARM_S` | ISOLATION, per level: pairs of `B` and `N` (3), length of `B` (300 s), length of `N` after its start-up (600 s), the unmeasured start-up (30 s) |
| `BENCH_RATE` | ISOLATION: queries per second of the observed database, a fraction is fine (default `0.5` = one every 2 seconds; BASELINE and `ramp.sh` keep 50) |
| `BENCH_Q_MODE` | ISOLATION: the question of the observed database, `list` (default; makes its tables first), `read` or `write` |
| `BENCH_LOAD_RATE` | optional: transactions per second of each ISOLATION neighbour client (`pgbench -R`); empty (default) = full speed |
| `BENCH_B_LAG_CMD` | optional: standby lag reading, sampled every 5 s during ISOLATION |
| `BENCH_COST_SQL`, `BENCH_DU_ENV` | the node's cost-view SQL and its values (default `/opt/dleam-infra/cost/tenant-cost.sql`, `/opt/dleam-infra/du.env`) |
| `BENCH_BUNDLE`, `BENCH_BUNDLE_DIGEST`, `BENCH_WBXCORE_PATH`, `BENCH_GUEST_PATH`, `BENCH_REGION`, `BENCH_P_TYPE`, `BENCH_B_TYPE`, `BENCH_W_TYPE` | copied into `header.json` |

Every runner documents its optional sizes (seconds, rounds, rates) in its header comment; the defaults are the protocol above.

### Steps

The routing table sits behind Cloudflare, which answers a request with the default Python `User-Agent` with HTTP 403 (error code 1010), so the runners' HTTP requests (route registration in `seed-cluster.sh`, the calls to the Worker in `edge/run.sh`) carry `User-Agent: dleam-bench/<version>` (`BENCH_VERSION` in `lib/common.sh`); the Worker's own requests to `/sql` carry only the driver's headers (see Edge).

On VM-Probe unless noted:

```sh
# Step 2: databases, roles, plan, route registration, targets.tsv (about 3 minutes; safe to run again)
provision/seed-cluster.sh 600
meta/header.sh

# Step 3-1: IDLE FOOTPRINT and the data load (about 34 minutes, 5 minutes of settle time at each of the 4 points). Before every reading the standby must have applied all WAL the
# Primary flushed: by default it is read from the core's control socket on both nodes (as root over BENCH_P_SSH / BENCH_B_SSH)
BENCH_P_SSH=root@primary BENCH_B_SSH=root@standby idle/run.sh
# the same with your own check (exit 0 = caught up), for example:
#   BENCH_B_READY_CMD='ssh root@standby /usr/local/bin/standby-caught-up' idle/run.sh

# Step 3-2: COLD START
BENCH_COLD_PLACE=loopback BENCH_HOSTADDR=127.0.0.1 cold/run.sh   # on the Primary, same repository path and targets.tsv
BENCH_COLD_PLACE=vm cold/run.sh
EDGE_MODES=cold edge/run.sh                                       # Edge column (see edge/)

# Step 3-3: BASELINE
baseline/run.sh
EDGE_MODES="read write" edge/run.sh

# Step 3-4: ISOLATION P99 (4 levels x 3 pairs x (300 + 600 + 30 s), about 3 hours 10 minutes)
isolation/run.sh
# optional, recorded only (replaced by the levels above): isolation/ramp.sh

# Step 4: summary (copy the suite outputs of the same bundle to $BENCH_OUT/suite.json and $BENCH_OUT/suite/ first)
python3 summarize/summarize.py "$BENCH_OUT"
```

`summarize.py` writes `summary.json` and `summary.md`: the numbers, n, errors, what each metric measures (`method`) and what
is missing (`gaps`). A missing input leaves its column empty rather than stopping the summary.

### Before publishing

`summary.json` and `summary.md` are the public files of a run. `summarize.py <run> --verdicts <file>` also writes an in-house
file (JSON) for the people who run the benchmark; it is not part of the results. Keep it outside `results/` (the public tree):
`summarize.py` refuses a path inside the run directory or under any directory named `results`, and `make test` (PublicTree)
fails when a file under `results/` carries such content.

## Edge (HTTPS `/sql`)

`edge/` measures the path a Cloudflare Workers user takes: Worker -> edge Worker -> Tunnel -> front -> core. It is one stateless Worker (`edge/worker.js`, no Durable Object, R2 or KV) plus a runner.

1. Deploy the Worker to your own Cloudflare account: `cd edge && npx wrangler@4.121.0 secret put BENCH_TOKEN && npx wrangler@4.121.0 deploy` (the wrangler version is pinned here and in the `Makefile`, `WRANGLER_VERSION`; there is no `package.json`). `wrangler.toml` has no account, route or name of ours. The read and write calls make 1,000 subrequests in one invocation, which needs the Workers Paid plan (the Free plan allows 50).
2. Run `EDGE_URL=https://<your-worker>.workers.dev/bench BENCH_TOKEN=... BENCH_TARGETS=targets.tsv BENCH_OUT=results/<run> BENCH_STATS_CMD=... edge/run.sh`. `targets.tsv` is the same file the other tools read (`host port db user password`, optional 6th column = full `/sql` URL; otherwise `EDGE_URL_TEMPLATE`, default `https://{host}/sql`). Use the 6th column when the HTTPS host differs from the TCP host.
3. Output: `$BENCH_OUT/edge/cold.csv`, `read.csv`, `write.csv`, one row per sample, plus the raw Worker replies (`raw-*.json`). The `colo` column is the Cloudflare data center that ran the Worker; check it is the one you intend (for example NRT).

What is measured: COLD = 4 calls x 50 distinct databases = 200 `SELECT 1`, each from a database confirmed asleep (its `tenant` line in the sweep statistics, checked before every call). BASELINE = 200 discarded warm-up queries, then 1,000 PK reads (`SELECT abalance FROM pgbench_accounts WHERE aid = $1`) and 1,000 synchronous writes (`UPDATE ... SET abalance = abalance + 1 WHERE aid = $1`) against one database, strictly one at a time (concurrency 1). Each request carries the headers the `@neondatabase/serverless` driver sends over HTTP (`Neon-Connection-String`, `Neon-Raw-Text-Output: true`, `Neon-Array-Mode: true`). Each sample is the time around `fetch()` until the whole response body is read. The Workers clock only advances on I/O and has about 1 ms resolution, so differences below 1 ms are not resolved. The Worker is called from where you run `run.sh`; it runs in the data center nearest to you.

Tests: `make edge-test` (`test/edge-box.sh`) on a throwaway Linux machine (Node >= 22). It installs the pinned wrangler outside the repository, runs the Worker in a local workerd against a fake `/sql` server (`test/edge-run.mjs`) and checks that 13 deliberately broken variants fail (`test/edge-break.sh`). Nothing is deployed and nothing talks to Cloudflare. A failed warm-up query stops `edge/run.sh` with a non-zero exit before any timed sample.

## Layout

| Path | Contents |
|---|---|
| `lib/bench.h`, `lib/common.sh` | libpq helpers (DNS outside the timed span, `verify-full`, SCRAM); shell helpers (`.pgpass`, sweep-counter wait, ssh) |
| `meta/header.sh` | `header.json`: bundle, digests, kernels, libpq and pgbench versions, tools commit |
| `provision/` | `seed-cluster.sh` (600 databases, roles, plan, routes), `make-targets.sh` (names and passwords), `pgbench-init.sh` (range, 16 parallel) |
| `idle/` | `mem.sh` (PSS and host memory readings), `run.sh` (Step 3-1) |
| `cold/` | `probe.c` (new connection + `SELECT 1`, warm control), `run.sh` |
| `baseline/` | `run.sh` (warm PK read and sync write) |
| `isolation/` | `qprobe.c` + `qlist.h` (open-loop probe, `-m list|read|write`, fractional `-r`, `lag_us`), `list-setup.sh` + `list-setup.sql` (the tables of the list question), `load.sh` (up to 599 pgbench clients, 32 every 100 ms), `hostsample.sh`, `run.sh` (the levels), `ramp.sh` (kept, recorded only) |
| `edge/` | stateless Cloudflare Worker for HTTPS `/sql` and its runner |
| `suite/` | declarations, `compare.sh`, `hunks.py`, PostgreSQL notice |
| `summarize/` | `summarize.py`, `pgbench_agg.py` |
| `test/` | unit tests (`make test`), edge Worker tests (`make edge-test`: `edge-box.sh`, `edge-run.mjs`, `edge-break.sh`), end-to-end functional check on one machine (`e2e-core.sh`, with the test TLS endpoint `tlsfront.py`) |
| `results/` | one directory per published run |
