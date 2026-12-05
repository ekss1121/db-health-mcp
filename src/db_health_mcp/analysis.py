"""Pure analysis logic: rows in, findings out.

Kept free of any database code so it can be unit-tested with mocked rows.
Each function returns a list of finding dicts with a consistent shape:
{severity, table/index, message, advice, ...metrics}.
"""

from __future__ import annotations

# --- Tunables ---------------------------------------------------------------

# A table needs at least this many live rows before a missing index is worth
# suggesting (indexing a 50-row table rarely matters).
MIN_ROWS_FOR_INDEX_ADVICE = 10_000
# Sequential scans must dominate index scans by this ratio.
SEQ_SCAN_RATIO = 3.0
# Dead-tuple ratio above which bloat is reported.
BLOAT_WARN_RATIO = 0.10
BLOAT_HIGH_RATIO = 0.25
# Unused indexes smaller than this are not worth flagging.
MIN_UNUSED_INDEX_BYTES = 1 * 1024 * 1024  # 1 MiB


def human_bytes(n: float | int | None) -> str:
    if n is None:
        return "unknown"
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(value) < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"


def analyze_missing_indexes(rows: list[dict]) -> list[dict]:
    """Flag tables read mostly by sequential scans.

    Heuristic: many seq scans, seq >> idx scans, and enough rows read via
    seq scans that the wasted work is real.
    """
    findings = []
    for r in rows:
        # int() casts: some drivers return Decimal for BIGINT columns.
        seq = int(r.get("seq_scan") or 0)
        idx = int(r.get("idx_scan") or 0)
        live = int(r.get("live_rows") or 0)
        if live < MIN_ROWS_FOR_INDEX_ADVICE:
            continue
        if seq < 50:  # barely touched; not worth an index yet
            continue
        if seq <= SEQ_SCAN_RATIO * max(idx, 1):
            continue
        findings.append(
            {
                "severity": "warning",
                "table": f"{r.get('schemaname')}.{r.get('table_name')}",
                "seq_scan": seq,
                "idx_scan": idx,
                "live_rows": live,
                "seq_tup_read": r.get("seq_tup_read") or 0,
                "message": (
                    f"Table is read mostly by sequential scans "
                    f"({seq} seq vs {idx} index scans over {live} live rows)."
                ),
                "advice": (
                    "Check the common WHERE/JOIN columns of queries hitting "
                    "this table and consider adding an index on them."
                ),
                "suggested_fix": (
                    f"CREATE INDEX idx_{r.get('table_name')}_<column> "
                    f"ON {r.get('schemaname')}.{r.get('table_name')} (<column>);"
                    " -- replace <column> with the column(s) filtered or "
                    "joined on by the sequential-scan queries"
                ),
            }
        )
    findings.sort(key=lambda f: f["seq_tup_read"], reverse=True)
    return findings


def analyze_bloat(rows: list[dict]) -> list[dict]:
    """Flag tables with a high dead-tuple ratio."""
    findings = []
    for r in rows:
        live = r.get("live_rows") or 0
        dead = r.get("dead_rows") or 0
        total = live + dead
        if total == 0 or dead == 0:
            continue
        ratio = dead / total
        if ratio < BLOAT_WARN_RATIO:
            continue
        severity = "high" if ratio >= BLOAT_HIGH_RATIO else "warning"
        findings.append(
            {
                "severity": severity,
                "table": f"{r.get('schemaname')}.{r.get('table_name')}",
                "live_rows": live,
                "dead_rows": dead,
                "dead_ratio": round(ratio, 3),
                "message": (
                    f"{ratio:.0%} of tuples are dead "
                    f"({dead} dead vs {live} live)."
                ),
                "advice": (
                    "Dead tuples are reclaimed by autovacuum; if the ratio "
                    "keeps growing, check autovacuum settings for this table "
                    "or run VACUUM (ANALYZE) during a quiet window."
                ),
                "suggested_fix": (
                    f"VACUUM (ANALYZE) {r.get('schemaname')}.{r.get('table_name')};"
                ),
            }
        )
    findings.sort(key=lambda f: f["dead_ratio"], reverse=True)
    return findings


def analyze_index_usage(rows: list[dict]) -> list[dict]:
    """Flag indexes that are never scanned (excluding PK / unique)."""
    findings = []
    for r in rows:
        if (r.get("idx_scan") or 0) > 0:
            continue
        if r.get("is_primary") or r.get("is_unique"):
            continue  # constraint indexes earn their keep even if unscanned
        size = r.get("index_bytes") or 0
        if size < MIN_UNUSED_INDEX_BYTES:
            continue
        findings.append(
            {
                "severity": "info",
                "table": f"{r.get('schemaname')}.{r.get('table_name')}",
                "index": r.get("index_name"),
                "index_size": human_bytes(size),
                "index_bytes": size,
                "message": (
                    f"Index has never been used for a scan since the stats "
                    f"were last reset, but occupies {human_bytes(size)}."
                ),
                "advice": (
                    "Candidate for removal (it still costs write overhead). "
                    "Confirm stats are not freshly reset and no query needs "
                    "it, then consider DROP INDEX CONCURRENTLY."
                ),
                "suggested_fix": (
                    f"DROP INDEX CONCURRENTLY "
                    f"{r.get('schemaname')}.{r.get('index_name')};"
                ),
            }
        )
    findings.sort(key=lambda f: f["index_bytes"], reverse=True)
    return findings


def summarize_slow_queries(
    rows: list[dict], limit: int = 10, engine: str = "postgres"
) -> list[dict]:
    """Normalize slow-query statistic rows into findings.

    Consumes both pg_stat_statements rows and MySQL digest rows (the
    MySQL query aliases its picosecond timers to the same millisecond
    keys). Only the EXPLAIN advice differs per engine.
    """
    if engine == "mysql":
        advice = (
            "Run EXPLAIN ANALYZE on this query and look for full table "
            "scans (type: ALL) or bad row estimates."
        )
    else:
        advice = (
            "Run EXPLAIN (ANALYZE, BUFFERS) on this query and look "
            "for sequential scans or bad row estimates."
        )
    out = []
    for r in rows[:limit]:
        mean_ms = float(r.get("mean_exec_time") or 0)
        severity = "high" if mean_ms >= 1000 else "warning" if mean_ms >= 100 else "info"
        out.append(
            {
                "severity": severity,
                "query": (r.get("query") or "").strip(),
                "calls": r.get("calls") or 0,
                "mean_ms": round(mean_ms, 2),
                "total_ms": round(float(r.get("total_exec_time") or 0), 2),
                "rows_per_call": (
                    round((r.get("rows") or 0) / r["calls"], 1)
                    if r.get("calls")
                    else 0
                ),
                "advice": advice,
            }
        )
    return out


# --- MySQL -------------------------------------------------------------------
#
# MySQL exposes different statistics than PostgreSQL, so the heuristics
# differ, but the finding shape is identical.

# Rows read through full table scans before a missing index is suggested.
MYSQL_MIN_FULL_SCAN_ROWS = 100_000
# ...and those scans must have read the whole table at least this many times.
MYSQL_FULL_SCAN_TABLE_MULTIPLE = 5.0
# Fragmentation smaller than this is normal InnoDB slack, not a finding.
MIN_FRAGMENT_FREE_BYTES = 10 * 1024 * 1024  # 10 MiB


def analyze_mysql_missing_indexes(rows: list[dict]) -> list[dict]:
    """Flag tables read heavily by full table scans (sys view rows).

    Heuristic: the table is big enough for an index to matter, full scans
    have read at least MYSQL_MIN_FULL_SCAN_ROWS rows in total, and at
    least MYSQL_FULL_SCAN_TABLE_MULTIPLE full passes over the table.
    """
    findings = []
    for r in rows:
        live = int(r.get("live_rows") or 0)
        scanned = int(r.get("rows_full_scanned") or 0)
        if live < MIN_ROWS_FOR_INDEX_ADVICE:
            continue
        if scanned < MYSQL_MIN_FULL_SCAN_ROWS:
            continue
        if scanned < MYSQL_FULL_SCAN_TABLE_MULTIPLE * live:
            continue
        schema, table = r.get("schemaname"), r.get("table_name")
        findings.append(
            {
                "severity": "warning",
                "table": f"{schema}.{table}",
                "rows_full_scanned": scanned,
                "live_rows": live,
                "message": (
                    f"Full table scans have read {scanned:,} rows from this "
                    f"~{live:,}-row table "
                    f"({scanned / max(live, 1):.0f} full passes)."
                ),
                "advice": (
                    "Check the common WHERE/JOIN columns of queries hitting "
                    "this table and consider adding an index on them."
                ),
                "suggested_fix": (
                    f"CREATE INDEX idx_{table}_<column> "
                    f"ON `{schema}`.`{table}` (<column>);"
                    " -- replace <column> with the column(s) filtered or "
                    "joined on by the full-scan queries"
                ),
            }
        )
    findings.sort(key=lambda f: f["rows_full_scanned"], reverse=True)
    return findings


def analyze_mysql_fragmentation(rows: list[dict]) -> list[dict]:
    """Flag InnoDB tables whose data_free is a large share of their size.

    The MySQL analogue of bloat: data_free is space freed by deletes that
    stays allocated to the table until OPTIMIZE TABLE rebuilds it.
    """
    findings = []
    for r in rows:
        data = int(r.get("data_bytes") or 0)
        free = int(r.get("free_bytes") or 0)
        total = data + free
        if total == 0 or free < MIN_FRAGMENT_FREE_BYTES:
            continue
        ratio = free / total
        if ratio < BLOAT_WARN_RATIO:
            continue
        severity = "high" if ratio >= BLOAT_HIGH_RATIO else "warning"
        schema, table = r.get("schemaname"), r.get("table_name")
        findings.append(
            {
                "severity": severity,
                "table": f"{schema}.{table}",
                "live_rows": r.get("live_rows") or 0,
                "free_bytes": free,
                "free_size": human_bytes(free),
                "free_ratio": round(ratio, 3),
                "message": (
                    f"{ratio:.0%} of the table's allocated space is free "
                    f"({human_bytes(free)} of {human_bytes(total)}), left "
                    f"behind by deletes/updates."
                ),
                "advice": (
                    "OPTIMIZE TABLE rebuilds the table and returns the free "
                    "space to the tablespace; it locks the table (or works "
                    "online for InnoDB in most cases), so run it in a quiet "
                    "window."
                ),
                "suggested_fix": f"OPTIMIZE TABLE `{schema}`.`{table}`;",
            }
        )
    findings.sort(key=lambda f: f["free_ratio"], reverse=True)
    return findings


def analyze_mysql_unused_indexes(rows: list[dict]) -> list[dict]:
    """Flag indexes the sys schema reports as never used.

    Primary keys and unique indexes are excluded (they enforce constraints).
    MySQL exposes no per-index size here, so every qualifying index is
    reported regardless of size.
    """
    findings = []
    for r in rows:
        if r.get("index_name") == "PRIMARY":
            continue
        if r.get("is_unique"):
            continue
        schema, table = r.get("schemaname"), r.get("table_name")
        findings.append(
            {
                "severity": "info",
                "table": f"{schema}.{table}",
                "index": r.get("index_name"),
                "message": (
                    "Index has never been used since the server started "
                    "(per sys.schema_unused_indexes), but still costs write "
                    "overhead on every insert/update."
                ),
                "advice": (
                    "Candidate for removal. Confirm the server has been up "
                    "long enough for statistics to be meaningful, then drop "
                    "it during a quiet window."
                ),
                "suggested_fix": (
                    f"DROP INDEX `{r.get('index_name')}` "
                    f"ON `{schema}`.`{table}`;"
                ),
            }
        )
    findings.sort(key=lambda f: (f["table"], f["index"] or ""))
    return findings
