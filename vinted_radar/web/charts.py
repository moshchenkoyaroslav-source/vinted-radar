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


# ------------------------------------------------------------------ 📊 аналитика
SERIES = ["var(--s1)", "var(--s2)", "var(--s3)"]     # не больше трёх линий на графике


def sold_curve(series: list[dict], days: int = 30) -> str:
    """Доля проданных к дню N (1 − Каплан–Мейер). series: [{name, curve, until}], ≤ 3.

    curve — [(день, доля_проданных)], until — до какого дня есть наблюдения. Линии — SVG,
    растянутый по блоку; подписи — обычный HTML, чтобы текст не масштабировался."""
    import json
    series = [s for s in series if s.get("curve") is not None][:3]
    if not series:
        return ""

    def px(d):          # % по горизонтали
        return min(max(d, 0), days) / days * 100

    def py(v):          # % сверху
        return (1 - v) * 100

    out = [f'<figure class="viz km" data-days="{days}">']
    if len(series) > 1:
        out.append('<div class="legend">' + "".join(
            f'<span><i class="key" style="background:{SERIES[i]}"></i>{escape(s["name"])}</span>'
            for i, s in enumerate(series)) + "</div>")
    out.append('<div class="km-plot"><div class="km-area" tabindex="0" role="img" '
               'aria-label="Доля проданных по дням; стрелками — по дням">')
    svg = ['<svg viewBox="0 0 1000 1000" preserveAspectRatio="none" aria-hidden="true">']
    for v in (0, 0.25, 0.5, 0.75, 1):
        y = py(v) * 10
        svg.append(f'<line class="grid{" base" if v == 0 else ""}" x1="0" x2="1000" y1="{y:.1f}" '
                   f'y2="{y:.1f}" vector-effect="non-scaling-stroke"/>')
        out.append(f'<span class="yt" style="top:{py(v):.2f}%">{v * 100:.0f} %</span>')
    for d in (0, 7, 14, 21, 30):
        if d <= days:
            out.append(f'<span class="xt" style="left:{px(d):.2f}%">{d} дн.</span>')
    ends, data = [], []
    for i, s in enumerate(series):
        until = min(max(s.get("until") or 0, 0), days)
        pts = [(t, v) for t, v in s["curve"] if t <= until]
        d = f"M0,{py(0) * 10:.1f}"
        last = 0.0
        for t, v in pts:
            d += f" H{px(t) * 10:.1f} V{py(v) * 10:.1f}"
            last = v
        d += f" H{px(until) * 10:.1f}"
        svg.append(f'<path class="line" d="{d}" stroke="{SERIES[i]}" vector-effect="non-scaling-stroke"/>')
        out.append(f'<i class="dot" style="left:{px(until):.2f}%;top:{py(last):.2f}%;'
                   f'background:{SERIES[i]}"></i>')
        ends.append((py(last), px(until), s["name"], last))
        data.append({"name": s["name"], "pts": [[round(t, 3), round(v, 4)] for t, v in pts],
                     "until": until, "color": SERIES[i]})
    ys = sorted(e[0] for e in ends)
    if all(b - a >= 9 for a, b in zip(ys, ys[1:])):        # подписи у концов — если не слипаются
        for y, x, name, last in ends:
            label = f"{last * 100:.0f} % {name[:18]}" if len(series) > 1 else f"{last * 100:.0f} %"
            out.append(f'<span class="end" style="left:{x:.2f}%;top:{y:.2f}%">{escape(label)}</span>')
    svg.append('<line class="cross" x1="0" x2="0" y1="0" y2="1000" visibility="hidden" '
               'vector-effect="non-scaling-stroke"/></svg>')
    out.insert(out.index('<div class="km-plot"><div class="km-area" tabindex="0" role="img" '
                         'aria-label="Доля проданных по дням; стрелками — по дням">') + 1, "".join(svg))
    out.append('</div><div class="viz-tip" hidden></div></div>')
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    out.append(f'<script type="application/json">{payload}</script></figure>')
    return "".join(out)


def share_bars(rows: list[tuple[str, float | None, str]], color: str = "var(--s1)") -> str:
    """Горизонтальные полоски долей 0…1: [(подпись, доля, подсказка)]. Подписи — HTML."""
    if not rows:
        return ""
    out = ['<div class="viz hbars">']
    for label, v, tip in rows:
        w = 0 if v is None else max(0.0, min(v, 1.0)) * 100
        val = "—" if v is None else f"{v * 100:.0f} %"
        out.append(f'<div class="hrow" tabindex="0" data-tip="{escape(tip)}">'
                   f'<span class="hl">{escape(label)}</span>'
                   f'<span class="track"><i style="width:{w:.1f}%;background:{color}"></i>'
                   f'<b>{val}</b></span></div>')
    out.append("</div>")
    return "".join(out)
