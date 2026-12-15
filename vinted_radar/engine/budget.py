"""Бюджет запросов к Vinted: сколько запросов в час уходит на наблюдения и проверки.

Главная защита от бана — не частить. Один поиск раз в 5 минут — 12 запросов в час; десяток
наблюдений с интервалом 5 минут — уже 120. Здесь — оценка по настройкам, чтобы видеть это
заранее, а не по блокировке.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from html import escape


@dataclass
class Budget:
    searches: float = 0.0          # поиски наблюдений
    tracked: float = 0.0           # «⭐ Следить» — страницы вещей
    listings: float = 0.0          # ваши объявления на складе
    research: float = 0.0          # 📊 перепроверки выборки (продано ли)
    watches: int = 0
    heavy: list = field(default_factory=list)   # [(id, name, в час)] — самые затратные

    @property
    def total(self) -> float:
        return self.searches + self.tracked + self.listings + self.research


def plan(db, settings) -> Budget:
    b = Budget()
    for w in db.watches(active_only=True):
        per_h = 60.0 / max(2.0, float(w.interval_min or 5))
        b.searches += per_h
        b.watches += 1
        b.heavy.append((w.id, w.name, per_h))
    b.heavy.sort(key=lambda x: -x[2])
    hours = float(settings["track_check_hours"] or 0)
    if hours > 0:
        n = db.q1("""SELECT COUNT(*) FROM tracked t JOIN items i ON i.id=t.item_id
                     WHERE i.status NOT IN ('sold','deleted')""")[0]
        b.tracked = n / hours
    hours = float(settings["listing_check_hours"] or 0)
    if hours > 0:
        n = db.q1("""SELECT COUNT(*) FROM deals WHERE listing_url IS NOT NULL
                     AND sold_price IS NULL AND sold_at IS NULL""")[0]
        b.listings = n / hours
    if any(w.research for w in db.watches(active_only=True)) or \
            db.q1("SELECT COUNT(*) FROM sample WHERE outcome IN ('active','reserved')")[0]:
        b.research = float(settings["research_checks_per_hour"] or 0)
    return b


def budget_line(b: Budget, limit: float, actual: int | None = None) -> str:
    """«📡 Запросов к Vinted ≈ 36 в час (поиски 36) · за последний час: 31»."""
    parts = [f"поиски {b.searches:.0f}"]
    if b.tracked >= 0.5:
        parts.append(f"слежу {b.tracked:.0f}")
    if b.listings >= 0.05:
        parts.append(f"склад {b.listings:.1f}")
    if b.research >= 0.5:
        parts.append(f"данные {b.research:.0f}")
    line = f"📡 Запросов к Vinted ≈ {b.total:.0f} в час ({', '.join(parts)})"
    if actual is not None:
        line += f" · за последний час: {actual}"
    if limit and b.total > limit:
        line += (f"\n⚠️ Это больше {limit:g} в час — растёт риск блокировки. Увеличьте интервал "
                 "у частых наблюдений или объедините похожие")
        if b.heavy:
            wid, name, per_h = b.heavy[0]
            line += f" (самое частое: #{wid} {escape(name[:30])} — {per_h:.0f}/ч)"
        line += "."
    return line


def watch_cost(interval_min: float) -> float:
    return 60.0 / max(2.0, float(interval_min or 5))
