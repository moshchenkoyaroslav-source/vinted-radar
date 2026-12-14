"""Маленькие SVG-графики без библиотек (лёгкие для Pi)."""
from __future__ import annotations

from html import escape


def bars(values: list[float], labels: list[str] | None = None, width: int = 640,
         height: int = 120, color: str = "var(--accent)") -> str:
    """Столбики: SVG тянется по ширине, подписи — обычным HTML (не искажаются)."""
    if not values:
        return ""
    vmax = max(values) or 1
    n = len(values)
    bw = width / n
    parts = [f'<div class="barchart"><svg class="bars" viewBox="0 0 {width} {height}" '
             f'preserveAspectRatio="none">']
    for i, v in enumerate(values):
        h = max((v / vmax) * height, 1.5 if v else 0)
        title = f"{labels[i]}: {v:g}" if labels else f"{v:g}"
        parts.append(f'<rect x="{i * bw + 1:.1f}" y="{height - h:.1f}" width="{max(bw - 2, 1):.1f}" '
                     f'height="{h:.1f}" fill="{color}" rx="1"><title>{escape(title)}</title></rect>')
    parts.append("</svg>")
    if labels:
        step = max(1, n // 8)
        parts.append('<div class="bars-x">')
        for i in range(n):
            parts.append(f"<span>{escape(labels[i]) if i % step == 0 else ''}</span>")
        parts.append("</div>")
    parts.append(f'<div class="bars-max">max {vmax:g}</div></div>')
    return "".join(parts)


def step_line(points: list[tuple[float, float]], width: int = 640, height: int = 140,
              color: str = "var(--accent)", unit: str = "") -> str:
    """Ступенчатая линия (цена меняется скачками)."""
    if len(points) < 1:
        return ""
    if len(points) == 1:
        points = points + [(points[0][0] + 1, points[0][1])]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    if y1 == y0:
        y0, y1 = y0 * 0.9, y1 * 1.1 + 1
    pad = 24

    def px(x):
        return pad + (x - x0) / ((x1 - x0) or 1) * (width - 2 * pad)

    def py(y):
        return height - pad / 2 - (y - y0) / (y1 - y0) * (height - pad)

    d = f"M{px(xs[0]):.1f},{py(ys[0]):.1f}"
    for (xa, ya), (xb, yb) in zip(points, points[1:]):
        d += f" H{px(xb):.1f} V{py(yb):.1f}"
    out = [f'<svg class="chart" viewBox="0 0 {width} {height}">',
           f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2"/>']
    for x, y in points:
        out.append(f'<circle cx="{px(x):.1f}" cy="{py(y):.1f}" r="3" fill="{color}">'
                   f"<title>{y:g}{unit}</title></circle>")
    out.append(f'<text x="2" y="12" font-size="10" fill="currentColor" opacity=".6">{y1:g}{unit}</text>')
    out.append(f'<text x="2" y="{height - 2}" font-size="10" fill="currentColor" opacity=".6">'
               f"{y0:g}{unit}</text></svg>")
    return "".join(out)
