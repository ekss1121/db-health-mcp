"""SQL queries for the PostgreSQL health checks (see queries_mysql.py for
the MySQL set).

Every query here is a read-only SELECT against catalog / statistics views.
The server additionally opens connections in read-only mode, so writes are
impossible even if a query were edited by mistake.

Every query carries the ``/* db-health-mcp */`` marker comment right after
its first keyword. pg_stat_statements keeps comments in the stored query
text, so the slow-query checks can exclude the server's own statements
(otherwise a health check would report its own catalog queries).
"""

# Marker embedded in every query this server runs (see module docstring).
MARKER = "db-health-mcp"

OVERVIEW = """
SELECT /* db-health-mcp */ version() AS version,
       current_database() AS database_name,
       pg_database_size(current_database()) AS size_bytes
"""

CONNECTION_COUNT = """
SELECT /* db-health-mcp */ count(*) AS connections FROM pg_stat_activity
"""

TOP_TABLES = """
SELECT /* db-health-mcp */
    schemaname,
    relname AS table_name,
    pg_total_relation_size(relid) AS total_bytes,
    n_live_tup AS live_rows
FROM pg_stat_user_tables
ORDER BY pg_total_relation_size(relid) DESC
LIMIT %(limit)s
"""

HAS_PG_STAT_STATEMENTS = """
SELECT /* db-health-mcp */ 1 FROM pg_extension WHERE extname = 'pg_stat_statements'
"""

# Statements are grouped by their text: pg_stat_statements keys entries on
# queryid, which embeds relation OIDs, so the same SQL run against a dropped
# and re-created table shows up as several rows. Statements called fewer
# than %(min_calls)s times are skipped (one-off bulk loads, migrations).
SLOW_QUERIES = """
SELECT /* db-health-mcp */
    left(query, 300) AS query,
    sum(calls) AS calls,
    sum(total_exec_time) / NULLIF(sum(calls), 0) AS mean_exec_time,
    sum(total_exec_time) AS total_exec_time,
    sum(rows) AS rows
FROM pg_stat_statements
WHERE query NOT LIKE '%%pg_stat_statements%%'
  AND query NOT LIKE '%%db-health-mcp%%'
  -- Only real workload statements: DDL and admin statements (CREATE,
  -- ANALYZE, ...) are one-off noise, not slow queries to tune.
  AND (query ILIKE 'SELECT%%'
    OR query ILIKE 'INSERT%%'
    OR query ILIKE 'UPDATE%%'
    OR query ILIKE 'DELETE%%'
    OR query ILIKE 'WITH%%')
GROUP BY query
HAVING sum(calls) >= %(min_calls)s
ORDER BY mean_exec_time DESC
LIMIT %(limit)s
"""

# Workload statements in the current database, most frequent first. Used
# to infer which column a missing index should cover.
WORKLOAD_STATEMENTS = """
SELECT /* db-health-mcp */
    query,
    sum(calls) AS calls
FROM pg_stat_statements
WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
  AND query NOT LIKE '%%db-health-mcp%%'
  AND (query ILIKE 'SELECT%%'
    OR query ILIKE 'UPDATE%%'
    OR query ILIKE 'DELETE%%'
    OR query ILIKE 'WITH%%')
GROUP BY query
ORDER BY sum(calls) DESC
LIMIT 500
"""

# Column names of the given tables (bare names), for validating inferred
# index columns.
TABLE_COLUMNS = """
SELECT /* db-health-mcp */
    table_schema AS schemaname,
    table_name,
    column_name
FROM information_schema.columns
WHERE table_name = ANY(%(tables)s)
  AND table_schema NOT IN ('pg_catalog', 'information_schema')
"""

# Tables that are read mostly via sequential scans despite being large enough
# for an index to matter. Thresholds are applied in analysis.py.
SEQ_SCAN_HEAVY = """
SELECT /* db-health-mcp */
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
SELECT /* db-health-mcp */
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
SELECT /* db-health-mcp */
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
