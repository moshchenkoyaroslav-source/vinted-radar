"""«Что сейчас в спросе»: модели и слова из названий, которые быстрее всего набирают лайки
и уходят. Считается по объявлениям, которые радар уже видел, — без лишних запросов к Vinted."""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from html import escape

from ..util import fmt_money, median, norm_text, now
from .market import SIZE_RE

STOP = {
    "und", "mit", "fur", "fuer", "the", "and", "with", "for", "von", "der", "die", "das", "den",
    "in", "im", "a", "an", "of", "zu", "wie", "auch", "nur", "sehr", "gut", "top", "neu", "new",
    "neuwertig", "getragen", "gr", "grosse", "groesse", "size", "taille", "herren", "damen", "men",
    "women", "mens", "womens", "man", "woman", "unisex", "kinder", "original", "orig", "echt",
    "selten", "rare", "np", "inkl", "versand", "fast", "kaum", "wenig", "condition", "zustand",
    "farbe", "color", "colour", "et", "le", "la", "de", "du", "en", "il", "di", "e", "y", "x",
    # цвета — не модель
    "schwarz", "weiss", "grau", "braun", "blau", "rot", "gruen", "gelb", "beige", "rosa", "lila",
    "dunkelblau", "hellblau", "navy", "black", "white", "grey", "gray", "brown", "blue", "red",
    "green", "yellow", "pink", "purple", "olive", "khaki", "creme", "cream", "bunt",
}


@dataclass
class HotKeyword:
    keyword: str
    n: int
    price: float | None          # медиана цены
    likes_day: float             # медиана лайков в сутки
    ratio: float                 # во сколько раз выше среднего по всем объявлениям
    sold: int                    # сколько из них радар видел проданными/в резерве
    brand: str | None            # самый частый бренд

    def to_dict(self) -> dict:
        return asdict(self)


def _tokens(title_norm: str, brand_norm: str) -> list[str]:
    btoks = set(brand_norm.split())
    out = []
    for t in title_norm.split():
        if t in STOP or t in btoks or SIZE_RE.match(t) or (len(t) < 2 and not t.isdigit()):
            out.append("")              # разрыв: биграммы не перепрыгивают через стоп-слова
            continue
        if t.isdigit() and len(t) == 1:
            out.append("")
            continue
        out.append(t)
    return out


def hot_keywords(db, days: int = 14, brand: str | None = None, min_count: int = 6,
                 limit: int = 12) -> tuple[list[HotKeyword], float | None]:
    """Возвращает (список, медиана лайков в сутки по всем объявлениям)."""
    t = now()
    sql = ("SELECT title_norm, brand, COALESCE(price, total_price) p, favourites, first_seen, "
           "last_seen, est_age_s, status FROM items WHERE first_seen>=? AND favourites IS NOT NULL "
           "AND title_norm IS NOT NULL AND title_norm != ''")
    args: list = [t - days * 86400]
    if brand:
        sql += " AND brand=? COLLATE NOCASE"
        args.append(brand)
    groups: dict[str, dict] = {}
    all_rates: list[float] = []
    for r in db.q(sql, args):
        age_h = ((r["last_seen"] or t) - r["first_seen"] + (r["est_age_s"] or 0)) / 3600
        if age_h < 6 or age_h > 24 * 21:   # слишком свежие (лайки ещё не набрались) или старые
            continue
        rate = r["favourites"] / age_h * 24
        all_rates.append(rate)
        bn = norm_text(r["brand"])
        toks = _tokens(r["title_norm"], bn)
        keys = {x for x in toks if x and len(x) >= 3}
        keys |= {f"{a} {b}" for a, b in zip(toks, toks[1:]) if a and b}
        for k in keys:
            g = groups.setdefault(k, {"rates": [], "prices": [], "sold": 0, "brands": {}})
            g["rates"].append(rate)
            if r["p"]:
                g["prices"].append(r["p"])
            if r["status"] in ("sold", "reserved"):
                g["sold"] += 1
            if r["brand"]:
                g["brands"][r["brand"]] = g["brands"].get(r["brand"], 0) + 1
    if not all_rates:
        return [], None
    base = median(all_rates) or 0.0
    items: list[HotKeyword] = []
    for k, g in groups.items():
        n = len(g["rates"])
        if n < min_count:
            continue
        lr = median(g["rates"]) or 0.0
        top_brand = max(g["brands"].items(), key=lambda x: x[1])[0] if g["brands"] else None
        items.append(HotKeyword(k, n, round(median(g["prices"]), 2) if g["prices"] else None,
                                round(lr, 2), round(lr / base, 1) if base > 0 else 0.0,
                                g["sold"], top_brand))
    # одно слово, которое почти всегда встречается в составе фразы, — лишнее
    by_kw = {h.keyword: h for h in items}
    drop = set()
    for h in items:
        if " " in h.keyword:
            for part in h.keyword.split():
                u = by_kw.get(part)
                if u and h.n >= 0.7 * u.n:
                    drop.add(part)
    items = [h for h in items if h.keyword not in drop and h.likes_day > 0]
    items.sort(key=lambda h: -(h.likes_day * math.log1p(h.n) + h.sold))
    return items[:limit], round(base, 2)


def hot_html(items: list[HotKeyword], base: float | None, brand: str | None = None,
             days: int = 14) -> str:
    head = f"🔥 <b>Что в спросе</b>{(' · ' + escape(brand)) if brand else ''} за {days} дн."
    if not items:
        return (head + "\nПока мало данных: нужны объявления, которые радар видел хотя бы 6 часов. "
                "Загляните через день-два.")
    lines = [head, "<i>по лайкам в сутки среди объявлений, которые видел радар</i>"]
    for i, h in enumerate(items, 1):
        extra = []
        if h.brand and norm_text(h.brand) not in h.keyword:
            extra.append(escape(h.brand))
        extra.append(f"{h.n} шт.")
        if h.price:
            extra.append(f"медиана {fmt_money(h.price)}")
        if h.sold:
            extra.append(f"продано {h.sold}")
        lines.append(f"{i}. <b>{escape(h.keyword)}</b> — ♥ {h.likes_day:g}/сутки"
                     + (f" (×{h.ratio:g})" if h.ratio and h.ratio >= 1.2 else "")
                     + " · " + " · ".join(extra))
    if base is not None:
        lines.append(f"В среднем объявление набирает ♥ {base:g} в сутки.")
    lines.append("Создать наблюдение: /add запрос · проверить цену: /price запрос")
    return "\n".join(lines)
