"""SQL queries for the PostgreSQL health checks (see queries_mysql.py for
the MySQL set).

Every query here is a read-only SELECT against catalog / statistics views.
The server additionally opens connections in read-only mode, so writes are
impossible even if a query were edited by mistake.
"""

OVERVIEW = """
SELECT version() AS version, pg_database_size(current_database()) AS size_bytes
"""

CONNECTION_COUNT = """
SELECT count(*) AS connections FROM pg_stat_activity
"""

TOP_TABLES = """
SELECT
    schemaname,
    relname AS table_name,
    pg_total_relation_size(relid) AS total_bytes,
    n_live_tup AS live_rows
FROM pg_stat_user_tables
ORDER BY pg_total_relation_size(relid) DESC
LIMIT %(limit)s
"""

HAS_PG_STAT_STATEMENTS = """
SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements'
"""

SLOW_QUERIES = """
SELECT
    left(query, 300) AS query,
    calls,
    mean_exec_time,
    total_exec_time,
    rows
FROM pg_stat_statements
WHERE query NOT LIKE '%%pg_stat_statements%%'
  -- Only real workload statements: DDL and admin statements (CREATE,
  -- ANALYZE, ...) are one-off noise, not slow queries to tune.
  AND (query ILIKE 'SELECT%%'
    OR query ILIKE 'INSERT%%'
    OR query ILIKE 'UPDATE%%'
    OR query ILIKE 'DELETE%%'
    OR query ILIKE 'WITH%%')
ORDER BY mean_exec_time DESC
LIMIT %(limit)s
"""

# Tables that are read mostly via sequential scans despite being large enough
# for an index to matter. Thresholds are applied in analysis.py.
SEQ_SCAN_HEAVY = """
SELECT
    schemaname,
    relname AS table_name,
    seq_scan,
    COALESCE(idx_scan, 0) AS idx_scan,
    seq_tup_read,
    n_live_tup AS live_rows
FROM pg_stat_user_tables
WHERE seq_scan > 0
ORDER BY seq_tup_read DESC
LIMIT 200
"""

TABLE_STATS = """
SELECT
    schemaname,
    relname AS table_name,
    n_live_tup AS live_rows,
    n_dead_tup AS dead_rows,
    last_autovacuum,
    last_autoanalyze
FROM pg_stat_user_tables
ORDER BY n_dead_tup DESC
LIMIT 200
"""

INDEX_USAGE = """
SELECT
    s.schemaname,
    s.relname AS table_name,
    s.indexrelname AS index_name,
    s.idx_scan,
    pg_relation_size(s.indexrelid) AS index_bytes,
    COALESCE(i.indisprimary, false) AS is_primary,
    COALESCE(i.indisunique, false) AS is_unique
FROM pg_stat_user_indexes s
LEFT JOIN pg_index i ON i.indexrelid = s.indexrelid
ORDER BY s.idx_scan ASC, pg_relation_size(s.indexrelid) DESC
LIMIT 200
"""
