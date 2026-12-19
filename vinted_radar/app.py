"""Сборка приложения: БД, клиент, опросчик, уведомления, Telegram, веб."""
from __future__ import annotations

import asyncio
import logging
import signal
import time
from html import escape

from .config import Env, Settings, load_env
from .db import Database
from .engine.poller import Poller
from .notify.outbox import Notifier
from .util import human_age, now
from .vinted.client import VintedClient

log = logging.getLogger("app")


class App:
    def __init__(self, env: Env | None = None, db: Database | None = None):
        self.env = env or load_env()
        self.db = db or Database(self.env.db_path)
        self.settings = Settings(self.db)
        s = self.settings
        self.client = VintedClient(domain=s["domain"], min_gap=float(s["min_gap_s"]),
                                   rotate_minutes=float(s["session_rotate_min"]),
                                   source=s["source"], proxy=self.env.proxy)
        self.telegram = None
        token = self.env.telegram_token or s.get("telegram_token") or ""
        if token:
            from .notify.telegram import TelegramService
            self.telegram = TelegramService(self, token)
        self.notifier = Notifier(self.db, s, self.telegram)
        self.poller = Poller(self.db, self.client, s, self.notifier)
        from .ai import AiAdvisor
        self.ai = AiAdvisor(self.db, s, vinted=self.client, scorer=self.poller.scorer)
        self.poller.ai = self.ai
        from .engine.pricecheck import PriceChecker
        self.prices = PriceChecker(self.db, self.client, s)
        from .engine.research import Researcher
        self.research = Researcher(self.db, self.client, s, self.poller.clock)
        self.poller.research = self.research
        self.notifier.weekly_hooks.append(self.weekly_backup)
        self.notifier.weekly_hooks.append(self.weekly_research)
        self.started_at = now()
        self.restart_requested = False
        self._stop: asyncio.Event | None = None
        self._tasks: list[asyncio.Task] = []
        self._web_server = None
        if self.env.telegram_chat_id:
            try:
                self.db.pair_chat(int(self.env.telegram_chat_id), "из .env")
            except ValueError:
                log.warning("TELEGRAM_CHAT_ID должен быть числом")

    # ------------------------------------------------------------ запуск
    def request_restart(self, delay: float = 2.0) -> None:
        """Остановиться и запустить себя заново (после /update). delay — чтобы ушёл ответ в Telegram."""
        self.restart_requested = True
        loop = asyncio.get_running_loop()
        loop.call_later(delay, lambda: self._stop.set() if self._stop else None)

    async def run(self, web: bool = True) -> None:
        stop = self._stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:  # Windows
                pass
        code = self.db.secret("pairing_code", 4)
        log.info("vinted-radar запущен. Код привязки Telegram: /start %s", code)
        if not self.telegram:
            log.warning("TELEGRAM_TOKEN не задан — уведомления не отправляются (только веб и логи)")
        self._tasks = [asyncio.create_task(self.poller.run_forever(), name="poller"),
                       asyncio.create_task(self.notifier.run(), name="outbox"),
                       asyncio.create_task(self.maintenance(), name="maintenance")]
        if self.telegram:
            self._tasks.append(asyncio.create_task(self.telegram.run(), name="telegram"))
        if web:
            self._tasks.append(asyncio.create_task(self.serve_web(), name="web"))
        if self.telegram and self.db.chats():
            from .ops import git_version
            ver = git_version()
            await self.notifier.text("✅ vinted-radar запущен" + (f" (версия {ver})" if ver else "")
                                     + ". /status — состояние.")
        await self.report_rollback()
        self._tasks.append(asyncio.create_task(self.confirm_update_later(), name="update-check"))
        waiter = asyncio.create_task(stop.wait())
        # update-check разовая (через 90 с подтверждает обновление и завершается): её конец не повод
        # останавливать бота
        watched = [t for t in self._tasks if t.get_name() != "update-check"]
        done, _ = await asyncio.wait([waiter, *watched], return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            if t is not waiter and t.exception():
                log.error("задача %s упала: %r", t.get_name(), t.exception())
        await self.shutdown()

    async def shutdown(self) -> None:
        log.info("останавливаюсь…")
        self.poller.stop()
        self.notifier.stop()
        if self._web_server:
            self._web_server.should_exit = True
        if self.telegram:
            await self.telegram.stop()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.client.close()
        self.db.close()

    async def serve_web(self) -> None:
        import uvicorn

        from .web.app import create_app
        config = uvicorn.Config(create_app(self), host=self.env.web_host, port=self.env.web_port,
                                log_level="warning", lifespan="off")
        server = uvicorn.Server(config)
        server.install_signal_handlers = lambda: None  # сигналы ловит App
        self._web_server = server
        log.info("веб-интерфейс: http://%s:%s", self.env.web_host, self.env.web_port)
        await server.serve()

    async def maintenance(self) -> None:
        last_cleanup = 0.0
        while True:
            await asyncio.sleep(300)
            try:
                if now() - last_cleanup > 86400:
                    self.db.cleanup(int(self.settings["keep_days"]),
                                    int(self.settings["research_keep_days"]))
                    if self.db.path != ":memory:":
                        import os
                        self.db.backup(os.path.join(self.env.data_dir, "backups"))
                    last_cleanup = now()
                await self.check_stall()
                await self.check_tracked()
                await self.check_listings()
                await self.research_checks()
                await self.remind_stock()
                await self.check_health()
                await self.check_auto_update()
            except Exception:  # noqa: BLE001
                log.exception("ошибка обслуживания")

    def analytics(self, days: int = 90):
        """📊 Сегменты рынка, общий вывод и «как продаются находки радара».

        На Pi расчёт по месяцу данных — несколько секунд, а данные меняются медленно: держим
        результат 5 минут, пока не изменились выборка, набор 📊-наблюдений или настройки."""
        import json
        ids = [w.id for w in self.db.watches() if w.research]
        key = (days, tuple(ids), json.dumps(self.settings.all(), sort_keys=True, default=str),
               tuple(self.db.q1("SELECT COUNT(*), (SELECT MAX(rowid) FROM sample_checks) FROM sample")))
        hit = getattr(self, "_analytics_cache", None)
        if hit and hit[0] == key and now() - hit[1] < 300:
            return hit[2]
        out = self._analytics(days, ids)
        self._analytics_cache = (key, now(), out)
        return out

    def _analytics(self, days: int, ids: list[int]):
        from .engine import analytics as A
        segs = A.segments(self.db, self.settings, ids, days)
        summary = A.summarize(self.db, self.settings, segs)
        finds_obs = A.load_obs(self.db, days, "matched")
        finds = None
        if finds_obs:
            finds = A.build_segment("Находки радара", None, finds_obs, [], self.settings)
            finds.label = "Находки радара"
        return segs, summary, finds

    async def research_checks(self) -> dict:
        """📊 Перепроверки выборки: за 5-минутный проход — двенадцатая часть часовой нормы."""
        per_hour = float(self.settings["research_checks_per_hour"] or 0)
        if per_hour <= 0 or now() < self.client.blocked_until:
            return {}
        self._research_carry = getattr(self, "_research_carry", 0.0) + per_hour / 12
        n = int(self._research_carry)
        self._research_carry -= n
        return await self.research.run_checks(n)

    # ------------------------------------------------------------ обновления
    async def report_rollback(self) -> None:
        """deploy/guard.sh вернул прежнюю версию — сообщить, почему всё «откатилось»."""
        from .ops import take_rollback_note
        info = take_rollback_note(self.env.data_dir)
        if info is None:
            return
        text = (f"↩️ Новая версия {info.get('to') or '?'} не запустилась 3 раза подряд — вернул "
                f"прежнюю ({str(info.get('from') or '?')[:7]}). Радар работает как раньше. "
                "Причина — в /logs err; /update покажет обновление снова, когда его исправят.")
        self.db.log_event("warning", "update", text)
        await self.notifier.text(escape(text))

    async def confirm_update_later(self) -> None:
        """Проработали 90 секунд без падения — обновление удалось, откат больше не нужен."""
        from .ops import HEALTHY_AFTER_S, confirm_update
        await asyncio.sleep(HEALTHY_AFTER_S)
        info = confirm_update(self.env.data_dir)
        if info is not None:
            self.db.log_event("info", "update", f"версия {info.get('to')} работает")

    async def check_auto_update(self, force: bool = False) -> str:
        """Раз в день в auto_update_hour: есть ли новая версия на GitHub.
        notify — прислать сообщение (обновление — кнопкой в /update); auto — обновиться самому."""
        from datetime import datetime

        from .notify.schedule import tz
        from .ops import apply_update, check_updates
        mode = str(self.settings["auto_update"])
        if mode not in ("notify", "auto"):
            return "off"
        local = datetime.now(tz(str(self.settings["timezone"])))
        today = local.strftime("%Y-%m-%d")
        if not force:
            if local.hour < int(self.settings["auto_update_hour"]):     # после этого часа, раз в день:
                return "not now"                                         # компьютер мог спать ровно в него
            if self.db.get_setting("update_checked_day") == today:
                return "done"
        self.db.set_setting("update_checked_day", today)
        info = await check_updates()
        if not info["ok"]:
            self.db.log_event("warning", "update", info["error"])
            await self.notifier.system_alert(f"⚠️ Не могу проверить обновления: {escape(info['error'])}",
                                             key="update_check", every_s=7 * 86400)
            return "error"
        if not info["commits"]:
            return "latest"
        lines = "\n".join(f"• {escape(c[8:] if len(c) > 8 else c)}" for c in info["commits"][:8])
        if mode == "auto" and not info["dirty"]:
            res = await apply_update(data_dir=self.env.data_dir)
            if not res["ok"]:
                await self.notifier.system_alert(
                    f"⚠️ Автообновление не прошло: {escape(res['error'])}. /logs err — подробности.",
                    key="update_apply", every_s=86400)
                return "failed"
            self.db.log_event("info", "update", f"автообновление до {res['version']}")
            await self.notifier.text(f"⬆️ Автообновление {escape(info['current'])} → "
                                     f"{escape(res['version'])}:\n{lines}\nПерезапускаюсь. Если новая "
                                     "версия не запустится, вернусь к прежней сам.")
            await asyncio.sleep(5)              # дать сообщению уйти
            self.request_restart()
            return "updated"
        if self.db.get_setting("update_notified") == info["remote"]:
            return "already notified"
        self.db.set_setting("update_notified", info["remote"])
        await self.notifier.text(f"🆕 Есть новая версия радара ({len(info['commits'])} изм.):\n{lines}\n"
                                 "Обновить: /update → «⬆️ Обновить и перезапустить».")
        return "notified"

    def health(self) -> dict:
        from .health import system_health
        return system_health(self.env.data_dir, self.db.path if self.db.path != ":memory:" else None)

    async def check_health(self) -> None:
        if not self.settings["health_alerts"]:
            return
        from .health import problems
        for key, text in problems(self.health()):
            await self.notifier.system_alert(text, key=f"health_{key}", every_s=6 * 3600)

    async def weekly_research(self) -> None:
        """📊 Раз в неделю — вывод «стоит ли» по собранным данным (если сбор идёт)."""
        if not self.db.q1("SELECT COUNT(*) FROM sample")[0]:
            return
        from .engine.analytics import summary_text
        segs, summary, _ = self.analytics()
        await self.notifier.text(summary_text(summary, segs, limit=4) + "\n\nПодробно: /research и «Аналитика» в веб-интерфейсе.")

    async def weekly_backup(self) -> None:
        if self.settings["backup_to_telegram"]:
            await self.send_backup()

    async def send_backup(self) -> str:
        """Сжатая копия базы — в Telegram (на случай, если карта памяти Pi умрёт)."""
        import gzip
        import os
        import shutil
        if not self.telegram or self.db.path == ":memory:":
            return "Telegram не настроен — копия только в data/backups"
        path = self.db.backup(os.path.join(self.env.data_dir, "backups"))
        gz = path + ".gz"
        with open(path, "rb") as src, gzip.open(gz, "wb", compresslevel=6) as dst:
            shutil.copyfileobj(src, dst)
        try:
            size_mb = os.path.getsize(gz) / 2**20
            if size_mb > 49:
                return (f"Копия базы {size_mb:.0f} МБ — больше лимита Telegram (50 МБ). "
                        "Она сохранена на Pi в data/backups; уменьшите «Хранить историю, дней».")
            caption = (f"💾 Копия базы vinted-radar ({size_mb:.1f} МБ). Восстановление: распакуйте "
                       "в data/radar.db при остановленном боте.")
            for chat in self.db.chats():
                await self.telegram.send_document(chat, gz, caption)
            return "Отправлено"
        finally:
            try:
                os.remove(gz)
            except OSError:
                pass

    async def check_stall(self) -> None:
        hours = float(self.settings["stall_alert_hours"])
        if self.settings["paused"] or not self.db.watches(active_only=True):
            return
        last_ok = self.client.last_ok_at or self.started_at
        if now() - last_ok > hours * 3600:
            await self.notifier.system_alert(
                f"😴 Уже {human_age(now() - last_ok)} нет успешных запросов к Vinted. "
                f"Последняя ошибка: {self.client.last_error or '—'}", key="stall", every_s=hours * 3600)

    async def check_tracked(self) -> None:
        """Отслеживаемые вещи: раз в N часов читаем страницу (лимит 3 за проход)."""
        every = float(self.settings["track_check_hours"]) * 3600
        rows = self.db.q("""SELECT t.*, i.url, i.price AS cur_price, i.status FROM tracked t
                            JOIN items i ON i.id=t.item_id
                            WHERE (t.last_check IS NULL OR t.last_check < ?)
                              AND i.status NOT IN ('sold','deleted')
                            ORDER BY t.last_check LIMIT 3""", (now() - every,))
        for r in rows:
            if now() < self.client.blocked_until:
                return
            try:
                info = await self.client.item_page(r["url"])
            except Exception as e:  # noqa: BLE001
                log.info("проверка вещи %s: %s", r["item_id"], e)
                self.db.x("UPDATE tracked SET last_check=? WHERE item_id=?", (now(), r["item_id"]))
                continue
            status = info.get("status")
            price = info.get("price")
            self.db.x("UPDATE tracked SET last_check=?, last_status=? WHERE item_id=?",
                      (now(), status, r["item_id"]))
            if info.get("favourites") is not None:
                self.db.x("INSERT INTO like_points(item_id, ts, favourites, views) VALUES(?,?,?,?)",
                          (r["item_id"], now(), info["favourites"], info.get("views")))
                self.db.x("UPDATE items SET favourites=?, views=COALESCE(?, views) WHERE id=?",
                          (info["favourites"], info.get("views"), r["item_id"]))
            if status in ("sold", "reserved", "deleted") and status != r["status"]:
                self.db.set_item_status(r["item_id"], status)
                label = {"sold": "✅ Продано", "reserved": "⏳ Зарезервировано",
                         "deleted": "🗑 Объявление удалено"}[status]
                await self.notifier.enqueue_event(f"status_{status}", r["item_id"], None, label)
            if price is not None and r["last_price"] is not None and price < r["last_price"] - 0.001:
                self.db.x("INSERT INTO price_points(item_id, ts, price) VALUES(?,?,?)",
                          (r["item_id"], now(), price))
                self.db.x("UPDATE items SET price=? WHERE id=?", (price, r["item_id"]))
                await self.notifier.enqueue_event(
                    "price_drop", r["item_id"], None,
                    f"📉 Цена снижена: {r['last_price']:g} → {price:g} €", unique=False)
            if price is not None:
                self.db.x("UPDATE tracked SET last_price=? WHERE item_id=?", (price, r["item_id"]))

    # ------------------------------------------------------------ склад
    async def check_listings(self) -> None:
        """Ваши объявления: раз в N часов читаем публичную страницу (лимит 3 за проход).
        Без входа в аккаунт — то же, что видит любой покупатель: лайки, цена, продано ли."""
        from .engine.inventory import days_held, profit
        from .vinted.errors import VintedError
        every = float(self.settings["listing_check_hours"]) * 3600
        if every <= 0:
            return
        rows = self.db.q("""SELECT * FROM deals WHERE listing_url IS NOT NULL AND sold_at IS NULL
                            AND sold_price IS NULL AND (last_check IS NULL OR last_check < ?)
                            ORDER BY last_check LIMIT 3""", (now() - every,))
        for r in rows:
            if now() < self.client.blocked_until or self.settings["paused"]:
                return
            try:
                info = await self.client.item_page(r["listing_url"])
            except VintedError as e:
                log.info("проверка объявления #%s: %s", r["id"], e)
                self.db.x("UPDATE deals SET last_check=? WHERE id=?", (now(), r["id"]))
                continue
            status, price, fav = info.get("status"), info.get("price"), info.get("favourites")
            self.db.x("INSERT INTO listing_points(deal_id, ts, price, favourites, status)"
                      " VALUES(?,?,?,?,?)", (r["id"], now(), price, fav, status))
            self.db.x("""UPDATE deals SET last_check=?, likes=COALESCE(?, likes),
                         listing_status=COALESCE(?, listing_status) WHERE id=?""",
                      (now(), fav, status, r["id"]))
            if price is not None and status in (None, "active", "reserved"):
                self.db.x("UPDATE deals SET listed_price=? WHERE id=?", (price, r["id"]))
            title = escape((r["title"] or "?")[:60])
            if status == "sold":
                self.db.mark_sold(r["id"], price)
                d = self.db.deal(r["id"])
                p = profit(d)
                days = days_held(d)
                await self.notifier.text(
                    f"🎉 <b>Продано:</b> {title}"
                    + (f" за ≈{d['sold_price']:g} €" if d["sold_price"] is not None else "")
                    + (f" · прибыль ≈{p:.0f} €" if p is not None and d["bought_price"] is not None else "")
                    + (f" · {days:.0f} дн. от покупки" if days is not None else "")
                    + f"\nЕсли сторговались на другую цену: /sold {r['id']} цена")
            elif status != r["listing_status"] and status == "reserved":
                await self.notifier.text(f"⏳ Вашу вещь зарезервировали: {title} (#{r['id']})")
            elif status != r["listing_status"] and status in ("deleted", "hidden"):
                await self.notifier.text(
                    f"🗑 Объявление «{title}» (#{r['id']}) скрыто или удалено. Продали вне Vinted — "
                    f"/sold {r['id']} цена; выложили заново — /listed {r['id']} новая_ссылка")

    def deal_market(self, r) -> float | None:
        """Медиана похожих по данным радара (цена продавца, без защиты покупателя). Без запросов."""
        sc = self.poller.scorer
        min_n = int(self.settings["median_min_count"])
        med, n = None, 0
        it = self.db.item(r["item_id"]) if r["item_id"] else None
        if it is not None:
            wi = self.db.q1("SELECT watch_id FROM watch_items WHERE item_id=? ORDER BY created_at LIMIT 1",
                            (r["item_id"],))
            if wi:
                med, n = sc.watch_median(wi[0])
        if (med is None or n < min_n) and (r["brand"] or (it and it["brand"])):
            med, n = sc.group_median(r["brand"] or it["brand"], it["size"] if it else None)
        if med is None or n < min_n:
            return None
        return round(max(0.0, (med - 0.70) / 1.05), 2)

    async def remind_stock(self, force: bool = False) -> int:
        """Раз в неделю по каждой вещи: «лежит N дней — вот что можно сделать». Днём, не ночью."""
        from .engine.inventory import advice, days_held, state
        stale = float(self.settings["stock_stale_days"])
        if stale <= 0 or not self.db.chats():
            return 0
        if not force and not 10 <= time.localtime().tm_hour < 20:
            return 0
        due = []
        for r in self.db.deals(unsold_only=True):
            d = days_held(r) or 0
            if d < stale or (r["reminded_at"] and r["reminded_at"] > now() - 7 * 86400):
                continue
            due.append((r, d))
        if not due:
            return 0
        due.sort(key=lambda x: -x[1])
        lines = [f"📦 <b>Залежалось на складе</b> ({len(due)})"]
        for r, d in due[:5]:
            st = state(r)
            head = f"#{r['id']} {escape((r['title'] or '?')[:45])} — {d:.0f} дн."
            if r["likes"] is not None:
                head += f", ❤️ {r['likes']}"
            if st == "listed" and r["listed_price"] is not None:
                head += f", цена {r['listed_price']:g} €"
            lines.append("\n" + head)
            tips = advice(r, self.db.listing_likes(r["id"]), self.deal_market(r))
            lines.extend("   " + t for t in tips[:2])
            self.db.x("UPDATE deals SET reminded_at=? WHERE id=?", (now(), r["id"]))
        lines.append("\n/stock — весь склад · /stock N — подсказки по вещи")
        await self.notifier.text("\n".join(lines))
        return len(due[:5])

    # ------------------------------------------------------------ тексты
    def status_text(self) -> str:
        c = self.client
        lines = ["<b>Состояние</b>"]
        lines.append(f"Работаю {human_age(now() - self.started_at)} · запросов к Vinted: {c.requests_made}")
        if self.settings["paused"]:
            lines.append("⏸ Опрос на паузе (/resume all)")
        if now() < c.blocked_until:
            lines.append(f"⛔ Пауза из-за защиты Vinted ещё {human_age(c.blocked_until - now())}")
        if c.last_ok_at:
            lines.append(f"Последний успешный запрос: {human_age(now() - c.last_ok_at)} назад")
        lines.append(f"Источник: {c.last_source or '—'} (режим {self.settings['source']})")
        if c.last_error:
            lines.append(f"Последняя ошибка: {escape(c.last_error[:150])}")
        rows = self.db.watch_rows()
        active = sum(1 for r in rows if r["active"])
        lines.append(f"Наблюдений: {active} активных из {len(rows)}")
        for r in rows:
            if r["active"] and r["next_run_at"]:
                lines.append(f"  #{r['id']}: следующий опрос через {human_age(max(0, r['next_run_at'] - now()))}"
                             + (" ⚠️" if r["last_error"] else ""))
        from .engine.budget import budget_line, plan
        lines.append(budget_line(plan(self.db, self.settings),
                                 float(self.settings["requests_per_hour_warn"] or 0),
                                 c.requests_last_hour() if hasattr(c, "requests_last_hour") else None))
        pending = self.db.q1("SELECT COUNT(*) FROM outbox WHERE status='pending'")[0]
        digest = self.db.q1("SELECT COUNT(*) FROM outbox WHERE status='digest'")[0]
        lines.append(f"Очередь: {pending} к отправке, {digest} в дайджесте")
        waiting = self.db.q1("SELECT COUNT(*) FROM watch_items WHERE state='pending'")[0]
        if waiting:
            lines.append(f"⏳ Ждут проверки продавца: {waiting} (лимит "
                         f"{self.settings['seller_lookups_per_run']} профилей за опрос)")
        if self.settings["seller_countries"]:
            lines.append(f"📍 Только продавцы из: {escape(str(self.settings['seller_countries']))}")
        if self.settings["quiet_hours"]:
            lines.append(f"🌙 Тихие часы: {self.settings['quiet_hours']}")
        from .health import health_line
        lines.append("Pi: " + health_line(self.health()))
        return "\n".join(lines)

    def stats_text(self, days: int = 7) -> str:
        since = now() - days * 86400
        rows = self.db.q("""SELECT i.brand, COUNT(*) n, AVG(i.total_price) avg FROM watch_items wi
                            JOIN items i ON i.id=wi.item_id WHERE wi.created_at>=? AND i.brand IS NOT NULL
                            GROUP BY i.brand ORDER BY n DESC LIMIT 8""", (since,))
        lines = [f"<b>Бренды за {days} дн.</b> (объявлений · средняя цена)"]
        for r in rows:
            lines.append(f"• {escape(r['brand'])}: {r['n']} · {r['avg']:.0f} €")
        hours = self.db.q("""SELECT CAST(strftime('%H', created_at, 'unixepoch', 'localtime') AS INT) h,
                             COUNT(*) n FROM watch_items WHERE created_at>=? AND state!='seeded'
                             GROUP BY h ORDER BY n DESC LIMIT 3""", (since,))
        if hours:
            lines.append("Больше всего новых: " + ", ".join(f"{r['h']}:00" for r in hours))
        return "\n".join(lines)


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    logging.getLogger("aiogram").setLevel(logging.WARNING)
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.Formatter.converter = time.localtime
    from .ops import install_log_buffer
    install_log_buffer()
