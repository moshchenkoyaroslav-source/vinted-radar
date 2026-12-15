"""Источник данных 2: JSON API https://api.vinted.<tld>/svc-catalogue/items
(Vinted перенёс поиск сюда в сентябре 2026). Фильтры: attribute_ids[<name>]=1,2,3.
"""
from __future__ import annotations

from ..util import parse_money
from .models import Item


def _first(d, *keys):
    for k in keys:
        cur = d
        for part in k.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur not in (None, ""):
            return cur
    return None


def parse_api_item(d: dict, base: str) -> Item | None:
    iid = _first(d, "id", "item_id")
    try:
        iid = int(iid)
    except (TypeError, ValueError):
        return None
    url = _first(d, "url", "path") or f"/items/{iid}"
    item = Item(id=iid, source="api", url=url if url.startswith("http") else base + url)
    item.title = _first(d, "title") or ""
    item.price = parse_money(_first(d, "price"))
    item.total_price = parse_money(_first(d, "total_item_price"))
    if item.total_price is None:
        fee = parse_money(_first(d, "service_fee"))
        if fee is not None and item.price is not None:
            item.total_price = round(item.price + fee, 2)
    cur = _first(d, "price.currency_code", "currency")
    if isinstance(cur, str):
        item.currency = cur
    item.brand = _first(d, "brand_title", "brand.title")
    item.size = _first(d, "size_title", "size.title")
    for key in ("brand", "size"):           # в гардеробе — просто строки
        if not getattr(item, key) and isinstance(d.get(key), str) and d[key].strip():
            setattr(item, key, d[key].strip())
    item.condition = _first(d, "status", "condition")
    box = d.get("item_box") or {}
    second = box.get("second_line") if isinstance(box, dict) else None
    if second and (not item.size or not item.condition):
        parts = [p.strip() for p in str(second).split("·")]
        if len(parts) >= 2:
            item.size = item.size or parts[0]
            item.condition = item.condition or parts[1]
    if not item.brand and isinstance(box, dict) and box.get("first_line"):
        item.brand = box["first_line"]
    photo = d.get("photo") or {}
    item.photo = _first(photo, "full_size_url", "url") if isinstance(photo, dict) else None
    ts = _first(photo, "high_resolution.timestamp") if isinstance(photo, dict) else None
    if isinstance(ts, (int, float)):
        item.extra["photo_ts"] = int(ts)
    if not item.photo:   # гардероб продавца: список photos вместо photo
        photos = d.get("photos")
        if isinstance(photos, list) and photos:
            main = next((p for p in photos if isinstance(p, dict) and p.get("is_main")), photos[0])
            if isinstance(main, dict):
                item.photo = main.get("full_size_url") or main.get("url")
    if d.get("is_closed") is True:
        item.extra["status"] = "sold"
    elif d.get("is_reserved") is True:
        item.extra["status"] = "reserved"
    elif d.get("is_hidden") is True or d.get("is_draft") is True:
        item.extra["status"] = "hidden"
    fav = _first(d, "favourite_count")
    item.favourites = fav if isinstance(fav, int) else None
    views = _first(d, "view_count")
    item.views = views if isinstance(views, int) else None
    promo = _first(d, "promoted", "is_promoted")
    item.promoted = promo if isinstance(promo, bool) else None
    user = d.get("user") or {}
    if isinstance(user, dict):
        uid = user.get("id") or d.get("user_id")
        try:
            item.seller_id = int(uid) if uid is not None else None
        except (TypeError, ValueError):
            pass
        item.seller_login = user.get("login")
        rep = user.get("feedback_reputation")
        if isinstance(rep, (int, float)):
            item.seller_rating = round(float(rep) * 5, 2) if rep <= 1 else float(rep)
        cnt = user.get("feedback_count")
        item.seller_reviews = cnt if isinstance(cnt, int) else None
        biz = user.get("business")
        item.seller_business = biz if isinstance(biz, bool) else None
    return item.finalize()


def parse_api_response(data: dict, base: str) -> list[Item]:
    items = data.get("items")
    if not isinstance(items, list):
        raise ValueError("в ответе нет списка items")
    out = []
    for d in items:
        if isinstance(d, dict):
            it = parse_api_item(d, base)
            if it:
                out.append(it)
    return out
