"""Дерево категорий Vinted — для выбора категории по названию вместо id.

Публичная таксономия каталога vinted.de (id, родитель, название), сохранена в
catalogs_de.json. Id категорий общие для всех доменов Vinted, названия — немецкие.
Поиск понимает и русские слова: «мужские куртки» → Herren › … › Jacken.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache

from ..util import norm_text

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "catalogs_de.json")

# Русское начало слова → немецкие слова в названиях категорий (уже нормализованные).
RU_WORDS: dict[str, list[str]] = {
    "мужск": ["herren"], "муж": ["herren"], "женск": ["damen"], "жен": ["damen"],
    "детск": ["kinder"], "дет": ["kinder"], "мальчик": ["jungen"], "девоч": ["madchen"],
    "куртк": ["jacke", "jacken"], "пальт": ["mantel"], "пухов": ["daunen"], "парк": ["parka"],
    "ветровк": ["windbreaker"], "жилет": ["weste"], "флис": ["fleece"],
    "кроссовк": ["sneaker"], "кед": ["sneaker"], "обув": ["schuhe"], "ботин": ["stiefel", "boots"],
    "сапог": ["stiefel"], "туфл": ["schuhe"], "сандал": ["sandalen"], "шлепан": ["pantoletten"],
    "джинс": ["jeans"], "брюк": ["hose"], "штан": ["hose"], "шорт": ["shorts"],
    "худи": ["hoodie"], "толстовк": ["sweat", "hoodie"], "свитшот": ["sweat"],
    "свитер": ["pullover"], "кофт": ["pullover", "strickjacke"], "кардиган": ["strickjacke"],
    "футболк": ["t shirt"], "рубашк": ["hemd"], "поло": ["polo"], "майк": ["top"],
    "плать": ["kleid"], "юбк": ["rock"], "костюм": ["anzug", "anzuge"], "пиджак": ["blazer", "sakko"],
    "сумк": ["tasche"], "рюкзак": ["rucksack"], "кошел": ["geldbor"], "ремен": ["gurtel"],
    "ремн": ["gurtel"], "шапк": ["mutze"], "кепк": ["cap", "kappe"], "шарф": ["schal"],
    "очк": ["brille"], "час": ["uhr"], "украшен": ["schmuck"], "аксессуар": ["accessoires"],
    "спорт": ["sport"], "дизайнер": ["designer"],
}


@lru_cache(maxsize=1)
def tree() -> dict[int, tuple[int, str]]:
    """{id: (родитель, название)}; пустой словарь, если файла нет."""
    try:
        with open(DATA, encoding="utf-8") as f:
            rows = json.load(f)["rows"]
    except (OSError, ValueError, KeyError):
        return {}
    return {int(i): (int(p or 0), str(t)) for i, p, t in rows}


@lru_cache(maxsize=1)
def _children() -> set[int]:
    return {p for p, _ in tree().values()}


def path(cid) -> list[str]:
    """[«Herren», «Kleidung», «Jacken & Mäntel», «Jacken»]; [] — неизвестный id."""
    t = tree()
    try:
        cur = int(cid)
    except (TypeError, ValueError):
        return []
    out: list[str] = []
    while cur in t and len(out) < 10:
        parent, title = t[cur]
        out.append(title)
        cur = parent
    return out[::-1]


def label(cid) -> str:
    """«Herren › Jacken» (без промежуточного «Kleidung»), для подписей; иначе сам id."""
    p = path(cid)
    if not p:
        return str(cid)
    if len(p) > 2:
        p = [p[0], *p[-2:]] if len(p) > 3 else [p[0], p[-1]]
    return " › ".join(p)


def _alternatives(word: str) -> list[str]:
    for prefix in sorted(RU_WORDS, key=len, reverse=True):
        if word.startswith(prefix):
            return RU_WORDS[prefix]
    return [word]


def search(q: str, limit: int = 20) -> list[dict]:
    """Категории, в пути которых есть все слова запроса (по-немецки или по-русски)."""
    t = tree()
    q = (q or "").strip()
    if q.isdigit():
        cid = int(q)
        return [_row(cid)] if cid in t else []
    words = norm_text(q).split()
    if not words:
        return []
    alts = [_alternatives(w) for w in words]
    hits = []
    for cid in t:
        p = path(cid)
        full = norm_text(" ".join(p))
        if not all(any(a in full for a in group) for group in alts):
            continue
        last = norm_text(p[-1])
        in_title = sum(any(a in last for a in group) for group in alts)
        hits.append((-in_title, len(p), len(full), cid))
    hits.sort()
    return [_row(cid) for *_, cid in hits[:limit]]


def _row(cid: int) -> dict:
    return {"id": cid, "title": tree()[cid][1], "path": " › ".join(path(cid)),
            "label": label(cid), "leaf": cid not in _children()}
