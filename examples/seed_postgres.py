"""Seed a throwaway PostgreSQL 16 database with one problem per health check.

It RESETS pg_stat_statements and the cumulative statistics, so only point
it at a disposable server, e.g.:

    docker run -d --name dbh-pg -e POSTGRES_PASSWORD=dbh -p 55432:5432 \\
        postgres:16 -c shared_preload_libraries=pg_stat_statements
    python examples/seed_postgres.py
    db-health-mcp report --url postgresql://postgres:dbh@localhost:55432/postgres

Planted problems: a 50k-row table scanned 80 times on an unindexed column
(missing index), a never-used 2.8 MB index (unused index), a table with
half its rows deleted and autovacuum off (bloat), and a statement that
takes about 150 ms, run six times (slow query).
"""

import os
import sys
import time

import psycopg

URL = os.environ.get("SEED_URL", "postgresql://postgres:dbh@localhost:55432/postgres")


def connect():
    last = None
    for _ in range(30):
        try:
            return psycopg.connect(URL, autocommit=True)
        except Exception as exc:
            last = exc
            time.sleep(1)
    sys.exit(f"Cannot connect to PostgreSQL at {URL}: {last}")


def main():
    with connect() as conn:
        c = conn.cursor()
        c.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
        c.execute("SELECT pg_stat_statements_reset()")
        c.execute("SELECT pg_stat_reset()")
        c.execute("DROP TABLE IF EXISTS orders, logs")
        c.execute("CREATE TABLE orders (id serial PRIMARY KEY, customer_id int, "
                  "amount numeric, note text)")
        c.execute("INSERT INTO orders (customer_id, amount, note) "
                  "SELECT (random()*1000)::int, random()*100, md5(g::text) "
                  "FROM generate_series(1, 50000) g")
        c.execute("CREATE INDEX idx_orders_note_unused ON orders (note)")
        c.execute("ANALYZE orders")
        for k in range(80):
            c.execute("SELECT count(*) FROM orders WHERE customer_id = %s", (k,))
        c.execute("CREATE TABLE logs (id serial PRIMARY KEY, msg text) "
                  "WITH (autovacuum_enabled = off)")
        c.execute("INSERT INTO logs (msg) SELECT repeat('x', 200) "
                  "FROM generate_series(1, 40000)")
        c.execute("DELETE FROM logs WHERE id % 2 = 0")
        for _ in range(6):
            c.execute("SELECT pg_sleep(0.15)")
    time.sleep(1)  # let the statistics flush
    print(f"Seeded. Now run:\n  db-health-mcp report --url {URL}")


if __name__ == "__main__":
    main()
