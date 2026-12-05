"""The consolidated health report — this project's signature output.

`health_report` runs every check for the connected engine and folds the
results into one report: an overall score, a severity-sorted findings
list, and a concrete suggested fix per finding (as SQL text — the server
is read-only and never executes fixes).

Scoring heuristic (deliberately simple and documented):

- Start at 100.
- Each finding deducts by severity: high -15, warning -7, info -2.
- Deductions from any single check category are capped at 30 points, so
  one bad category cannot mask (or fake) the state of the others.
- The score floors at 0. Grades: A >= 90, B >= 75, C >= 60, D >= 40,
  F < 40.

This is a triage score, not a measurement: it exists so an agent (or a
human skimming) can rank databases and watch the number move over time.
"""

from __future__ import annotations

import re

SEVERITY_ORDER = {"high": 0, "warning": 1, "info": 2}
SEVERITY_DEDUCTION = {"high": 15, "warning": 7, "info": 2}
CATEGORY_DEDUCTION_CAP = 30

CHECK_LABELS = {
    "slow_queries": "Slow queries",
    "missing_indexes": "Missing indexes",
    "table_bloat": "Table bloat / fragmentation",
    "unused_indexes": "Unused indexes",
}


def grade_for(score: int) -> str:
    if score >= 90:
        return "A"
    if score >= 75:
        return "B"
    if score >= 60:
        return "C"
    if score >= 40:
        return "D"
    return "F"


def compute_score(findings: list[dict]) -> int:
    """Score a flat findings list (each finding carries a `check` key)."""
    per_category: dict[str, int] = {}
    for f in findings:
        deduction = SEVERITY_DEDUCTION.get(f.get("severity"), 0)
        category = f.get("check", "other")
        per_category[category] = per_category.get(category, 0) + deduction
    total = sum(min(d, CATEGORY_DEDUCTION_CAP) for d in per_category.values())
    return max(0, 100 - total)


def sort_findings(findings: list[dict]) -> list[dict]:
    """Severity first (high > warning > info); stable within a severity."""
    return sorted(
        findings, key=lambda f: SEVERITY_ORDER.get(f.get("severity"), 99)
    )


def build_report(
    engine: str,
    overview: dict,
    sections: dict[str, list[dict]],
    notes: dict[str, str] | None = None,
) -> dict:
    """Assemble the report dict from per-check findings lists.

    `sections` maps a check name (see CHECK_LABELS) to its findings; every
    finding is tagged with its check so scoring and rendering can group it.
    """
    findings: list[dict] = []
    counts: dict[str, int] = {}
    for check, items in sections.items():
        counts[check] = len(items)
        for item in items:
            findings.append({**item, "check": check})
    findings = sort_findings(findings)
    score = compute_score(findings)

    by_severity = {"high": 0, "warning": 0, "info": 0}
    for f in findings:
        if f.get("severity") in by_severity:
            by_severity[f["severity"]] += 1

    report = {
        "engine": engine,
        "score": score,
        "grade": grade_for(score),
        "overview": overview,
        "summary": {
            "total_findings": len(findings),
            "by_severity": by_severity,
            "by_check": counts,
            "checks": check_summaries(findings, list(sections), notes or {}),
        },
        "findings": findings,
        "notes": notes or {},
    }
    report["report_text"] = render_markdown(report)
    return report


def check_summaries(
    findings: list[dict], checks: list[str], notes: dict[str, str]
) -> list[dict]:
    """Per-check rollup shared by the Markdown report and the SVG card.

    `points_lost` is what the check actually costs the score (after the
    per-category cap); `status` is the worst severity, "ok", or
    "not_checked" when the check could not run (it then has a note).
    """
    out = []
    for check in checks:
        items = [f for f in findings if f.get("check") == check]
        raw = sum(SEVERITY_DEDUCTION.get(f.get("severity"), 0) for f in items)
        lost = min(raw, CATEGORY_DEDUCTION_CAP)
        if items:
            status = min(
                (f.get("severity") for f in items),
                key=lambda sev: SEVERITY_ORDER.get(sev, 99),
            )
        elif check in notes:
            status = "not_checked"
        else:
            status = "ok"
        out.append(
            {
                "check": check,
                "label": CHECK_LABELS.get(check, check),
                "findings": len(items),
                "points_lost": lost,
                "capped": raw > CATEGORY_DEDUCTION_CAP,
                "status": status,
            }
        )
    return out


# --- Markdown rendering ---------------------------------------------------------

SEVERITY_BADGE = {
    "high": "🔴 HIGH",
    "warning": "🟠 WARNING",
    "info": "🔵 INFO",
    "ok": "🟢 OK",
    "not_checked": "⚪ not checked",
}


def short_version(version: str | None) -> str:
    """'PostgreSQL 16.16 (Debian ...) on x86_64-pc-linux-gnu, compiled by
    gcc ...' -> 'PostgreSQL 16.16'; MySQL '8.0.46-0ubuntu0.24.04.5' ->
    'MySQL 8.0.46'."""
    if not version:
        return "unknown version"
    m = re.match(r"PostgreSQL\s+[\d.]+\w*", version)
    if m:
        return m.group(0)
    m = re.match(r"(\d+\.\d+\.\d+)", version)
    if m:
        return f"MySQL {m.group(1)}"
    return version.split(" ")[0]


def code_span(text: str) -> str:
    """Inline code that survives backticks inside `text` (MySQL quotes
    identifiers with them). CommonMark: use a fence longer than the longest
    backtick run, padded with spaces when the text touches a backtick."""
    text = " ".join(str(text).split())
    longest = max((len(r) for r in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    if longest:
        text = f" {text} "
    return f"{fence}{text}{fence}"


def code_block(text: str, lang: str = "sql") -> str:
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}{lang}\n{text.strip()}\n{fence}"


def _shorten(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _finding_subject(f: dict) -> str:
    if f.get("index") and f.get("table"):
        return f"{code_span(f['index'])} on {code_span(f['table'])}"
    if f.get("table"):
        return code_span(f["table"])
    if f.get("query"):
        return code_span(_shorten(f["query"], 70))
    return ""


def _slow_query_metrics(f: dict) -> str:
    total = f.get("total_ms") or 0
    total_txt = f"{total / 1000:,.1f} s" if total >= 1000 else f"{total:,.0f} ms"
    return (
        f"Mean **{f.get('mean_ms', 0):,.0f} ms** over {int(f.get('calls') or 0):,} "
        f"calls ({total_txt} in total, {f.get('rows_per_call', 0):,} rows per call)."
    )


def render_markdown(report: dict) -> str:
    ov = report["overview"]
    s = report["summary"]
    sev = s["by_severity"]

    facts = [short_version(ov.get("version"))]
    if ov.get("database_name"):
        facts.append(f"database {code_span(ov['database_name'])}")
    if ov.get("database_size"):
        facts.append(ov["database_size"])
    if ov.get("active_connections") is not None:
        n = ov["active_connections"]
        facts.append(f"{n} connection{'s' if n != 1 else ''}")
    if ov.get("top_tables"):
        top = ov["top_tables"][0]
        facts.append(f"largest table {code_span(top['table'])} ({top['size']})")

    lines = [
        f"# Database health report: {report['score']}/100 (grade {report['grade']})",
        "",
        " · ".join(facts),
        "",
    ]
    if s["total_findings"]:
        lines.append(
            f"**{s['total_findings']} finding{'s' if s['total_findings'] != 1 else ''}**: "
            f"{sev['high']} high, {sev['warning']} warning, {sev['info']} info."
        )
    else:
        lines.append("**No issues found** by the checks that ran.")

    lines += ["", "| Check | Status | Findings | Points lost |", "| --- | --- | ---: | ---: |"]
    for c in s.get("checks", []):
        lost = f"−{c['points_lost']}" if c["points_lost"] else "0"
        if c["capped"]:
            lost += " (capped)"
        lines.append(
            f"| {c['label']} | {SEVERITY_BADGE.get(c['status'], c['status'])} "
            f"| {c['findings']} | {lost} |"
        )

    if report["findings"]:
        lines += ["", "## Findings"]
    for i, f in enumerate(report["findings"], 1):
        label = CHECK_LABELS.get(f.get("check"), f.get("check", "Check"))
        badge = SEVERITY_BADGE.get(f.get("severity"), str(f.get("severity", "?")).upper())
        subject = _finding_subject(f)
        lines += ["", f"### {i}. {badge} · {label}" + (f": {subject}" if subject else ""), ""]
        if f.get("check") == "slow_queries" and f.get("query"):
            lines += [_slow_query_metrics(f), "", code_block(f["query"])]
        elif f.get("message"):
            lines.append(f["message"])
        if f.get("advice") and f.get("advice") != f.get("message"):
            lines += ["", f"**What to do:** {f['advice']}"]
        if f.get("suggested_fix"):
            lines += ["", code_block(f["suggested_fix"])]

    notes = report.get("notes") or {}
    if notes:
        lines += ["", "## Notes", ""]
        for check, note in notes.items():
            lines.append(f"- **{CHECK_LABELS.get(check, check)}:** {note}")

    lines += [
        "",
        "---",
        "",
        "_Score: start at 100; each finding costs 15 (high), 7 (warning) or "
        f"2 (info) points, capped at {CATEGORY_DEDUCTION_CAP} per check. "
        "Suggested fixes are never executed._",
    ]
    return "\n".join(lines)
