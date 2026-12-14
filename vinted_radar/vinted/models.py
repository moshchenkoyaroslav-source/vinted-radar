"""Модель объявления и справочник состояний."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from ..util import norm_text

# id состояний Vinted (status_ids[] / attribute_ids[status]).
# Проверяется скриптом capture.py (шаг 7); при расхождении поправить здесь.
CONDITIONS: dict[int, str] = {
    6: "Новое с биркой",
    1: "Новое без бирки",
    2: "Очень хорошее",
    3: "Хорошее",
    4: "Удовлетворительное",
}

_CONDITION_WORDS = {
    6: ["new with tags", "neu mit etikett", "neuf avec etiquette", "nuovo con cartellino",
        "nowy z metka", "nieuw met prijskaartje"],
    1: ["new without tags", "neu ohne etikett", "neuf sans etiquette", "nuovo senza cartellino",
        "nowy bez metki", "nieuw zonder prijskaartje"],
    2: ["very good", "sehr gut", "tres bon etat", "ottime", "ottimo", "bardzo dobry", "zeer goed"],
    3: ["good", "gut", "bon etat", "buone", "buono", "dobry", "goed"],
    4: ["satisfactory", "zufriedenstellend", "satisfaisant", "discrete", "discreto",
        "zadowalajacy", "redelijk"],
}


def condition_id(text: str | None) -> int | None:
    """Текст состояния на любом языке → id. Сначала длинные фразы."""
    t = norm_text(text)
    if not t:
        return None
    pairs = sorted(((w, cid) for cid, ws in _CONDITION_WORDS.items() for w in ws),
                   key=lambda p: -len(p[0]))
    for w, cid in pairs:
        if t == w or t.startswith(w + " ") or t.endswith(" " + w) or f" {w} " in f" {t} ":
            return cid
    return None


@dataclass
class Item:
    id: int
    title: str = ""
    url: str = ""
    brand: str | None = None
    size: str | None = None
    condition: str | None = None
    condition_id: int | None = None
    price: float | None = None          # цена продавца
    total_price: float | None = None    # с защитой покупателя
    currency: str = "EUR"
    photo: str | None = None
    favourites: int | None = None
    views: int | None = None
    seller_id: int | None = None
    seller_login: str | None = None
    seller_rating: float | None = None  # 0..5
    seller_reviews: int | None = None
    seller_business: bool | None = None
    promoted: bool | None = None
    source: str = ""
    extra: dict = field(default_factory=dict)

    def finalize(self) -> "Item":
        if self.condition_id is None and self.condition:
            self.condition_id = condition_id(self.condition)
        if self.total_price is None and self.price is not None:
            self.total_price = self.price
        return self

    def to_dict(self) -> dict:
        return asdict(self)
