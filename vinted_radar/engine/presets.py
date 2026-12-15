"""Готовые наблюдения для флипа: бренды, которые быстро перепродаются на vinted.de.

Это стартовые настройки, а не правило: «до N €» — потолок цены продавца, дальше «только
выгодные» отсекают всё, что не дешевле медианы этого поиска. Через неделю /tune подскажет,
что подкрутить. Интервал 10 минут — чтобы пара пресетов не съела бюджет запросов.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .watch import Watch

ADULT = ["kinder", "kids", "baby", "jungen", "madchen"]


@dataclass(frozen=True)
class Preset:
    key: str
    title: str
    why: str
    query: str
    brands: tuple = ()
    price_to: float | None = None
    include: tuple = ()
    exclude: tuple = tuple(ADULT)
    extra: dict = field(default_factory=dict)

    def watch(self, interval_min: float = 10) -> Watch:
        return Watch(name=f"⭐ {self.title}", query=self.query, brand_names=list(self.brands),
                     price_to=self.price_to, include=list(self.include),
                     exclude=list(self.exclude), only_deals=True, interval_min=interval_min,
                     note=f"пресет {self.key}: {self.why}", **self.extra).normalize()


PRESETS: list[Preset] = [
    Preset("carhartt", "Carhartt: куртки, штаны", "workwear всегда в спросе, Detroit/Active — хиты",
           "carhartt", ("Carhartt",), 45),
    Preset("tnf", "The North Face: куртки", "пуховики Nuptse и флис, сезон — осень–зима",
           "the north face jacke", ("The North Face",), 60),
    Preset("ralph", "Ralph Lauren: свитера, поло", "часто отдают дёшево, хорошо уходят",
           "ralph lauren", ("Ralph Lauren", "Polo Ralph Lauren"), 25),
    Preset("levis", "Levi's 501", "классика, стабильный спрос во всех размерах",
           "levis 501", ("Levi's",), 20),
    Preset("stone", "Stone Island", "дорогой бренд: высокая маржа, проверяйте оригинальность",
           "stone island", ("Stone Island",), 80),
    Preset("arcteryx", "Arc'teryx", "outdoor-премиум, растущий спрос", "arcteryx",
           ("Arc'teryx",), 100),
    Preset("patagonia", "Patagonia: флис, куртки", "флис Synchilla и Retro-X уходят быстро",
           "patagonia", ("Patagonia",), 50),
    Preset("newbalance", "New Balance 990/2002R/550", "модели, которые перепродают",
           "new balance", ("New Balance",), 50, include=("990|991|992|993|2002r|550|1906r|9060",)),
    Preset("docs", "Dr. Martens", "1460/1461: прочные, легко продаются", "dr martens",
           ("Dr. Martens",), 45),
    Preset("barbour", "Barbour: вощёные куртки", "Bedale/Beaufort: б/у ценятся почти как новые",
           "barbour jacke", ("Barbour",), 70),
]
BY_KEY = {p.key: p for p in PRESETS}


def existing_preset_watch(db, p: Preset):
    """Уже созданное по этому пресету наблюдение (по запросу и бренду) или None."""
    for w in db.watches():
        if w.query.lower() == p.query and [b.lower() for b in w.brand_names] == [b.lower() for b in p.brands]:
            return w
    return None
