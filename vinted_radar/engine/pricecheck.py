"""Разовая проверка цены: «сколько это стоит на Vinted?» — один поиск, медиана, дешёвые
предложения, данные радара о продажах и подсказка, до какой цены выгодно брать на перепродажу.

Удобно на блошином рынке: /price carhartt detroit jacket L или фото вещи боту.
"""
from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass, field
from html import escape

from ..util import fmt_money, median, norm_text, now
from ..vinted.models import CONDITIONS, Item
from .filters import size_matches, term_matches
from .market import SIZE_RE, quantile
from .watch import Watch

# слова, которые не помогают понять, та ли это вещь
STOP = {"und", "mit", "fur", "fuer", "the", "and", "with", "for", "von", "der", "die", "das",
        "in", "im", "a", "an", "of", "gr", "grosse", "groesse", "size", "neu", "new", "top",
        "herren", "damen", "men", "women", "mens", "womens", "unisex", "original", "orig"}
MIN_RELEVANT = 5


@dataclass
class PriceCheck:
    query: str
    size: str | None = None
    size_ignored: bool = False        # с этим размером слишком мало, считали по всем
    found: int = 0                    # сколько вернул Vinted
    n: int = 0                        # сколько похожи на запрос
    median: float | None = None       # цена продавца (столько получите вы, продавая)
    q1: float | None = None
    q3: float | None = None
    lo: float | None = None
    hi: float | None = None
    median_total: float | None = None # с защитой покупателя (столько платит покупатель)
    realistic: float | None = None    # реально продать (между Q1 и медианой)
    max_buy: float | None = None      # до какой цены брать, чтобы заработать markup_pct
    markup_pct: float = 50
    avg_likes: float | None = None
    conditions: list = field(default_factory=list)   # [(состояние, n, медиана)]
    brands: list = field(default_factory=list)       # [(бренд, n)]
    cheapest: list = field(default_factory=list)     # [dict]
    sold_n: int = 0                   # по данным радара (вещи, которые мы видели проданными)
    sold_median: float | None = None
    sold_hours: float | None = None
    url: str = ""
    source: str = ""
    checked_at: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


def query_tokens(q: str) -> list[str]:
    toks = []
    for t in norm_text(q).split():
        if t in STOP or (len(t) < 2 and not t.isdigit()):
            continue
        toks.append(t)
    return toks


def split_size(q: str) -> tuple[str, str | None]:
    """«carhartt detroit jacket L» → ("carhartt detroit jacket", "L"). Размер — только в конце;
    число считаем размером, если это 34–50 (обувь), иначе это модель: «air max 90», «550»."""
    parts = q.split()
    if len(parts) >= 2:
        last = parts[-1]
        if SIZE_RE.match(last) and (not last.isdigit() or 34 <= int(last) <= 50):
            return " ".join(parts[:-1]), last.upper().replace(",", ".")
    return q.strip(), None


def relevant(items: list[Item], query: str) -> list[Item]:
    """Vinted ищет нечётко: оставляем вещи, где есть ≥ 60 % слов запроса (с синонимами)."""
    toks = query_tokens(query)
    if not toks:
        return items
    need = max(1, math.ceil(len(toks) * 0.6))
    out = []
    for it in items:
        text = norm_text(f"{it.title} {it.brand or ''}")
        if sum(1 for t in toks if term_matches(t, text)) >= need:
            out.append(it)
    return out


def _seller_price(it: Item) -> float | None:
    return it.price if it.price is not None else it.total_price


def build(query: str, items: list[Item], size: str | None = None, markup_pct: float = 50,
          db=None) -> PriceCheck:
    pc = PriceCheck(query=query, size=size, markup_pct=markup_pct, found=len(items),
                    checked_at=now())
    uniq: dict[int, Item] = {}
    for it in items:
        uniq.setdefault(it.id, it)
    rel = relevant(list(uniq.values()), query)
    if len(rel) < MIN_RELEVANT:
        rel = list(uniq.values())      # слишком строго — берём всё, что дал поиск
    if size:
        sized = [it for it in rel if size_matches(it.size, [size])]
        if len(sized) >= MIN_RELEVANT:
            rel = sized
        else:
            pc.size_ignored = True
    rel = [it for it in rel if (_seller_price(it) or 0) > 0]
    pc.n = len(rel)
    if not rel:
        return pc
    prices = sorted(_seller_price(it) for it in rel)
    pc.median = round(median(prices), 2)
    pc.q1 = round(quantile(prices, 0.25), 2)
    pc.q3 = round(quantile(prices, 0.75), 2)
    pc.lo, pc.hi = prices[0], prices[-1]
    totals = [it.total_price for it in rel if it.total_price]
    pc.median_total = round(median(totals), 2) if totals else None
    likes = [it.favourites for it in rel if it.favourites is not None]
    pc.avg_likes = round(sum(likes) / len(likes), 1) if likes else None
    # предложения ≠ продажи: дешёвые уходят первыми, поэтому реальная цена — ближе к Q1
    pc.realistic = round((pc.q1 + pc.median) / 2, 2)
    pc.max_buy = math.floor(pc.realistic / (1 + markup_pct / 100))

    groups: dict[str, list[float]] = {}
    for it in rel:
        label = CONDITIONS.get(it.condition_id) if it.condition_id else (it.condition or "")
        if label:
            groups.setdefault(label, []).append(_seller_price(it))
    order = list(CONDITIONS.values())
    pc.conditions = sorted(((k, len(v), round(median(v), 2)) for k, v in groups.items()),
                           key=lambda x: order.index(x[0]) if x[0] in order else 99)
    brands: dict[str, int] = {}
    for it in rel:
        if it.brand:
            brands[it.brand] = brands.get(it.brand, 0) + 1
    pc.brands = sorted(brands.items(), key=lambda x: -x[1])[:3]
    cheap = sorted(rel, key=lambda it: _seller_price(it))
    pc.cheapest = [{"id": it.id, "title": it.title, "url": it.url, "price": it.price,
                    "total": it.total_price, "size": it.size, "brand": it.brand,
                    "condition": CONDITIONS.get(it.condition_id) or it.condition,
                    "photo": it.photo, "likes": it.favourites} for it in cheap[:5]]
    if db is not None:
        _sold_stats(pc, db)
    return pc


def _sold_stats(pc: PriceCheck, db) -> None:
    """Вещи, которые радар видел проданными/зарезервированными, с теми же словами."""
    toks = query_tokens(pc.query)
    if not toks:
        return
    longest = max(toks, key=len)
    rows = db.q("""SELECT title_norm, brand, price, total_price, first_seen, status_at FROM items
                   WHERE status IN ('sold','reserved') AND title_norm LIKE ? AND status_at IS NOT NULL
                   AND first_seen>=?""", (f"%{longest}%", now() - 90 * 86400))
    need = max(1, math.ceil(len(toks) * 0.6))
    vals, hours = [], []
    for r in rows:
        text = f"{r['title_norm'] or ''} {norm_text(r['brand'])}"
        if sum(1 for t in toks if term_matches(t, text)) < need:
            continue
        p = r["price"] if r["price"] is not None else r["total_price"]
        if p:
            vals.append(p)
        if r["status_at"] and r["first_seen"] and r["status_at"] > r["first_seen"]:
            hours.append((r["status_at"] - r["first_seen"]) / 3600)
    pc.sold_n = len(vals)
    if len(vals) >= 3:
        pc.sold_median = round(median(vals), 2)
    if len(hours) >= 3:
        pc.sold_hours = round(median(hours), 1)


class PriceChecker:
    """Поиск на Vinted с ограничением частоты (каждая проверка — 1 запрос)."""

    def __init__(self, db, client, settings):
        self.db = db
        self.client = client
        self.s = settings
        self.times: list[float] = []
        self.cache: dict[str, PriceCheck] = {}

    def limit_left(self) -> int:
        t = time.time()
        self.times = [x for x in self.times if t - x < 3600]
        return max(0, int(self.s["price_checks_per_hour"]) - len(self.times))

    async def check(self, text: str, size: str | None = None) -> PriceCheck:
        """Бросает VintedError (в т. ч. Blocked) или ValueError с понятным текстом."""
        query, size2 = split_size(text.strip())
        size = size or size2
        if not query_tokens(query):
            raise ValueError("пустой запрос — напишите, например: carhartt detroit jacket L")
        key = f"{norm_text(query)}|{norm_text(size)}"
        old = self.cache.get(key)
        if old and now() - old.checked_at < 600:
            return old
        if now() < self.client.blocked_until:
            from ..vinted.errors import Blocked
            raise Blocked("Vinted ограничил запросы, радар на паузе")
        if self.limit_left() <= 0:
            raise ValueError(f"не больше {self.s['price_checks_per_hour']} проверок в час — "
                             "бережём аккаунт от бана, попробуйте позже")
        self.times.append(time.time())
        w = Watch(query=query, order="relevance").normalize()
        items = await self.client.search(w, 1)
        for it in items:
            self.db.upsert_item(it)         # заодно пополняем данные рынка
        pc = build(query, items, size, float(self.s["flip_markup_pct"]), self.db)
        pc.url = w.vinted_url(getattr(self.client, "www", "https://www.vinted.de"))
        pc.source = getattr(self.client, "last_source", "") or ""
        self.cache[key] = pc
        if len(self.cache) > 50:
            self.cache.pop(next(iter(self.cache)))
        return pc


# ================================================================ оформление
def price_html(pc: PriceCheck, title: str | None = None) -> str:
    """Результат для Telegram (HTML)."""
    head = title or f"💶 <b>Цена на Vinted:</b> {escape(pc.query)}" + (
        f" · {escape(pc.size)}" if pc.size and not pc.size_ignored else "")
    out = [head]
    if not pc.n:
        out.append("Ничего похожего не нашлось — попробуйте короче или по-английски/по-немецки.")
        if pc.url:
            out.append(f'<a href="{escape(pc.url)}">Открыть поиск на Vinted</a>')
        return "\n".join(out)
    if pc.size_ignored:
        out.append(f"<i>С размером {escape(pc.size or '')} мало объявлений — считал по всем размерам.</i>")
    out.append(f"Медиана <b>{fmt_money(pc.median)}</b> · обычно {fmt_money(pc.q1)}–{fmt_money(pc.q3)}"
               f" · {pc.n} объявл.")
    if pc.median_total and pc.median_total != pc.median:
        out.append(f"Покупатель платит с защитой ≈ {fmt_money(pc.median_total)}")
    if pc.conditions and len(pc.conditions) > 1:
        out.append("По состоянию: " + " · ".join(f"{escape(c)} {fmt_money(m)} ({n})"
                                                 for c, n, m in pc.conditions[:4]))
    if pc.sold_n >= 3 and pc.sold_median:
        s = f"Продано (видел радар): {pc.sold_n}, медиана {fmt_money(pc.sold_median)}"
        if pc.sold_hours:
            s += f", уходит за ~{_hours(pc.sold_hours)}"
        out.append(s)
    out.append(f"\n🎯 Реально продать: ≈ <b>{fmt_money(pc.realistic)}</b>")
    out.append(f"🛒 Выгодно брать до <b>{fmt_money(pc.max_buy)}</b> (наценка {pc.markup_pct:g} %)")
    if pc.cheapest:
        out.append("\nСамые дешёвые сейчас:")
        for c in pc.cheapest[:3]:
            meta = " · ".join(x for x in (c.get("size"), c.get("condition")) if x)
            out.append(f'• <a href="{escape(c["url"] or "")}">{escape((c["title"] or "")[:45])}</a>'
                       f" — {fmt_money(c['price'])}" + (f" ({escape(meta)})" if meta else ""))
    if pc.url:
        out.append(f'<a href="{escape(pc.url)}">Все объявления на Vinted</a>')
    out.append("<i>Это цены предложений, не продаж: продать дороже медианы удаётся редко.</i>")
    return "\n".join(out)


def _hours(h: float) -> str:
    return f"{h:.0f} ч" if h < 48 else f"{h / 24:.1f} дн."
