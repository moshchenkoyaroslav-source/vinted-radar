"""Синонимы для фильтров слов и брендов: «af1» = «air force 1», «jacke» = «jacket».

Работают только в локальной фильтрации (обязательные/исключающие слова, бренды):
лишних запросов к Vinted не добавляют. Свои группы задаются в настройке
`synonyms`: «af1 = air force 1; tnf = the north face» (через `;` или с новой строки).
"""
from __future__ import annotations

from ..util import norm_text

BUILTIN: list[list[str]] = [
    # модели и бренды
    ["air force 1", "af1", "airforce 1", "airforce1", "air force one"],
    ["air max", "airmax"],
    ["air jordan", "jordan"],
    ["the north face", "north face", "tnf"],
    ["stone island", "stoney"],
    ["carhartt wip", "carhartt work in progress"],
    ["levis", "levi s", "levi strauss"],
    ["ralph lauren", "polo ralph lauren", "polo by ralph lauren"],
    ["tommy hilfiger", "tommy jeans"],
    ["new balance", "newbalance"],
    ["dr martens", "dr. martens", "doc martens", "docs"],
    ["arcteryx", "arc teryx", "arc'teryx"],
    ["moncler", "moncler grenoble"],
    # типы вещей (de / en / fr / it / es / nl / pl)
    ["jacke", "jacket", "veste", "giacca", "chaqueta", "jas", "kurtka"],
    ["daunenjacke", "down jacket", "puffer", "pufferjacke", "doudoune", "piumino"],
    ["mantel", "coat", "manteau", "cappotto", "abrigo", "jas lang", "plaszcz"],
    ["hoodie", "hoody", "kapuzenpullover", "sweat a capuche", "felpa con cappuccio", "bluza z kapturem"],
    ["pullover", "sweater", "pulli", "jumper", "pull", "maglione", "sweter"],
    ["strickjacke", "cardigan", "gilet en laine"],
    ["weste", "vest", "gilet", "bodywarmer", "kamizelka"],
    ["hose", "pants", "trousers", "pantalon", "pantaloni", "broek", "spodnie"],
    ["sneaker", "sneakers", "turnschuhe", "baskets", "scarpe da ginnastica", "zapatillas"],
    ["stiefel", "boots", "bottes", "stivali", "botas", "laarzen", "buty za kostke"],
    ["tasche", "bag", "sac", "borsa", "bolso", "tas", "torba"],
    ["rucksack", "backpack", "sac a dos", "zaino", "mochila", "plecak"],
    ["mutze", "muetze", "beanie", "bonnet", "berretto", "gorro", "czapka"],
    ["hemd", "button down", "chemise", "camicia", "camisa", "overhemd", "koszula"],
    ["kleid", "dress", "robe", "vestito", "vestido", "jurk", "sukienka"],
    ["vintage", "retro", "90s", "y2k"],
]


class Synonyms:
    def __init__(self) -> None:
        self.enabled = True
        self._key = None
        self._map: dict[str, set[str]] = {}
        self.configure("")

    def configure(self, user_text: str | None, enabled: bool = True) -> None:
        key = (user_text or "", bool(enabled))
        if key == self._key:
            return
        self._key = key
        self.enabled = bool(enabled)
        groups = [list(g) for g in BUILTIN] + parse_groups(user_text or "")
        m: dict[str, set[str]] = {}
        for g in groups:
            words = {norm_text(w) for w in g if norm_text(w)}
            # пересекающиеся группы склеиваются
            merged = set(words)
            for w in words:
                merged |= m.get(w, set())
            for w in merged:
                m[w] = merged
        self._map = m

    def alternatives(self, term: str) -> list[str]:
        """Варианты для одного термина (без «|»); сам термин всегда первый."""
        if not self.enabled or term.endswith("*"):
            return [term]
        group = self._map.get(norm_text(term))
        if not group:
            return [term]
        return [term] + sorted(g for g in group if g != norm_text(term))

    def groups(self) -> list[list[str]]:
        seen, out = set(), []
        for g in self._map.values():
            k = frozenset(g)
            if k not in seen:
                seen.add(k)
                out.append(sorted(g))
        return out


def parse_groups(text: str) -> list[list[str]]:
    out = []
    for line in text.replace(";", "\n").splitlines():
        parts = [p.strip() for p in line.replace(",", "=").split("=") if p.strip()]
        if len(parts) >= 2:
            out.append(parts)
    return out


SYNONYMS = Synonyms()
