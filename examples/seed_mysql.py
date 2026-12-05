"""Seed a throwaway MySQL 8 database with one problem per health check.

Used to produce the sample report and card in the README. It creates the
`healthdemo` schema and RESETS performance_schema statement and table-I/O
statistics, so only point it at a disposable server, e.g.:

    docker run -d --name dbh-mysql -e MYSQL_ROOT_PASSWORD=dbh -p 53306:3306 \\
        mysql:8.0 --default-authentication-plugin=mysql_native_password
    python examples/seed_mysql.py
    db-health-mcp report --url mysql://root:dbh@127.0.0.1:53306/healthdemo \\
        --card docs/health-card.svg

Planted problems: a 50k-row table scanned 80 times on an unindexed column
(missing index), a never-used secondary index (unused index), a table with
75% of its rows deleted (fragmentation), and a statement that takes about
150 ms, run six times (slow query).
"""

import os
import sys
import time

import pymysql

HOST = os.environ.get("SEED_HOST", "127.0.0.1")
PORT = int(os.environ.get("SEED_PORT", "53306"))
USER = os.environ.get("SEED_USER", "root")
PASSWORD = os.environ.get("SEED_PASSWORD", "dbh")
DB = "healthdemo"


def connect():
    last = None
    for _ in range(90):  # first start of the container takes a while
        try:
            return pymysql.connect(host=HOST, port=PORT, user=USER,
                                   password=PASSWORD, autocommit=True)
        except Exception as exc:
            last = exc
            time.sleep(2)
    sys.exit(f"Cannot connect to MySQL at {HOST}:{PORT}: {last}")


def main():
    conn = connect()
    cur = conn.cursor()

    def run(sql, *args):
        cur.execute(sql, args or None)

    run(f"CREATE DATABASE IF NOT EXISTS {DB}")
    run(f"USE {DB}")
    run("SET SESSION cte_max_recursion_depth = 100000")
    run("DROP TABLE IF EXISTS orders, logs")
    for table in ("events_statements_summary_by_digest",
                  "table_io_waits_summary_by_index_usage",
                  "table_io_waits_summary_by_table"):
        run(f"TRUNCATE TABLE performance_schema.{table}")

    run("CREATE TABLE orders (id INT AUTO_INCREMENT PRIMARY KEY, "
        "customer_id INT, amount DECIMAL(10,2), note CHAR(32))")
    run("""INSERT INTO orders (customer_id, amount, note)
           WITH RECURSIVE seq(n) AS (
               SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 50000)
           SELECT n % 1000, RAND() * 100, MD5(n) FROM seq""")
    run("CREATE INDEX idx_orders_note_unused ON orders (note)")
    run("ANALYZE TABLE orders")
    for k in range(80):
        run("SELECT COUNT(*) FROM orders WHERE customer_id = %s", k)

    run("CREATE TABLE logs (id INT AUTO_INCREMENT PRIMARY KEY, msg VARCHAR(1000))")
    run("""INSERT INTO logs (msg)
           WITH RECURSIVE seq(n) AS (
               SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 40000)
           SELECT REPEAT('x', 1000) FROM seq""")
    run("DELETE FROM logs WHERE id <= 30000")
    time.sleep(8)  # let InnoDB purge free the deleted pages
    run("ANALYZE TABLE logs")  # refresh cached information_schema stats

    for _ in range(6):
        run("SELECT SLEEP(0.15)")
    conn.close()
    print(f"Seeded {DB}. Now run:\n  db-health-mcp report --url "
          f"mysql://{USER}:{PASSWORD}@{HOST}:{PORT}/{DB}")


if __name__ == "__main__":
    main()
