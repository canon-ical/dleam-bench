/* COLD START probe. One new connection per database through the public endpoint (TLS verify-full, SCRAM), then SELECT 1.
 *   Timed span = TCP connect start -> TLS -> startup -> SCRAM -> the SELECT 1 row. Name resolution (DNS) is outside the span
 *   and recorded in its own column.
 *   usage: probe -t targets.tsv -o out.csv [-r <round>] [-s <seed>] [-c <control seconds>] [-n <max databases>]
 *     Every sample is one CSV line (summarize computes nearest-rank percentiles over all samples).
 *     -c SEC: warm control. SEC seconds after each cold sample, the same database is connected again (kind=warm), interleaved
 *             with the cold samples of the round; a warm sample that falls due runs before the next cold sample.
 *   CSV: round,kind,seq,db,addr,dns_us,total_us,status,err    (status 0 = SELECT 1 returned 1)
 *   Order: a seeded shuffle. One connection at a time, never in parallel. */
#include "../lib/bench.h"
#include <unistd.h>

static void shuffle(int *a, int n, unsigned seed) { srand(seed); for (int i = n - 1; i > 0; i--) { int j = rand() % (i + 1); int t = a[i]; a[i] = a[j]; a[j] = t; } }

static int one(FILE *o, const char *round, const char *kind, int seq, const target_t *t) {
  char addr[64] = "", e[200] = ""; int64_t dns = resolve(t->host, t->port, addr, sizeof addr);
  if (dns < 0) { fprintf(o, "%s,%s,%d,%s,,,,dns,resolve failed\n", round, kind, seq, t->db); fflush(o); return 1; }
  int64_t t0 = now_us(); PGconn *c = open_conn(t, addr); int st = 0;
  if (PQstatus(c) != CONNECTION_OK) { st = 1; err1(PQerrorMessage(c), e, sizeof e); }
  else { PGresult *r = PQexec(c, "SELECT 1");
    if (PQresultStatus(r) != PGRES_TUPLES_OK || PQntuples(r) != 1 || strcmp(PQgetvalue(r, 0, 0), "1")) { st = 2; err1(PQerrorMessage(c), e, sizeof e); }
    PQclear(r); }
  int64_t t1 = now_us();
  fprintf(o, "%s,%s,%d,%s,%s,%lld,%lld,%d,%s\n", round, kind, seq, t->db, addr, (long long)dns, (long long)(t1 - t0), st, e);
  fflush(o); PQfinish(c); return st;
}

int main(int argc, char **argv) {
  const char *tf = NULL, *of = NULL, *round = "1"; unsigned seed = 1; int ctl = 0, maxn = 0, opt;
  while ((opt = getopt(argc, argv, "t:o:r:s:c:n:")) != -1) switch (opt) {
    case 't': tf = optarg; break; case 'o': of = optarg; break; case 'r': round = optarg; break;
    case 's': seed = (unsigned)atoi(optarg); break; case 'c': ctl = atoi(optarg); break; case 'n': maxn = atoi(optarg); break;
    default: return 2; }
  if (!tf || !of) { fprintf(stderr, "usage: probe -t targets.tsv -o out.csv [-r round] [-s seed] [-c control_s] [-n max]\n"); return 2; }
  target_t *T; int n = read_targets(tf, &T); if (n <= 0) return 2; if (maxn && maxn < n) n = maxn;
  int *ord = malloc(sizeof(int) * n); for (int i = 0; i < n; i++) ord[i] = i; shuffle(ord, n, seed);
  FILE *o = fopen(of, "a"); if (!o) { perror(of); return 2; }
  if (ftell(o) == 0) fprintf(o, "round,kind,seq,db,addr,dns_us,total_us,status,err\n");
  int64_t *due = malloc(sizeof(int64_t) * n); int bad = 0, w = 0;   /* w = next warm sample */
  for (int i = 0; i < n; i++) {
    while (ctl > 0 && w < i && now_us() >= due[w]) { bad += one(o, round, "warm", w, &T[ord[w]]); w++; }
    due[i] = now_us() + (int64_t)ctl * 1000000;
    bad += one(o, round, "cold", i, &T[ord[i]]);
  }
  while (ctl > 0 && w < n) { int64_t d = due[w] - now_us(); if (d > 0) usleep((useconds_t)d); bad += one(o, round, "warm", w, &T[ord[w]]); w++; }
  fclose(o); fprintf(stderr, "probe round=%s n=%d bad=%d\n", round, n, bad); return bad ? 1 : 0;
}
