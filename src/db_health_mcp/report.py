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
        },
        "findings": findings,
        "notes": notes or {},
    }
    report["report_text"] = render_markdown(report)
    return report


def render_markdown(report: dict) -> str:
    ov = report["overview"]
    lines = [
        f"# Database health report ({report['engine']})",
        "",
        f"**Score: {report['score']}/100 (grade {report['grade']})**",
        "",
        f"- Server: {ov.get('version', 'unknown')}",
        f"- Database size: {ov.get('database_size', 'unknown')}",
        f"- Active connections: {ov.get('active_connections', 'unknown')}",
    ]
    if ov.get("top_tables"):
        top = ov["top_tables"][0]
        lines.append(f"- Largest table: {top['table']} ({top['size']})")
    s = report["summary"]
    lines += [
        "",
        f"Findings: {s['total_findings']} "
        f"({s['by_severity']['high']} high, "
        f"{s['by_severity']['warning']} warning, "
        f"{s['by_severity']['info']} info)",
    ]
    if not report["findings"]:
        lines += ["", "No issues found by the checks that ran."]
    for f in report["findings"]:
        label = CHECK_LABELS.get(f.get("check"), f.get("check", "Check"))
        subject = f.get("table") or f.get("index") or ""
        if not subject and f.get("query"):
            subject = f"`{f['query'][:80]}`"
        lines += ["", f"## [{f.get('severity', '?').upper()}] {label}: {subject}", ""]
        body = f.get("message")
        if body:
            lines.append(body)
        if f.get("advice") and f.get("advice") != body:
            lines.append(f["advice"])
        if f.get("suggested_fix"):
            lines += ["", f"Suggested fix: `{f['suggested_fix']}`"]
    for check, note in (report.get("notes") or {}).items():
        lines += ["", f"_{CHECK_LABELS.get(check, check)}: {note}_"]
    return "\n".join(lines)
