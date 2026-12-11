/* Cases of isolation/qsample.h with a clock that only moves when something takes time (no libpq, no sleep, no real connection).
 * One line per case: name lat_us lag_us status reconnect */
#include "../isolation/qsample.h"
#include <stdio.h>

typedef struct { int64_t t, reopen_us, query_us; int alive, reopen_rc, query_rc, reopens, queries; } fake_t;
static int64_t f_now(void *x) { return ((fake_t *)x)->t; }
static int f_alive(void *x) { return ((fake_t *)x)->alive; }
static int f_reopen(void *x) { fake_t *f = x; f->reopens++; f->t += f->reopen_us; return f->reopen_rc; }
static int f_query(void *x) { fake_t *f = x; f->queries++; f->t += f->query_us; return f->query_rc; }

static void run(const char *name, fake_t f, int64_t sched) {
  qsample_ops ops = {f_now, f_alive, f_reopen, f_query, &f};
  qsample_t r = qsample_run(&ops, sched);
  printf("%s %lld %lld %d %d reopens=%d queries=%d\n", name, (long long)r.lat_us, (long long)r.lag_us, r.status, r.reconnect, f.reopens, f.queries);
}

int main(void) {
  /* clock at 10,000,000 us; the sample was due at 9,999,000 (sent 1,000 late); a query takes 2,000 us; a reconnect takes 3,000,000 us */
  run("live",         (fake_t){10000000, 3000000, 2000, 1, 0, 0, 0, 0}, 9999000);
  run("reconnect_ok", (fake_t){10000000, 3000000, 2000, 0, 0, 0, 0, 0}, 9999000);
  run("reconnect_failed", (fake_t){10000000, 3000000, 2000, 0, 1, 0, 0, 0}, 9999000);
  run("reconnect_then_wrong", (fake_t){10000000, 3000000, 2000, 0, 0, 1, 0, 0}, 9999000);
  run("live_wrong",   (fake_t){10000000, 3000000, 2000, 1, 0, 1, 0, 0}, 9999000);
  return 0;
}
