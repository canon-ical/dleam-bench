-- Tables of the observed database q for `qprobe -m list` (isolation/qlist.h). Run once before ISOLATION by isolation/list-setup.sh, on q's
-- database only, as the DDL role, in one transaction (psql -1). Safe to run again: a table, an index or rows that are there are left as they are.
-- The content is a formula of the row number (no random(), no clock), so every run builds the same rows:
--   bench_customers   1,000 rows   id, name 'customer-<id>', plan free / pro / team / enterprise
--   bench_items      10,000 rows   id, customer_id (1..1000), category (id - 1) mod 100 = 100 rows per category 0..99, status open / paid / void,
--                                  title, amount, created_at (every 7 minutes from 2026-01-01 UTC)
SET client_min_messages = warning;   -- no NOTICE for what is already there
CREATE TABLE IF NOT EXISTS bench_customers (id int PRIMARY KEY, name text NOT NULL, plan text NOT NULL);
CREATE TABLE IF NOT EXISTS bench_items (
  id int PRIMARY KEY, customer_id int NOT NULL REFERENCES bench_customers (id), category int NOT NULL, status text NOT NULL,
  title text NOT NULL, amount numeric NOT NULL, created_at timestamptz NOT NULL);
CREATE INDEX IF NOT EXISTS bench_items_category_created_at ON bench_items (category, created_at DESC);
INSERT INTO bench_customers (id, name, plan)
  SELECT g, 'customer-' || g, (ARRAY['free', 'pro', 'team', 'enterprise'])[1 + g % 4] FROM generate_series(1, 1000) g
  WHERE NOT EXISTS (SELECT 1 FROM bench_customers);
INSERT INTO bench_items (id, customer_id, category, status, title, amount, created_at)
  SELECT g, 1 + (g * 7919) % 1000, (g - 1) % 100, (ARRAY['open', 'paid', 'void'])[1 + g % 3], 'item ' || g, ((g * 37) % 100000) / 100.0,
         timestamptz '2026-01-01 00:00:00+00' + g * interval '7 minutes' FROM generate_series(1, 10000) g
  WHERE NOT EXISTS (SELECT 1 FROM bench_items);
