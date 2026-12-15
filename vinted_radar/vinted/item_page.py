"""Страница отдельного объявления (HTML): лайки, просмотры, статус, цена."""
from __future__ import annotations

import html
import re

from ..util import parse_money
from .catalog_html import decode_flight


def parse_item_page(page: str) -> dict:
    flight = decode_flight(page) if "__next_f" in page else ""
    text = flight + "\n" + page.replace('\\"', '"')
    out: dict = {}

    def num(*keys):
        for k in keys:
            m = re.search(r'"%s"\s*:\s*(\d+)' % k, text)
            if m:
                return int(m.group(1))
        return None

    def flag(*keys):
        for k in keys:
            m = re.search(r'"%s"\s*:\s*(true|false)' % k, text)
            if m:
                return m.group(1) == "true"
        return None

    out["favourites"] = num("favourite_count", "favouriteCount")
    out["views"] = num("view_count", "viewCount")
    closed = flag("is_closed", "isClosed")
    reserved = flag("is_reserved", "isReserved")
    sold = flag("is_sold", "isSold")
    hidden = flag("is_hidden", "isHidden")
    if sold or (closed and not reserved):
        out["status"] = "sold"
    elif reserved:
        out["status"] = "reserved"
    elif hidden:
        out["status"] = "hidden"
    elif closed is False or reserved is False:
        out["status"] = "active"
    m = re.search(r'"price"\s*:\s*\{[^{}]*"amount"\s*:\s*"?([\d.,]+)', text)
    if m:
        out["price"] = parse_money(m.group(1))
    m = re.search(r'/member/(\d+)', page)
    if m:
        out["seller_id"] = int(m.group(1))
    m = re.search(r'"description"\s*:\s*"((?:[^"\\]|\\.){0,2000})"', text)
    if m:
        out["description"] = _unescape(m.group(1))[:2000]
    photos: list[str] = []
    for m in PHOTO_RE.finditer(text.replace("\\/", "/").replace("\\u0026", "&")):
        url = m.group(0)
        if url not in photos:
            photos.append(url)
    if photos:
        out["photos"] = photos[:8]
    m = re.search(r'"brand_dto"\s*:\s*\{[^{}]*?"title"\s*:\s*"((?:[^"\\]|\\.)+)"', text)
    if m:
        out["brand"] = _unescape(m.group(1))
    m = re.search(r'<meta property="og:title" content="([^"]*)"', page)
    if m:
        title = re.sub(r"\s*\|\s*Vinted\s*$", "", html.unescape(m.group(1))).strip()
        sm = SIZE_SUFFIX.search(title)
        if sm:
            out["size"] = sm.group(1).strip()
            title = title[:sm.start()].strip()
        if title:
            out["title"] = title
    m = re.search(r'<meta property="og:image" content="([^"]+)"', page)
    if m and m.group(1).startswith("https://"):
        out["photo"] = html.unescape(m.group(1))
    return out


# «Carhartt Detroit Jacket - Größe L» — размер в заголовке страницы на разных языках
SIZE_SUFFIX = re.compile(r"\s+-\s+(?:Größe|Grösse|Taglia|Taille|Size|Rozmiar|Maat|Talla|Velikost|"
                         r"Tamanho|Méret|Storlek|Størrelse|Koko)\s+(.{1,20})$", re.I)


PHOTO_RE = re.compile(r'https://images\d*\.vinted\.net/t/[^"\s\\<>]+?/(?:f800|full_size|f1200)/[^"\s\\<>]+')


def _unescape(s: str) -> str:
    try:
        import json
        return json.loads('"' + s + '"')
    except ValueError:
        return s.replace("\\n", "\n")
