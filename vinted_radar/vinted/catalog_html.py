"""Разбор HTML-страницы поиска https://www.vinted.<tld>/catalog.

Источник данных 1 (проверен в декабре 2026): карточки в HTML
(`data-testid="product-item-id-<id>"` + подпись «Title, brand: X,
condition: Y, size: Z, 7.00 €, 8.05 €») и встроенный JSON Next.js
(`self.__next_f.push([1,"..."])`) с объектами `productItem`
(favouriteCount, price, serviceFee, ...).
"""
from __future__ import annotations

import html as htmllib
import json
import re

from ..util import parse_money
from .models import Item

CARD_RE = re.compile(r'data-testid="product-item-id-(\d+)"')
FLIGHT_RE = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', re.S)
_MONEY = r"[^\d\s,]{0,4}\s*[\d.,\u00a0\u202f]*\d\s*[^\d\s,]{0,4}"
PRICE_TAIL_RE = re.compile(r",\s*(" + _MONEY + r")\s*,\s*(" + _MONEY + r")\s*$")
LABEL_KEYS = (("size", ", size: "), ("condition", ", condition: "), ("brand", ", brand: "))
# немецкая/французская подпись на случай другой локали
LABEL_KEYS_ALT = ((("size", ", größe: "), ("condition", ", zustand: "), ("brand", ", marke: ")),
                  (("size", ", taille: "), ("condition", ", état: "), ("brand", ", marque: ")))


def parse_label(label: str) -> dict:
    """'Nike Jacket, brand: Nike, condition: Good, size: M, 7.00 €, 8.05 €' → поля."""
    out = {"title": label, "brand": None, "condition": None, "size": None,
           "price": None, "total": None, "currency": None}
    rest = label
    m = PRICE_TAIL_RE.search(rest)
    if m and parse_money(m.group(1)) is not None and parse_money(m.group(2)) is not None:
        out["price"] = parse_money(m.group(1))
        out["total"] = parse_money(m.group(2))
        cur = re.sub(r"[\d.,\s  ]", "", m.group(1))
        out["currency"] = {"€": "EUR", "£": "GBP", "zł": "PLN"}.get(cur, cur or None)
        rest = rest[: m.start()]
    key_sets = [LABEL_KEYS, *LABEL_KEYS_ALT]
    low = rest.lower()
    keys = next((ks for ks in key_sets if any(mk in low for _, mk in ks)), LABEL_KEYS)
    for key, marker in keys:
        idx = rest.lower().rfind(marker)
        if idx >= 0:
            out[key] = rest[idx + len(marker):].strip() or None
            rest = rest[:idx]
    out["title"] = rest.strip()
    return out


def decode_flight(page: str) -> str:
    """Склеивает и раскодирует строки self.__next_f.push([1,"..."])."""
    parts = []
    for chunk in FLIGHT_RE.findall(page):
        try:
            parts.append(json.loads('"' + chunk + '"'))
        except ValueError:
            parts.append(chunk.replace('\\"', '"'))
    return "".join(parts)


def extract_object(text: str, start: int) -> str | None:
    """JSON-объект, начинающийся с text[start] == '{' (учёт строк и экранирования)."""
    if start >= len(text) or text[start] != "{":
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def product_items(flight: str) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for m in re.finditer(r'"productItem"\s*:\s*\{', flight):
        raw = extract_object(flight, m.end() - 1)
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        try:
            out[int(obj.get("id"))] = obj
        except (TypeError, ValueError):
            continue
    return out


def _first(d: dict, *paths):
    for p in paths:
        cur = d
        for k in p.split("."):
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            else:
                cur = None
                break
        if cur not in (None, "", "$undefined"):
            return cur
    return None


def _apply_product(item: Item, p: dict) -> None:
    item.title = item.title or _first(p, "title") or ""
    fav = _first(p, "favouriteCount", "favourite_count")
    if isinstance(fav, int):
        item.favourites = fav
    views = _first(p, "viewCount", "view_count")
    if isinstance(views, int):
        item.views = views
    price = parse_money(_first(p, "price"))
    if price is not None:
        item.price = price
    cur = _first(p, "price.currencyCode", "price.currency_code")
    if cur:
        item.currency = cur
    total = parse_money(_first(p, "totalItemPrice", "total_item_price"))
    fee = parse_money(_first(p, "serviceFee", "service_fee"))
    if total is not None:
        item.total_price = total
    elif fee is not None and item.price is not None:
        item.total_price = round(item.price + fee, 2)
    item.brand = item.brand or _first(p, "brandTitle", "brand_title", "brand.title")
    item.size = item.size or _first(p, "sizeTitle", "size_title", "size.title")
    item.condition = item.condition or _first(p, "status", "condition", "statusTitle")
    photo = _first(p, "photo.url", "photo.fullSizeUrl", "photo.full_size_url",
                   "thumbnailUrl", "image.url", "photos.0.url")
    if isinstance(photo, str) and photo.startswith("http"):
        item.photo = photo
    uid = _first(p, "user.id", "userId", "user_id", "seller.id")
    if uid is not None:
        try:
            item.seller_id = int(uid)
        except (TypeError, ValueError):
            pass
    item.seller_login = item.seller_login or _first(p, "user.login", "seller.login")
    promo = _first(p, "isPromoted", "promoted", "is_promoted")
    if isinstance(promo, bool):
        item.promoted = promo
    item.extra["product_keys"] = sorted(p.keys())


def parse_catalog_html(page: str, base: str) -> list[Item]:
    marks = list(CARD_RE.finditer(page))
    items: dict[int, Item] = {}
    order: list[int] = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else min(len(page), m.start() + 20000)
        card = page[m.start():end]
        iid = int(m.group(1))
        link = re.search(r'href="(/items/\d+[^"?]*)', card)
        label = re.search(r'title="([^"]+)"', card) or re.search(r'alt="([^"]+)"', card)
        img = re.search(r'<img[^>]+src="(https://[^"]+)"', card)
        item = Item(id=iid, source="html")
        if label:
            f = parse_label(htmllib.unescape(label.group(1)))
            item.title, item.brand, item.size, item.condition = (
                f["title"], f["brand"], f["size"], f["condition"])
            item.price, item.total_price = f["price"], f["total"]
            if f["currency"]:
                item.currency = f["currency"]
        if link:
            item.url = base + htmllib.unescape(link.group(1))
        if img:
            item.photo = htmllib.unescape(img.group(1))
        items[iid] = item
        order.append(iid)

    products = product_items(decode_flight(page)) if "__next_f" in page else {}
    for iid, p in products.items():
        if iid not in items:
            url = _first(p, "url", "path") or ""
            items[iid] = Item(id=iid, url=(url if url.startswith("http") else base + url),
                              source="html-json")
            order.append(iid)
        _apply_product(items[iid], p)
        if not items[iid].url:
            url = _first(p, "url", "path") or ""
            items[iid].url = url if url.startswith("http") else base + url
    return [items[i].finalize() for i in order]
