"""Unit tests for the analysis layer, using mocked statistic rows."""

from db_health_mcp import analysis


def test_human_bytes():
    assert analysis.human_bytes(0) == "0 B"
    assert analysis.human_bytes(2048) == "2.0 KB"
    assert analysis.human_bytes(5 * 1024**3) == "5.0 GB"
    assert analysis.human_bytes(None) == "unknown"


# --- missing indexes ---------------------------------------------------------

def test_missing_index_flagged():
    rows = [
        {
            "schemaname": "public",
            "table_name": "orders",
            "seq_scan": 900,
            "idx_scan": 10,
            "seq_tup_read": 45_000_000,
            "live_rows": 500_000,
        }
    ]
    findings = analysis.analyze_missing_indexes(rows)
    assert len(findings) == 1
    assert findings[0]["table"] == "public.orders"


def test_missing_index_ignores_small_tables():
    rows = [
        {
            "schemaname": "public",
            "table_name": "tiny_lookup",
            "seq_scan": 5000,
            "idx_scan": 0,
            "seq_tup_read": 100_000,
            "live_rows": 200,
        }
    ]
    assert analysis.analyze_missing_indexes(rows) == []


def test_missing_index_ignores_index_friendly_tables():
    rows = [
        {
            "schemaname": "public",
            "table_name": "users",
            "seq_scan": 100,
            "idx_scan": 50_000,
            "seq_tup_read": 2_000_000,
            "live_rows": 800_000,
        }
    ]
    assert analysis.analyze_missing_indexes(rows) == []


# --- bloat -------------------------------------------------------------------

def test_bloat_flagged_and_severity():
    rows = [
        {
            "schemaname": "public",
            "table_name": "events",
            "live_rows": 700,
            "dead_rows": 300,  # 30% dead -> high
        },
        {
            "schemaname": "public",
            "table_name": "sessions",
            "live_rows": 880,
            "dead_rows": 120,  # 12% dead -> warning
        },
        {
            "schemaname": "public",
            "table_name": "clean",
            "live_rows": 990,
            "dead_rows": 10,  # 1% dead -> fine
        },
    ]
    findings = analysis.analyze_bloat(rows)
    assert [f["table"] for f in findings] == ["public.events", "public.sessions"]
    assert findings[0]["severity"] == "high"
    assert findings[1]["severity"] == "warning"


def test_bloat_empty_table():
    rows = [{"schemaname": "public", "table_name": "t", "live_rows": 0, "dead_rows": 0}]
    assert analysis.analyze_bloat(rows) == []


# --- index usage -------------------------------------------------------------

def test_unused_index_flagged():
    rows = [
        {
            "schemaname": "public",
            "table_name": "orders",
            "index_name": "orders_legacy_idx",
            "idx_scan": 0,
            "index_bytes": 64 * 1024 * 1024,
            "is_primary": False,
            "is_unique": False,
        }
    ]
    findings = analysis.analyze_index_usage(rows)
    assert len(findings) == 1
    assert findings[0]["index"] == "orders_legacy_idx"
    assert findings[0]["index_size"] == "64.0 MB"


def test_unused_index_skips_constraints_and_used():
    rows = [
        {  # PK index: never flagged
            "schemaname": "public", "table_name": "users",
            "index_name": "users_pkey", "idx_scan": 0,
            "index_bytes": 128 * 1024 * 1024,
            "is_primary": True, "is_unique": True,
        },
        {  # used index: never flagged
            "schemaname": "public", "table_name": "users",
            "index_name": "users_email_idx", "idx_scan": 42,
            "index_bytes": 32 * 1024 * 1024,
            "is_primary": False, "is_unique": False,
        },
        {  # tiny unused index: below size threshold
            "schemaname": "public", "table_name": "users",
            "index_name": "users_tiny_idx", "idx_scan": 0,
            "index_bytes": 16 * 1024,
            "is_primary": False, "is_unique": False,
        },
    ]
    assert analysis.analyze_index_usage(rows) == []


# --- slow queries ------------------------------------------------------------

def test_slow_query_summary():
    rows = [
        {
            "query": "SELECT * FROM orders WHERE user_id = $1",
            "calls": 100,
            "mean_exec_time": 2500.0,
            "total_exec_time": 250_000.0,
            "rows": 1000,
        },
        {
            "query": "SELECT 1",
            "calls": 5,
            "mean_exec_time": 3.0,
            "total_exec_time": 15.0,
            "rows": 5,
        },
    ]
    out = analysis.summarize_slow_queries(rows)
    assert out[0]["severity"] == "high"
    assert out[0]["mean_ms"] == 2500.0
    assert out[0]["rows_per_call"] == 10.0
    assert out[1]["severity"] == "info"
