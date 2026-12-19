"""SQLite: схема, миграции и запросы. Один процесс, один поток событий."""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
from typing import Any, Iterable

from ..engine.watch import Watch
from ..util import norm_text, now
from ..vinted.models import Item

MIGRATIONS: list[str] = [
    # 1 — начальная схема
    """
    CREATE TABLE watches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        data TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1,
        seeded INTEGER NOT NULL DEFAULT 0,
        position INTEGER NOT NULL DEFAULT 0,
        created_at REAL, updated_at REAL,
        next_run_at REAL NOT NULL DEFAULT 0,
        last_run_at REAL, last_ok_at REAL, last_error TEXT,
        runs INTEGER NOT NULL DEFAULT 0,
        found INTEGER NOT NULL DEFAULT 0,
        sent INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE items (
        id INTEGER PRIMARY KEY,
        title TEXT, url TEXT, brand TEXT, size TEXT, condition TEXT, condition_id INTEGER,
        price REAL, total_price REAL, currency TEXT, photo TEXT,
        favourites INTEGER, views INTEGER,
        seller_id INTEGER, seller_login TEXT, promoted INTEGER, source TEXT,
        first_seen REAL, last_seen REAL, est_age_s REAL,
        status TEXT NOT NULL DEFAULT 'active', status_at REAL
    );
    CREATE INDEX items_first_seen ON items(first_seen);
    CREATE INDEX items_seller ON items(seller_id);
    CREATE INDEX items_brand ON items(brand);
    CREATE TABLE watch_items (
        watch_id INTEGER NOT NULL, item_id INTEGER NOT NULL,
        state TEXT NOT NULL, reason TEXT, flags TEXT,
        deal_pct REAL, tier TEXT, median REAL,
        created_at REAL NOT NULL,
        PRIMARY KEY (watch_id, item_id)
    );
    CREATE INDEX wi_watch_time ON watch_items(watch_id, created_at);
    CREATE INDEX wi_state_time ON watch_items(state, created_at);
    CREATE TABLE price_points (item_id INTEGER NOT NULL, ts REAL NOT NULL,
                               price REAL, total_price REAL);
    CREATE INDEX pp_item ON price_points(item_id, ts);
    CREATE TABLE like_points (item_id INTEGER NOT NULL, ts REAL NOT NULL,
                              favourites INTEGER, views INTEGER);
    CREATE INDEX lp_item ON like_points(item_id, ts);
    CREATE TABLE sellers (
        id INTEGER PRIMARY KEY, login TEXT, country TEXT, rating REAL, reviews INTEGER,
        business INTEGER, items INTEGER, checked_at REAL
    );
    CREATE TABLE blocklist (
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, value TEXT NOT NULL,
        note TEXT, created_at REAL, UNIQUE(kind, value)
    );
    CREATE TABLE hidden (item_id INTEGER PRIMARY KEY, created_at REAL);
    CREATE TABLE tracked (
        item_id INTEGER PRIMARY KEY, note TEXT, target_price REAL, created_at REAL,
        last_check REAL, last_price REAL, last_status TEXT
    );
    CREATE TABLE deals (
        id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER, title TEXT, brand TEXT,
        bought_price REAL, bought_at REAL, sold_price REAL, sold_at REAL,
        costs REAL, note TEXT
    );
    CREATE TABLE outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER NOT NULL, kind TEXT NOT NULL,
        item_id INTEGER, watch_id INTEGER, payload TEXT,
        silent INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending',
        attempts INTEGER NOT NULL DEFAULT 0, error TEXT,
        created_at REAL, send_after REAL NOT NULL DEFAULT 0, sent_at REAL, message_id INTEGER
    );
    CREATE UNIQUE INDEX outbox_unique ON outbox(chat_id, kind, item_id, watch_id)
        WHERE item_id IS NOT NULL;
    CREATE INDEX outbox_pending ON outbox(status, send_after);
    CREATE TABLE chats (chat_id INTEGER PRIMARY KEY, title TEXT, paired_at REAL,
                        muted INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, level TEXT,
                         source TEXT, message TEXT);
    CREATE INDEX events_ts ON events(ts);
    """,
    # 2 — перевыложенные объявления, глубокая проверка, AI-оценки
    """
    ALTER TABLE items ADD COLUMN title_norm TEXT;
    ALTER TABLE items ADD COLUMN description TEXT;
    ALTER TABLE items ADD COLUMN photos TEXT;
    ALTER TABLE items ADD COLUMN checked_at REAL;
    ALTER TABLE items ADD COLUMN risk TEXT;
    UPDATE items SET title_norm = norm(title);
    CREATE INDEX items_title_norm ON items(title_norm);
    CREATE TABLE ai_reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER NOT NULL, created_at REAL,
        model TEXT, verdict TEXT, cost_usd REAL, error TEXT
    );
    CREATE INDEX ai_item ON ai_reviews(item_id, created_at);
    """,
    # 3 — разные виды AI-запросов (оценка, фото, объявление), отпечатки фото
    """
    ALTER TABLE ai_reviews ADD COLUMN kind TEXT NOT NULL DEFAULT 'review';
    CREATE TABLE photo_hashes (
        item_id INTEGER PRIMARY KEY, hash INTEGER NOT NULL, seller_id INTEGER,
        seller_login TEXT, created_at REAL
    );
    CREATE INDEX ph_created ON photo_hashes(created_at);
    """,
    # 4 — где продавец и насколько активен (для быстрого оборота)
    """
    ALTER TABLE sellers ADD COLUMN city TEXT;
    ALTER TABLE sellers ADD COLUMN holiday INTEGER;
    ALTER TABLE sellers ADD COLUMN last_login REAL;
    """,
    # 5 — склад: выложено/продано, слежение за своими объявлениями
    """
    ALTER TABLE deals ADD COLUMN listed_price REAL;
    ALTER TABLE deals ADD COLUMN listed_at REAL;
    ALTER TABLE deals ADD COLUMN listing_url TEXT;
    ALTER TABLE deals ADD COLUMN listing_id INTEGER;
    ALTER TABLE deals ADD COLUMN listing_status TEXT;
    ALTER TABLE deals ADD COLUMN likes INTEGER;
    ALTER TABLE deals ADD COLUMN last_check REAL;
    ALTER TABLE deals ADD COLUMN reminded_at REAL;
    CREATE TABLE listing_points (deal_id INTEGER NOT NULL, ts REAL NOT NULL, price REAL,
                                 favourites INTEGER, status TEXT);
    CREATE INDEX lpts_deal ON listing_points(deal_id, ts);
    """,
    # 6 — данные о рынке: выборка вещей, которые перепроверяем (продано ли, за сколько, как быстро)
    """
    ALTER TABLE items ADD COLUMN catalog_id INTEGER;
    ALTER TABLE items ADD COLUMN brand_id INTEGER;
    CREATE TABLE sample (
        item_id INTEGER PRIMARY KEY, source TEXT NOT NULL, watch_id INTEGER,
        enrolled_at REAL NOT NULL, listed_at REAL, first_price REAL,
        next_check REAL, checks INTEGER NOT NULL DEFAULT 0, last_check REAL,
        last_active REAL, last_price REAL, last_favourites INTEGER,
        outcome TEXT NOT NULL DEFAULT 'active', ended_at REAL
    );
    CREATE INDEX sample_due ON sample(outcome, next_check);
    CREATE TABLE sample_checks (item_id INTEGER NOT NULL, ts REAL NOT NULL, status TEXT,
                                price REAL, favourites INTEGER);
    CREATE INDEX sc_item ON sample_checks(item_id, ts);
    """,
    # 7 — охват 📊-наблюдений: сколько новых увидели и сколько их было (оценка по id)
    """
    CREATE TABLE research_polls (watch_id INTEGER NOT NULL, ts REAL NOT NULL,
                                 seen INTEGER NOT NULL, est INTEGER NOT NULL);
    CREATE INDEX rp_watch ON research_polls(watch_id, ts);
    ALTER TABLE items ADD COLUMN seg TEXT;   -- модель или тип вещи (research.segment_of), '' — не узнали
    """,
    # 8 — категория вещи (шапки, куртки…) у каждого объявления, независимо от модели
    """
    ALTER TABLE items ADD COLUMN kind TEXT;  -- research.category_of, '' — не узнали
    """,
]


class Database:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.create_function("norm", 1, norm_text, deterministic=True)
        self.migrate()

    # ------------------------------------------------------------ базовое
    def migrate(self) -> None:
        self.conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        row = self.conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        version = int(row[0]) if row else 0
        for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
            with self.tx():
                for stmt in _split(sql):
                    self.conn.execute(stmt)
                self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema', ?)",
                                  (str(i),))

    def tx(self):
        db = self

        class _Tx:
            def __enter__(self):
                db.conn.execute("BEGIN")

            def __exit__(self, et, ev, tb):
                db.conn.execute("ROLLBACK" if et else "COMMIT")
                return False
        return _Tx()

    def q(self, sql: str, args: Iterable = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, tuple(args)).fetchall()

    def q1(self, sql: str, args: Iterable = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, tuple(args)).fetchone()

    def x(self, sql: str, args: Iterable = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, tuple(args))

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------ настройки
    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.q1("SELECT value FROM settings WHERE key=?", (key,))
        if row is None:
            return default
        try:
            return json.loads(row[0])
        except ValueError:
            return row[0]

    def set_setting(self, key: str, value: Any) -> None:
        self.x("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
               (key, json.dumps(value, ensure_ascii=False)))

    def secret(self, key: str, nbytes: int = 16) -> str:
        val = self.get_setting(key)
        if not val:
            val = secrets.token_urlsafe(nbytes)
            self.set_setting(key, val)
        return val

    def log_event(self, level: str, source: str, message: str) -> None:
        self.x("INSERT INTO events(ts, level, source, message) VALUES(?,?,?,?)",
               (now(), level, source, message[:2000]))

    # ------------------------------------------------------------ наблюдения
    def _watch(self, row) -> Watch:
        w = Watch.from_json(row["data"], row["id"])
        w.active = bool(row["active"])
        return w

    def watches(self, active_only: bool = False) -> list[Watch]:
        sql = "SELECT * FROM watches" + (" WHERE active=1" if active_only else "")
        return [self._watch(r) for r in self.q(sql + " ORDER BY position, id")]

    def watch(self, wid: int) -> Watch | None:
        row = self.q1("SELECT * FROM watches WHERE id=?", (wid,))
        return self._watch(row) if row else None

    def watch_row(self, wid: int) -> sqlite3.Row | None:
        return self.q1("SELECT * FROM watches WHERE id=?", (wid,))

    def watch_rows(self) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM watches ORDER BY position, id")

    def save_watch(self, w: Watch) -> Watch:
        w.normalize()
        t = now()
        if w.id:
            old = self.watch(w.id)
            self.x("UPDATE watches SET data=?, active=?, updated_at=? WHERE id=?",
                   (w.to_json(), int(w.active), t, w.id))
            if old and _search_key(old) != _search_key(w):
                # условия поиска изменились — снова «тихий» первый проход
                self.x("UPDATE watches SET seeded=0, next_run_at=0 WHERE id=?", (w.id,))
        else:
            pos = (self.q1("SELECT COALESCE(MAX(position), 0) + 1 FROM watches") or [1])[0]
            cur = self.x("INSERT INTO watches(data, active, position, created_at, updated_at)"
                         " VALUES(?,?,?,?,?)", (w.to_json(), int(w.active), pos, t, t))
            w.id = cur.lastrowid
        return w

    def set_watch_active(self, wid: int, active: bool) -> None:
        w = self.watch(wid)
        if w:
            w.active = active
            self.x("UPDATE watches SET data=?, active=?, next_run_at=0 WHERE id=?",
                   (w.to_json(), int(active), wid))

    def delete_watch(self, wid: int) -> None:
        with self.tx():
            self.x("DELETE FROM watch_items WHERE watch_id=?", (wid,))
            self.x("DELETE FROM outbox WHERE watch_id=? AND status='pending'", (wid,))
            self.x("DELETE FROM watches WHERE id=?", (wid,))

    def watch_run_done(self, wid: int, ok: bool, error: str | None, next_run_at: float,
                       found: int = 0, seeded: bool | None = None) -> None:
        t = now()
        self.x("UPDATE watches SET last_run_at=?, last_ok_at=CASE WHEN ? THEN ? ELSE last_ok_at END,"
               " last_error=?, next_run_at=?, runs=runs+1, found=found+?"
               + (", seeded=1" if seeded else "") + " WHERE id=?",
               (t, int(ok), t, error, next_run_at, found, wid))

    # ------------------------------------------------------------ объявления
    def known_item_ids(self, wid: int, ids: list[int]) -> set[int]:
        if not ids:
            return set()
        marks = ",".join("?" * len(ids))
        rows = self.q(f"SELECT item_id FROM watch_items WHERE watch_id=? AND item_id IN ({marks})",
                      [wid, *ids])
        return {r[0] for r in rows}

    def upsert_item(self, it: Item, age_s: float | None = None) -> sqlite3.Row | None:
        """Сохраняет объявление; возвращает прежние цену/лайки (None — новое)."""
        t = now()
        old = self.q1("SELECT price, total_price, favourites, views FROM items WHERE id=?", (it.id,))
        if old is None:
            self.x("""INSERT INTO items(id, title, url, brand, size, condition, condition_id,
                      price, total_price, currency, photo, favourites, views, seller_id,
                      seller_login, promoted, source, first_seen, last_seen, est_age_s, title_norm)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (it.id, it.title, it.url, it.brand, it.size, it.condition, it.condition_id,
                    it.price, it.total_price, it.currency, it.photo, it.favourites, it.views,
                    it.seller_id, it.seller_login, _b(it.promoted), it.source, t, t, age_s,
                    norm_text(it.title)))
            if it.price is not None:
                self.x("INSERT INTO price_points(item_id, ts, price, total_price) VALUES(?,?,?,?)",
                       (it.id, t, it.price, it.total_price))
            if it.favourites is not None:
                self.x("INSERT INTO like_points(item_id, ts, favourites, views) VALUES(?,?,?,?)",
                       (it.id, t, it.favourites, it.views))
            return None
        if it.title:
            self.x("UPDATE items SET title_norm=? WHERE id=?", (norm_text(it.title), it.id))
        self.x("""UPDATE items SET title=COALESCE(?, title), url=COALESCE(?, url),
                  brand=COALESCE(?, brand), size=COALESCE(?, size),
                  condition=COALESCE(?, condition), condition_id=COALESCE(?, condition_id),
                  price=COALESCE(?, price), total_price=COALESCE(?, total_price),
                  photo=COALESCE(?, photo), favourites=COALESCE(?, favourites),
                  views=COALESCE(?, views), seller_id=COALESCE(?, seller_id),
                  seller_login=COALESCE(?, seller_login), last_seen=? WHERE id=?""",
               (it.title or None, it.url or None, it.brand, it.size, it.condition,
                it.condition_id, it.price, it.total_price, it.photo, it.favourites, it.views,
                it.seller_id, it.seller_login, t, it.id))
        if it.price is not None and old["price"] is not None and abs(it.price - old["price"]) > 0.001:
            self.x("INSERT INTO price_points(item_id, ts, price, total_price) VALUES(?,?,?,?)",
                   (it.id, t, it.price, it.total_price))
        if it.favourites is not None and it.favourites != old["favourites"]:
            self.x("INSERT INTO like_points(item_id, ts, favourites, views) VALUES(?,?,?,?)",
                   (it.id, t, it.favourites, it.views))
        return old

    def save_item_page(self, iid: int, info: dict, risks: list[str] | None = None) -> None:
        """Данные со страницы вещи: описание, фото, лайки, просмотры, статус, риски."""
        self.x("""UPDATE items SET description=COALESCE(?, description),
                  photos=COALESCE(?, photos), checked_at=?, risk=?,
                  favourites=COALESCE(?, favourites), views=COALESCE(?, views),
                  seller_id=COALESCE(seller_id, ?) WHERE id=?""",
               (info.get("description") or None,
                json.dumps(info["photos"]) if info.get("photos") else None, now(),
                json.dumps(risks, ensure_ascii=False) if risks else None,
                info.get("favourites"), info.get("views"), info.get("seller_id"), iid))
        if info.get("favourites") is not None:
            self.x("INSERT INTO like_points(item_id, ts, favourites, views) VALUES(?,?,?,?)",
                   (iid, now(), info["favourites"], info.get("views")))
        if info.get("status") in ("sold", "reserved", "deleted", "hidden", "active"):
            row = self.q1("SELECT status FROM items WHERE id=?", (iid,))
            if row and row["status"] != info["status"]:
                self.set_item_status(iid, info["status"])

    def add_watch_item(self, wid: int, iid: int, state: str, reason: str | None = None,
                       flags: list[str] | None = None, deal_pct: float | None = None,
                       tier: str | None = None, median: float | None = None,
                       created_at: float | None = None) -> None:
        self.x("""INSERT OR REPLACE INTO watch_items(watch_id, item_id, state, reason, flags,
                  deal_pct, tier, median, created_at) VALUES(?,?,?,?,?,?,?,?,?)""",
               (wid, iid, state, reason, json.dumps(flags or []), deal_pct, tier, median,
                created_at or now()))

    def pending_items(self, wid: int) -> dict[int, float]:
        """Находки, которые ждут проверки продавца: id → с какого времени ждут."""
        return {r[0]: r[1] for r in self.q(
            "SELECT item_id, created_at FROM watch_items WHERE watch_id=? AND state='pending'", (wid,))}

    def set_seg(self, iid: int, seg: str | None, kind: str | None = None) -> None:
        self.x("UPDATE items SET seg=?, kind=? WHERE id=?", (seg or "", kind or "", iid))

    def item(self, iid: int) -> sqlite3.Row | None:
        return self.q1("SELECT * FROM items WHERE id=?", (iid,))

    def item_obj(self, iid: int) -> Item | None:
        r = self.item(iid)
        if not r:
            return None
        it = Item(id=r["id"], title=r["title"] or "", url=r["url"] or "", brand=r["brand"],
                  size=r["size"], condition=r["condition"], condition_id=r["condition_id"],
                  price=r["price"], total_price=r["total_price"], currency=r["currency"] or "EUR",
                  photo=r["photo"], favourites=r["favourites"], views=r["views"],
                  seller_id=r["seller_id"], seller_login=r["seller_login"],
                  promoted=None if r["promoted"] is None else bool(r["promoted"]),
                  source=r["source"] or "")
        s = self.seller(it.seller_id) if it.seller_id else None
        if s:
            apply_seller(it, s)
        return it

    def set_item_status(self, iid: int, status: str) -> None:
        self.x("UPDATE items SET status=?, status_at=? WHERE id=?", (status, now(), iid))

    # ------------------------------------------------------------ продавцы
    def seller(self, sid: int) -> sqlite3.Row | None:
        return self.q1("SELECT * FROM sellers WHERE id=?", (sid,))

    def save_seller(self, d: dict) -> None:
        rep = d.get("feedback_reputation")
        rating = round(float(rep) * 5, 2) if isinstance(rep, (int, float)) and rep <= 1 else rep
        city = d.get("city") if d.get("expose_location", True) is not False else None
        self.x("""INSERT OR REPLACE INTO sellers(id, login, country, rating, reviews, business,
                  items, checked_at, city, holiday, last_login) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
               (int(d["id"]), d.get("login"),
                d.get("country_iso_code") or d.get("country_code") or d.get("country"),
                rating, d.get("feedback_count"), _b(d.get("business")),
                d.get("item_count"), now(), (city or "").strip() or None,
                _b(d.get("is_on_holiday")), _ts(d.get("last_loged_on_ts") or d.get("last_loged_on"))))

    # ------------------------------------------------------------ блок-лист
    def blocklist(self):
        from ..engine.filters import Blocklist
        from ..util import norm_text
        b = Blocklist()
        for r in self.q("SELECT kind, value FROM blocklist"):
            if r["kind"] == "seller":
                b.sellers.add(r["value"].lower())
            elif r["kind"] == "word":
                b.words.append(r["value"])
            elif r["kind"] == "brand":
                b.brands.add(norm_text(r["value"]))
        return b

    def block(self, kind: str, value: str, note: str = "") -> bool:
        value = value.strip()
        if kind == "seller":
            value = value.lower()
        cur = self.x("INSERT OR IGNORE INTO blocklist(kind, value, note, created_at)"
                     " VALUES(?,?,?,?)", (kind, value, note, now()))
        return cur.rowcount > 0

    def unblock(self, bid: int) -> None:
        self.x("DELETE FROM blocklist WHERE id=?", (bid,))

    def hidden_ids(self) -> set[int]:
        return {r[0] for r in self.q("SELECT item_id FROM hidden")}

    def hide(self, iid: int) -> None:
        self.x("INSERT OR IGNORE INTO hidden(item_id, created_at) VALUES(?,?)", (iid, now()))

    # ------------------------------------------------------------ склад (deals)
    def add_deal(self, title: str, bought_price: float | None, brand: str | None = None,
                 item_id: int | None = None, bought_at: float | None = None,
                 note: str | None = None) -> int:
        cur = self.x("INSERT INTO deals(item_id, title, brand, bought_price, bought_at, note)"
                     " VALUES(?,?,?,?,?,?)",
                     (item_id, title, brand, bought_price, bought_at or now(), note))
        return int(cur.lastrowid)

    def deal(self, did: int) -> sqlite3.Row | None:
        return self.q1("SELECT * FROM deals WHERE id=?", (did,))

    def deals(self, unsold_only: bool = False) -> list[sqlite3.Row]:
        where = " WHERE sold_price IS NULL AND sold_at IS NULL" if unsold_only else ""
        return self.q("SELECT * FROM deals" + where + " ORDER BY COALESCE(sold_at, bought_at) DESC")

    def mark_listed(self, did: int, price: float | None = None, url: str | None = None) -> None:
        from ..engine.inventory import listing_id
        r = self.deal(did)
        if not r:
            raise KeyError(did)
        self.x("""UPDATE deals SET listed_price=COALESCE(?, listed_price),
                  listing_url=COALESCE(?, listing_url), listing_id=COALESCE(?, listing_id),
                  listed_at=COALESCE(listed_at, ?) WHERE id=?""",
               (price, url, listing_id(url), now(), did))

    def mark_sold(self, did: int, price: float | None, at: float | None = None) -> None:
        if not self.deal(did):
            raise KeyError(did)
        self.x("UPDATE deals SET sold_price=COALESCE(?, sold_price, listed_price), sold_at=? WHERE id=?",
               (price, at or now(), did))

    def listing_likes(self, did: int) -> list[tuple[float, int]]:
        return [(r[0], r[1]) for r in self.q(
            "SELECT ts, favourites FROM listing_points WHERE deal_id=? AND favourites IS NOT NULL"
            " ORDER BY ts", (did,))]

    # ------------------------------------------------------------ чаты
    def chats(self) -> list[int]:
        return [r[0] for r in self.q("SELECT chat_id FROM chats WHERE muted=0")]

    def pair_chat(self, chat_id: int, title: str = "") -> None:
        self.x("INSERT OR REPLACE INTO chats(chat_id, title, paired_at, muted) VALUES(?,?,?,0)",
               (chat_id, title, now()))

    def is_paired(self, chat_id: int) -> bool:
        return self.q1("SELECT 1 FROM chats WHERE chat_id=?", (chat_id,)) is not None

    # ------------------------------------------------------------ обслуживание
    def backup(self, folder: str, keep: int = 14) -> str:
        import time
        os.makedirs(folder, exist_ok=True)
        dst_path = os.path.join(folder, time.strftime("radar-%Y%m%d-%H%M%S.db"))
        dst = sqlite3.connect(dst_path)
        self.conn.backup(dst)
        dst.close()
        files = sorted(f for f in os.listdir(folder) if f.startswith("radar-") and f.endswith(".db"))
        for old in files[:-keep]:
            os.remove(os.path.join(folder, old))
        return dst_path

    # ------------------------------------------------------------ выборка для анализа рынка
    def enroll(self, iid: int, source: str, watch_id: int | None, next_check: float,
               listed_at: float | None = None, price: float | None = None) -> bool:
        """Включить вещь в выборку (перепроверять позже). False — уже была."""
        cur = self.x("""INSERT OR IGNORE INTO sample(item_id, source, watch_id, enrolled_at,
                        listed_at, first_price, next_check, last_active, last_price)
                        VALUES(?,?,?,?,?,?,?,?,?)""",
                     (iid, source, watch_id, now(), listed_at, price, next_check, now(), price))
        return cur.rowcount > 0

    def enrolled_since(self, since: float, watch_id: int | None = None) -> int:
        if watch_id is None:
            return self.q1("SELECT COUNT(*) FROM sample WHERE enrolled_at >= ?", (since,))[0]
        return self.q1("SELECT COUNT(*) FROM sample WHERE enrolled_at >= ? AND watch_id=?",
                       (since, watch_id))[0]

    def due_samples(self, limit: int, t: float | None = None) -> list[sqlite3.Row]:
        return self.q("""SELECT s.*, i.url FROM sample s JOIN items i ON i.id=s.item_id
                         WHERE s.outcome IN ('active','reserved') AND s.next_check <= ?
                         ORDER BY s.next_check LIMIT ?""", (t or now(), limit))

    def record_check(self, iid: int, status: str, price: float | None, favourites: int | None,
                     next_check: float | None, t: float | None = None) -> None:
        """Итог перепроверки. status: active · reserved · sold · deleted · hidden.
        next_check=None — больше не проверять (исход известен или вышел срок)."""
        t = t or now()
        self.x("INSERT INTO sample_checks(item_id, ts, status, price, favourites) VALUES(?,?,?,?,?)",
               (iid, t, status, price, favourites))
        alive = status in ("active", "reserved")
        outcome = status if status in ("active", "reserved", "sold", "deleted") else "deleted"
        if alive and next_check is None:
            outcome = "expired"                      # всё ещё висит, но следить хватит
        self.x("""UPDATE sample SET checks=checks+1, last_check=?, next_check=?,
                  last_active=CASE WHEN ? THEN ? ELSE last_active END,
                  last_price=COALESCE(?, last_price),
                  last_favourites=COALESCE(?, last_favourites), outcome=?,
                  ended_at=CASE WHEN ? THEN NULL ELSE ? END WHERE item_id=?""",
               (t, next_check, int(status == "active"), t, price, favourites, outcome,
                int(outcome in ("active", "reserved")), t, iid))

    def cleanup(self, keep_days: int = 60, research_keep_days: int = 90) -> None:
        cutoff = now() - keep_days * 86400
        with self.tx():
            self.x("DELETE FROM watch_items WHERE created_at < ? AND state IN ('seeded','rejected')",
                   (cutoff,))
            self.x("DELETE FROM outbox WHERE status IN ('sent','dropped','failed') AND created_at < ?",
                   (cutoff,))
            self.x("DELETE FROM events WHERE ts < ?", (cutoff,))
            # «видел, не храню» нужно, только пока вещь на первой странице выдачи
            self.x("DELETE FROM watch_items WHERE state='skip' AND created_at < ?",
                   (now() - 3 * 86400,))
            self.x("DELETE FROM research_polls WHERE ts < ?",
                   (now() - max(keep_days, research_keep_days) * 86400,))
            self.x("DELETE FROM watch_items WHERE created_at < ? AND state='seen'",
                   (now() - max(keep_days, research_keep_days) * 86400,))
            self.x("""DELETE FROM items WHERE last_seen < ? AND id NOT IN (SELECT item_id FROM tracked)
                      AND id NOT IN (SELECT item_id FROM watch_items)
                      AND id NOT IN (SELECT item_id FROM sample)""", (cutoff,))
            self.x("DELETE FROM price_points WHERE item_id NOT IN (SELECT id FROM items)")
            self.x("DELETE FROM like_points WHERE item_id NOT IN (SELECT id FROM items)")
            self.x("DELETE FROM photo_hashes WHERE created_at < ?", (cutoff,))


def apply_seller(it: Item, s) -> None:
    it.seller_rating = s["rating"] if it.seller_rating is None else it.seller_rating
    it.seller_reviews = s["reviews"] if it.seller_reviews is None else it.seller_reviews
    if it.seller_business is None and s["business"] is not None:
        it.seller_business = bool(s["business"])
    if s["country"]:
        it.extra["seller_country"] = s["country"]
    keys = s.keys()
    if "city" in keys and s["city"]:
        it.extra["seller_city"] = s["city"]
    if "holiday" in keys and s["holiday"]:
        it.extra["seller_holiday"] = True
    if "last_login" in keys and s["last_login"]:
        it.extra["seller_last_login"] = s["last_login"]
    it.extra["seller_known"] = True
    it.seller_login = it.seller_login or s["login"]


def _ts(v) -> float | None:
    """Время последнего входа: число или ISO-строка Vinted."""
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v) / (1000 if v > 1e12 else 1)
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _search_key(w: Watch) -> tuple:
    return (w.query, tuple(w.brand_ids), tuple(w.catalog_ids), tuple(w.size_ids),
            tuple(w.status_ids), tuple(w.color_ids), tuple(w.material_ids),
            w.price_from, w.price_to)


def _b(v):
    return None if v is None else int(bool(v))


def _split(sql: str) -> list[str]:
    return [s.strip() for s in sql.split(";") if s.strip()]
