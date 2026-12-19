"""Аналитика рынка для перепродажи: продаётся ли, за сколько, как быстро, сколько остаётся.

Данные — выборка `sample` (вещи, которые радар перепроверяет) и всё, что видели
📊-наблюдения. Методы:
- время до продажи — кривая Каплана–Мейера: вещи, которые ещё висят или удалены, не
  выкидываются, а учитываются как «не продано по крайней мере N дней» (цензурирование).
  Момент продажи — середина между последней проверкой «висит» и первой «продано»;
- доверительные интервалы: для доли проданных — формула Гринвуда, для медианной цены —
  бутстрэп;
- цена продажи — последняя цена проданной вещи. Это верхняя граница: торг в личке Vinted
  не показывает, поэтому дальше вычитается обычная скидка `haggle_pct`.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from ..util import median, now
from .market import quantile
from .research import SEG_VERSION, brand_key, category_of, segment_of

DAY = 86400.0
PRICE_BUCKETS = [(0, 0.8, "дешевле рынка на 20 %+"), (0.8, 0.95, "чуть дешевле рынка"),
                 (0.95, 1.1, "по рынку"), (1.1, 99, "дороже рынка на 10 %+")]
MIN_SOLD = 10          # продаж в сегменте, чтобы делать выводы
MIN_SAMPLE = 30        # вещей в выборке сегмента
CAPTURE = 0.25         # из подходящих объявлений успеваете купить примерно каждое 4-е


# ================================================================ статистика
def kaplan_meier(durations: list[float], events: list[int]) -> list[tuple[float, float, float]]:
    """[(t, S(t), стандартная ошибка)] — доля ещё не проданных к моменту t."""
    pairs = sorted(zip(durations, events))
    n = len(pairs)
    out: list[tuple[float, float, float]] = []
    s, gw, i = 1.0, 0.0, 0
    while i < n:
        t = pairs[i][0]
        d = c = 0
        while i < n and pairs[i][0] == t:
            d += pairs[i][1]
            c += 1
            i += 1
        at_risk = n - (i - c)
        if d:
            s *= 1 - d / at_risk
            if at_risk > d:
                gw += d / (at_risk * (at_risk - d))
            out.append((t, s, s * math.sqrt(gw)))
    return out


def surv_at(curve, t: float) -> tuple[float, float]:
    """S(t) и ошибка; до первой продажи S = 1."""
    s, se = 1.0, 0.0
    for ti, si, sei in curve:
        if ti > t:
            break
        s, se = si, sei
    return s, se


def km_median(curve) -> float | None:
    for t, s, _ in curve:
        if s <= 0.5:
            return t
    return None


def bootstrap_median(vals: list[float], n: int = 300, seed: int = 7) -> tuple[float, float] | None:
    """95 % интервал медианы. До 60 значений — бутстрэп; больше — по порядковым статистикам
    (биномиальный интервал без предположений о распределении): то же, но без 300 пересортировок."""
    m = len(vals)
    if m < 5:
        return None
    if m > 60:
        s = sorted(vals)
        half = 1.96 * math.sqrt(m) / 2
        return s[max(0, int(m / 2 - half))], s[min(m - 1, int(math.ceil(m / 2 + half)))]
    rng = random.Random(seed)
    meds = sorted(median(rng.choices(vals, k=m)) for _ in range(n))
    return meds[int(n * 0.025)], meds[int(n * 0.975) - 1]


# ================================================================ данные
@dataclass
class Obs:
    """Одна вещь выборки — строка для анализа."""
    item_id: int
    brand: str
    model: str | None
    size: str | None
    condition_id: int | None
    catalog_id: int | None
    source: str
    first_price: float | None
    last_price: float | None
    outcome: str
    days: float                   # до продажи или до последнего «висит»
    event: int                    # 1 — продано
    favourites: int | None
    rel: float | None = None      # цена / медиана сегмента


def fill_kinds(db, rows) -> tuple[dict[int, str | None], dict[int, str | None]]:
    """id → (модель/тип вещи, категория). Посчитанное хранится в items.seg и items.kind:
    заголовков за месяц — сотни тысяч, а Pi разбирает их в разы медленнее ноутбука.
    Словари поменялись (SEG_VERSION) — пересчёт."""
    if db.get_setting("seg_version") != SEG_VERSION:
        db.x("UPDATE items SET seg=NULL, kind=NULL")
        db.set_setting("seg_version", SEG_VERSION)
        rows = [{**dict(r), "seg": None, "kind": None} for r in rows]
    segs, kinds, todo = {}, {}, []
    for r in rows:
        keys = r.keys()
        s, k = r["seg"], (r["kind"] if "kind" in keys else "")
        if s is None or k is None:
            s = segment_of(r["brand"], r["title"]) or ""
            k = category_of(r["brand"], r["title"]) or ""
            todo.append((s, k, r["id"]))
        segs[r["id"]] = s or None
        kinds[r["id"]] = k or None
    if todo:
        with db.tx():
            db.conn.executemany("UPDATE items SET seg=?, kind=? WHERE id=?", todo)
    return segs, kinds


def fill_segs(db, rows) -> dict[int, str | None]:
    return fill_kinds(db, rows)[0]


def load_obs(db, days: int = 90, source: str | None = "research", t: float | None = None) -> list[Obs]:
    t = t or now()
    sql = """SELECT s.*, i.id, i.brand, i.title, i.seg, i.kind, i.size, i.condition_id, i.catalog_id,
                    i.favourites
             FROM sample s JOIN items i ON i.id=s.item_id WHERE s.enrolled_at >= ?"""
    args: list = [t - days * DAY]
    if source:
        sql += " AND s.source=?"
        args.append(source)
    rows = db.q(sql, args)
    segs = fill_segs(db, rows)
    out = []
    for r in rows:
        listed = r["listed_at"] or r["enrolled_at"]
        if r["outcome"] == "sold":
            seen_alive = r["last_active"] or listed
            sold_at = (seen_alive + (r["ended_at"] or r["last_check"] or seen_alive)) / 2
            dur, ev = sold_at - listed, 1
        elif r["outcome"] == "deleted":
            dur, ev = (r["last_active"] or listed) - listed, 0
        else:
            dur, ev = (r["last_check"] or r["last_active"] or listed) - listed, 0
        out.append(Obs(r["item_id"], r["brand"] or "—", segs[r["id"]], r["size"],
                       r["condition_id"], r["catalog_id"], r["source"], r["first_price"],
                       r["last_price"], r["outcome"], max(dur, 0) / DAY, ev,
                       r["last_favourites"] if r["last_favourites"] is not None else r["favourites"]))
    return out


def asks(db, research_ids: list[int], days: int = 30, t: float | None = None) -> list[tuple]:
    """(id, brand, title, price, first_seen, модель/тип, категория) объявлений, которые сохранили
    📊-наблюдения (без «поднятых» старых и без тех, что сверх research_max_per_hour)."""
    if not research_ids:
        return []
    t = t or now()
    marks = ",".join("?" * len(research_ids))
    rows = db.q(f"""SELECT DISTINCT i.id, i.brand, i.title, i.price, i.first_seen, i.seg, i.kind
                    FROM items i
                    JOIN watch_items wi ON wi.item_id=i.id
                    WHERE wi.watch_id IN ({marks}) AND wi.state='seen'
                      AND i.first_seen >= ? AND i.price > 0""",
                [*research_ids, t - days * DAY])
    segs, kinds = fill_kinds(db, rows)
    return [(r["id"], r["brand"], r["title"], r["price"], r["first_seen"], segs[r["id"]],
             kinds[r["id"]]) for r in rows]


# ================================================================ сегменты
@dataclass
class Segment:
    brand: str
    model: str | None
    n: int = 0                    # вещей в выборке
    sold: int = 0
    deleted: int = 0
    listings_week: float = 0.0    # объявлений в неделю (что видели 📊-наблюдения)
    ask_median: float | None = None
    ask_p25: float | None = None
    sold_median: float | None = None
    sold_ci: tuple | None = None
    cut_before_sale: float | None = None   # насколько снижали цену до продажи, доля
    p7: float | None = None
    p30: float | None = None
    p30_ci: tuple | None = None
    days_median: float | None = None
    likes_sold: float | None = None
    likes_unsold: float | None = None
    curve: list = field(default_factory=list)
    follow: float = 0.0           # сколько дней наблюдаем самую давнюю вещь
    buckets: list = field(default_factory=list)   # [(подпись, n, p7, p30)]
    econ: "Economics | None" = None
    verdict: str = "data"
    reason: str = ""
    label: str | None = None      # своя подпись («Находки радара»)

    @property
    def key(self) -> str:
        return f"{self.brand}|{self.model or ''}"

    def sold_curve(self) -> list[tuple[float, float]]:
        """[(день, доля проданных)] для графика."""
        return [(t, 1 - s) for t, s, _ in self.curve]

    @property
    def title(self) -> str:
        if self.label:
            return self.label
        return f"{self.brand} {self.model}" if self.model else f"{self.brand} (все)"


@dataclass
class Economics:
    buy: float
    buy_total: float              # с защитой покупателя, доставкой, упаковкой
    sell: float
    profit: float
    roi: float
    expected: float               # с учётом риска не продать за 30 дней
    per_hour: float
    capital_days: float | None
    deals_week: float             # объявлений по цене покупки в неделю


def _p(curve, days: float) -> tuple[float, tuple]:
    s, se = surv_at(curve, days)
    return 1 - s, (max(0.0, 1 - s - 1.96 * se), min(1.0, 1 - s + 1.96 * se))


def build_segment(brand: str, model: str | None, obs: list[Obs], ask_rows: list[tuple],
                  settings, ask_days: float = 30, coverage: float = 1.0) -> Segment:
    """ask_days — за сколько дней ask_rows; coverage — какую долю новых объявлений бренда
    📊-наблюдение успело увидеть (у массовых брендов за опрос выкладывают больше страницы)."""
    per_week = 7 / max(ask_days, 1.0) / min(max(coverage, 0.05), 1.0)
    seg = Segment(brand, model, n=len(obs))
    seg.sold = sum(o.event for o in obs)
    seg.deleted = sum(o.outcome == "deleted" for o in obs)
    prices = sorted(r[3] for r in ask_rows if r[3])
    if prices:
        seg.ask_median = quantile(prices, 0.5)
        seg.ask_p25 = quantile(prices, 0.25)
        seg.listings_week = len(prices) * per_week
    elif obs:
        fp = sorted(o.first_price for o in obs if o.first_price)
        if fp:
            seg.ask_median, seg.ask_p25 = quantile(fp, 0.5), quantile(fp, 0.25)
    sold_prices = [o.last_price for o in obs if o.event and o.last_price]
    if sold_prices:
        seg.sold_median = median(sold_prices)
        seg.sold_ci = bootstrap_median(sold_prices)
        cuts = [(o.first_price - o.last_price) / o.first_price for o in obs
                if o.event and o.first_price and o.last_price and o.first_price > 0]
        seg.cut_before_sale = median(cuts) if cuts else None
    if obs:
        seg.curve = kaplan_meier([o.days for o in obs], [o.event for o in obs])
        seg.follow = max(o.days for o in obs)
        seg.p7 = _p(seg.curve, 7)[0]
        seg.p30, seg.p30_ci = _p(seg.curve, 30)
        seg.days_median = km_median(seg.curve)
        ls = [o.favourites for o in obs if o.event and o.favourites is not None]
        lu = [o.favourites for o in obs if not o.event and o.outcome != "deleted" and o.favourites is not None]
        seg.likes_sold = median(ls) if ls else None
        seg.likes_unsold = median(lu) if lu else None
        if seg.ask_median:
            for o in obs:     # rel уже задан — относительно медианы своей модели (см. segments)
                if o.rel is None and o.first_price:
                    o.rel = o.first_price / seg.ask_median
            for lo, hi, label in PRICE_BUCKETS:
                b = [o for o in obs if o.rel is not None and lo <= o.rel < hi]
                if b:
                    c = kaplan_meier([o.days for o in b], [o.event for o in b])
                    seg.buckets.append((label, len(b), _p(c, 7)[0], _p(c, 30)[0]))
    seg.econ = economics(seg, prices, settings, per_week)
    seg.verdict, seg.reason = verdict(seg, settings)
    return seg


def economics(seg: Segment, prices: list[float], settings, per_week: float = 7 / 30
              ) -> Economics | None:
    """Если купить на 💰-уровне (ниже медианы на deal_pct) и продать по цене продаж минус торг."""
    if not seg.ask_median or not seg.sold_median:
        return None
    deal = float(settings["deal_pct"] or 20) / 100
    buy = seg.ask_median * (1 - deal)
    ship = float(settings["default_shipping"] or 0)
    pack = float(settings["packaging_cost"] or 0)
    buy_total = buy + 0.70 + 0.05 * buy + ship + pack          # защита покупателя Vinted ≈ 0,70 € + 5 %
    sell = seg.sold_median * (1 - float(settings["haggle_pct"] or 0) / 100)
    profit = sell - buy_total                                   # продавец на Vinted комиссию не платит
    p30 = seg.p30 if seg.p30 is not None else 0.0
    expected = p30 * profit + (1 - p30) * (profit - 0.25 * sell)   # не ушло за месяц → −25 %
    minutes = max(float(settings["flip_minutes"] or 40), 1)
    deals_week = sum(1 for p in prices if p <= buy) * per_week if prices else 0.0
    return Economics(round(buy, 2), round(buy_total, 2), round(sell, 2), round(profit, 2),
                     profit / buy_total if buy_total else 0.0, round(expected, 2),
                     round(expected / (minutes / 60), 2),
                     (seg.days_median + 7) if seg.days_median is not None else None, deals_week)


def verdict(seg: Segment, settings) -> tuple[str, str]:
    if seg.sold < MIN_SOLD or seg.n < MIN_SAMPLE:
        return "data", f"мало данных: {seg.sold} продаж из {MIN_SOLD}, {seg.n} вещей из {MIN_SAMPLE}"
    e = seg.econ
    if e is None:
        return "data", "нет цен объявлений — нужно 📊-наблюдение за брендом"
    target = float(settings["hourly_target"] or 0)
    if e.profit <= 0:
        return "no", f"не окупается: продажа ≈ {e.sell:.0f} €, покупка со всеми расходами ≈ {e.buy_total:.0f} €"
    if e.per_hour < target:
        return "weak", f"прибыль есть, но ≈ {e.per_hour:.0f} €/ч — ниже вашей цели {target:.0f} €/ч"
    if (seg.p30 or 0) < 0.4:
        return "slow", f"за месяц продаётся только {100 * (seg.p30 or 0):.0f} % — деньги зависают"
    if e.deals_week * CAPTURE < 0.5:
        return "rare", f"выгодных объявлений мало: ≈ {e.deals_week:.1f} в неделю"
    return "yes", f"≈ {e.expected:.0f} € с вещи, ≈ {e.per_hour:.0f} €/ч"


VERDICT_LABEL = {"yes": "✅ стоит", "weak": "⚠️ мало за час", "slow": "🐢 медленно",
                 "rare": "🔍 редко", "no": "❌ не окупается", "data": "⏳ мало данных"}


def segments(db, settings, research_ids: list[int], days: int = 90, min_n: int = 5,
             source: str | None = "research") -> list[Segment]:
    """Сегменты «бренд + модель» и «бренд целиком», лучшие сверху."""
    obs = load_obs(db, days, source)
    ask_rows = asks(db, research_ids, 30)
    cov = coverage_by_brand(db, research_ids, 30)
    by_brand: dict[str, list[Obs]] = {}
    for o in obs:
        by_brand.setdefault(brand_key(o.brand), []).append(o)
    asks_by: dict[str, list[tuple]] = {}
    seg_of: dict[int, str | None] = {}
    for r in ask_rows:
        asks_by.setdefault(brand_key(r[1]), []).append(r)
        seg_of[r[0]] = r[5]
    out = []
    for bk, group in by_brand.items():
        name = _display_brand(group)
        a = asks_by.get(bk, [])
        # сбор мог начаться меньше 30 дней назад: делим на реальный срок, а не на 30
        span = min(30.0, max(1.0, (now() - min(r[4] for r in a)) / DAY)) if a else 30.0
        c = cov.get(bk, 1.0)
        # цена «дешевле/дороже рынка» — относительно своей модели: иначе у бренда с дорогими
        # и дешёвыми моделями «дорогие» окажутся просто другой моделью (парадокс Симпсона)
        by_model: dict[str, list[float]] = {}
        rows_by_model: dict[str, list[tuple]] = {}
        for r in a:
            m = seg_of[r[0]]
            if m:
                rows_by_model.setdefault(m, []).append(r)
                if r[3]:
                    by_model.setdefault(m, []).append(r[3])
        model_med = {m: median(p) for m, p in by_model.items() if len(p) >= 5}
        for o in group:
            med = model_med.get(o.model or "")
            if o.first_price and med:
                o.rel = o.first_price / med
        out.append(build_segment(name, None, group, a, settings, span, c))
        models: dict[str, list[Obs]] = {}
        for o in group:
            if o.model:
                models.setdefault(o.model, []).append(o)
        for m, mo in models.items():
            if len(mo) >= min_n:
                out.append(build_segment(name, m, mo, rows_by_model.get(m, []), settings, span, c))
    rank = {"yes": 0, "weak": 1, "slow": 2, "rare": 3, "no": 4, "data": 5}
    out.sort(key=lambda s: (rank[s.verdict], -(s.econ.per_hour if s.econ else -1e9), -s.n))
    return out


@dataclass
class PriceRow:
    brand: str
    seg: str | None              # модель/тип; None — бренд целиком или категория
    n: int
    p25: float
    p50: float
    p75: float
    last_week: float | None = None   # медиана за последние 7 дней — видно, дорожает ли
    cat: str | None = None           # категория («шапки и кепки») — строка «бренд × категория»


def price_table(db, research_ids: list[int], days: int = 30, min_n: int = 10,
                t: float | None = None) -> list[PriceRow]:
    """Цены объявлений (что просят) по бренду и по модели/типу: 25 % · медиана · 75 %.
    Считается по всем сохранённым объявлениям 📊-наблюдений, продажи для этого не нужны."""
    t = t or now()
    groups: dict[tuple, list[tuple[float, float]]] = {}      # (бренд, модель/тип, категория)
    names: dict[str, dict[str, int]] = {}
    for r in asks(db, research_ids, days, t):
        bk = brand_key(r[1])
        names.setdefault(bk, {}).setdefault(r[1] or "—", 0)
        names[bk][r[1] or "—"] += 1
        groups.setdefault((bk, None, None), []).append((r[3], r[4]))
        if r[5]:
            groups.setdefault((bk, r[5], None), []).append((r[3], r[4]))
        if r[6]:
            groups.setdefault((bk, None, r[6]), []).append((r[3], r[4]))
    out = []
    for (bk, seg, cat), vals in groups.items():
        if len(vals) < min_n:
            continue
        prices = sorted(v[0] for v in vals)
        recent = sorted(v[0] for v in vals if v[1] >= t - 7 * DAY)
        out.append(PriceRow(max(names[bk], key=names[bk].get), seg, len(prices),
                            quantile(prices, 0.25), quantile(prices, 0.5), quantile(prices, 0.75),
                            quantile(recent, 0.5) if len(recent) >= 5 else None, cat))
    out.sort(key=lambda r: (r.brand.lower(), r.seg is not None, r.cat is not None, -r.n))
    return out


def coverage_by_brand(db, research_ids: list[int], days: int = 30, t: float | None = None
                      ) -> dict[str, float]:
    """Доля новых объявлений бренда, которую видели 📊-наблюдения (1.0 — все).

    Пишется после каждого опроса (research_polls): seen — сколько новых увидели, est — сколько их
    было на самом деле (если в выдаче не нашлось ни одной знакомой вещи, оценка по разбросу id)."""
    if not research_ids:
        return {}
    t = t or now()
    marks = ",".join("?" * len(research_ids))
    seen: dict[str, list[int]] = {}
    for r in db.q(f"""SELECT watch_id, SUM(seen), SUM(est) FROM research_polls
                      WHERE watch_id IN ({marks}) AND ts >= ? GROUP BY watch_id""",
                  [*research_ids, t - days * DAY]):
        w = db.watch(r[0])
        if w is None or not r[2]:
            continue
        acc = seen.setdefault(brand_key(w.brand_names[0] if w.brand_names else w.name), [0, 0])
        acc[0] += r[1] or 0
        acc[1] += r[2]
    return {k: max(0.05, min(1.0, a / b)) for k, (a, b) in seen.items() if b}


def _display_brand(group: list[Obs]) -> str:
    names: dict[str, int] = {}
    for o in group:
        names[o.brand] = names.get(o.brand, 0) + 1
    return max(names, key=names.get)


# ================================================================ общий вывод
@dataclass
class Summary:
    verdict: str
    headline: str
    lines: list[str]
    weekly_profit: float = 0.0
    hourly: float = 0.0
    capital: float = 0.0
    plan: list = field(default_factory=list)      # [(сегмент, вещей в неделю, прибыль)]
    days_collected: float = 0.0
    sold_total: int = 0
    sample_total: int = 0
    own: dict | None = None


def own_results(db, settings) -> dict | None:
    """Ваши реальные сделки со склада: проверка прогноза фактом."""
    rows = db.q("SELECT * FROM deals WHERE sold_price IS NOT NULL")
    if not rows:
        return None
    profits = [r["sold_price"] - (r["bought_price"] or 0) - (r["costs"] or 0) for r in rows]
    days = [(r["sold_at"] - r["bought_at"]) / DAY for r in rows if r["sold_at"] and r["bought_at"]]
    minutes = max(float(settings["flip_minutes"] or 40), 1)
    avg = sum(profits) / len(profits)
    return {"n": len(rows), "avg_profit": avg, "total": sum(profits),
            "median_days": median(days) if days else None, "per_hour": avg / (minutes / 60)}


def summarize(db, settings, segs: list[Segment]) -> Summary:
    first = db.q1("SELECT MIN(enrolled_at) FROM sample")[0]
    days = (now() - first) / DAY if first else 0.0
    sold_total = db.q1("SELECT COUNT(*) FROM sample WHERE outcome='sold'")[0]
    total = db.q1("SELECT COUNT(*) FROM sample")[0]
    own = own_results(db, settings)
    target = float(settings["hourly_target"] or 0)
    hours = float(settings["hours_per_week"] or 0)
    minutes = max(float(settings["flip_minutes"] or 40), 1)
    capacity = hours * 60 / minutes
    good = [s for s in segs if s.verdict in ("yes", "weak") and s.econ and s.econ.expected > 0]
    good.sort(key=lambda s: -s.econ.per_hour)
    plan, left = [], capacity
    used_brands: set[str] = set()
    for s in good:
        if left <= 0.05:
            break
        if s.brand in used_brands:          # один сегмент на бренд: «все» уже включает модели
            continue
        n = min(left, s.econ.deals_week * CAPTURE)
        if n <= 0.05:
            continue
        plan.append((s, n, n * s.econ.expected))
        used_brands.add(s.brand)
        left -= n
    weekly = sum(p for _, _, p in plan)
    flips = sum(n for _, n, _ in plan)
    used_h = flips * minutes / 60
    hourly = weekly / used_h if used_h else 0.0
    capital = sum(n * s.econ.buy_total * ((s.econ.capital_days or 14) / 7) for s, n, _ in plan)
    lines = [f"Собрано: {days:.0f} дн., {total} вещей в выборке, из них продано {sold_total}."]
    if sold_total < 30 or days < 7:
        need = max(0, 30 - sold_total)
        pace = sold_total / days if days >= 1 else 0
        eta = f" (≈ через {math.ceil(need / pace)} дн. при нынешнем темпе)" if pace and need else ""
        head = "⏳ Пока рано делать вывод"
        lines.append(f"Нужно хотя бы 7 дней и 30 продаж в выборке — не хватает {need} продаж{eta}.")
        v = "data"
    elif not plan:
        head = "❌ По собранным данным перепродажа не окупает ваше время"
        lines.append(f"Ни один сегмент не даёт прибыли выше 0 с учётом расходов — или выгодных "
                     f"объявлений слишком мало. Цель: {target:.0f} €/ч, {minutes:.0f} мин на вещь.")
        v = "no"
    elif hourly >= target:
        head = f"✅ Стоит: ≈ {weekly:.0f} € в неделю за {used_h:.1f} ч (≈ {hourly:.0f} €/ч)"
        v = "yes"
    else:
        head = f"⚠️ Как подработка: ≈ {weekly:.0f} € в неделю, ≈ {hourly:.0f} €/ч — ниже цели {target:.0f} €/ч"
        v = "weak"
    if plan:
        lines.append(f"Что брать (до {capacity:.0f} вещей в неделю при {hours:g} ч и {minutes:.0f} мин на вещь):")
        for s, n, p in plan[:5]:
            e = s.econ
            lines.append(f"• {s.title}: ≈ {n:.1f}/нед. — покупать до {e.buy:.0f} €, продавать ≈ {e.sell:.0f} €, "
                         f"≈ {e.expected:.0f} € с вещи, уходит за ~{s.days_median or 0:.0f} дн.")
        lines.append(f"Денег в обороте нужно ≈ {capital:.0f} €.")
    if own:
        lines.append(f"Ваши сделки: продано {own['n']}, в среднем {own['avg_profit']:.0f} € с вещи "
                     f"(≈ {own['per_hour']:.0f} €/ч при {minutes:.0f} мин на вещь)"
                     + (f", продавали за ~{own['median_days']:.0f} дн." if own["median_days"] else "") + ".")
    return Summary(v, head, lines, weekly, hourly, capital, plan, days, sold_total, total, own)


def summary_text(s: Summary, segs: list[Segment], limit: int = 6) -> str:
    """Для Telegram (/research)."""
    from html import escape
    out = [f"<b>📊 {escape(s.headline)}</b>", *[escape(x) for x in s.lines]]
    shown = [g for g in segs if g.n >= MIN_SAMPLE or g.sold][:limit]
    if shown:
        out.append("\n<b>Сегменты</b> (продано за 30 дн. · медиана цены продажи · дней до продажи):")
        for g in shown:
            p30 = f"{100 * g.p30:.0f} %" if g.p30 is not None else "—"
            sp = f"{g.sold_median:.0f} €" if g.sold_median else "—"
            dm = f"{g.days_median:.1f}" if g.days_median is not None else "—"
            out.append(f"{VERDICT_LABEL[g.verdict]} {escape(g.title)}: {p30} · {sp} · {dm} · n={g.n}")
    return "\n".join(out)
