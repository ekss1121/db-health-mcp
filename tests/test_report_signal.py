"""Tests for health_report signal quality.

Regression tests for noise seen in a live PostgreSQL 16 run (Dec 2026):
- one-off bulk INSERTs and fast queries were scored as slow-query findings,
  maxing out the category and dragging a demo database to grade D;
- the server's own catalog queries showed up as slow queries;
- the same statement appeared twice after its table was re-created;
- the missing-index fix said `<column>` even though pg_stat_statements
  showed exactly which column the scans filtered on.
"""

import re

import pytest

from db_health_mcp import analysis, db, queries, queries_mysql, server


def _sql_constants(module):
    return {
        name: value
        for name, value in vars(module).items()
        if name.isupper() and isinstance(value, str) and "SELECT" in value
    }


# --- 1. slow-query noise -------------------------------------------------------

def test_fast_queries_are_listed_but_not_findings():
    rows = [
        {"query": "SELECT slow", "calls": 50, "mean_exec_time": 2500.0,
         "total_exec_time": 125_000.0, "rows": 50},
        {"query": "SELECT medium", "calls": 50, "mean_exec_time": 150.0,
         "total_exec_time": 7500.0, "rows": 50},
        {"query": "SELECT fast", "calls": 5000, "mean_exec_time": 4.0,
         "total_exec_time": 20_000.0, "rows": 5000},
    ]
    summary = analysis.summarize_slow_queries(rows)
    assert [f["severity"] for f in summary] == ["high", "warning", "info"]
    findings = analysis.slow_query_findings(summary)
    assert [f["query"] for f in findings] == ["SELECT slow", "SELECT medium"]


@pytest.mark.parametrize("module", [queries, queries_mysql])
def test_slow_query_sql_merges_duplicates_and_requires_min_calls(module):
    sql = module.SLOW_QUERIES
    assert re.search(r"GROUP BY (query|DIGEST_TEXT)", sql)
    assert "%(min_calls)s" in sql
    assert "%(limit)s" in sql


# --- 2. the server's own statements ------------------------------------------

def test_every_postgres_query_carries_the_marker():
    for name, sql in _sql_constants(queries).items():
        assert f"/* {queries.MARKER} */" in sql, name


@pytest.mark.parametrize("name", ["SLOW_QUERIES", "WORKLOAD_STATEMENTS"])
def test_postgres_statement_queries_exclude_own_statements(name):
    assert f"NOT LIKE '%%{queries.MARKER}%%'" in getattr(queries, name)


def test_every_mysql_query_is_excluded_by_the_digest_filters():
    # DIGEST_TEXT strips comments, so MySQL relies on every server query
    # touching information_schema or performance_schema, both of which the
    # slow-query filters exclude.
    for name, sql in _sql_constants(queries_mysql).items():
        assert re.search(r"information_schema|performance_schema", sql), name


# --- 3. inferring the index column ---------------------------------------------

COLUMNS = {"id", "customer_id", "user_id", "status", "note", "amount"}


def test_infers_column_from_postgres_statement():
    st = [{"query": "SELECT count(*) FROM orders WHERE customer_id = $1",
           "calls": 80}]
    out = analysis.infer_index_columns("orders", st, COLUMNS)
    assert [c["column"] for c in out] == ["customer_id"]
    assert out[0]["calls"] == 80


def test_infers_column_from_mysql_digest():
    st = [{"query": "SELECT COUNT ( * ) FROM `shop` . `orders` "
                    "WHERE `status` = ? AND `amount` > ?", "calls": 12}]
    out = analysis.infer_index_columns("orders", st, COLUMNS)
    assert {c["column"] for c in out} == {"status", "amount"}


def test_respects_aliases_and_join_sides():
    st = [{"query": "SELECT o.id FROM orders o JOIN users u "
                    "ON u.id = o.user_id WHERE o.status = $1 AND u.note = $2",
           "calls": 30}]
    out = analysis.infer_index_columns("orders", st, COLUMNS)
    # u.id and u.note belong to users, even though orders has id/note too.
    assert {c["column"] for c in out} == {"user_id", "status"}


def test_ignores_statements_on_other_tables_and_unknown_tokens():
    st = [
        {"query": "SELECT * FROM users WHERE customer_id = $1", "calls": 999},
        {"query": "SELECT * FROM orders WHERE lower(nope) = $1", "calls": 5},
    ]
    assert analysis.infer_index_columns("orders", st, COLUMNS) == []


def test_ranks_by_total_calls():
    st = [
        {"query": "SELECT * FROM orders WHERE status = $1", "calls": 10},
        {"query": "SELECT * FROM orders WHERE customer_id = $1", "calls": 40},
        {"query": "UPDATE orders SET note = $1 WHERE status = $2", "calls": 35},
    ]
    out = analysis.infer_index_columns("orders", st, COLUMNS)
    assert [(c["column"], c["calls"]) for c in out] == [
        ("status", 45), ("customer_id", 40)
    ]


def _missing_finding(table="public.orders"):
    return {"severity": "warning", "table": table, "message": "Seq scans.",
            "suggested_fix": "CREATE INDEX idx_orders_<column> ...;"}


def test_enrich_replaces_placeholder_postgres():
    f = _missing_finding()
    st = [{"query": "SELECT * FROM orders WHERE customer_id = $1", "calls": 80}]
    analysis.enrich_missing_index_findings(
        [f], st, {"public.orders": COLUMNS}, engine="postgres")
    assert f["suggested_fix"] == (
        "CREATE INDEX CONCURRENTLY idx_orders_customer_id "
        "ON public.orders (customer_id);")
    assert f["candidate_columns"][0]["column"] == "customer_id"
    assert "customer_id" in f["message"]


def test_enrich_replaces_placeholder_mysql():
    f = _missing_finding("shop.orders")
    st = [{"query": "SELECT * FROM `orders` WHERE `status` = ?", "calls": 9}]
    analysis.enrich_missing_index_findings(
        [f], st, {"shop.orders": COLUMNS}, engine="mysql")
    assert f["suggested_fix"] == (
        "CREATE INDEX idx_orders_status ON `shop`.`orders` (`status`);")


def test_enrich_keeps_placeholder_without_evidence():
    f = _missing_finding()
    analysis.enrich_missing_index_findings([f], [], {"public.orders": COLUMNS})
    assert "<column>" in f["suggested_fix"]
    assert "candidate_columns" not in f


# --- end to end through health_report, with a scripted connection -----------

class _ScriptedConn:
    """Stands in for db.Connection: answers each known query constant."""

    engine = db.POSTGRES

    def __init__(self, answers, fail_on=()):
        self.answers = answers
        self.fail_on = set(fail_on)
        self.calls = []
        self.rolled_back = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def _answer(self, sql, params):
        self.calls.append((sql, params))
        if sql in self.fail_on:
            raise RuntimeError("permission denied")
        return self.answers.get(sql, [])

    def fetch_all(self, sql, params=None):
        return self._answer(sql, params)

    def fetch_one(self, sql, params=None):
        rows = self._answer(sql, params)
        return rows[0] if rows else None

    def rollback(self):
        self.rolled_back = True


def _pg_answers():
    q = queries
    return {
        q.OVERVIEW: [{"version": "PostgreSQL 16", "size_bytes": 1}],
        q.CONNECTION_COUNT: [{"connections": 1}],
        q.HAS_PG_STAT_STATEMENTS: [{"present": 1}],
        q.SLOW_QUERIES: [
            {"query": "SELECT count(*) FROM orders WHERE customer_id = $1",
             "calls": 80, "mean_exec_time": 4.0, "total_exec_time": 320.0,
             "rows": 80},
        ],
        q.WORKLOAD_STATEMENTS: [
            {"query": "SELECT count(*) FROM orders WHERE customer_id = $1",
             "calls": 80},
        ],
        q.TABLE_COLUMNS: [
            {"schemaname": "public", "table_name": "orders", "column_name": c}
            for c in ("id", "customer_id", "note")
        ],
        q.SEQ_SCAN_HEAVY: [
            {"schemaname": "public", "table_name": "orders", "seq_scan": 82,
             "idx_scan": 0, "seq_tup_read": 4_050_000, "live_rows": 50_000},
        ],
    }


def _run_report(monkeypatch, conn):
    monkeypatch.setattr(server.db, "connect", lambda url=None: conn)
    return server.health_report("postgresql://x")


def test_health_report_wiring(monkeypatch):
    conn = _ScriptedConn(_pg_answers())
    rep = _run_report(monkeypatch, conn)

    slow_params = [p for sql, p in conn.calls if sql == queries.SLOW_QUERIES]
    assert slow_params == [
        {"limit": 10, "min_calls": analysis.MIN_CALLS_FOR_SLOW_FINDING}]
    # A 4 ms query is not a finding.
    assert rep["summary"]["by_check"]["slow_queries"] == 0

    (missing,) = [f for f in rep["findings"] if f["check"] == "missing_indexes"]
    assert "(customer_id)" in missing["suggested_fix"]
    # one warning only: 100 - 7
    assert rep["score"] == 93


def test_health_report_survives_unreadable_statement_stats(monkeypatch):
    conn = _ScriptedConn(_pg_answers(), fail_on={queries.WORKLOAD_STATEMENTS})
    rep = _run_report(monkeypatch, conn)
    assert "error" not in rep
    assert conn.rolled_back
    (missing,) = [f for f in rep["findings"] if f["check"] == "missing_indexes"]
    assert "<column>" in missing["suggested_fix"]
    # the checks after missing_indexes still ran
    ran = {sql for sql, _ in conn.calls}
    assert {queries.TABLE_STATS, queries.INDEX_USAGE} <= ran
