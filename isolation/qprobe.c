/* Open-loop probe on one warm connection (ISOLATION and BASELINE).
 * Keeps one TLS connection to one database (SCRAM once) and sends RATE queries per second on a fixed schedule.
 *   -m list : a page of a list screen (the default): 100 rows of bench_items of one category, newest first, joined to bench_customers
 *             (isolation/qlist.h has the statement, isolation/list-setup.sql the tables); category is uniform in [0, 99]; right when 100 rows return
 *   -m read : SELECT abalance FROM pgbench_accounts WHERE aid = $1                  (one row back)
 *   -m write: UPDATE pgbench_accounts SET abalance = abalance + 1 WHERE aid = $1    (until the COMMIT reply of the autocommit statement)
 * aid is uniform random in [1, -a]. The timed span is from sending the query to receiving its result.
 *   usage: qprobe -t targets.tsv -i <line, 0-based> -o out.csv -d <seconds> [-m list|read|write] [-r 0.5] [-w <warmup queries>] [-a 100000] [-s seed]
 *          qprobe -S -r <rate> -d <seconds>      print the schedule (seq,sched_ms, one line per query) and exit; no connection, no file
 *          qprobe -Q [-m read|write|list]        print the statement of that mode and exit
 * RATE is queries per second and may be a fraction: -r 0.5 is one query every 2 seconds. The number of queries is round(seconds x RATE), at least 1.
 * Open loop: query k is due at t0 + k / RATE. If the previous query ran past that time, the query is sent as soon as possible and
 * the delay from its due time is kept in lag_us (it is not hidden and not removed from the latency).
 * Warmup (-w N) runs N queries back to back before t0; they are not written.
 * A dropped connection is reopened inside the timed span of the sample that found it dropped: lat_us runs from the moment the sample was sent
 * (the due time plus lag_us) and so includes the time of the reconnect, and the sample is marked reconnect = 1 (status 0 when the query then
 * returned the expected result). If the connection cannot be reopened the sample has status 3 and reconnect = 1 (isolation/qsample.h).
 *   CSV: seq,sched_ms,lat_us,lag_us,status,err,wall_ms,reconnect     status 0 = the query returned the expected result; reconnect 0|1
 *   sched_ms is the due time from t0; the query was actually sent at sched_ms + lag_us / 1000 (what the summary counts by).
 *   wall_ms is the due time as milliseconds since the Unix epoch (t0 on the wall clock), so a probe can be lined up with a load window. */
#include "../lib/bench.h"
#include "qlist.h"
#include "qsample.h"
#include <math.h>
#include <unistd.h>

static const char *SQL_READ = "SELECT abalance FROM pgbench_accounts WHERE aid = $1";
static const char *SQL_WRITE = "UPDATE pgbench_accounts SET abalance = abalance + 1 WHERE aid = $1";

static PGconn *open_prepared(const target_t *t, const char *addr, const char *sql, char *e, size_t en) {
  PGconn *c = open_conn(t, addr);
  if (PQstatus(c) != CONNECTION_OK) { err1(PQerrorMessage(c), e, en); return c; }
  PGresult *r = PQprepare(c, "q", sql, 1, NULL);
  if (PQresultStatus(r) != PGRES_COMMAND_OK) err1(PQerrorMessage(c), e, en);
  PQclear(r); return c;
}

enum { M_READ, M_WRITE, M_LIST };

/* the parameter of one query: aid for read and write, the category for list */
static long pick(int mode, long amax) {
  if (mode == M_LIST) return (long)((double)rand() / ((double)RAND_MAX + 1.0) * QPROBE_LIST_CATEGORIES);
  return 1 + (long)(((double)rand() / RAND_MAX) * (amax - 1));
}

/* one query: 0 ok, 1 wrong result */
static int one(PGconn *c, int mode, long arg, char *e, size_t en) {
  char v[24]; snprintf(v, sizeof v, "%ld", arg); const char *pv[1] = {v};
  PGresult *r = PQexecPrepared(c, "q", 1, pv, NULL, NULL, 0); int st = 0;
  if (mode == M_WRITE) { if (PQresultStatus(r) != PGRES_COMMAND_OK || strcmp(PQcmdTuples(r), "1")) st = 1; }
  else if (mode == M_LIST) { if (PQresultStatus(r) != PGRES_TUPLES_OK || !list_rows_ok(PQntuples(r))) st = 1; }
  else if (PQresultStatus(r) != PGRES_TUPLES_OK || PQntuples(r) != 1) st = 1;
  if (st) err1(PQresultStatus(r) == PGRES_TUPLES_OK ? "wrong number of rows" : PQerrorMessage(c), e, en);
  PQclear(r); return st;
}

/* the connection of one sample, behind the callbacks of qsample.h */
typedef struct { const target_t *t; const char *addr, *sql; int mode; long arg; PGconn *c; char *e; size_t en; } probe_t;
static int64_t p_now(void *x) { (void)x; return now_us(); }
static int p_alive(void *x) { return PQstatus(((probe_t *)x)->c) == CONNECTION_OK; }
static int p_reopen(void *x) {
  probe_t *p = x; PQfinish(p->c); p->c = open_prepared(p->t, p->addr, p->sql, p->e, p->en);
  return PQstatus(p->c) != CONNECTION_OK || p->e[0];
}
static int p_query(void *x) { probe_t *p = x; return one(p->c, p->mode, p->arg, p->e, p->en); }

int main(int argc, char **argv) {
  const char *tf = NULL, *of = NULL, *mode = "list"; int idx = 0, secs = 0, warm = 0, opt, sched_only = 0, stmt_only = 0; double rate = 0.5; long amax = 100000; unsigned seed = 7;
  while ((opt = getopt(argc, argv, "t:i:o:d:r:a:s:m:w:SQ")) != -1) switch (opt) {
    case 't': tf = optarg; break; case 'i': idx = atoi(optarg); break; case 'o': of = optarg; break; case 'd': secs = atoi(optarg); break;
    case 'r': { char *end = NULL; rate = strtod(optarg, &end); if (end == optarg || *end) rate = 0; break; } case 'a': amax = atol(optarg); break; case 's': seed = (unsigned)atoi(optarg); break;
    case 'm': mode = optarg; break; case 'w': warm = atoi(optarg); break; case 'S': sched_only = 1; break; case 'Q': stmt_only = 1; break; default: return 2; }
  int md = !strcmp(mode, "write") ? M_WRITE : !strcmp(mode, "list") ? M_LIST : M_READ;
  if (strcmp(mode, "read") && strcmp(mode, "write") && strcmp(mode, "list")) { fprintf(stderr, "qprobe: -m is read, write or list, got '%s'\n", mode); return 2; }
  const char *sql = md == M_WRITE ? SQL_WRITE : md == M_LIST ? QPROBE_LIST_SQL : SQL_READ;
  if (stmt_only) { printf("%s\n", sql); return 0; }
  if ((!sched_only && (!tf || !of)) || secs <= 0 || !(rate > 0) || rate > 1e6 || amax < 1) {
    fprintf(stderr, "usage: qprobe -t targets.tsv -i idx -o out.csv -d secs [-m list|read|write] [-r 0.5 (may be a fraction)] [-w warmup] [-a 100000] [-s seed]\n"
                    "       qprobe -S -r rate -d secs   (print the schedule only)     qprobe -Q [-m mode]   (print the statement only)\n"); return 2; }
  int64_t step = (int64_t)llround(1e6 / rate), total = (int64_t)llround((double)secs * rate); if (total < 1) total = 1;
  if (sched_only) { for (int64_t k = 0; k < total; k++) printf("%lld,%lld\n", (long long)k, (long long)(k * step / 1000)); return 0; }
  target_t *T = NULL; int n = read_targets(tf, &T); if (idx < 0 || idx >= n) { fprintf(stderr, "line index out of range\n"); return 2; }
  char addr[64]; if (resolve(T[idx].host, T[idx].port, addr, sizeof addr) < 0) { fprintf(stderr, "resolve failed\n"); return 2; }
  FILE *o = fopen(of, "w"); if (!o) { perror(of); return 2; }
  fprintf(o, "seq,sched_ms,lat_us,lag_us,status,err,wall_ms,reconnect\n"); srand(seed);
  char e0[200] = ""; PGconn *c = open_prepared(&T[idx], addr, sql, e0, sizeof e0);
  if (PQstatus(c) != CONNECTION_OK || e0[0]) { fprintf(stderr, "connect/prepare: %s\n", e0); return 2; }
  for (int k = 0; k < warm; k++) { char e[200] = ""; one(c, md, pick(md, amax), e, sizeof e); }
  int64_t t0 = now_us(), w0 = wall_us(); long errs = 0;
  for (int64_t k = 0; k < total; k++) {
    int64_t sched = t0 + k * step, d = sched - now_us(); if (d > 0) usleep((useconds_t)d);
    long aid = pick(md, amax); char e[200] = "";
    probe_t pr = {&T[idx], addr, sql, md, aid, c, e, sizeof e};
    qsample_ops ops = {p_now, p_alive, p_reopen, p_query, &pr};
    qsample_t sm = qsample_run(&ops, sched); c = pr.c; int st = sm.status; if (st) errs++;
    fprintf(o, "%lld,%lld,%lld,%lld,%d,%s,%lld,%d\n", (long long)k, (long long)((sched - t0) / 1000), (long long)sm.lat_us, (long long)sm.lag_us, st, e,
            (long long)((w0 + (sched - t0)) / 1000), sm.reconnect);
  }
  PQfinish(c); fclose(o); fprintf(stderr, "qprobe mode=%s n=%lld errs=%ld\n", mode, (long long)total, errs); return errs ? 1 : 0;
}
