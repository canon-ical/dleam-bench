/* Shared parts of cold/probe.c and isolation/qprobe.c.
 * targets.tsv: one database per line, TAB separated: host port dbname user password [edge_url]
 * ('#' lines and blank lines are skipped). Endpoints and passwords come from that file and the environment. */
#ifndef BENCH_H
#define BENCH_H
#include <libpq-fe.h>
#include <netdb.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <arpa/inet.h>

typedef struct { char host[256], port[16], db[128], user[128], pw[256]; } target_t;

static inline int64_t now_us(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (int64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000; }
static inline int64_t wall_us(void) { struct timespec t; clock_gettime(CLOCK_REALTIME, &t); return (int64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000; }

static int read_targets(const char *path, target_t **out) {
  FILE *f = fopen(path, "r"); if (!f) { perror(path); return -1; }
  int cap = 1024, n = 0; target_t *a = malloc(sizeof(target_t) * cap); char line[1024];
  while (fgets(line, sizeof line, f)) {
    if (line[0] == '#' || line[0] == '\n') continue;
    line[strcspn(line, "\r\n")] = 0;
    char *tok[5]; int k = 0; char *s = line;
    while (k < 5) { tok[k++] = s; char *t = strchr(s, '\t'); if (!t) break; *t = 0; s = t + 1; }
    if (k < 5) { fprintf(stderr, "targets: 5 columns (host port db user password) are required: %s\n", line); fclose(f); return -1; }
    if (n == cap) { cap *= 2; a = realloc(a, sizeof(target_t) * cap); }
    snprintf(a[n].host, 256, "%s", tok[0]); snprintf(a[n].port, 16, "%s", tok[1]); snprintf(a[n].db, 128, "%s", tok[2]);
    snprintf(a[n].user, 128, "%s", tok[3]); snprintf(a[n].pw, 256, "%s", tok[4]); n++;
  }
  fclose(f); *out = a; return n;
}

/* Resolve host. Returns the DNS time in us and writes the address string to addr; -1 on failure.
 * BENCH_HOSTADDR (e.g. 127.0.0.1 for the loopback column) skips DNS: the address is used as is and the DNS time is 0. */
static int64_t resolve(const char *host, const char *port, char *addr, size_t alen) {
  const char *fixed = getenv("BENCH_HOSTADDR");
  if (fixed && *fixed) { snprintf(addr, alen, "%s", fixed); return 0; }
  struct addrinfo hints = {0}, *res = NULL; hints.ai_socktype = SOCK_STREAM; hints.ai_family = AF_UNSPEC;
  int64_t t0 = now_us(); int rc = getaddrinfo(host, port, &hints, &res); int64_t d = now_us() - t0;
  if (rc || !res) return -1;
  void *p = res->ai_family == AF_INET ? (void *)&((struct sockaddr_in *)res->ai_addr)->sin_addr : (void *)&((struct sockaddr_in6 *)res->ai_addr)->sin6_addr;
  inet_ntop(res->ai_family, p, addr, alen); freeaddrinfo(res); return d;
}

/* verify-full connection. host is used for the certificate check (and SNI), hostaddr for the socket, so DNS is outside the timed span. */
static PGconn *open_conn(const target_t *t, const char *addr) {
  const char *sslmode = getenv("BENCH_SSLMODE"); if (!sslmode) sslmode = "verify-full";
  const char *root = getenv("BENCH_SSLROOTCERT"); /* empty = libpq default (BENCH_SSLROOTCERT=system for the OS store) */
  const char *neg = getenv("BENCH_SSLNEGOTIATION");
  const char *k[12], *v[12]; int i = 0;
  k[i] = "host"; v[i++] = t->host; k[i] = "hostaddr"; v[i++] = addr; k[i] = "port"; v[i++] = t->port;
  k[i] = "user"; v[i++] = t->user; k[i] = "dbname"; v[i++] = t->db; k[i] = "password"; v[i++] = t->pw;
  k[i] = "sslmode"; v[i++] = sslmode; if (root && *root) { k[i] = "sslrootcert"; v[i++] = root; }
  if (neg && *neg) { k[i] = "sslnegotiation"; v[i++] = neg; }
  k[i] = "connect_timeout"; v[i++] = "30"; k[i] = "application_name"; v[i++] = "dleam-bench"; k[i] = NULL; v[i] = NULL;
  return PQconnectdbParams(k, v, 0);
}

static int cmp_i64(const void *a, const void *b) { int64_t x = *(const int64_t *)a, y = *(const int64_t *)b; return x < y ? -1 : x > y; }
static void err1(const char *s, char *out, size_t n) { size_t j = 0; for (; s && *s && j + 1 < n; s++) out[j++] = (*s == '\n' || *s == ',' || *s == '"' || *s == '\t') ? ' ' : *s; out[j] = 0; }
#endif
