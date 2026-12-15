"""Оценка выгодности: медиана рынка, уровень сделки, маржа, «горячесть»."""
from __future__ import annotations

from dataclasses import dataclass

from ..util import median, norm_text, now
from ..vinted.models import Item
from .watch import Watch


@dataclass
class Score:
    median: float | None = None
    n: int = 0
    basis: str = ""                 # 'поиск' | 'бренд+размер'
    deal_pct: float | None = None   # +32 = на 32 % дешевле медианы
    tier: str | None = None         # steal | deal | None
    margin: float | None = None
    lot_n: int | None = None        # лот: сколько вещей в объявлении
    lot_unit: float | None = None   # цена за штуку
    lot_pct: float | None = None    # скидка за штуку к медиане

    @property
    def best_pct(self) -> float | None:
        """Скидка к рынку с учётом лота (для «только выгодные» и мин. скидки)."""
        vals = [v for v in (self.deal_pct, self.lot_pct) if v is not None]
        return max(vals) if vals else None

    @property
    def badge(self) -> str:
        if self.tier == "steal":
            return "🔥"
        if self.tier == "deal":
            return "💰"
        return ""


class Scorer:
    def __init__(self, db, settings):
        self.db = db
        self.s = settings
        self._cache: dict = {}

    def reset_cache(self) -> None:
        self._cache.clear()

    def _since(self) -> float:
        return now() - float(self.s["median_days"]) * 86400

    def watch_median(self, wid: int) -> tuple[float | None, int]:
        key = ("w", wid)
        if key not in self._cache:
            rows = self.db.q(
                """SELECT i.total_price FROM watch_items wi JOIN items i ON i.id = wi.item_id
                   WHERE wi.watch_id=? AND wi.created_at>=? AND i.total_price IS NOT NULL
                     AND (wi.reason IS NULL OR (wi.reason NOT LIKE 'похоже на фейк%'
                          AND wi.reason NOT LIKE 'другой бренд%'))""",
                (wid, self._since()))
            vals = [r[0] for r in rows]
            self._cache[key] = (median(vals), len(vals))
        return self._cache[key]

    def group_median(self, brand: str | None, size: str | None) -> tuple[float | None, int]:
        if not brand:
            return None, 0
        key = ("g", norm_text(brand), norm_text(size))
        if key not in self._cache:
            args = [brand, self._since()]
            sql = ("SELECT total_price FROM items WHERE brand=? COLLATE NOCASE AND first_seen>=?"
                   " AND total_price IS NOT NULL")
            if size:
                sql += " AND size=? COLLATE NOCASE"
                args.append(size)
            vals = [r[0] for r in self.db.q(sql, args)]
            self._cache[key] = (median(vals), len(vals))
        return self._cache[key]

    def score(self, it: Item, w: Watch) -> Score:
        sc = Score()
        price = it.total_price if it.total_price is not None else it.price
        min_n = int(self.s["median_min_count"])
        med, n = self.watch_median(w.id) if w.id else (None, 0)
        basis = "поиск"
        if (med is None or n < min_n) and it.brand:
            gmed, gn = self.group_median(it.brand, it.size)
            if gmed is not None and gn >= min_n:
                med, n, basis = gmed, gn, "бренд+размер"
        if med is not None and n >= min_n:
            sc.median, sc.n, sc.basis = round(med, 2), n, basis
            if price is not None and med > 0:
                sc.deal_pct = round((1 - price / med) * 100, 1)
                if sc.deal_pct >= float(self.s["steal_pct"]):
                    sc.tier = "steal"
                elif sc.deal_pct >= float(self.s["deal_pct"]):
                    sc.tier = "deal"
        from .lots import lot_count
        lot = lot_count(it.title)
        if lot and price is not None:
            sc.lot_n, sc.lot_unit = lot, round(price / lot, 2)
            if sc.median:
                sc.lot_pct = round((1 - sc.lot_unit / sc.median) * 100, 1)
        resale = w.resale_price or (sc.median if sc.tier else None)
        if resale and price is not None:
            ship = w.shipping_cost if w.shipping_cost is not None else float(self.s["default_shipping"])
            sc.margin = round(resale - price - ship, 2)
        return sc


def likes_per_hour(points: list[tuple[float, int]]) -> float | None:
    """points: [(ts, likes)] по возрастанию времени."""
    if len(points) < 2:
        return None
    (t1, l1), (t2, l2) = points[0], points[-1]
    hours = (t2 - t1) / 3600
    if hours < 0.25:
        return None
    return (l2 - l1) / hours
