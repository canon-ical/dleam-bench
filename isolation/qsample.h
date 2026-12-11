/* One sample of qprobe, with its clock and its connection handed in, so the way a sample is timed can be tested without libpq.
 * A sample is timed from the moment it is sent (s): a connection that was found dropped is reopened INSIDE that span, so the time of the
 * reconnect is part of lat_us. reconnect = 1 marks such a sample. status 3 = the connection could not be reopened (the query is not sent). */
#ifndef QSAMPLE_H
#define QSAMPLE_H
#include <stdint.h>
typedef struct {
  int64_t (*now)(void *ctx);   /* a monotonic clock, microseconds */
  int (*alive)(void *ctx);     /* 1 when the connection can be used */
  int (*reopen)(void *ctx);    /* close and open again (and prepare); 0 = ok */
  int (*query)(void *ctx);     /* the query; 0 = the expected result, 1 = wrong */
  void *ctx;
} qsample_ops;
typedef struct { int64_t lat_us, lag_us; int status, reconnect; } qsample_t;
static inline qsample_t qsample_run(const qsample_ops *op, int64_t sched) {
  qsample_t r = {0, 0, 0, 0}; int64_t s = op->now(op->ctx);
  r.lag_us = s - sched;
  if (!op->alive(op->ctx)) {
    r.reconnect = 1;
    int failed = op->reopen(op->ctx);
    if (failed) r.status = 3;
  }
  if (!r.status) r.status = op->query(op->ctx);
  r.lat_us = op->now(op->ctx) - s;
  return r;
}
#endif
