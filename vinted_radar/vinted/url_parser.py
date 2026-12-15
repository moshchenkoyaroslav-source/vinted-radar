"""Ссылка поиска Vinted из браузера → Watch."""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, unquote_plus, urlparse

from ..engine.watch import Watch

_LIST_KEYS = {
    "brand_ids": "brand_ids", "brand_id": "brand_ids", "brand": "brand_ids",
    "catalog": "catalog_ids", "catalog_ids": "catalog_ids", "catalog_id": "catalog_ids",
    "size_ids": "size_ids", "size_id": "size_ids", "size": "size_ids",
    "status_ids": "status_ids", "status_id": "status_ids", "status": "status_ids",
    "color_ids": "color_ids", "color_id": "color_ids", "color": "color_ids",
    "material_ids": "material_ids", "material_id": "material_ids", "material": "material_ids",
}


class UrlError(ValueError):
    pass


def is_vinted_url(text: str) -> bool:
    return bool(re.search(r"https?://(?:www\.)?vinted\.[a-z.]+/", text or ""))


def parse_vinted_url(url: str) -> tuple[Watch, str]:
    """Возвращает (наблюдение, домен вида 'vinted.de')."""
    url = (url or "").strip()
    m = re.search(r"https?://\S+", url)
    if not m:
        raise UrlError("Не вижу ссылку")
    u = urlparse(m.group(0))
    host = (u.hostname or "").lower()
    hm = re.match(r"^(?:www\.|api\.)?(vinted\.[a-z.]+)$", host)
    if not hm:
        raise UrlError("Это не ссылка Vinted")
    domain = hm.group(1)
    w = Watch(source_url=m.group(0))
    lists: dict[str, list[int]] = {}

    path = unquote_plus(u.path)
    mm = re.match(r"^/member/(\d+)(?:-([^/?#]+))?", path)
    if mm:   # страница продавца → следить за его новыми вещами
        sw = Watch.for_seller(int(mm.group(1)), mm.group(2) or "")
        sw.source_url = m.group(0)
        return sw, domain
    pm = re.match(r"^/catalog/(\d+)", path)
    if pm:
        lists.setdefault("catalog_ids", []).append(int(pm.group(1)))
    bm = re.match(r"^/brand/(\d+)(?:-([^/?]+))?", path)
    if bm:
        lists.setdefault("brand_ids", []).append(int(bm.group(1)))
        if bm.group(2):
            w.brand_names.append(bm.group(2).replace("-", " ").title())

    for key, value in parse_qsl(u.query, keep_blank_values=False):
        k = key.strip()
        am = re.match(r"^attribute_ids\[(\w+)\]$", k)
        base = am.group(1) if am else re.sub(r"\[\d*\]$", "", k)
        if base in _LIST_KEYS:
            dest = _LIST_KEYS[base]
            for part in re.split(r"[,\s]+", value):
                if part.isdigit():
                    lists.setdefault(dest, []).append(int(part))
        elif base == "search_text":
            w.query = value.strip()
        elif base == "price_from":
            w.price_from = value
        elif base == "price_to":
            w.price_to = value
    for dest, ids in lists.items():
        setattr(w, dest, ids)
    if not w.query and not lists:
        raise UrlError("В ссылке нет ни текста поиска, ни фильтров")
    w.name = ""
    w.normalize()
    return w, domain
