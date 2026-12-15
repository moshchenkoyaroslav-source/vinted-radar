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
        self.notifier.weekly_hooks.append(self.weekly_backup)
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
        waiter = asyncio.create_task(stop.wait())
        done, _ = await asyncio.wait([waiter, *self._tasks], return_when=asyncio.FIRST_COMPLETED)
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
                    self.db.cleanup(int(self.settings["keep_days"]))
                    if self.db.path != ":memory:":
                        import os
                        self.db.backup(os.path.join(self.env.data_dir, "backups"))
                    last_cleanup = now()
                await self.check_stall()
                await self.check_tracked()
                await self.check_health()
            except Exception:  # noqa: BLE001
                log.exception("ошибка обслуживания")

    def health(self) -> dict:
        from .health import system_health
        return system_health(self.env.data_dir, self.db.path if self.db.path != ":memory:" else None)

    async def check_health(self) -> None:
        if not self.settings["health_alerts"]:
            return
        from .health import problems
        for key, text in problems(self.health()):
            await self.notifier.system_alert(text, key=f"health_{key}", every_s=6 * 3600)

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
