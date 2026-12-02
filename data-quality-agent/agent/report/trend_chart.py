"""Trend section of the HTML dashboard: one stat tile per changed metric.

Each tile follows the stat-tile contract: label, current value, change since
the last run, and a sparkline of the last runs (inline SVG, no scripts, so the
dashboard stays a single self-contained file). The line is drawn in the muted
ink and the current run's point in the accent; an alert is marked with an icon
and the word "alert", never by color alone. Every point has a native tooltip
(SVG <title>) with its run time and value, and every value shown in a tile is
also in the "Changes since last run" table of the task's report.
"""
from __future__ import annotations

import html
from typing import Any

from agent.report.trends import describe_key, fmt_change, fmt_value, series

MAX_TILES = 24
W, H, PAD = 160, 40, 6

_CSS = """
<style>
  .trend-summary { color: var(--muted); margin: 8px 0 16px; }
  .trend-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 12px; }
  .trend-tile { background: var(--surface2); border: 1px solid var(--border); border-radius: var(--radius); padding: 12px 14px; }
  .trend-label { color: var(--muted); font-size: 12px; }
  .trend-label code { color: var(--text); }
  .trend-value { color: var(--text); font-size: 20px; font-weight: 600; margin-top: 2px; }
  .trend-delta { color: var(--muted); font-size: 12px; }
  .trend-alert { color: var(--text); font-size: 12px; font-weight: 600; }
  .trend-alert .icon { color: var(--warn); }
  .trend-spark { display: block; margin-top: 8px; }
  .trend-spark .line { fill: none; stroke: var(--muted); stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
  .trend-spark .now { fill: var(--accent); stroke: var(--surface2); stroke-width: 2; }
  .trend-spark .hit { fill: transparent; }
  .trend-list { color: var(--text); margin: 12px 0 0 18px; font-size: 13px; }
</style>
"""


def sparkline(values: list[float | None], labels: list[str], key: str) -> str:
    """Inline SVG line through the known values; gaps where a run lacks the metric."""
    known = [v for v in values if v is not None]
    if not known:
        return ""
    lo, hi = min(known), max(known)
    span = hi - lo or 1.0
    n = len(values)

    def x(i: int) -> float:
        return PAD + (W - 2 * PAD) * (i / (n - 1) if n > 1 else 0.5)

    def y(v: float) -> float:
        # Flat series sit mid-height; otherwise the highest value at the top.
        return H / 2 if hi == lo else PAD + (H - 2 * PAD) * (1 - (v - lo) / span)

    paths, run = [], []
    for i, v in enumerate(values):
        if v is None:
            if run:
                paths.append(run)
            run = []
        else:
            run.append(f"{x(i):.1f},{y(v):.1f}")
    if run:
        paths.append(run)
    lines = "".join(f'<polyline class="line" points="{" ".join(p)}"/>' for p in paths if len(p) > 1)
    points = []
    for i, v in enumerate(values):
        if v is None:
            continue
        tip = html.escape(f"{labels[i]}: {fmt_value(key, v)}")
        cls = "now" if i == n - 1 else "hit"
        r = 4 if i == n - 1 else 7          # hit target larger than the line
        points.append(f'<circle class="{cls}" cx="{x(i):.1f}" cy="{y(v):.1f}" r="{r}"><title>{tip}</title></circle>')
    desc = html.escape(f"{describe_key(key)} over the last {n} runs: "
                       + ", ".join("—" if v is None else fmt_value(key, v) for v in values))
    return (f'<svg class="trend-spark" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" '
            f'aria-label="{desc}">{lines}{"".join(points)}</svg>')


def _tile(change: dict[str, Any], values: list[float | None], labels: list[str]) -> str:
    key = change["key"]
    task = key.split(".", 1)[0].replace("_", " ")
    label = html.escape(describe_key(key)).replace("`", "")
    alert = ('<div class="trend-alert"><span class="icon" aria-hidden="true">⚠</span> alert</div>'
             if change["alert"] else "")
    return (
        '<div class="trend-tile">'
        f'<div class="trend-label">{html.escape(task)} · {label}</div>'
        f'<div class="trend-value">{html.escape(fmt_value(key, change["after"]))}</div>'
        f'<div class="trend-delta">{html.escape(fmt_change(change))} since last run</div>'
        f"{alert}{sparkline(values, labels, key)}</div>"
    )


def render_trends_html(record: dict[str, Any], history: list[dict[str, Any]], cfg: dict[str, Any]) -> str:
    """The dashboard's Trends section, or "" when trends were not computed."""
    trends = record.get("trends")
    if trends is None:
        return ""
    head = '<section id="trends" class="task-section"><h2 class="section-title">Trends</h2><div class="section-body">'
    if trends.get("previous_run_at") is None:
        return (_CSS + head + '<p class="trend-summary">No earlier run of this CSV to compare with. '
                "Trends appear from the second run.</p></div></section>")

    runs = [*history, record]
    labels = [(r.get("run_at") or "?")[:16].replace("T", " ") + " UTC" for r in runs]
    changes = sorted(trends.get("changes", []), key=lambda c: (not c["alert"], -abs(c["relative"] or 1e9), c["key"]))
    shown = changes[:MAX_TILES]
    summary = (f"Compared with the run of {labels[-2] if len(labels) > 1 else '?'}: "
               f"{len(changes)} metric(s) changed, {trends.get('alerts', 0)} alert(s), "
               f"{len(trends.get('new_findings', []))} new and "
               f"{len(trends.get('resolved_findings', []))} resolved finding(s). "
               f"Lines show the last {len(runs)} runs.")
    if len(changes) > len(shown):
        summary += f" Showing the {len(shown)} largest changes; every change is in the task reports below."
    tiles = "".join(_tile(c, series(history, record, c["key"]), labels) for c in shown)
    body = f'<p class="trend-summary">{html.escape(summary)}</p>'
    if tiles:
        body += f'<div class="trend-grid">{tiles}</div>'
    items = ([f"New: {describe_key(k)}" for k in trends.get("new_findings", [])]
             + [f"Resolved: {describe_key(k)}" for k in trends.get("resolved_findings", [])]
             + [f"Column added: {c}" for c in trends.get("columns_added", [])]
             + [f"Column removed: {c}" for c in trends.get("columns_removed", [])])
    if items:
        body += '<ul class="trend-list">' + "".join(
            f"<li>{html.escape(i).replace('`', '')}</li>" for i in items) + "</ul>"
    return _CSS + head + body + "</div></section>"
