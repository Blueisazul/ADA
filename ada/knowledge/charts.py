"""
Declarative Local SVG Chart Generator for ADA Data & Knowledge AI (Phase 4.2 & 4.4).
100% offline, zero CDN, XSS-safe (html.escape), WCAG-accessible SVG output.
"""

from __future__ import annotations

import html
from typing import Any, Dict, List, Optional

from ada.knowledge.models import ChartSpec, QueryResult


def _to_float(val: Any) -> Optional[float]:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        return float(str(val))
    except Exception:
        return None


def build_chart(
    result: QueryResult,
    *,
    chart_type: str = "bar",
    x_field: Optional[str] = None,
    y_field: Optional[str] = None,
    title: str = "",
) -> ChartSpec:
    """
    Builds a declarative ChartSpec and renders a clean, accessible local SVG
    from a QueryResult without any external charting CDN.
    """
    ctype = (chart_type or "bar").strip().lower()
    if ctype not in ("bar", "line", "kpi"):
        ctype = "bar"

    cols = list(result.columns or [])
    if not cols or not result.rows:
        return ChartSpec(chart_type=ctype, title=title or "No Data", x_field="", y_field="", points=[], svg="")

    # Infer x_field (first column) and y_field (first numeric column) if omitted
    x_idx = cols.index(x_field) if (x_field and x_field in cols) else 0
    if y_field and y_field in cols:
        y_idx = cols.index(y_field)
    else:
        y_idx = 0
        for ci in range(len(cols)):
            if ci != x_idx and _to_float(result.rows[0][ci]) is not None:
                y_idx = ci
                break

    eff_x = cols[x_idx]
    eff_y = cols[y_idx]
    points: List[Dict[str, Any]] = []
    for row in result.rows[:40]:
        yv = _to_float(row[y_idx])
        if yv is None:
            continue
        points.append({"x": str(row[x_idx]), "y": yv})

    eff_title = title or f"{eff_y} by {eff_x}"
    svg = _render_svg(ctype, eff_title, eff_x, eff_y, points)
    return ChartSpec(
        chart_type=ctype,
        title=eff_title,
        x_field=eff_x,
        y_field=eff_y,
        points=points,
        svg=svg,
    )


def _render_svg(
    chart_type: str,
    title: str,
    x_field: str,
    y_field: str,
    points: List[Dict[str, Any]],
) -> str:
    safe_title = html.escape(title)
    if not points:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 160" role="img" aria-label="{safe_title}">'
            f'<text x="24" y="84" fill="currentColor" font-size="14">No numeric data available for {safe_title}</text>'
            "</svg>"
        )

    if chart_type == "kpi":
        val = points[0]["y"]
        label = html.escape(points[0]["x"])
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 140" role="img" aria-label="{safe_title}">'
            f'<title>{safe_title}</title>'
            f'<rect x="4" y="4" width="412" height="132" rx="10" fill="none" stroke="currentColor" stroke-opacity="0.2" />'
            f'<text x="24" y="42" fill="currentColor" font-size="13" opacity="0.75">{safe_title} ({label})</text>'
            f'<text x="24" y="98" fill="#1d4ed8" font-size="36" font-weight="700">{val:,.2f}</text>'
            "</svg>"
        )

    width, height = 640, 280
    pad_l, pad_r, pad_t, pad_b = 58, 20, 38, 46
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    max_y = max(max(p["y"] for p in points), 1.0)
    min_y = min(min(p["y"] for p in points), 0.0)
    span_y = max(max_y - min_y, 1e-6)

    parts: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" aria-label="{safe_title}">',
        f"<title>{safe_title}</title>",
        f'<text x="{pad_l}" y="22" fill="currentColor" font-size="14" font-weight="600">{safe_title}</text>',
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + plot_h}" stroke="currentColor" stroke-opacity="0.35" />',
        f'<line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{width - pad_r}" y2="{pad_t + plot_h}" stroke="currentColor" stroke-opacity="0.35" />',
        f'<text x="{pad_l - 8}" y="{pad_t + 10}" text-anchor="end" fill="currentColor" font-size="11" opacity="0.75">{max_y:,.1f}</text>',
        f'<text x="{pad_l - 8}" y="{pad_t + plot_h}" text-anchor="end" fill="currentColor" font-size="11" opacity="0.75">{min_y:,.1f}</text>',
    ]

    n = len(points)
    slot = plot_w / max(n, 1)

    if chart_type == "line":
        coords: List[str] = []
        for i, p in enumerate(points):
            cx = pad_l + (i + 0.5) * slot
            cy = pad_t + plot_h - ((p["y"] - min_y) / span_y) * plot_h
            coords.append(f"{cx:.1f},{cy:.1f}")
            lbl = html.escape(p["x"][:12])
            parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="4" fill="#1d4ed8" />')
            parts.append(f'<text x="{cx:.1f}" y="{pad_t + plot_h + 18}" text-anchor="middle" fill="currentColor" font-size="11">{lbl}</text>')
        parts.append(f'<polyline fill="none" stroke="#1d4ed8" stroke-width="2.5" points="{" ".join(coords)}" />')
    else:
        bar_w = max(min(slot * 0.65, 56.0), 8.0)
        for i, p in enumerate(points):
            cx = pad_l + (i + 0.5) * slot
            bx = cx - bar_w / 2.0
            bh = ((p["y"] - min_y) / span_y) * plot_h
            by = pad_t + plot_h - bh
            lbl = html.escape(p["x"][:12])
            parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{max(bh, 1.0):.1f}" rx="4" fill="#1d4ed8" />')
            parts.append(f'<text x="{cx:.1f}" y="{max(by - 5, pad_t + 10):.1f}" text-anchor="middle" fill="currentColor" font-size="11">{p["y"]:,.1f}</text>')
            parts.append(f'<text x="{cx:.1f}" y="{pad_t + plot_h + 18}" text-anchor="middle" fill="currentColor" font-size="11">{lbl}</text>')

    parts.append("</svg>")
    return "".join(parts)
