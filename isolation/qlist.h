/* The question of qprobe -m list: one page of a list screen of an ordinary SaaS. Filter on an indexed column (category), order, take
 * 100 rows, join one lookup table. Tables: isolation/list-setup.sql (bench_customers 1,000 rows, bench_items 10,000 rows, 100 rows per
 * category, index (category, created_at DESC)). No libpq here, so the statement and the row check can be tested on their own. */
#ifndef QLIST_H
#define QLIST_H
#define QPROBE_LIST_SQL "SELECT i.id, i.title, i.amount, i.status, i.created_at, c.name, c.plan " \
                        "FROM bench_items i JOIN bench_customers c ON c.id = i.customer_id " \
                        "WHERE i.category = $1 ORDER BY i.created_at DESC LIMIT 100"
#define QPROBE_LIST_ROWS 100         /* every category has 100 items, so a page is always 100 rows */
#define QPROBE_LIST_CATEGORIES 100   /* category is uniform in [0, 99] */
static inline int list_rows_ok(int ntuples) { return ntuples == QPROBE_LIST_ROWS; }
#endif
