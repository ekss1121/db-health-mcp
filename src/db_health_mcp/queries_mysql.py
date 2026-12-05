"""SQL queries for the MySQL 8 health checks.

Every query is a read-only SELECT against performance_schema, the sys
schema, or information_schema. Row keys are aliased to the same names the
PostgreSQL queries produce wherever the analysis logic is shared.

Notes:
- ``events_statements_summary_by_digest`` timer columns are picoseconds;
  they are converted to milliseconds in SQL so `summarize_slow_queries`
  can consume the rows unchanged.
- Literal percent signs are doubled (``%%``) because PyMySQL binds
  parameters client-side with %-formatting, exactly like psycopg.
"""

OVERVIEW = """
SELECT VERSION() AS version,
       (SELECT COALESCE(SUM(data_length + index_length), 0)
          FROM information_schema.tables
         WHERE table_schema = DATABASE()) AS size_bytes
"""

CONNECTION_COUNT = """
SELECT COUNT(*) AS connections FROM information_schema.processlist
"""

TOP_TABLES = """
SELECT
    table_schema AS schemaname,
    table_name,
    (data_length + index_length) AS total_bytes,
    table_rows AS live_rows
FROM information_schema.tables
WHERE table_schema = DATABASE()
ORDER BY (data_length + index_length) DESC
LIMIT %(limit)s
"""

# performance_schema statement digests exist whenever performance_schema is
# enabled (the default on MySQL 8). If it is off, the table is absent from
# information_schema and this returns no row.
HAS_STATEMENT_DIGESTS = """
SELECT 1 AS present
FROM information_schema.tables
WHERE table_schema = 'performance_schema'
  AND table_name = 'events_statements_summary_by_digest'
"""

SLOW_QUERIES = """
SELECT
    LEFT(DIGEST_TEXT, 300) AS query,
    COUNT_STAR AS calls,
    AVG_TIMER_WAIT / 1000000000.0 AS mean_exec_time,
    SUM_TIMER_WAIT / 1000000000.0 AS total_exec_time,
    SUM_ROWS_SENT AS `rows`
FROM performance_schema.events_statements_summary_by_digest
WHERE DIGEST_TEXT NOT LIKE '%%performance_schema%%'
  AND DIGEST_TEXT NOT LIKE '%%information_schema%%'
  -- Only real workload statements: DDL and admin statements (CREATE,
  -- FLUSH, GRANT, ...) are one-off noise, not slow queries to tune.
  AND (DIGEST_TEXT LIKE 'SELECT%%'
    OR DIGEST_TEXT LIKE 'INSERT%%'
    OR DIGEST_TEXT LIKE 'UPDATE%%'
    OR DIGEST_TEXT LIKE 'DELETE%%'
    OR DIGEST_TEXT LIKE 'REPLACE%%')
ORDER BY AVG_TIMER_WAIT DESC
LIMIT %(limit)s
"""

# Tables read by full table scans. The sys view counts rows read through
# full scans per table; information_schema supplies the approximate row
# count. Thresholds are applied in analysis.py.
FULL_TABLE_SCANS = """
SELECT
    f.object_schema AS schemaname,
    f.object_name AS table_name,
    f.rows_full_scanned,
    COALESCE(t.table_rows, 0) AS live_rows
FROM sys.schema_tables_with_full_table_scans f
JOIN information_schema.tables t
  ON t.table_schema = f.object_schema AND t.table_name = f.object_name
WHERE f.object_schema = DATABASE()
ORDER BY f.rows_full_scanned DESC
LIMIT 200
"""

# Fragmentation: for InnoDB, data_free is space allocated to the table but
# not holding row data (freed by deletes, reusable only by that table).
TABLE_FRAGMENTATION = """
SELECT
    table_schema AS schemaname,
    table_name,
    table_rows AS live_rows,
    data_length AS data_bytes,
    data_free AS free_bytes
FROM information_schema.tables
WHERE table_schema = DATABASE()
  AND data_free > 0
ORDER BY data_free DESC
LIMIT 200
"""

UNUSED_INDEXES = """
SELECT
    u.object_schema AS schemaname,
    u.object_name AS table_name,
    u.index_name,
    COALESCE(MAX(s.non_unique = 0), 0) AS is_unique
FROM sys.schema_unused_indexes u
LEFT JOIN information_schema.statistics s
  ON s.table_schema = u.object_schema
 AND s.table_name = u.object_name
 AND s.index_name = u.index_name
WHERE u.object_schema = DATABASE()
GROUP BY u.object_schema, u.object_name, u.index_name
LIMIT 200
"""
