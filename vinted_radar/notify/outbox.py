"""Очередь уведомлений: доставка ровно один раз, тихие часы, дайджест, сводки."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import asdict
from datetime import datetime

from ..util import now
from .formatter import digest_line
from .schedule import quiet_until, tz

log = logging.getLogger("outbox")


class PermanentError(Exception):
    """Сообщение не может быть доставлено (чат удалён, бот заблокирован)."""


class RetryLater(Exception):
    def __init__(self, seconds: float):
        super().__init__(f"retry after {seconds}")
        self.seconds = seconds


class Notifier:
    def __init__(self, db, settings, sender=None):
        self.db = db
        self.s = settings
        self.sender = sender
        self.wake = asyncio.Event()
        self.running = False
        self.weekly_hooks: list = []            # доп. задачи вместе с недельным отчётом

    # ------------------------------------------------------------ постановка
    def _quiet(self, status: str, silent: bool) -> tuple[str, bool, float]:
        until = quiet_until(self.s["quiet_hours"], self.s["timezone"])
        if not until or status != "pending":
            return status, silent, 0.0
        mode = self.s["quiet_mode"]
        if mode == "drop":
            return "dropped", silent, 0.0
        if mode == "silent":
            return status, True, 0.0
        return status, silent, until.timestamp()

    def _insert(self, chat_id, kind, item_id, watch_id, payload: dict, status="pending",
                silent=False) -> None:
        status, silent, after = self._quiet(status, silent)
        self.db.x("""INSERT OR IGNORE INTO outbox(chat_id, kind, item_id, watch_id, payload,
                     silent, status, created_at, send_after) VALUES(?,?,?,?,?,?,?,?,?)""",
                  (chat_id, kind, item_id, watch_id, json.dumps(payload, ensure_ascii=False),
                   int(silent), status, now(), after))

    async def enqueue_match(self, m) -> None:
        payload = {"watch_name": m.watch.name, "score": asdict(m.score), "flags": m.flags,
                   "age_s": m.age_s, "header": getattr(m, "header", ""),
                   "notes": getattr(m, "notes", [])}
        deliver = m.watch.deliver
        for chat in self.db.chats():
            if self._merge_duplicate(chat, m, deliver):
                continue
            self._insert(chat, "item", m.item.id, m.watch.id, payload,
                         "digest" if deliver == "digest" else "pending", deliver == "silent")
        self.wake.set()

    def _merge_duplicate(self, chat, m, deliver: str) -> bool:
        """Вещь уже подошла под другое наблюдение — вторую карточку не шлём.
        Если первая ещё не ушла, в ней будут названия обоих наблюдений."""
        other = self.db.q1("SELECT id, status, payload FROM outbox WHERE chat_id=? AND kind='item' "
                           "AND item_id=? AND watch_id IS NOT ? AND created_at > ? "
                           "ORDER BY id DESC LIMIT 1", (chat, m.item.id, m.watch.id, now() - 7 * 86400))
        if not other:
            return False
        if other["status"] in ("pending", "digest"):
            p = json.loads(other["payload"] or "{}")
            names = p.get("watch_name") or ""
            if m.watch.name and m.watch.name not in names.split(" + "):
                p["watch_name"] = f"{names} + {m.watch.name}" if names else m.watch.name
            status = "pending" if other["status"] == "digest" and deliver != "digest" else other["status"]
            self.db.x("UPDATE outbox SET payload=?, status=? WHERE id=?",
                      (json.dumps(p, ensure_ascii=False), status, other["id"]))
        return True

    async def enqueue_event(self, kind: str, item_id: int, watch_id: int | None, text: str,
                            unique: bool = True) -> None:
        w = self.db.watch(watch_id) if watch_id else None
        payload = {"header": text, "watch_name": w.name if w else ""}
        k = kind if unique else f"{kind}:{int(now())}"
        for chat in self.db.chats():
            self._insert(chat, k, item_id, watch_id, payload)
        self.wake.set()

    async def system_alert(self, text: str, key: str = "", every_s: float = 3600) -> None:
        if key:
            last = self.db.get_setting(f"alert_ts_{key}", 0) or 0
            if now() - last < every_s:
                return
            self.db.set_setting(f"alert_ts_{key}", now())
        self.db.log_event("warning", "system", text)
        for chat in self.db.chats():
            self.db.x("INSERT INTO outbox(chat_id, kind, payload, status, created_at, send_after)"
                      " VALUES(?, 'system', ?, 'pending', ?, 0)",
                      (chat, json.dumps({"text": text}, ensure_ascii=False), now()))
        self.wake.set()

    async def text(self, text: str) -> None:
        for chat in self.db.chats():
            self.db.x("INSERT INTO outbox(chat_id, kind, payload, status, created_at, send_after)"
                      " VALUES(?, 'text', ?, 'pending', ?, 0)",
                      (chat, json.dumps({"text": text}, ensure_ascii=False), now()))
        self.wake.set()

    # ------------------------------------------------------------ отправка
    async def run(self) -> None:
        self.running = True
        while self.running:
            try:
                sent = await self.flush()
                await self.periodic()
            except Exception:  # noqa: BLE001
                log.exception("ошибка очереди уведомлений")
                sent = 0
            if not sent:
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=10)
                except asyncio.TimeoutError:
                    pass
                self.wake.clear()

    def stop(self) -> None:
        self.running = False
        self.wake.set()

    async def flush(self, limit: int = 20) -> int:
        if not self.sender:
            return 0
        rows = self.db.q("SELECT * FROM outbox WHERE status='pending' AND send_after<=? "
                         "ORDER BY id LIMIT ?", (now(), limit))
        sent = 0
        for r in rows:
            payload = json.loads(r["payload"] or "{}")
            try:
                if r["kind"] in ("system", "text"):
                    mid = await self.sender.send_text(r["chat_id"], payload.get("text", ""),
                                                      silent=bool(r["silent"]))
                else:
                    it = self.db.item_obj(r["item_id"])
                    if it is None:
                        self.db.x("UPDATE outbox SET status='failed', error='нет вещи' WHERE id=?",
                                  (r["id"],))
                        continue
                    mid = await self.sender.send_item(r["chat_id"], it, payload,
                                                      silent=bool(r["silent"]),
                                                      watch_id=r["watch_id"])
                self.db.x("UPDATE outbox SET status='sent', sent_at=?, message_id=? WHERE id=?",
                          (now(), mid, r["id"]))
                if r["kind"] == "item" and r["watch_id"]:
                    self.db.x("UPDATE watches SET sent=sent+1 WHERE id=?", (r["watch_id"],))
                sent += 1
            except RetryLater as e:
                self.db.x("UPDATE outbox SET send_after=?, attempts=attempts+1 WHERE id=?",
                          (now() + e.seconds, r["id"]))
                break
            except PermanentError as e:
                self.db.x("UPDATE outbox SET status='failed', error=? WHERE id=?",
                          (str(e)[:300], r["id"]))
            except Exception as e:  # noqa: BLE001
                attempts = r["attempts"] + 1
                status = "failed" if attempts >= 5 else "pending"
                self.db.x("UPDATE outbox SET attempts=?, status=?, error=?, send_after=? WHERE id=?",
                          (attempts, status, str(e)[:300], now() + 30 * attempts, r["id"]))
                log.warning("не отправилось (%s): %s", r["id"], e)
            await asyncio.sleep(1.1)
        return sent

    # ------------------------------------------------------------ периодика
    async def periodic(self) -> None:
        await self.digest_job()
        await self.daily_job()
        await self.weekly_job()

    async def weekly_job(self, force: bool = False) -> bool:
        """Недельный отчёт: находки, цены по брендам, сделки, расходы на AI."""
        day = int(self.s["weekly_report_day"])
        if day < 0 and not force:
            return False
        local = datetime.now(tz(self.s["timezone"]))
        week = local.strftime("%G-W%V")
        if not force:
            if local.weekday() != day or local.hour != int(self.s["weekly_report_hour"]):
                return False
            if self.db.get_setting("weekly_report_week") == week:
                return False
        self.db.set_setting("weekly_report_week", week)
        from ..engine.market import ai_spent_since, weekly_report_text
        text = weekly_report_text(self.db, self.s, ai_spent_since(self.db, now() - 7 * 86400))
        await self.text(text)
        for hook in self.weekly_hooks:          # копия базы и т. п.
            try:
                await hook()
            except Exception:  # noqa: BLE001
                log.exception("недельная задача")
        return True

    async def digest_job(self, force: bool = False) -> int:
        if not self.sender:
            return 0
        every = float(self.s["digest_every_h"] or 3) * 3600
        last = self.db.get_setting("digest_last", 0) or 0
        if not force and now() - last < every:
            return 0
        if quiet_until(self.s["quiet_hours"], self.s["timezone"]) and not force:
            return 0
        self.db.set_setting("digest_last", now())
        total = 0
        for chat in {r[0] for r in self.db.q("SELECT DISTINCT chat_id FROM outbox WHERE status='digest'")}:
            rows = self.db.q("SELECT * FROM outbox WHERE status='digest' AND chat_id=? ORDER BY id",
                             (chat,))
            lines, groups = [], {}
            for r in rows:
                p = json.loads(r["payload"] or "{}")
                groups.setdefault(p.get("watch_name") or "Поиск", []).append((r, p))
            for name, entries in groups.items():
                lines.append(f"\n<b>🔎 {name}</b> — {len(entries)}")
                for r, p in entries[:15]:
                    it = self.db.item_obj(r["item_id"])
                    if it:
                        lines.append(digest_line(it, p.get("score")))
                if len(entries) > 15:
                    lines.append(f"… и ещё {len(entries) - 15}")
            if lines:
                text = f"🗞 Дайджест: {len(rows)} новых" + "\n".join(lines)
                try:
                    await self.sender.send_text(chat, text[:4000], silent=True)
                except Exception as e:  # noqa: BLE001
                    log.warning("дайджест не отправлен: %s", e)
                    continue
            ids = [r["id"] for r in rows]
            self.db.x(f"UPDATE outbox SET status='sent', sent_at=? WHERE id IN ({','.join('?' * len(ids))})",
                      [now(), *ids])
            total += len(rows)
        return total

    async def daily_job(self) -> None:
        zone = tz(self.s["timezone"])
        local = datetime.now(zone)
        today = local.strftime("%Y-%m-%d")
        if local.hour != int(self.s["daily_summary_hour"]):
            return
        if self.db.get_setting("summary_day") == today:
            return
        self.db.set_setting("summary_day", today)
        await self.text(self.summary_text(24))

    def summary_text(self, hours: int = 24) -> str:
        since = now() - hours * 3600
        found = self.db.q1("SELECT COUNT(*) FROM watch_items WHERE state='matched' AND created_at>=?",
                           (since,))[0]
        seen = self.db.q1("SELECT COUNT(*) FROM watch_items WHERE created_at>=?", (since,))[0]
        rejected = self.db.q1("SELECT COUNT(*) FROM watch_items WHERE state='rejected' AND created_at>=?",
                              (since,))[0]
        deals = self.db.q("""SELECT wi.deal_pct, i.title, i.url, i.total_price FROM watch_items wi
                             JOIN items i ON i.id=wi.item_id WHERE wi.state='matched'
                             AND wi.created_at>=? AND wi.deal_pct IS NOT NULL
                             ORDER BY wi.deal_pct DESC LIMIT 3""", (since,))
        errors = self.db.q1("SELECT COUNT(*) FROM watches WHERE active=1 AND last_error IS NOT NULL")[0]
        lines = [f"📊 <b>Сводка за {hours} ч</b>",
                 f"Просмотрено объявлений: {seen}",
                 f"Подошло: {found} · отсеяно: {rejected}"]
        if deals:
            lines.append("Лучшие находки:")
            for d in deals:
                lines.append(f'• −{d["deal_pct"]:.0f}% <a href="{d["url"]}">{(d["title"] or "")[:50]}</a>'
                             f" — {d['total_price']:g} €")
        if errors:
            lines.append(f"⚠️ Наблюдений с ошибкой: {errors} (/status)")
        return "\n".join(lines)


def ts_hm(ts: float) -> str:
    return time.strftime("%d.%m %H:%M", time.localtime(ts))
