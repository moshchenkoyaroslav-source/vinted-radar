"""Выгрузка собранных данных для своего анализа (pandas, Excel, Jupyter): zip с CSV.

Время — Unix-секунды (как в базе) и рядом читаемая дата UTC. Логины продавцов и ссылки
на профили не выгружаются: для анализа рынка они не нужны.
"""
from __future__ import annotations

import csv
import io
import os
import zipfile
from datetime import datetime, timezone

from .util import now

# таблица → (столбцы, SQL). Время — *_at / ts / first_seen / last_seen.
TABLES: dict[str, tuple[list[str], str]] = {
    "items": (["id", "title", "brand", "seg", "kind", "brand_id", "catalog_id", "size", "condition_id", "condition",
               "price", "total_price", "currency", "favourites", "views", "status", "first_seen",
               "last_seen", "seller_id", "url"],
              "SELECT {cols} FROM items WHERE id IN (SELECT item_id FROM sample) "
              "OR id IN (SELECT item_id FROM watch_items WHERE created_at >= :since)"),
    "sample": (["item_id", "source", "watch_id", "enrolled_at", "listed_at", "first_price", "checks",
                "last_check", "last_active", "last_price", "last_favourites", "outcome", "ended_at",
                "next_check"], "SELECT {cols} FROM sample"),
    "sample_checks": (["item_id", "ts", "status", "price", "favourites"],
                      "SELECT {cols} FROM sample_checks ORDER BY item_id, ts"),
    "price_points": (["item_id", "ts", "price", "total_price"],
                     "SELECT {cols} FROM price_points WHERE item_id IN (SELECT item_id FROM sample) "
                     "OR ts >= :since"),
    "like_points": (["item_id", "ts", "favourites", "views"],
                    "SELECT {cols} FROM like_points WHERE item_id IN (SELECT item_id FROM sample) "
                    "OR ts >= :since"),
    "watch_items": (["watch_id", "item_id", "state", "created_at"],
                    "SELECT {cols} FROM watch_items WHERE created_at >= :since"),
    "research_polls": (["watch_id", "ts", "seen", "est"],
                       "SELECT {cols} FROM research_polls WHERE ts >= :since ORDER BY watch_id, ts"),
    "watches": (["id", "name", "research", "query", "brands", "price_from", "price_to"], None),
    "deals": (["id", "item_id", "title", "brand", "bought_price", "bought_at", "listed_price",
               "listed_at", "sold_price", "sold_at", "costs", "likes", "listing_status"],
              "SELECT {cols} FROM deals"),
}
TIME_COLS = {"first_seen", "last_seen", "enrolled_at", "listed_at", "last_check", "last_active",
             "ended_at", "next_check", "ts", "created_at", "bought_at", "sold_at"}


def _iso(v):
    if v in (None, ""):
        return ""
    return datetime.fromtimestamp(float(v), timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _existing(db, table: str) -> set[str]:
    return {r[1] for r in db.q(f"PRAGMA table_info({table})")}


def table_rows(db, name: str, since: float):
    cols, sql = TABLES[name]
    if name == "watches":
        yield cols
        for w in db.watches():
            yield [w.id, w.name, int(bool(getattr(w, "research", False))), w.query,
                   "|".join(w.brand_names), w.price_from, w.price_to]
        return
    have = _existing(db, name if name != "items" else "items")
    cols = [c for c in cols if c in have]
    header = []
    for c in cols:
        header.append(c)
        if c in TIME_COLS:
            header.append(c + "_utc")
    yield header
    for r in db.conn.execute(sql.format(cols=", ".join(cols)), {"since": since}):
        row = []
        for c in cols:
            row.append(r[c])
            if c in TIME_COLS:
                row.append(_iso(r[c]))
        yield row


def data_dictionary() -> str:
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "DATA.md")
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return "Описание столбцов: docs/DATA.md в репозитории vinted-radar.\n"


def export_zip(db, days: int = 365) -> bytes:
    """Все таблицы для анализа одним zip-архивом."""
    from .engine.analytics import fill_kinds
    since = now() - days * 86400
    fill_kinds(db, db.q("SELECT id, brand, title, seg, kind FROM items WHERE seg IS NULL OR kind IS NULL"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in TABLES:
            s = io.StringIO()
            w = csv.writer(s)
            for row in table_rows(db, name, since):
                w.writerow(row)
            z.writestr(f"{name}.csv", s.getvalue())
        z.writestr("DATA.md", data_dictionary())
    return buf.getvalue()
