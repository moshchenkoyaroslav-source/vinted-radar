"""Объявление для перепродажи на Vinted без модели: заголовок и описание на немецком по шаблону,
цена — по рынку (между нижней четвертью и медианой предложений, такие уходят за 1–2 недели).

Ничего не выдумываем: чего нет в данных (замеры, материал), то перечисляем в «добавьте сами»."""
from __future__ import annotations

from ..util import fmt_money, norm_text
from .market import SIZE_RE
from .trends import STOP

CONDITION_DE = {6: "Neu mit Etikett", 1: "Neu ohne Etikett", 2: "Sehr gut", 3: "Gut",
                4: "Zufriedenstellend"}
CONDITION_LINE = {
    6: "Neu mit Etikett, nie getragen.",
    1: "Neu ohne Etikett, nie getragen.",
    2: "Sehr guter Zustand, kaum getragen.",
    3: "Guter Zustand mit normalen Gebrauchsspuren (siehe Fotos).",
    4: "Getragen, sichtbare Gebrauchsspuren (siehe Fotos).",
}
PHOTO_TIPS = ["вещь целиком спереди и сзади при дневном свете",
              "бирка бренда и размера крупно",
              "детали и дефекты крупным планом",
              "на себе или на вешалке — так продаётся лучше"]


def seller_price(total: float | None) -> float | None:
    """Цена с защитой покупателя → цена продавца. Защита на Vinted ≈ 0,70 € + 5 %."""
    if not total:
        return None
    return max(0.0, (total - 0.70) / 1.05)


def nice_price(v: float) -> float:
    if v < 10:
        return max(1.0, round(v * 2) / 2)
    if v < 100:
        return float(round(v))
    return float(round(v / 5) * 5)


def _clip_words(text: str, n: int) -> str:
    if len(text) <= n:
        return text
    cut = text[:n].rsplit(" ", 1)[0]
    return cut.rstrip(" -,·")


def hashtags(title: str, brand: str | None, limit: int = 6) -> list[str]:
    out: list[str] = []
    if brand:
        out.append(norm_text(brand).replace(" ", ""))
    btoks = set(norm_text(brand).split())
    for t in norm_text(title).split():
        if t in STOP or t in btoks or SIZE_RE.match(t) or len(t) < 3 or t.isdigit() and len(t) < 3:
            continue
        if t not in out:
            out.append(t)
        if len(out) >= limit:
            break
    return out


def make_listing(title: str, brand: str | None = None, size: str | None = None,
                 condition_id: int | None = None, median: float | None = None,
                 q1: float | None = None, n: int = 0, bought: float | None = None,
                 basis: str = "") -> dict:
    """Возвращает словарь в том же виде, что и AI (LISTING_SCHEMA). Цены рынка — цены продавца."""
    title = " ".join((title or "").split()) or (brand or "Artikel")
    base = title
    if brand and norm_text(brand) not in norm_text(base):
        base = f"{brand} {base}"
    head = base
    if size and norm_text(size) not in norm_text(base).split():
        head = f"{base} Gr. {size}"
    lines = [f"{base}." if not base.endswith((".", "!")) else base]
    if size:
        lines.append(f"Größe: {size}")
    if condition_id in CONDITION_LINE:
        lines.append(f"Zustand: {CONDITION_LINE[condition_id]}")
    lines += ["Maße gerne auf Anfrage.", "Schneller Versand, sorgfältig verpackt.",
              "Bei Fragen einfach schreiben!"]
    res = {
        "title_de": _clip_words(head, 60),
        "description_de": "\n".join(lines),
        "hashtags": hashtags(title, brand),
        "condition_de": CONDITION_DE.get(condition_id or 0, "Gut"),
        "category_hint_ru": "как у похожих объявлений этого бренда (откройте любое и посмотрите путь)",
        "price_eur": None,
        "min_price_eur": None,
        "price_reasoning_ru": "",
        "measurements_to_add_ru": ["замеры: длина и ширина подмышками (обувь — длина стельки)",
                                   "состав ткани с бирки",
                                   "дефекты, если есть, — честно и с фото"],
        "photo_tips_ru": list(PHOTO_TIPS),
    }
    if condition_id not in CONDITION_DE:
        res["measurements_to_add_ru"].insert(0, "состояние: выберите честно (по умолчанию «Gut»)")
    if median:
        real = (q1 + median) / 2 if q1 else median * 0.9
        price = nice_price(real)
        res["price_eur"] = price
        res["min_price_eur"] = nice_price(price * 0.85)
        res["price_reasoning_ru"] = (
            f"рынок{(' ' + basis) if basis else ''}: медиана {fmt_money(median)}"
            + (f", нижняя четверть {fmt_money(q1)}" if q1 else "") + (f" ({n} предложений)" if n else "")
            + " — цена между ними обычно уходит за 1–2 недели")
        if bought:
            gain = price - bought
            res["price_reasoning_ru"] += (f"; куплено за {fmt_money(bought)}, наценка ≈ "
                                          f"{fmt_money(gain)} ({gain / bought * 100:.0f} %)")
            if gain <= 0:
                res["price_reasoning_ru"] += " — дешевле покупки, может, стоит подождать"
    else:
        res["price_reasoning_ru"] = "мало данных о ценах — проверьте: /price " + _clip_words(base, 40)
    return res
