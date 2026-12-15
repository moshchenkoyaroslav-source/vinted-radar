"""Лоты: «Paket 3 Stück», «lot de 4», «2x Carhartt T-Shirt», «3er Set».

Цена лота против медианы одиночных вещей выглядит дорогой, и такие находки отсеивались,
хотя за штуку они часто дешевле рынка. Здесь — сколько вещей в лоте (только явное число).
"""
from __future__ import annotations

import re

from ..util import norm_text

MIN_N, MAX_N = 2, 20
# «2x getragen» — «носил 2 раза», а не два предмета
_VERBS = (r"getragen|angezogen|anprobiert|benutzt|gewaschen|genutzt|an|worn|used|washed|"
          r"porte|portee|portes|mis|utilise|lave|indossato|usato|gedragen|gebruikt|noszone|uzywane")
_PATTERNS = [
    re.compile(r"(?<!\w)(?:lot|lotto|lote|paket|pakket|set|bundle|konvolut|zestaw|pack|kit)"
               r"(?:\s+(?:de|di|von|aus|of|mit|van|z|with|da))?\s+(\d{1,2})(?!\w)"),
    re.compile(r"(?<!\w)(\d{1,2})\s+(?:stuck|stk|teile|pieces|piece|pcs|pezzi|stuks|sztuk|sztuki|"
               r"paar|pairs|pares|paires|paia|articles|artikel|kleidungsstucke|teilen)(?!\w)"),
    re.compile(r"(?<!\w)(\d{1,2})er\s+(?:set|pack|paket|pak|bundle)(?!\w)"),
    re.compile(r"(?<!\w)(\d{1,2})\s?x\s+(?!(?:" + _VERBS + r")(?!\w))[a-z]"),
    re.compile(r"(?<!\w)x\s?(\d{1,2})$"),
]
# «3 in 1» — одна куртка, «3-teilig» — один костюм
_NOT_LOT = re.compile(r"(?<!\w)\d\s+in\s+1(?!\w)|(?<!\w)\d{1,2}\s+teilig(?!\w)")


def lot_count(title: str | None) -> int | None:
    t = norm_text(title)
    if not t or _NOT_LOT.search(t):
        return None
    for rx in _PATTERNS:
        m = rx.search(t)
        if m:
            n = int(m.group(1))
            if MIN_N <= n <= MAX_N:
                return n
    return None
