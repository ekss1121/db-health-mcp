"""Unit tests for the MySQL analysis paths and engine dispatch."""

import pytest

from db_health_mcp import analysis, db


# --- engine dispatch -----------------------------------------------------------

def test_detect_engine():
    assert db.detect_engine("mysql://u:p@h:3306/db") == db.MYSQL
    assert db.detect_engine("postgresql://u:p@h:5432/db") == db.POSTGRES
    assert db.detect_engine("postgres://u:p@h:5432/db") == db.POSTGRES


def test_detect_engine_rejects_unknown_scheme():
    with pytest.raises(ValueError, match="Unsupported"):
        db.detect_engine("sqlite:///tmp/x.db")


def test_resolve_database_url_missing(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="DATABASE_URL"):
        db.resolve_database_url(None)


# --- MySQL missing indexes -----------------------------------------------------

def test_mysql_missing_index_flagged():
    rows = [
        {
            "schemaname": "shop",
            "table_name": "orders",
            "rows_full_scanned": 4_500_000,  # 9 full passes over 500k rows
            "live_rows": 500_000,
        }
    ]
    findings = analysis.analyze_mysql_missing_indexes(rows)
    assert len(findings) == 1
    assert findings[0]["table"] == "shop.orders"
    assert findings[0]["suggested_fix"].startswith("CREATE INDEX idx_orders_")


def test_mysql_missing_index_ignores_small_or_lightly_scanned():
    rows = [
        {  # too few rows for an index to matter
            "schemaname": "shop", "table_name": "tiny",
            "rows_full_scanned": 5_000_000, "live_rows": 200,
        },
        {  # big table, but full scans read few rows in total
            "schemaname": "shop", "table_name": "users",
            "rows_full_scanned": 50_000, "live_rows": 900_000,
        },
        {  # enough scanned rows, but < 5 full passes over the table
            "schemaname": "shop", "table_name": "events",
            "rows_full_scanned": 300_000, "live_rows": 200_000,
        },
    ]
    assert analysis.analyze_mysql_missing_indexes(rows) == []


# --- MySQL fragmentation ---------------------------------------------------------

def test_mysql_fragmentation_flagged_and_severity():
    mib = 1024 * 1024
    rows = [
        {  # 40% free -> high
            "schemaname": "shop", "table_name": "events",
            "live_rows": 1000, "data_bytes": 60 * mib, "free_bytes": 40 * mib,
        },
        {  # ~15% free -> warning
            "schemaname": "shop", "table_name": "sessions",
            "live_rows": 1000, "data_bytes": 85 * mib, "free_bytes": 15 * mib,
        },
        {  # 50% free but tiny in absolute terms -> ignored
            "schemaname": "shop", "table_name": "small",
            "live_rows": 10, "data_bytes": 1 * mib, "free_bytes": 1 * mib,
        },
        {  # 2% free -> fine
            "schemaname": "shop", "table_name": "clean",
            "live_rows": 1000, "data_bytes": 98 * mib, "free_bytes": 2 * mib,
        },
    ]
    findings = analysis.analyze_mysql_fragmentation(rows)
    assert [f["table"] for f in findings] == ["shop.events", "shop.sessions"]
    assert findings[0]["severity"] == "high"
    assert findings[1]["severity"] == "warning"
    assert findings[0]["suggested_fix"] == "OPTIMIZE TABLE `shop`.`events`;"


# --- MySQL unused indexes ---------------------------------------------------------

def test_mysql_unused_index_flagged():
    rows = [
        {
            "schemaname": "shop", "table_name": "orders",
            "index_name": "orders_legacy_idx", "is_unique": 0,
        }
    ]
    findings = analysis.analyze_mysql_unused_indexes(rows)
    assert len(findings) == 1
    assert findings[0]["index"] == "orders_legacy_idx"
    assert findings[0]["suggested_fix"] == (
        "DROP INDEX `orders_legacy_idx` ON `shop`.`orders`;"
    )


def test_mysql_unused_index_skips_primary_and_unique():
    rows = [
        {"schemaname": "shop", "table_name": "users",
         "index_name": "PRIMARY", "is_unique": 1},
        {"schemaname": "shop", "table_name": "users",
         "index_name": "users_email_uq", "is_unique": 1},
        {"schemaname": "shop", "table_name": "users",
         "index_name": "users_email_idx", "is_unique": True},
    ]
    assert analysis.analyze_mysql_unused_indexes(rows) == []


# --- MySQL slow queries reuse the shared summarizer --------------------------------

def test_mysql_slow_query_rows_normalized():
    # Rows as produced by queries_mysql.SLOW_QUERIES (times already in ms).
    rows = [
        {
            "query": "SELECT * FROM orders WHERE user_id = ?",
            "calls": 200, "mean_exec_time": 1800.0,
            "total_exec_time": 360_000.0, "rows": 2000,
        }
    ]
    out = analysis.summarize_slow_queries(rows, engine="mysql")
    assert out[0]["severity"] == "high"
    assert out[0]["mean_ms"] == 1800.0
    assert out[0]["rows_per_call"] == 10.0
    assert "EXPLAIN ANALYZE" in out[0]["advice"]
    assert "BUFFERS" not in out[0]["advice"]
