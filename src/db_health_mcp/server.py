"""db-health-mcp: database health checks as MCP tools.

MySQL-first, PostgreSQL also supported. The engine is chosen by the
connection-string scheme (mysql:// or postgresql://). Run over stdio:

    DATABASE_URL=mysql://user:pass@localhost:3306/mydb db-health-mcp

All tools are read-only. Each takes an optional `database_url`; when
omitted the DATABASE_URL environment variable is used.

The headline tool is `health_report`: one call runs every check and
returns a single scored report with severity-sorted findings and a
suggested fix for each. The five individual check tools remain for
follow-up questions.
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

import json
import sys
from pathlib import Path

from . import analysis, card, db, queries, queries_mysql, report

mcp = FastMCP("db-health-mcp")


def _run(database_url: str | None, fn):
    """Open a connection, run fn(conn), and shape errors as tool results."""
    try:
        with db.connect(database_url) as conn:
            return fn(conn)
    except ValueError as exc:  # missing configuration / bad scheme
        return {"error": str(exc)}
    except Exception as exc:  # connection / query failure
        return {"error": f"Database check failed: {exc}"}


# --- per-engine check implementations ---------------------------------------
#
# Each returns (payload_dict, findings_list). The payload is what the
# individual tool returns; the findings feed `health_report`.


def _overview(conn) -> dict:
    q = queries_mysql if conn.engine == db.MYSQL else queries
    info = conn.fetch_one(q.OVERVIEW)
    conns = conn.fetch_one(q.CONNECTION_COUNT)
    tables = conn.fetch_all(q.TOP_TABLES, {"limit": 10})
    return {
        "engine": conn.engine,
        "version": info["version"],
        "database_name": info.get("database_name"),
        "database_size": analysis.human_bytes(info["size_bytes"]),
        "database_size_bytes": info["size_bytes"],
        "active_connections": conns["connections"],
        "top_tables": [
            {
                "table": f"{t['schemaname']}.{t['table_name']}",
                "size": analysis.human_bytes(t["total_bytes"]),
                "size_bytes": t["total_bytes"],
                "live_rows": t["live_rows"],
            }
            for t in tables
        ],
    }


def _slow_queries(conn, limit: int, min_calls: int = 1) -> tuple[dict, list[dict]]:
    if conn.engine == db.MYSQL:
        if not conn.fetch_one(queries_mysql.HAS_STATEMENT_DIGESTS):
            return (
                {
                    "available": False,
                    "message": (
                        "performance_schema statement digests are "
                        "unavailable, so slow-query data cannot be read. "
                        "Enable performance_schema in my.cnf "
                        "(performance_schema=ON) and restart MySQL."
                    ),
                },
                [],
            )
        rows = conn.fetch_all(
            queries_mysql.SLOW_QUERIES, {"limit": limit, "min_calls": min_calls}
        )
        findings = analysis.summarize_slow_queries(rows, limit, engine=db.MYSQL)
        return (
            {
                "available": True,
                "slowest_by_mean_time": findings,
                "note": (
                    "Stats accumulate since the server started or the "
                    "digest table was last truncated."
                ),
            },
            findings,
        )
    if not conn.fetch_one(queries.HAS_PG_STAT_STATEMENTS):
        return (
            {
                "available": False,
                "message": (
                    "pg_stat_statements is not installed, so slow-query data "
                    "is unavailable. To enable it: add "
                    "'pg_stat_statements' to shared_preload_libraries, "
                    "restart PostgreSQL, then run: "
                    "CREATE EXTENSION pg_stat_statements;"
                ),
            },
            [],
        )
    rows = conn.fetch_all(
        queries.SLOW_QUERIES, {"limit": limit, "min_calls": min_calls}
    )
    findings = analysis.summarize_slow_queries(rows, limit)
    return (
        {
            "available": True,
            "slowest_by_mean_time": findings,
            "note": "Stats accumulate since the last pg_stat_statements reset.",
        },
        findings,
    )


def _suggest_index_columns(conn, findings: list[dict]) -> None:
    """Fill in the index column for missing-index findings from the
    statement statistics, when available. Best effort: without statement
    stats (or the privileges to read them) the placeholder fix stays."""
    if not findings:
        return
    mysql = conn.engine == db.MYSQL
    q = queries_mysql if mysql else queries
    has_stats = q.HAS_STATEMENT_DIGESTS if mysql else q.HAS_PG_STAT_STATEMENTS
    tables = sorted({f["table"].split(".", 1)[-1] for f in findings})
    try:
        if not conn.fetch_one(has_stats):
            return
        statements = conn.fetch_all(q.WORKLOAD_STATEMENTS)
        columns = conn.fetch_all(
            q.TABLE_COLUMNS, {"tables": tuple(tables) if mysql else tables}
        )
    except Exception:
        conn.rollback()
        return
    columns_by_table: dict[str, set[str]] = {}
    for c in columns:
        key = f"{c['schemaname']}.{c['table_name']}"
        columns_by_table.setdefault(key, set()).add(str(c["column_name"]).lower())
    analysis.enrich_missing_index_findings(
        findings, statements, columns_by_table, engine=conn.engine
    )


def _missing_indexes(conn) -> tuple[dict, list[dict]]:
    if conn.engine == db.MYSQL:
        rows = conn.fetch_all(queries_mysql.FULL_TABLE_SCANS)
        findings = analysis.analyze_mysql_missing_indexes(rows)
        _suggest_index_columns(conn, findings)
        return (
            {
                "suspect_tables": findings,
                "checked_tables": len(rows),
                "note": (
                    "Heuristic: >=10k rows, full scans read >=100k rows, "
                    "and >=5 full passes over the table."
                ),
            },
            findings,
        )
    rows = conn.fetch_all(queries.SEQ_SCAN_HEAVY)
    findings = analysis.analyze_missing_indexes(rows)
    _suggest_index_columns(conn, findings)
    return (
        {
            "suspect_tables": findings,
            "checked_tables": len(rows),
            "note": (
                "Heuristic: >10k live rows, >=50 seq scans, and seq scans "
                "outnumbering index scans by more than 3:1."
            ),
        },
        findings,
    )


def _table_bloat(conn) -> tuple[dict, list[dict]]:
    if conn.engine == db.MYSQL:
        rows = conn.fetch_all(queries_mysql.TABLE_FRAGMENTATION)
        findings = analysis.analyze_mysql_fragmentation(rows)
        return (
            {
                "fragmented_tables": findings,
                "checked_tables": len(rows),
                "note": (
                    "data_free share >= 10% (and >= 10 MiB free) is "
                    "reported; >= 25% is high."
                ),
            },
            findings,
        )
    rows = conn.fetch_all(queries.TABLE_STATS)
    findings = analysis.analyze_bloat(rows)
    return (
        {
            "bloated_tables": findings,
            "checked_tables": len(rows),
            "note": "Dead-tuple ratio >= 10% is reported; >= 25% is high.",
        },
        findings,
    )


def _index_usage(conn) -> tuple[dict, list[dict]]:
    if conn.engine == db.MYSQL:
        rows = conn.fetch_all(queries_mysql.UNUSED_INDEXES)
        findings = analysis.analyze_mysql_unused_indexes(rows)
        return (
            {
                "unused_indexes": findings,
                "checked_indexes": len(rows),
                "note": (
                    "From sys.schema_unused_indexes (stats since server "
                    "start). Primary-key and unique indexes are excluded."
                ),
            },
            findings,
        )
    rows = conn.fetch_all(queries.INDEX_USAGE)
    findings = analysis.analyze_index_usage(rows)
    return (
        {
            "unused_indexes": findings,
            "checked_indexes": len(rows),
            "note": (
                "Only indexes >= 1 MiB are reported. Verify stats are not "
                "freshly reset before dropping anything."
            ),
        },
        findings,
    )


# --- tools --------------------------------------------------------------------


def _health_report(conn) -> dict:
    overview = _overview(conn)
    slow_payload, slow = _slow_queries(
        conn, limit=10, min_calls=analysis.MIN_CALLS_FOR_SLOW_FINDING
    )
    slow = analysis.slow_query_findings(slow)
    _, missing = _missing_indexes(conn)
    _, bloat = _table_bloat(conn)
    _, unused = _index_usage(conn)
    notes = {}
    if not slow_payload.get("available", True):
        notes["slow_queries"] = slow_payload["message"]
    return report.build_report(
        conn.engine,
        overview,
        {
            "slow_queries": slow,
            "missing_indexes": missing,
            "table_bloat": bloat,
            "unused_indexes": unused,
        },
        notes=notes,
    )


def _write_card(rep: dict, card_path: str) -> dict:
    """Write the SVG card next to the report; never fail the report."""
    try:
        path = Path(card_path).expanduser().resolve()
        if path.suffix.lower() != ".svg":
            return {"card_error": "card_path must end in .svg"}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(card.render_card_svg(rep), encoding="utf-8")
        return {"card_path": str(path)}
    except Exception as exc:
        return {"card_error": f"Could not write the card: {exc}"}


@mcp.tool()
def health_report(
    database_url: str | None = None, card_path: str | None = None
) -> dict:
    """Run every health check in one call and return a single report:
    an overall score (0-100), findings sorted by severity, and a concrete
    suggested fix for each finding (SQL text, never executed). Works for
    MySQL and PostgreSQL; the engine is picked from the URL scheme.

    `report_text` is a ready-to-show Markdown report. Pass `card_path`
    (a path ending in .svg) to also write a visual summary card there."""
    rep = _run(database_url, _health_report)
    if card_path and "error" not in rep:
        rep.update(_write_card(rep, card_path))
    return rep


@mcp.tool()
def db_overview(database_url: str | None = None) -> dict:
    """Get a quick snapshot: server version, database size, active
    connection count, and the largest tables by total size."""
    return _run(database_url, _overview)


@mcp.tool()
def slow_queries(
    database_url: str | None = None, limit: int = 10, min_calls: int = 1
) -> dict:
    """List the slowest queries by mean execution time (MySQL:
    performance_schema statement digests; PostgreSQL: pg_stat_statements).
    Identical statement texts are merged; statements run fewer than
    `min_calls` times are skipped. If the statistics source is unavailable,
    returns instructions for enabling it instead of failing."""
    return _run(
        database_url, lambda conn: _slow_queries(conn, limit, min_calls)[0]
    )


@mcp.tool()
def missing_indexes(database_url: str | None = None) -> dict:
    """Find tables that are read mostly by full/sequential scans — the
    classic symptom of a missing index. When statement statistics are
    available, the suggested index names the column the workload filters
    or joins on most."""
    return _run(database_url, lambda conn: _missing_indexes(conn)[0])


@mcp.tool()
def table_bloat(database_url: str | None = None) -> dict:
    """Find bloated tables (PostgreSQL: dead-tuple ratio; MySQL: InnoDB
    fragmentation via data_free)."""
    return _run(database_url, lambda conn: _table_bloat(conn)[0])


@mcp.tool()
def index_usage(database_url: str | None = None) -> dict:
    """Find indexes that have never been used for a scan — they still cost
    write overhead and disk. Primary-key and unique indexes are excluded."""
    return _run(database_url, lambda conn: _index_usage(conn)[0])


def _cli_report(args) -> int:
    rep = _run(args.url, _health_report)
    if "error" in rep:
        print(rep["error"], file=sys.stderr)
        return 1
    if args.card:
        result = _write_card(rep, args.card)
        if "card_error" in result:
            print(result["card_error"], file=sys.stderr)
            return 1
        print(f"Card written to {result['card_path']}", file=sys.stderr)
    if args.json:
        Path(args.json).write_text(
            json.dumps(rep, indent=2, default=str), encoding="utf-8"
        )
    if args.output:
        Path(args.output).write_text(rep["report_text"] + "\n", encoding="utf-8")
    else:
        print(rep["report_text"])
    return 0


def main(argv: list[str] | None = None) -> None:
    """With no arguments: run the MCP server over stdio (what MCP clients
    launch). `db-health-mcp report ...` runs one health report from the
    command line instead."""
    import argparse

    parser = argparse.ArgumentParser(prog="db-health-mcp")
    sub = parser.add_subparsers(dest="command")
    rp = sub.add_parser("report", help="run health_report once and print it")
    rp.add_argument("--url", help="database URL (default: $DATABASE_URL)")
    rp.add_argument("--card", metavar="PATH.svg", help="also write the SVG card")
    rp.add_argument("--output", "-o", metavar="PATH.md",
                    help="write the Markdown report to a file instead of stdout")
    rp.add_argument("--json", metavar="PATH.json",
                    help="also write the full report as JSON")
    args = parser.parse_args(argv)
    if args.command == "report":
        # Windows consoles default to a legacy code page; the report has
        # non-ASCII characters (badges, dashes).
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        sys.exit(_cli_report(args))
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
