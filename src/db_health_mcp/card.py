"""SVG summary card for a health report.

`render_card_svg(report)` turns the dict built by `report.build_report`
into a self-contained SVG: the score as a ring gauge, and one bar per
check showing the points it costs (out of the per-check cap). Everything
on the card comes from the report; nothing is decorative data.

The SVG has no external fonts, images or scripts, so it renders the same
in a browser, on GitHub, and in an image viewer.
"""

from __future__ import annotations

from datetime import date
from xml.sax.saxutils import escape

from .report import CATEGORY_DEDUCTION_CAP, short_version

WIDTH = 680
ROW_TOP = 128
ROW_STEP = 58

BG = "#0d1117"
BORDER = "#30363d"
TRACK = "#262c36"
TEXT = "#e6edf3"
MUTED = "#8b949e"

STATUS_COLOR = {
    "high": "#f85149",
    "warning": "#d29922",
    "info": "#58a6ff",
    "ok": "#3fb950",
    "not_checked": "#6e7681",
}
STATUS_LABEL = {
    "high": "HIGH",
    "warning": "WARNING",
    "info": "INFO",
    "ok": "OK",
    "not_checked": "NOT CHECKED",
}
GRADE_COLOR = {
    "A": "#3fb950",
    "B": "#3fb950",
    "C": "#d29922",
    "D": "#db6d28",
    "F": "#f85149",
}
FONT = (
    "font-family=\"-apple-system, BlinkMacSystemFont, 'Segoe UI', "
    "Helvetica, Arial, sans-serif\""
)


def _t(x, y, text, size, color, weight="normal", anchor="start") -> str:
    return (
        f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" '
        f'font-weight="{weight}" text-anchor="{anchor}">{escape(str(text))}</text>'
    )


def render_card_svg(report: dict, generated: date | None = None) -> str:
    ov = report.get("overview", {})
    checks = report["summary"].get("checks", [])
    score, grade = report["score"], report["grade"]
    sev = report["summary"]["by_severity"]
    height = ROW_TOP + ROW_STEP * max(len(checks), 3) + 30

    subtitle = [short_version(ov.get("version"))]
    if ov.get("database_name"):
        subtitle.append(str(ov["database_name"]))
    if ov.get("database_size"):
        subtitle.append(str(ov["database_size"]))
    subtitle.append((generated or date.today()).isoformat())

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" '
        f'height="{height}" viewBox="0 0 {WIDTH} {height}" role="img" '
        f'aria-label="Database health report: score {score} of 100, grade {grade}">',
        f'<g {FONT}>',
        f'<rect x="0.5" y="0.5" width="{WIDTH - 1}" height="{height - 1}" '
        f'rx="14" fill="{BG}" stroke="{BORDER}"/>',
        _t(32, 48, "Database health report", 22, TEXT, "600"),
        _t(32, 74, " · ".join(subtitle), 13, MUTED),
    ]

    # Score ring: the arc covers score/100 of the circle, from 12 o'clock.
    cx, cy, r = 116, ROW_TOP + (ROW_STEP * max(len(checks), 3)) / 2 - 12, 72
    circumference = 2 * 3.14159265 * r
    filled = circumference * max(0, min(score, 100)) / 100
    color = GRADE_COLOR.get(grade, MUTED)
    parts += [
        f'<circle cx="{cx}" cy="{cy:.1f}" r="{r}" fill="none" stroke="{TRACK}" '
        f'stroke-width="10"/>',
        f'<circle cx="{cx}" cy="{cy:.1f}" r="{r}" fill="none" stroke="{color}" '
        f'stroke-width="10" stroke-linecap="round" '
        f'stroke-dasharray="{filled:.1f} {circumference:.1f}" '
        f'transform="rotate(-90 {cx} {cy:.1f})"/>',
        _t(cx, cy + 8, score, 42, TEXT, "700", "middle"),
        _t(cx, cy + 30, "/ 100", 13, MUTED, anchor="middle"),
        _t(cx, cy + 49, f"grade {grade}", 13, color, "600", "middle"),
    ]

    # One row per check: label, status, points lost, bar = lost / cap.
    x0, bar_w = 232, WIDTH - 232 - 32
    for i, c in enumerate(checks):
        y = ROW_TOP + i * ROW_STEP
        status = c["status"]
        col = STATUS_COLOR.get(status, MUTED)
        lost = c["points_lost"]
        right = STATUS_LABEL.get(status, status.upper())
        if lost:
            right += f" · −{lost} pts"
        if c["findings"] > 1:
            label = f"{c['label']} ({c['findings']})"
        else:
            label = c["label"]
        fill_w = bar_w * min(lost, CATEGORY_DEDUCTION_CAP) / CATEGORY_DEDUCTION_CAP
        parts += [
            _t(x0, y, label, 15, TEXT),
            _t(x0 + bar_w, y, right, 13, col, "600", "end"),
            f'<rect x="{x0}" y="{y + 12}" width="{bar_w}" height="8" rx="4" '
            f'fill="{TRACK}"/>',
        ]
        if fill_w > 0:
            parts.append(
                f'<rect x="{x0}" y="{y + 12}" width="{max(fill_w, 8):.1f}" '
                f'height="8" rx="4" fill="{col}"/>'
            )

    foot = (
        f"{report['summary']['total_findings']} findings "
        f"({sev['high']} high, {sev['warning']} warning, {sev['info']} info)"
        f" · bars: points lost per check, max {CATEGORY_DEDUCTION_CAP}"
    )
    parts += [_t(32, height - 20, foot, 11, MUTED), "</g>", "</svg>"]
    return "\n".join(parts) + "\n"
