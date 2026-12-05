"""Tests for db.Connection row normalization.

Regression tests for bugs found by the first run against a real MySQL 8
server (Dec 2026):
- information_schema columns arrive with UPPERCASE keys (TABLE_NAME),
  which broke `db_overview` (KeyError) and produced "schema.None"
  table names in `table_bloat`.
- COALESCE over BIGINT UNSIGNED returns Decimal, which broke
  `missing_indexes` (float * Decimal TypeError).
"""

from decimal import Decimal

from db_health_mcp.db import Connection, MYSQL, _normalize_row


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, sql, params=None):
        pass

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def close(self):
        pass


class _FakeRaw:
    def __init__(self, rows):
        self._rows = rows

    def cursor(self, *args, **kwargs):
        return _FakeCursor(self._rows)

    def close(self):
        pass


def test_normalize_row_lowercases_keys():
    row = _normalize_row({"TABLE_NAME": "orders", "SCHEMANAME": "healthdemo"})
    assert row == {"table_name": "orders", "schemaname": "healthdemo"}


def test_normalize_row_converts_decimal():
    row = _normalize_row({"live_rows": Decimal("19922"), "ratio": Decimal("0.5")})
    assert row["live_rows"] == 19922 and isinstance(row["live_rows"], int)
    assert row["ratio"] == 0.5 and isinstance(row["ratio"], float)


def test_fetch_all_normalizes_rows():
    conn = Connection(_FakeRaw([{"TABLE_NAME": "orders", "live_rows": Decimal("10")}]), MYSQL)
    rows = conn.fetch_all("SELECT 1")
    assert rows == [{"table_name": "orders", "live_rows": 10}]


def test_fetch_one_normalizes_row():
    conn = Connection(_FakeRaw([{"VERSION()": "8.0.46", "size_bytes": Decimal("123")}]), MYSQL)
    row = conn.fetch_one("SELECT 1")
    assert row == {"version()": "8.0.46", "size_bytes": 123}
