"""Unit tests for the health_report scoring, sorting, and rendering."""

from db_health_mcp import report


def _finding(check, severity, **kw):
    return {"check": check, "severity": severity, **kw}


def test_grade_bands():
    assert report.grade_for(100) == "A"
    assert report.grade_for(90) == "A"
    assert report.grade_for(89) == "B"
    assert report.grade_for(75) == "B"
    assert report.grade_for(60) == "C"
    assert report.grade_for(40) == "D"
    assert report.grade_for(39) == "F"
    assert report.grade_for(0) == "F"


def test_score_deductions():
    findings = [
        _finding("missing_indexes", "high"),     # -15
        _finding("missing_indexes", "warning"),  # -7
        _finding("unused_indexes", "info"),      # -2
    ]
    assert report.compute_score(findings) == 100 - 15 - 7 - 2


def test_score_category_cap():
    # Ten high findings in one category would be -150 uncapped; cap is 30.
    findings = [_finding("table_bloat", "high") for _ in range(10)]
    assert report.compute_score(findings) == 70


def test_score_floor_at_zero():
    findings = [
        _finding(cat, "high")
        for cat in ("slow_queries", "missing_indexes", "table_bloat",
                    "unused_indexes")
        for _ in range(5)
    ]
    assert report.compute_score(findings) == 0


def test_sort_findings_by_severity():
    findings = [
        _finding("unused_indexes", "info"),
        _finding("missing_indexes", "high"),
        _finding("table_bloat", "warning"),
        _finding("slow_queries", "high"),
    ]
    ordered = report.sort_findings(findings)
    assert [f["severity"] for f in ordered] == ["high", "high", "warning", "info"]


def _sample_report():
    overview = {
        "version": "8.0.40",
        "database_size": "12.0 GB",
        "database_size_bytes": 12 * 1024**3,
        "active_connections": 14,
        "top_tables": [
            {"table": "shop.orders", "size": "8.0 GB",
             "size_bytes": 8 * 1024**3, "live_rows": 500_000},
        ],
    }
    sections = {
        "slow_queries": [
            {"severity": "high", "query": "SELECT * FROM orders WHERE user_id = ?",
             "calls": 200, "mean_ms": 1800.0, "total_ms": 360_000.0,
             "rows_per_call": 10.0, "advice": "Run EXPLAIN on this query."},
        ],
        "missing_indexes": [
            {"severity": "warning", "table": "shop.orders",
             "message": "Full table scans have read 4,500,000 rows.",
             "advice": "Add an index.",
             "suggested_fix": "CREATE INDEX idx_orders_<column> ON `shop`.`orders` (<column>);"},
        ],
        "table_bloat": [],
        "unused_indexes": [
            {"severity": "info", "table": "shop.orders", "index": "orders_legacy_idx",
             "message": "Index has never been used.",
             "advice": "Candidate for removal.",
             "suggested_fix": "DROP INDEX `orders_legacy_idx` ON `shop`.`orders`;"},
        ],
    }
    return report.build_report("mysql", overview, sections)


def test_build_report_shape_and_score():
    r = _sample_report()
    # high -15 (slow) + warning -7 (missing) + info -2 (unused) = 76 -> B
    assert r["score"] == 76
    assert r["grade"] == "B"
    assert r["engine"] == "mysql"
    assert r["summary"]["total_findings"] == 3
    assert r["summary"]["by_severity"] == {"high": 1, "warning": 1, "info": 1}
    assert r["summary"]["by_check"]["table_bloat"] == 0
    # findings sorted high -> warning -> info, each tagged with its check
    assert [f["check"] for f in r["findings"]] == [
        "slow_queries", "missing_indexes", "unused_indexes",
    ]


def test_build_report_clean_database():
    overview = {"version": "8.0.40", "database_size": "1.0 MB",
                "active_connections": 1, "top_tables": []}
    r = report.build_report(
        "mysql", overview,
        {"slow_queries": [], "missing_indexes": [],
         "table_bloat": [], "unused_indexes": []},
    )
    assert r["score"] == 100
    assert r["grade"] == "A"
    assert "No issues found" in r["report_text"]


def test_report_text_contains_fix_and_score():
    text = _sample_report()["report_text"]
    assert "# Database health report: 76/100 (grade B)" in text
    assert "DROP INDEX `orders_legacy_idx` ON `shop`.`orders`;" in text
    assert "🔴 HIGH · Slow queries" in text
    assert "shop.orders" in text
