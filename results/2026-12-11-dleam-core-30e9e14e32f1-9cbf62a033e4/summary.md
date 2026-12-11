# Dleam benchmark summary

Bundle `dleam-core-30e9e14e32f1-9cbf62a033e4`, region `tyo`, measured 2026-12-11T05:28:56Z, tools commit `ef9a2d7`.

## Landing page metrics

| Metric | Value | What is measured |
|---|---|---|
| COLD START | 23 ms | p50 of the Primary loopback column: TCP connect + TLS + SCRAM + SELECT 1 to a database asleep, DNS excluded; the VM and Edge columns are measured the same way and reported alongside |
| IDLE FOOTPRINT | ~0 KB / DB | least-squares slope of the core's (wbxcore) PSS (Pss_Anon + Pss_Shmem) over the N > 0 points (150/300/600), per database, on the Primary, read after the databases went to sleep and a settle time passed (BENCH_IDLE_SETTLE_S, 300 s by default); the front (beam.smp) keeps its client connections open and lives on another lifecycle than the databases, so its PSS is reported apart (slope and median per point), not counted; the Standby's slope and host MemTotal - MemAvailable are reported alongside; Primary core PSS slope -2.084 +/- 6.515 KB / DB, the +/- being the spread of the slope that the reads at each point allow (half the distance between the lowest and the highest slope); ~0 when the slope is no larger than that spread: not told apart from 0 |
| ISOLATION P99 | 2.2 x BASE | per level (n busy neighbour databases): the p99 of the NOISY samples (probe queries sent while every neighbour's load ran) against that level's BASE p99 (neighbours idle) and against the BASE p99 of all levels together. The largest level (599 neighbours and q, 600 databases on one host) is measured at the capacity limit of one host: in production the databases are rebalanced continuously across clusters by disk usage and CPU usage, with synchronous replication, so a host never runs like this; it is the Noise of a whole host at its maximum load. The neighbours' own errors under that load (refused or failed connections, aborted clients, failed transactions) are counted per segment and reported by kind alongside the latencies; they do not remove a segment; q's own errors do, and so does a load that was not launched as asked (not the level it names); the value is the highest level's (L599) NOISY p99 / the BASE p99 of all levels together |
| PG 19 SUITE | 100 % ※ | pg_regress regression and isolation schedules of PostgreSQL 19 against the bundle; 241 of 243 regression tests and 139 of 139 isolation tests ok; ※ marks intentionally unsupported features (suite/declared.txt, suite/declared-hunks.txt) |

Gaps in the data (not counted, or n too small):

- ISOLATION P99: L599: seg-3-N: not counted, 1 q errors

## Baseline query latency (ms, warm connection)

| Route | Query | n | p50 | p95 | p99 | errors |
|---|---|---|---|---|---|---|
| Same-region VM, TCP TLS :5432 | PK point read | 3000 | 4.000 | 5.385 | 10.294 | 0 |
| Same-region VM, TCP TLS :5432 | Sync write COMMIT | 3000 | 8.766 | 12.192 | 22.707 | 0 |
| Cloudflare Worker, HTTPS /sql | PK point read | 1000 | 21.000 | 27.000 | 33.000 | 0 |
| Cloudflare Worker, HTTPS /sql | Sync write COMMIT | 1000 | 24.000 | 30.000 | 35.000 | 0 |

## COLD START (ms, TCP connect + TLS + SCRAM + SELECT 1; DNS excluded)

| Column | n | min | p50 | p95 | p99 | max | errors | warm control p50 |
|---|---|---|---|---|---|---|---|---|
| Primary loopback | 1800 | 16.823 | 22.532 | 48.013 | 67.313 | 158.222 | 0 | 15.697 |
| Same-region VM, TCP | 600 | 28.116 | 34.147 | 44.923 | 65.952 | 319.371 | 0 |  |
| Cloudflare Worker, HTTPS /sql | 200 | 52.000 | 80.000 | 131.000 | 228.000 | 424.000 | 0 |  |

## IDLE FOOTPRINT

Read after the databases went to sleep and a settle time passed. Counted: the core (wbxcore) PSS. The front (beam.smp) keeps its client connections open and lives on another lifecycle than the databases: its PSS is reported apart below, not counted.

| Node | Core PSS slope (KB / DB) | +/- from the reads (KB / DB) | Core PSS intercept (MB) | Host used slope (KB / DB) | Host used intercept (MB) |
|---|---|---|---|---|---|
| Standby | -0.299 | 0.014 | 148.525 | -13.983 | 793.771 |
| Primary | -2.084 | 6.515 | 81.055 | 6.891 | 997.160 |

Front (beam.smp) PSS, apart:

| Node | Front PSS slope (KB / DB) | Median at N=0 (MB) | Median at N=150 (MB) | Median at N=300 (MB) | Median at N=600 (MB) |
|---|---|---|---|---|---|
| Standby | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| Primary | 28.720 | 83.164 | 83.184 | 89.598 | 96.246 |

## ISOLATION P99: the observed database q against N busy neighbours (ms)

Each level: the NOISY samples (queries sent while every neighbour of the level ran) against that level's BASE (neighbours idle) and against the BASE of all levels together.

| Neighbours | NOISY n | p50 | p95 | p99 | BASE (level) n | p50 | p95 | p99 | p99 NOISY / BASE (level) | p99 NOISY / BASE (all levels) |
|---|---|---|---|---|---|---|---|---|---|---|
| 2 | 900 | 8.774 | 18.171 | 26.371 | 450 | 8.208 | 22.292 | 51.242 | 0.515 | 0.217 |
| 150 | 900 | 19.215 | 94.955 | 257.315 | 450 | 11.422 | 59.586 | 242.688 | 1.060 | 2.120 |
| 599 | 900 | 19.008 | 79.803 | 257.795 | 600 | 8.420 | 31.048 | 79.043 | 3.261 | 2.124 |
| BASE, all levels | | | | | 1500 | 8.872 | 31.998 | 121.374 | | |

### The load, the probe and the Primary

| Neighbours | neighbours' total tx/s | Primary CPU mean % (NOISY) | Primary CPU mean % (BASE) | q errors | q reconnects (NOISY / BASE) | neighbours' failed tx | neighbours not reported | neighbours' error lines (connection / aborted / other) | probe behind | load launch |
|---|---|---|---|---|---|---|---|---|---|---|
| 2 | 63.643 | 36.100 | 16.700 | 0 | 0 / 0 | 0 | 0 | 0 / 0 / 0 | no | ok |
| 150 | 158.511 | 91.000 | 43.700 | 0 | 0 / 0 | 0 | 53 | 111 / 5 / 0 | no | ok |
| 599 | 158.547 | 90.400 | 24.800 | 1 | 0 / 0 | 0 | 1522 | 3337 / 293 / 0 | no | ok |

### Segments

The neighbours' columns count the Noise side's own errors (a host at its limit refuses or drops some of them); the q columns (errors, reconnects) are the observed database's.

| Neighbours | Segment | n | p50 | p95 | p99 | errors | reconnects | lag p99 | sent / due | after load n | after load p50 | Primary CPU mean % | client CPU max % | background tx | neighbours reported / started | neighbours' error lines (connection / aborted / other) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2 | 1-B | 150 | 8.686 | 31.104 | 66.241 | 0 | 0 | 0.093 | 150 / 150 |  |  | 33.700 | 3.500 |  |  |  |
| 2 | 1-N | 300 | 9.124 | 15.925 | 25.249 | 0 | 0 | 0.080 | 300 / 300 | 0 |  | 35.600 | 3.600 | 42090 | 2 / 2 | 0 / 0 / 0 |
| 2 | 2-B | 150 | 6.973 | 10.903 | 38.422 | 0 | 0 | 0.087 | 150 / 150 |  |  | 8.100 | 3.500 |  |  |  |
| 2 | 2-N | 300 | 7.498 | 14.089 | 23.377 | 0 | 0 | 0.080 | 300 / 300 | 0 |  | 36.800 | 3.600 | 42481 | 2 / 2 | 0 / 0 / 0 |
| 2 | 3-B | 150 | 8.431 | 12.636 | 23.524 | 0 | 0 | 0.088 | 150 / 150 |  |  | 8.200 | 3.600 |  |  |  |
| 2 | 3-N | 300 | 8.806 | 19.571 | 28.272 | 0 | 0 | 0.088 | 300 / 300 | 0 |  | 35.800 | 3.900 | 42014 | 2 / 2 | 0 / 0 / 0 |
| 150 | 1-B | 150 | 12.253 | 151.540 | 436.853 | 0 | 0 | 0.094 | 150 / 150 |  |  | 37.900 | 1.700 |  |  |  |
| 150 | 1-N | 300 | 19.661 | 118.167 | 318.284 | 0 | 0 | 0.094 | 300 / 300 | 0 |  | 92.300 | 3.600 | 109926 | 97 / 150 | 106 / 0 / 0 |
| 150 | 2-B | 150 | 11.101 | 26.784 | 68.694 | 0 | 0 | 0.088 | 150 / 150 |  |  | 47.000 | 3.500 |  |  |  |
| 150 | 2-N | 300 | 19.215 | 85.476 | 180.723 | 0 | 0 | 0.088 | 300 / 300 | 0 |  | 90.100 | 1.700 | 101624 | 150 / 150 | 0 / 0 / 0 |
| 150 | 3-B | 150 | 11.370 | 29.706 | 56.894 | 0 | 0 | 0.095 | 150 / 150 |  |  | 46.200 | 3.500 |  |  |  |
| 150 | 3-N | 300 | 18.969 | 87.147 | 273.023 | 0 | 0 | 0.094 | 300 / 300 | 0 |  | 90.500 | 1.700 | 103729 | 150 / 150 | 5 / 5 / 0 |
| 599 | 1-B | 150 | 7.117 | 21.901 | 67.729 | 0 | 0 | 0.081 | 150 / 150 |  |  | 24.100 | 3.400 |  |  |  |
| 599 | 1-N | 300 | 19.148 | 76.884 | 273.298 | 0 | 0 | 0.080 | 300 / 300 | 0 |  | 91.500 | 3.500 | 115024 | 154 / 599 | 964 / 74 / 0 |
| 599 | 2-B | 150 | 8.872 | 40.074 | 72.597 | 0 | 0 | 0.081 | 150 / 150 |  |  | 32.800 | 4.100 |  |  |  |
| 599 | 2-N | 300 | 19.036 | 72.713 | 257.795 | 0 | 0 | 0.089 | 300 / 300 | 0 |  | 89.900 | 36.200 | 99855 | 220 / 599 | 791 / 33 / 0 |
| 599 | 3-B | 150 | 9.368 | 38.553 | 176.248 | 0 | 0 | 0.084 | 150 / 150 |  |  | 33.600 | 3.500 |  |  |  |
| 599 | 3-N | 299 | 20.131 | 85.430 | 204.803 | 1 | 0 | 0.083 | 300 / 300 | 0 |  | 89.800 | 3.600 | 99375 | 221 / 599 | 796 / 40 / 0 |
| 599 | 4-B | 150 | 7.758 | 12.152 | 31.948 | 0 | 0 | 0.100 | 150 / 150 |  |  | 8.700 | 3.600 |  |  |  |
| 599 | 4-N | 300 | 18.978 | 79.803 | 162.589 | 0 | 0 | 0.089 | 300 / 300 | 0 |  | 89.800 | 3.600 | 100471 | 279 / 599 | 786 / 146 / 0 |
