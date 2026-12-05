"""Tests for the Markdown report layout, the SVG card, and the CLI."""

import xml.dom.minidom
from datetime import date

from db_health_mcp import card, report, server

OVERVIEW = {
    "version": "8.0.46-0ubuntu0.24.04.5",
    "database_name": "healthdemo",
    "database_size": "19.1 MB",
    "active_connections": 2,
    "top_tables": [{"table": "healthdemo.logs", "size": "13.1 MB"}],
}


def _report(notes=None, **sections):
    base = {"slow_queries": [], "missing_indexes": [], "table_bloat": [],
            "unused_indexes": []}
    base.update(sections)
    return report.build_report("mysql", OVERVIEW, base, notes=notes)


def _f(sev, **kw):
    return {"severity": sev, "message": "msg", **kw}


# --- helpers -------------------------------------------------------------------

def test_short_version():
    assert report.short_version(
        "PostgreSQL 16.16 (Debian 16.16-1.pgdg13+1) on x86_64-pc-linux-gnu, "
        "compiled by gcc (Debian 14.2.0-19) 14.2.0, 64-bit"
    ) == "PostgreSQL 16.16"
    assert report.short_version("8.0.46-0ubuntu0.24.04.5") == "MySQL 8.0.46"
    assert report.short_version(None) == "unknown version"


def test_code_span_survives_backticks():
    assert report.code_span("public.orders") == "`public.orders`"
    # MySQL identifiers: fence must be longer than any backtick run (#13)
    assert report.code_span("SELECT `SLEEP` (?)") == "`` SELECT `SLEEP` (?) ``"


def test_code_block_uses_sql_fence():
    assert report.code_block("OPTIMIZE TABLE `a`.`b`;") == (
        "```sql\nOPTIMIZE TABLE `a`.`b`;\n```")
    assert report.code_block("x ``` y").startswith("````sql")


# --- per-check rollup --------------------------------------------------------------

def test_check_summaries_points_status_and_cap():
    r = _report(
        table_bloat=[_f("high", table=f"s.t{i}") for i in range(3)],  # 45 -> 30
        unused_indexes=[_f("info", table="s.t", index="i")],
        notes={"slow_queries": "not installed"},
    )
    checks = {c["check"]: c for c in r["summary"]["checks"]}
    assert checks["table_bloat"] == {
        "check": "table_bloat", "label": "Table bloat / fragmentation",
        "findings": 3, "points_lost": 30, "capped": True, "status": "high"}
    assert checks["unused_indexes"]["points_lost"] == 2
    assert checks["slow_queries"]["status"] == "not_checked"
    assert checks["missing_indexes"]["status"] == "ok"
    assert r["score"] == 100 - 30 - 2


# --- Markdown -------------------------------------------------------------------

def test_markdown_layout():
    r = _report(
        table_bloat=[_f("high", table="healthdemo.logs", advice="Rebuild it.",
                        suggested_fix="OPTIMIZE TABLE `healthdemo`.`logs`;")],
        slow_queries=[{"severity": "warning", "query": "SELECT `SLEEP` (?)",
                       "calls": 7, "mean_ms": 214.3, "total_ms": 1500.1,
                       "rows_per_call": 1.0, "advice": "Run EXPLAIN."}],
    )
    text = r["report_text"]
    assert text.startswith("# Database health report: 78/100 (grade B)")
    assert "MySQL 8.0.46 · database `healthdemo` · 19.1 MB" in text
    assert "| Table bloat / fragmentation | 🔴 HIGH | 1 | −15 |" in text
    assert "| Missing indexes | 🟢 OK | 0 | 0 |" in text
    assert "### 1. 🔴 HIGH · Table bloat / fragmentation: `healthdemo.logs`" in text
    assert "```sql\nOPTIMIZE TABLE `healthdemo`.`logs`;\n```" in text
    assert "**What to do:** Rebuild it." in text
    assert "### 2. 🟠 WARNING · Slow queries: `` SELECT `SLEEP` (?) ``" in text
    assert "Mean **214 ms** over 7 calls (1.5 s in total" in text
    # the old single-backtick rendering that broke MySQL fixes (#13)
    assert "`OPTIMIZE TABLE `healthdemo`" not in text


def test_markdown_capped_and_not_checked():
    r = _report(table_bloat=[_f("high", table=f"s.t{i}") for i in range(3)],
                notes={"slow_queries": "Enable performance_schema."})
    text = r["report_text"]
    assert "| −30 (capped) |" in text
    assert "| Slow queries | ⚪ not checked | 0 | 0 |" in text
    assert "- **Slow queries:** Enable performance_schema." in text


# --- SVG card ---------------------------------------------------------------------

def test_card_is_valid_svg_with_report_data():
    r = _report(table_bloat=[_f("high", table="s.t")],
                unused_indexes=[_f("info", table="s.t", index="i")] * 2)
    svg = card.render_card_svg(r, generated=date(2026, 12, 5))
    xml.dom.minidom.parseString(svg)  # well-formed
    assert ">81</text>" in svg and "grade B" in svg
    assert "MySQL 8.0.46 · healthdemo · 19.1 MB · 2026-12-05" in svg
    assert "HIGH · −15 pts" in svg
    assert "Unused indexes (2)" in svg and "INFO · −4 pts" in svg
    assert "OK</text>" in svg  # checks without findings


def test_card_bar_width_tracks_points_lost():
    r = _report(table_bloat=[_f("high", table=f"s.t{i}") for i in range(2)])
    svg = card.render_card_svg(r)
    bar_w = card.WIDTH - 232 - 32
    # 30 of 30 points -> full-width bar in the bloat colour
    assert f'width="{bar_w:.1f}" height="8" rx="4" fill="#f85149"' in svg


def test_card_escapes_text():
    ov = {**OVERVIEW, "database_name": "a<b&c"}
    r = report.build_report("mysql", ov, {"slow_queries": []})
    svg = card.render_card_svg(r)
    xml.dom.minidom.parseString(svg)
    assert "a&lt;b&amp;c" in svg


# --- tool + CLI ---------------------------------------------------------------------

def _fake_report(conn=None):
    return _report(table_bloat=[_f("high", table="s.t")])


def test_health_report_writes_card(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_run", lambda url, fn: _fake_report())
    out = tmp_path / "card.svg"
    rep = server.health_report("mysql://x", card_path=str(out))
    assert rep["card_path"] == str(out.resolve())
    xml.dom.minidom.parse(str(out))


def test_health_report_rejects_non_svg_card_path(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_run", lambda url, fn: _fake_report())
    rep = server.health_report("mysql://x", card_path=str(tmp_path / "x.png"))
    assert "card_error" in rep and "score" in rep
    assert not (tmp_path / "x.png").exists()


def test_cli_report(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(server, "_run", lambda url, fn: _fake_report())
    md, svg, js = tmp_path / "r.md", tmp_path / "c.svg", tmp_path / "r.json"
    try:
        server.main(["report", "--url", "mysql://x", "-o", str(md),
                     "--card", str(svg), "--json", str(js)])
    except SystemExit as exc:
        assert exc.code == 0
    assert md.read_text(encoding="utf-8").startswith("# Database health report")
    xml.dom.minidom.parse(str(svg))
    assert '"score"' in js.read_text(encoding="utf-8")


def test_cli_report_error_exit_code(monkeypatch, capsys):
    monkeypatch.setattr(server, "_run", lambda url, fn: {"error": "nope"})
    try:
        server.main(["report"])
    except SystemExit as exc:
        assert exc.code == 1
    assert "nope" in capsys.readouterr().err
