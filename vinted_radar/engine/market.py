"""Аналитика рынка по накопленным объявлениям: цены бренда/размера, тренд по неделям,
распределение цен, когда выкладывают, как быстро уходит, обзор брендов и недельный отчёт."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from html import escape

from ..notify.schedule import tz
from ..util import fmt_money, median, now

SIZE_RE = re.compile(r"^(xxs|xs|s|m|l|xl|xxl|xxxl|[2-6]xl|\d{2}(?:[.,]5)?|\d{2}/\d{2}|w\d{2}(?:/?l\d{2})?|"
                     r"one ?size|os)$", re.I)
WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def quantile(sorted_vals: list[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def split_brand_size(text: str) -> tuple[str, str | None]:
    """«Stone Island L» → ("Stone Island", "L"); «Nike 42.5» → ("Nike", "42.5")."""
    parts = text.split()
    if len(parts) >= 2 and SIZE_RE.match(parts[-1]):
        return " ".join(parts[:-1]), parts[-1].upper().replace(",", ".")
    return text.strip(), None


@dataclass
class MarketStats:
    brand: str
    size: str | None
    days: int
    n: int = 0
    median: float | None = None
    q1: float | None = None
    q3: float | None = None
    lo: float | None = None
    hi: float | None = None
    avg_likes: float | None = None
    trend_pct: float | None = None             # медиана за 7 дн. против предыдущих 7 дн.
    weekly: list = field(default_factory=list)       # [(ts начала недели, медиана, n)]
    hist: list = field(default_factory=list)         # [(подпись, количество)]
    heat: list = field(default_factory=list)         # 7×24: когда появлялись новые
    sizes: list = field(default_factory=list)        # [(размер, n, медиана)]
    conditions: list = field(default_factory=list)   # [(состояние, n, медиана)]
    sold_n: int = 0
    sold_hours: float | None = None            # медиана: сколько часов до продажи/резерва
    best_hours: list = field(default_factory=list)   # [(день, час, n)]

    def to_dict(self) -> dict:
        return asdict(self)


def _rows(db, brand: str, size: str | None, since: float):
    sql = ("SELECT id, title, size, condition, condition_id, COALESCE(total_price, price) p, "
           "favourites, first_seen, status, status_at FROM items "
           "WHERE brand=? COLLATE NOCASE AND first_seen>=? AND COALESCE(total_price, price) > 0")
    args: list = [brand, since]
    if size:
        sql += " AND size=? COLLATE NOCASE"
        args.append(size)
    return db.q(sql, args)


def market_stats(db, settings, brand: str, size: str | None = None, days: int = 30) -> MarketStats:
    zone = tz(settings["timezone"])
    t = now()
    st = MarketStats(brand=brand, size=size or None, days=days)
    rows = _rows(db, brand, size, t - days * 86400)
    prices = sorted(r["p"] for r in rows)
    st.n = len(prices)
    if not prices:
        return st
    st.median = median(prices)
    st.q1, st.q3 = quantile(prices, 0.25), quantile(prices, 0.75)
    st.lo, st.hi = prices[0], prices[-1]
    likes = [r["favourites"] for r in rows if r["favourites"] is not None]
    st.avg_likes = round(sum(likes) / len(likes), 1) if likes else None

    recent = [r["p"] for r in rows if r["first_seen"] >= t - 7 * 86400]
    before = [r["p"] for r in _rows(db, brand, size, t - 14 * 86400) if r["first_seen"] < t - 7 * 86400]
    if len(recent) >= 5 and len(before) >= 5:
        st.trend_pct = round((median(recent) / median(before) - 1) * 100, 1)

    # по неделям (понедельник — начало)
    weeks: dict[float, list[float]] = {}
    for r in rows:
        d = datetime.fromtimestamp(r["first_seen"], zone)
        start = (d - timedelta(days=d.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        weeks.setdefault(start.timestamp(), []).append(r["p"])
    st.weekly = [(k, round(median(v), 2), len(v)) for k, v in sorted(weeks.items())]

    # распределение: до 10 корзин между 5-м и 95-м перцентилями
    a, b = quantile(prices, 0.05), quantile(prices, 0.95)
    if b - a < 1:
        st.hist = [(fmt_money(st.median), st.n)]
    else:
        step = _nice_step((b - a) / 8)
        start = int(a // step) * step
        last = int((b - start) // step)
        counts = [0] * (last + 1)
        for p in prices:                     # выбросы — в крайние корзины
            counts[min(max(int((p - start) // step), 0), last)] += 1
        st.hist = [(f"{start + i * step:g}–{start + (i + 1) * step:g}", c)
                   for i, c in enumerate(counts)]

    # когда появляются новые (по моменту, когда опросчик их нашёл; без «тихого» первого прохода)
    sql = ("SELECT wi.created_at FROM watch_items wi JOIN items i ON i.id=wi.item_id "
           "WHERE i.brand=? COLLATE NOCASE AND wi.created_at>=? AND wi.state!='seeded'")
    args: list = [brand, t - days * 86400]
    if size:
        sql += " AND i.size=? COLLATE NOCASE"
        args.append(size)
    heat = [[0] * 24 for _ in range(7)]
    seen_at = db.q(sql + " GROUP BY wi.item_id", args)
    for r in seen_at:
        d = datetime.fromtimestamp(r[0], zone)
        heat[d.weekday()][d.hour] += 1
    st.heat = heat
    cells = sorted(((heat[wd][h], wd, h) for wd in range(7) for h in range(24)), reverse=True)
    st.best_hours = [(WEEKDAYS[wd], h, c) for c, wd, h in cells[:3] if c > 0]

    def groups(key):
        g: dict[str, list[float]] = {}
        for r in rows:
            g.setdefault(key(r) or "—", []).append(r["p"])
        return sorted(((k, len(v), round(median(v), 2)) for k, v in g.items()),
                      key=lambda x: -x[1])[:12]
    from ..vinted.models import CONDITIONS
    if not size:
        st.sizes = groups(lambda r: r["size"])
    st.conditions = groups(lambda r: CONDITIONS.get(r["condition_id"]) or r["condition"])

    sold = [(r["status_at"] - r["first_seen"]) / 3600 for r in rows
            if r["status"] in ("sold", "reserved") and r["status_at"] and r["status_at"] > r["first_seen"]]
    st.sold_n = len(sold)
    if len(sold) >= 3:
        st.sold_hours = round(median(sold), 1)
    return st


def cheapest_now(db, brand: str, size: str | None, below: float | None, limit: int = 8):
    """Самые дешёвые активные объявления дешевле нижнего квартиля — «где купить»."""
    if below is None:
        return []
    sql = ("SELECT * FROM items WHERE brand=? COLLATE NOCASE AND status='active' "
           "AND COALESCE(total_price, price) <= ? AND last_seen>=? "
           "AND id NOT IN (SELECT item_id FROM hidden)")
    args: list = [brand, below, now() - 3 * 86400]
    if size:
        sql += " AND size=? COLLATE NOCASE"
        args.append(size)
    return db.q(sql + " ORDER BY COALESCE(total_price, price) LIMIT ?", args + [limit])


def brands_overview(db, days: int = 7, limit: int = 15) -> list[dict]:
    """Бренды с наибольшим числом объявлений за период: медиана и изменение к прошлому периоду."""
    t = now()
    cur = db.q("""SELECT brand, COUNT(*) n, GROUP_CONCAT(COALESCE(total_price, price)) ps
                  FROM items WHERE brand IS NOT NULL AND brand!='' AND first_seen>=?
                  AND COALESCE(total_price, price) > 0
                  GROUP BY brand COLLATE NOCASE ORDER BY n DESC LIMIT ?""", (t - days * 86400, limit))
    out = []
    for r in cur:
        prices = [float(x) for x in (r["ps"] or "").split(",") if x]
        prev = [x[0] for x in db.q("""SELECT COALESCE(total_price, price) FROM items
                                      WHERE brand=? COLLATE NOCASE AND first_seen>=? AND first_seen<?
                                      AND COALESCE(total_price, price) > 0""",
                                   (r["brand"], t - 2 * days * 86400, t - days * 86400))]
        med = median(prices)
        trend = round((med / median(prev) - 1) * 100, 1) if len(prices) >= 5 and len(prev) >= 5 else None
        out.append({"brand": r["brand"], "n": r["n"], "median": round(med, 2) if med else None,
                    "prev_n": len(prev), "trend_pct": trend})
    return out


def _nice_step(raw: float) -> float:
    for s in (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000):
        if raw <= s:
            return float(s)
    return float(round(raw, -3))


def _trend(p: float | None) -> str:
    if p is None:
        return ""
    if abs(p) < 3:
        return " → без изменений"
    return f" {'↗️' if p > 0 else '↘️'} {p:+.0f}%"


# ================================================================ тексты для Telegram
def market_text(st: MarketStats) -> str:
    title = escape(st.brand + (f", размер {st.size}" if st.size else ""))
    if not st.n:
        return (f"<b>Рынок: {title}</b>\nЗа {st.days} дн. объявлений не видел. Радар знает только то, "
                "что попадалось в наблюдениях: добавьте наблюдение по этому бренду.")
    lines = [f"<b>Рынок: {title}</b> · {st.days} дн., {st.n} объявл.",
             f"Медиана <b>{fmt_money(st.median)}</b>{_trend(st.trend_pct)}",
             f"Обычно {fmt_money(st.q1)} – {fmt_money(st.q3)} · от {fmt_money(st.lo)} до {fmt_money(st.hi)}"]
    if st.q1:
        lines.append(f"💰 Выгодно — дешевле {fmt_money(st.q1)}")
    if st.sold_hours is not None:
        lines.append(f"⏱ Уходит в среднем за {_hours(st.sold_hours)} (по {st.sold_n} проданным)")
    if st.avg_likes is not None:
        lines.append(f"♥ В среднем {st.avg_likes:g} лайков")
    if st.best_hours:
        lines.append("🕐 Чаще выкладывают: " + ", ".join(f"{d} {h}:00" for d, h, _ in st.best_hours))
    if st.sizes:
        lines.append("Размеры: " + ", ".join(f"{escape(s)} ({n}, {fmt_money(m)})" for s, n, m in st.sizes[:6]))
    return "\n".join(lines)


def overview_text(rows: list[dict], days: int = 7) -> str:
    if not rows:
        return "Данных пока нет — радар накапливает цены из наблюдений."
    lines = [f"<b>Рынок за {days} дн.</b> (объявлений · медиана · к прошлой неделе)"]
    for r in rows[:12]:
        lines.append(f"• {escape(r['brand'])}: {r['n']} · {fmt_money(r['median'])}{_trend(r['trend_pct'])}")
    lines.append("\nПодробно: /market Бренд [размер], например /market Carhartt L")
    return "\n".join(lines)


def _hours(h: float) -> str:
    return f"{h:.0f} ч" if h < 48 else f"{h / 24:.1f} дн."


def weekly_report_text(db, settings, ai_spent: float | None = None) -> str:
    t = now()
    since = t - 7 * 86400
    c = db.q1("""SELECT SUM(state!='seeded') new, SUM(state='matched') m FROM watch_items
                 WHERE created_at>=?""", (since,))
    sent = db.q1("SELECT COUNT(*) FROM outbox WHERE kind='item' AND status='sent' AND sent_at>=?",
                 (since,))[0]
    lines = ["<b>📊 Неделя в vinted-radar</b>",
             f"Новых объявлений: {c['new'] or 0} · подошло: {c['m'] or 0} · прислано: {sent}"]
    best = db.q("""SELECT wi.deal_pct, i.title, i.url, i.total_price, i.status FROM watch_items wi
                   JOIN items i ON i.id=wi.item_id WHERE wi.state='matched' AND wi.created_at>=?
                   AND wi.deal_pct IS NOT NULL GROUP BY i.id ORDER BY wi.deal_pct DESC LIMIT 5""",
                (since,))
    if best:
        lines.append("\n<b>Лучшие находки</b>")
        for r in best:
            st = " · продано" if r["status"] == "sold" else ""
            lines.append(f'• −{r["deal_pct"]:.0f}% <a href="{escape(r["url"] or "")}">'
                         f'{escape((r["title"] or "")[:45])}</a> — {fmt_money(r["total_price"])}{st}')
    ov = brands_overview(db, 7, 8)
    moving = [r for r in ov if r["trend_pct"] is not None and abs(r["trend_pct"]) >= 3]
    if ov:
        lines.append("\n<b>Цены по брендам</b> (медиана, к прошлой неделе)")
        for r in ov:
            lines.append(f"• {escape(r['brand'])}: {fmt_money(r['median'])}{_trend(r['trend_pct'])}")
        if moving:
            top = max(moving, key=lambda r: abs(r["trend_pct"]))
            lines.append(f"Сильнее всего изменился {escape(top['brand'])}: {top['trend_pct']:+.0f}%")
    deals = db.q("SELECT * FROM deals WHERE bought_at>=? OR sold_at>=?", (since, since))
    if deals:
        bought = sum(1 for d in deals if d["bought_at"] and d["bought_at"] >= since)
        sold = [d for d in deals if d["sold_at"] and d["sold_at"] >= since and d["sold_price"]]
        profit = sum(d["sold_price"] - (d["bought_price"] or 0) - (d["costs"] or 0) for d in sold)
        lines.append(f"\n<b>Склад</b>: куплено {bought}, продано {len(sold)}"
                     + (f", прибыль {fmt_money(profit)}" if sold else ""))
    from .inventory import summarize
    stock = summarize(db.q("SELECT * FROM deals WHERE sold_price IS NULL AND sold_at IS NULL"))
    if stock.bought + stock.listed:
        lines.append(f"📦 В наличии {stock.bought + stock.listed} шт., заморожено {fmt_money(stock.capital)}"
                     + (f", {len(stock.stale)} лежат дольше 2 недель" if stock.stale else "") + " — /stock")
    if ai_spent:
        lines.append(f"🤖 AI-оценки: ${ai_spent:.2f} за неделю")
    from .trends import hot_keywords
    hot, _ = hot_keywords(db, 7, limit=3)
    if hot:
        lines.append("\n<b>🔥 В спросе</b> (лайков в сутки)")
        for h in hot:
            lines.append(f"• {escape(h.keyword)}" + (f" ({escape(h.brand)})" if h.brand and
                                                     h.brand.lower() not in h.keyword else "")
                         + f" — ♥ {h.likes_day:g}, {h.n} шт.")
    lines.append("\nПодробнее: /market · /hot · веб-интерфейс → Рынок")
    return "\n".join(lines)


def ai_spent_since(db, since: float) -> float:
    return float(db.q1("SELECT COALESCE(SUM(cost_usd),0) FROM ai_reviews WHERE created_at>=?",
                       (since,))[0] or 0)
