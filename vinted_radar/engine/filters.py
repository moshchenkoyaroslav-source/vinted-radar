"""Фильтры: решают, отправлять ли объявление, и объясняют почему нет."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..util import norm_text
from ..vinted.models import CONDITIONS, Item
from .dictionaries import DAMAGE_TERMS, FAKE_TERMS
from .synonyms import SYNONYMS
from .watch import Watch


@dataclass
class Blocklist:
    sellers: set[str] = field(default_factory=set)   # id или login (нижний регистр)
    words: list[str] = field(default_factory=list)
    brands: set[str] = field(default_factory=set)    # norm_text

    def seller_blocked(self, item: Item) -> bool:
        keys = {str(item.seller_id)} if item.seller_id else set()
        if item.seller_login:
            keys.add(item.seller_login.lower())
        return bool(keys & self.sellers)


@dataclass
class Verdict:
    ok: bool = True
    reasons: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    needs_seller: bool = False

    def reject(self, reason: str) -> None:
        self.ok = False
        self.reasons.append(reason)


def _term_regex(term: str) -> re.Pattern | None:
    wildcard = term.endswith("*")
    n = norm_text(term.rstrip("*"))
    if not n:
        return None
    tail = "" if wildcard else r"(?!\w)"
    return re.compile(r"(?<!\w)" + re.escape(n) + tail)


def term_matches(term: str, text_norm: str, synonyms: bool = True) -> bool:
    """Термин: «слово», «фраза из слов», «a|b» (или), «слово*» (начало слова).
    С синонимами «af1» находит и «air force 1»."""
    for alt in term.strip().strip('"').split("|"):
        alts = SYNONYMS.alternatives(alt.strip()) if synonyms else [alt.strip()]
        for a in alts:
            rx = _term_regex(a)
            if rx and rx.search(text_norm):
                return True
    return False


def find_terms(terms, text_norm: str, synonyms: bool = True) -> list[str]:
    return [t for t in terms if term_matches(t, text_norm, synonyms)]


def brand_matches(item_brand: str | None, wanted: list[str]) -> bool:
    b = norm_text(item_brand)
    if not b:
        return False
    for w in wanted:
        for alt in SYNONYMS.alternatives(w):
            n = norm_text(alt)
            if n and (b == n or b.startswith(n + " ") or n.startswith(b + " ")):
                return True
    return False


def size_matches(item_size: str | None, wanted: list[str]) -> bool:
    s = f" {norm_text(item_size)} "
    if not s.strip():
        return False
    return any(f" {norm_text(w)} " in s for w in wanted if norm_text(w))


def evaluate(item: Item, w: Watch, block: Blocklist | None = None,
             age_s: float | None = None, hidden: set[int] | None = None) -> Verdict:
    v = Verdict()
    block = block or Blocklist()
    text = norm_text(f"{item.title} {item.brand or ''}")

    if hidden and item.id in hidden:
        v.reject("скрыто вами")
    if block.seller_blocked(item):
        v.reject(f"продавец в блок-листе ({item.seller_login or item.seller_id})")
    if item.brand and norm_text(item.brand) in block.brands:
        v.reject(f"бренд в блок-листе ({item.brand})")
    bw = find_terms(block.words, text)
    if bw:
        v.reject("стоп-слово из блок-листа: " + ", ".join(bw))

    if w.brand_names and not brand_matches(item.brand, w.brand_names):
        v.reject(f"другой бренд ({item.brand or 'не указан'})")
    if w.size_labels and not size_matches(item.size, w.size_labels):
        v.reject(f"размер {item.size or '?'} не из списка")
    if w.status_ids and item.condition_id is not None and item.condition_id not in w.status_ids:
        v.reject(f"состояние «{CONDITIONS.get(item.condition_id, item.condition)}»")

    if item.price is not None:
        if w.price_from is not None and item.price < w.price_from:
            v.reject(f"цена {item.price:g} < {w.price_from:g}")
        if w.price_to is not None and item.price > w.price_to:
            v.reject(f"цена {item.price:g} > {w.price_to:g}")
    if w.max_total is not None and item.total_price is not None and item.total_price > w.max_total:
        v.reject(f"с защитой {item.total_price:g} > {w.max_total:g}")

    for term in w.include:
        if not term_matches(term, text):
            v.reject(f"нет слова «{term}»")
    ex = find_terms(w.exclude, text)
    if ex:
        v.reject("исключающее слово: " + ", ".join(ex))

    fakes = find_terms(FAKE_TERMS, text, synonyms=False)
    if fakes:
        if w.skip_fakes:
            v.reject("похоже на фейк: " + ", ".join(fakes))
        else:
            v.flags.append("fake?")
    damage = find_terms(DAMAGE_TERMS, text, synonyms=False)
    if damage:
        if w.skip_damaged:
            v.reject("дефект: " + ", ".join(damage))
        else:
            v.flags.append("damaged")

    if w.max_age_hours and age_s is not None and age_s > w.max_age_hours * 3600:
        v.reject(f"старое объявление (≈{age_s / 3600:.0f} ч), поднято в выдаче")

    seller_rules = (w.seller_min_rating is not None or w.seller_min_reviews is not None
                    or w.skip_business or w.seller_countries)
    if seller_rules:
        known = item.seller_rating is not None or item.seller_reviews is not None
        if not known and not item.extra.get("seller_country"):
            v.needs_seller = True
        else:
            if w.seller_min_rating is not None and (item.seller_rating or 0) < w.seller_min_rating:
                v.reject(f"рейтинг продавца {item.seller_rating or 0:.1f} < {w.seller_min_rating:g}")
            if w.seller_min_reviews is not None and (item.seller_reviews or 0) < w.seller_min_reviews:
                v.reject(f"отзывов {item.seller_reviews or 0} < {w.seller_min_reviews}")
            if w.skip_business and item.seller_business:
                v.reject("бизнес-продавец")
            country = item.extra.get("seller_country")
            if w.seller_countries and country and country.upper() not in w.seller_countries:
                v.reject(f"страна продавца {country}")
    return v
