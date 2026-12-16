"""Telegram: отправка карточек и управление ботом (aiogram 3)."""
from __future__ import annotations

import logging
import re
import socket
from html import escape

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import (TelegramBadRequest, TelegramForbiddenError,
                                TelegramRetryAfter)
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..engine.watch import DELIVER_MODES, Watch
from ..util import fmt_money, human_age, now
from ..vinted.errors import VintedError
from ..vinted.models import CONDITIONS
from ..vinted.url_parser import UrlError, is_vinted_url, parse_vinted_url
from .formatter import home_country, item_caption
from .outbox import PermanentError, RetryLater
from .schedule import parse_quiet

log = logging.getLogger("telegram")

MODE_LABEL = {"instant": "🔔 сразу", "silent": "🔕 без звука", "digest": "🗞 дайджест",
              "off": "⛔ не слать"}
COMMANDS = [
    ("list", "Мои наблюдения"), ("add", "Новое наблюдение"), ("presets", "Готовые наблюдения для флипа"),
    ("status", "Состояние бота"),
    ("deals", "Лучшие находки за сутки"), ("stats", "Статистика"),
    ("market", "Рынок: цены и тренды брендов"), ("report", "Отчёт за неделю"),
    ("research", "Данные: стоит ли перепродавать"),
    ("price", "Сколько стоит на Vinted"), ("hot", "Что сейчас в спросе"),
    ("sell", "Текст объявления для перепродажи"), ("stock", "Склад: купленное и выложенное"),
    ("tune", "Подсказки по наблюдениям"),
    ("backup", "Копия базы в чат"),
    ("tracked", "Вещи, за которыми слежу"), ("block", "Блок-лист"),
    ("quiet", "Тихие часы"), ("pause", "Пауза"), ("resume", "Продолжить"),
    ("settings", "Настройки"), ("web", "Веб-интерфейс"), ("ai", "Локальная модель (необязательно)"),
    ("logs", "Журнал работы"), ("update", "Обновить бота"), ("help", "Справка"),
]
HELP = """<b>vinted-radar</b> — слежу за Vinted и присылаю находки.

<b>Наблюдения</b>
/add — новое (ссылка поиска Vinted или пошагово)
/presets — готовые наблюдения для флипа: Carhartt, TNF, Ralph Lauren, Levi's… в одно нажатие
/list — список, нажмите на наблюдение для настроек
/pause N|all, /resume N|all — пауза и продолжение
/check N — проверить наблюдение сейчас (без отправки)

<b>Цены и перепродажа</b>
/price carhartt detroit jacket L — сколько стоит на Vinted и до какой цены брать
📸 Фото вещи (можно с биркой) — узнаю, что это, и проверю цены (если подключена локальная модель)
/sell ссылка — текст объявления на немецком и цена · /hot — что сейчас в спросе
Кнопка «💬 Торг» под карточкой — какую цену предложить продавцу

<b>Склад</b>
Кнопка «💸 Купил» под находкой или /bought 25 Carhartt Jacke L — записать покупку
/listed N 45 ссылка — выложил: слежу за лайками раз в сутки и сам замечу продажу
/sold N 48 — продал · /stock — склад, деньги в вещах, прибыль · /stock N — что делать с вещью

<b>📊 Данные о рынке</b>
/research — стоит ли перепродавать: что брать, за сколько продаётся, сколько € в час
/research start — собирать данные по набору брендов · /research add Carhartt — свой бренд · /research status — сколько собрано

<b>Находки</b>
/deals — лучшие за сутки · /stats — статистика
/market — цены и тренды брендов · /market Carhartt L — подробно · /report — отчёт за неделю
/tracked — вещи, за которыми слежу (кнопка ⭐ под карточкой)
/ai — локальная модель (необязательно): статус и настройка

<b>Фильтры</b>
/block — блок-лист · /block word СЛОВО · /block seller ЛОГИН · /block brand БРЕНД
/unblock ID

<b>Режим</b>
/quiet 23-07 | off — тихие часы · /digest 3 — дайджест раз в 3 ч
/mode N instant|silent|digest|off — как присылать по наблюдению N
/settings — основные настройки · /web — адрес веб-интерфейса
/status — состояние, ошибки, защита Vinted, здоровье Pi
/tune — подсказки: где слишком много или мало находок, кнопка «применить»
/backup — прислать копию базы (раз в неделю приходит сама)
/logs — последние строки журнала · /logs err — только ошибки
/update — обновить бота с GitHub и перезапустить

Подсказка: просто пришлите ссылку поиска Vinted — я предложу создать наблюдение."""


class AddFlow(StatesGroup):
    query = State()
    brand = State()
    price = State()
    sizes = State()
    conditions = State()
    confirm = State()


class EditFlow(StatesGroup):
    value = State()


EDIT_FIELDS = {
    "price_to": ("Цена до, €", "число или «-»"),
    "price_from": ("Цена от, €", "число или «-»"),
    "max_total": ("Макс. цена с защитой, €", "число или «-»"),
    "include": ("Обязательные слова", "через запятую; «a|b» — любое из; «-» очистить"),
    "exclude": ("Исключающие слова", "через запятую; «-» очистить"),
    "size_labels": ("Размеры", "через запятую: M, L, 42; «-» очистить"),
    "brand_names": ("Точный бренд", "через запятую; «-» очистить"),
    "interval_min": ("Интервал, мин", "число ≥ 2"),
    "max_age_hours": ("Макс. возраст, ч", "число или «-»"),
    "resale_price": ("Цена перепродажи, €", "для расчёта маржи; «-» очистить"),
    "seller_min_rating": ("Мин. рейтинг продавца", "0–5 или «-»"),
    "seller_min_reviews": ("Мин. отзывов продавца", "число или «-»"),
    "seller_countries": ("Страны продавца", "DE, AT…; «*» — любые; «-» — как в общих настройках"),
    "name": ("Название", "текст"),
    "query": ("Текст поиска", "текст"),
}


def lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "raspberrypi.local"


def _parse_list(text: str) -> list[str]:
    if text.strip() in ("-", "—", "нет", "очистить"):
        return []
    return [p.strip() for p in text.replace(";", ",").split(",") if p.strip()]


def _parse_num(text: str):
    t = text.strip().replace(",", ".").replace("€", "")
    if t in ("-", "—", "нет", ""):
        return None
    return float(t)


class TelegramService:
    def __init__(self, app, token: str):
        self.app = app
        self.bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML,
                                                           link_preview_is_disabled=True))
        self.dp = Dispatcher(storage=MemoryStorage())
        self.router = Router()
        self.dp.include_router(self.router)
        self._register()

    # ================================================================ отправка
    def _item_kb(self, it, watch_id: int | None):
        kb = InlineKeyboardBuilder()
        kb.button(text="🛒 Открыть", url=it.url)
        kb.button(text="⭐ Следить", callback_data=f"trk:{it.id}")
        kb.button(text="🙈 Скрыть", callback_data=f"hid:{it.id}")
        if it.seller_id or it.seller_login:
            kb.button(text="🚫 Продавец", callback_data=f"bls:{it.id}")
        if watch_id:
            kb.button(text="⏸ Поиск", callback_data=f"wp:{watch_id}")
        if getattr(self.app, "ai", None) is not None and self.app.ai.available:
            kb.button(text="🤖 AI-оценка", callback_data=f"ai:{it.id}")
        if it.seller_id and not (watch_id and self._is_seller_watch(watch_id)):
            kb.button(text="👤 Все вещи продавца", callback_data=f"sw:{it.id}")
        if it.price:
            kb.button(text="💬 Торг", callback_data=f"of:{it.id}")
        kb.button(text="💸 Купил", callback_data=f"buy:{it.id}")
        kb.adjust(1, 2, 2, 2, 2)
        return kb.as_markup()

    def _is_seller_watch(self, wid: int) -> bool:
        w = self.app.db.watch(wid)
        return bool(w and w.seller_id)

    async def send_item(self, chat_id: int, it, payload: dict, silent: bool = False,
                        watch_id: int | None = None) -> int:
        text = item_caption(it, watch_name=payload.get("watch_name", ""),
                            score=payload.get("score"), flags=payload.get("flags"),
                            age_s=payload.get("age_s"), header=payload.get("header", ""),
                            notes=payload.get("notes"),
                            home=home_country(self.app.settings["domain"]))
        kb = self._item_kb(it, watch_id)
        try:
            if it.photo and self.app.settings["show_photo"]:
                try:
                    msg = await self.bot.send_photo(chat_id, it.photo, caption=text, reply_markup=kb,
                                                    disable_notification=silent)
                    return msg.message_id
                except TelegramBadRequest as e:
                    log.info("фото не отправилось (%s), шлю текстом", e)
            msg = await self.bot.send_message(chat_id, text, reply_markup=kb,
                                              disable_notification=silent)
            return msg.message_id
        except TelegramRetryAfter as e:
            raise RetryLater(e.retry_after + 1) from e
        except TelegramForbiddenError as e:
            raise PermanentError(str(e)) from e

    async def send_document(self, chat_id: int, path: str, caption: str = "") -> None:
        from aiogram.types import FSInputFile
        await self.bot.send_document(chat_id, FSInputFile(path), caption=caption,
                                     disable_notification=True)

    async def send_text(self, chat_id: int, text: str, silent: bool = False) -> int:
        try:
            msg = await self.bot.send_message(chat_id, text, disable_notification=silent)
            return msg.message_id
        except TelegramRetryAfter as e:
            raise RetryLater(e.retry_after + 1) from e
        except TelegramForbiddenError as e:
            raise PermanentError(str(e)) from e

    async def run(self) -> None:
        try:
            await self.bot.set_my_commands([BotCommand(command=c, description=d) for c, d in COMMANDS])
        except Exception as e:  # noqa: BLE001
            log.warning("не удалось задать меню команд: %s", e)
        await self.dp.start_polling(self.bot, handle_signals=False)

    async def stop(self) -> None:
        try:
            await self.dp.stop_polling()
        except Exception:  # noqa: BLE001
            pass
        await self.bot.session.close()

    # ================================================================ доступ
    def _allowed(self, chat_id: int) -> bool:
        return self.app.db.is_paired(chat_id)

    # ================================================================ обработчики
    def _register(self) -> None:
        r = self.router
        db = self.app.db

        @r.message(Command("start"))
        async def start(msg: Message, command: CommandObject):
            chat = msg.chat.id
            if self._allowed(chat):
                await msg.answer("Я на связи 👋\n\n" + HELP)
                return
            code = (command.args or "").strip()
            env_chat = self.app.env.telegram_chat_id
            if (code and code == db.secret("pairing_code", 4)) or (env_chat and str(chat) == env_chat):
                db.pair_chat(chat, msg.chat.full_name or "")
                db.log_event("info", "telegram", f"привязан чат {chat}")
                await msg.answer("✅ Чат привязан. Теперь уведомления будут приходить сюда.\n\n" + HELP)
            else:
                await msg.answer("🔒 Это личный бот. Отправьте <code>/start КОД</code> — код показан "
                                 "в логах запуска и в веб-интерфейсе (Настройки).")

        @r.message(Command("help"))
        async def help_(msg: Message):
            if self._allowed(msg.chat.id):
                await msg.answer(HELP)

        @r.message(Command("cancel"))
        async def cancel(msg: Message, state: FSMContext):
            await state.clear()
            await msg.answer("Отменено.")

        # ------------------------------------------------------------ список
        @r.message(Command("list"))
        async def list_(msg: Message):
            if not self._allowed(msg.chat.id):
                return
            await self._send_list(msg)

        @r.callback_query(F.data == "list")
        async def list_cb(cb: CallbackQuery):
            await cb.answer()
            await self._send_list(cb.message, edit=True)

        @r.callback_query(F.data.startswith("w:"))
        async def watch_card(cb: CallbackQuery):
            if not self._allowed(cb.message.chat.id):
                return
            wid = int(cb.data.split(":")[1])
            await cb.answer()
            await self._send_watch_card(cb.message, wid, edit=True)

        @r.callback_query(F.data.startswith("wa:"))
        async def watch_action(cb: CallbackQuery, state: FSMContext):
            if not self._allowed(cb.message.chat.id):
                return
            _, action, wid = cb.data.split(":", 2)
            wid = int(wid)
            w = db.watch(wid)
            if not w:
                await cb.answer("Наблюдение не найдено")
                return
            if action == "toggle":
                db.set_watch_active(wid, not w.active)
                await cb.answer("Включено" if not w.active else "На паузе")
            elif action == "mode":
                modes = list(DELIVER_MODES)
                w.deliver = modes[(modes.index(w.deliver) + 1) % len(modes)]
                db.save_watch(w)
                await cb.answer(MODE_LABEL[w.deliver])
            elif action == "deals":
                w.only_deals = not w.only_deals
                db.save_watch(w)
                await cb.answer("Только выгодные: " + ("да" if w.only_deals else "нет"))
            elif action == "fakes":
                w.skip_fakes = not w.skip_fakes
                db.save_watch(w)
                await cb.answer("Отсев фейков: " + ("да" if w.skip_fakes else "нет"))
            elif action == "dmg":
                w.skip_damaged = not w.skip_damaged
                db.save_watch(w)
                await cb.answer("Отсев дефектов: " + ("да" if w.skip_damaged else "нет"))
            elif action == "edit":
                await cb.answer()
                kb = InlineKeyboardBuilder()
                for key, (label, _) in EDIT_FIELDS.items():
                    kb.button(text=label, callback_data=f"we:{key}:{wid}")
                kb.button(text="⬅️ Назад", callback_data=f"w:{wid}")
                kb.adjust(2)
                await cb.message.edit_text(f"✏️ Что изменить в «{escape(w.name)}»?",
                                           reply_markup=kb.as_markup())
                return
            elif action == "del":
                kb = InlineKeyboardBuilder()
                kb.button(text="🗑 Да, удалить", callback_data=f"wa:delok:{wid}")
                kb.button(text="Отмена", callback_data=f"w:{wid}")
                await cb.answer()
                await cb.message.edit_text(f"Удалить «{escape(w.name)}»?", reply_markup=kb.as_markup())
                return
            elif action == "delok":
                db.delete_watch(wid)
                await cb.answer("Удалено")
                await self._send_list(cb.message, edit=True)
                return
            elif action == "check":
                await cb.answer("Проверяю…")
                await self._check_watch(cb.message, w)
                return
            elif action == "rej":
                await cb.answer()
                await self._send_rejected(cb.message, wid)
                return
            await self._send_watch_card(cb.message, wid, edit=True)

        @r.callback_query(F.data.startswith("we:"))
        async def edit_field(cb: CallbackQuery, state: FSMContext):
            if not self._allowed(cb.message.chat.id):
                return
            _, key, wid = cb.data.split(":", 2)
            w = db.watch(int(wid))
            label, hint = EDIT_FIELDS[key]
            cur = getattr(w, key)
            cur_s = ", ".join(map(str, cur)) if isinstance(cur, list) else ("—" if cur is None else cur)
            await state.set_state(EditFlow.value)
            await state.update_data(key=key, wid=int(wid))
            await cb.answer()
            await cb.message.answer(f"<b>{label}</b>\nСейчас: {escape(str(cur_s))}\n"
                                    f"Пришлите новое значение ({hint}). /cancel — отмена.")

        @r.message(EditFlow.value)
        async def edit_value(msg: Message, state: FSMContext):
            data = await state.get_data()
            w = db.watch(data["wid"])
            key = data["key"]
            text = (msg.text or "").strip()
            try:
                if key in ("include", "exclude", "size_labels", "brand_names", "seller_countries"):
                    setattr(w, key, _parse_list(text))
                elif key in ("name", "query"):
                    setattr(w, key, text)
                elif key == "seller_min_reviews":
                    v = _parse_num(text)
                    w.seller_min_reviews = None if v is None else int(v)
                else:
                    setattr(w, key, _parse_num(text))
            except ValueError:
                await msg.answer("Не понял значение, попробуйте ещё раз или /cancel")
                return
            db.save_watch(w)
            await state.clear()
            await msg.answer("✅ Сохранено.")
            await self._send_watch_card(msg, w.id)

        # ------------------------------------------------------------ добавление
        @r.message(Command("add"))
        async def add(msg: Message, state: FSMContext, command: CommandObject):
            if not self._allowed(msg.chat.id):
                return
            await state.clear()
            if command.args:
                await self._add_from_text(msg, state, command.args)
                return
            await state.set_state(AddFlow.query)
            await msg.answer("➕ <b>Новое наблюдение</b>\nПришлите <b>ссылку поиска Vinted</b> "
                             "(настройте фильтры на сайте и скопируйте адрес) или <b>текст запроса</b>, "
                             "например <i>carhartt detroit jacket</i>.\n/cancel — отмена.")

        @r.message(AddFlow.query)
        async def add_query(msg: Message, state: FSMContext):
            await self._add_from_text(msg, state, msg.text or "")

        @r.callback_query(F.data.startswith("ab:"))
        async def add_brand_pick(cb: CallbackQuery, state: FSMContext):
            data = await state.get_data()
            w = Watch.from_dict(data.get("w", {}))
            val = cb.data[3:]
            if val != "none":
                bid, _, title = val.partition("|")
                w.brand_ids = [int(bid)]
                w.brand_names = [title]
            await state.update_data(w=_wd(w))
            await cb.answer()
            await state.set_state(AddFlow.price)
            await cb.message.answer("💶 Максимальная цена в € (например 60) или «-» без ограничения:")

        @r.message(AddFlow.brand)
        async def add_brand_text(msg: Message, state: FSMContext):
            data = await state.get_data()
            w = Watch.from_dict(data.get("w", {}))
            text = (msg.text or "").strip()
            if text not in ("-", "—"):
                w.brand_names = _parse_list(text)
            await state.update_data(w=_wd(w))
            await state.set_state(AddFlow.price)
            await msg.answer("💶 Максимальная цена в € (например 60) или «-» без ограничения:")

        @r.message(AddFlow.price)
        async def add_price(msg: Message, state: FSMContext):
            data = await state.get_data()
            w = Watch.from_dict(data.get("w", {}))
            try:
                w.price_to = _parse_num(msg.text or "")
            except ValueError:
                await msg.answer("Нужно число, например 60, или «-»")
                return
            await state.update_data(w=_wd(w))
            await state.set_state(AddFlow.sizes)
            await msg.answer("📏 Размеры через запятую (M, L, 42) или «-» любые:")

        @r.message(AddFlow.sizes)
        async def add_sizes(msg: Message, state: FSMContext):
            data = await state.get_data()
            w = Watch.from_dict(data.get("w", {}))
            w.size_labels = _parse_list(msg.text or "")
            await state.update_data(w=_wd(w), cond=[])
            await state.set_state(AddFlow.conditions)
            await msg.answer("🏷 Состояние (можно несколько), затем «Готово»:",
                             reply_markup=self._cond_kb([]))

        @r.callback_query(AddFlow.conditions, F.data.startswith("ac:"))
        async def add_cond(cb: CallbackQuery, state: FSMContext):
            data = await state.get_data()
            chosen = data.get("cond", [])
            val = cb.data[3:]
            if val == "done":
                w = Watch.from_dict(data.get("w", {}))
                w.status_ids = chosen
                await state.update_data(w=_wd(w))
                await cb.answer()
                await self._add_confirm(cb.message, state, w)
                return
            cid = int(val)
            chosen = [c for c in chosen if c != cid] if cid in chosen else chosen + [cid]
            await state.update_data(cond=chosen)
            await cb.answer()
            await cb.message.edit_reply_markup(reply_markup=self._cond_kb(chosen))

        @r.callback_query(F.data.in_({"add:save", "add:cancel"}))
        async def add_save(cb: CallbackQuery, state: FSMContext):
            if not self._allowed(cb.message.chat.id):
                return
            data = await state.get_data()
            await state.clear()
            if cb.data == "add:cancel" or "w" not in data:
                await cb.answer("Отменено")
                await cb.message.edit_text("Отменено.")
                return
            w = Watch.from_dict(data["w"])
            if not w.interval_min:
                w.interval_min = float(self.app.settings["default_interval_min"])
            w = db.save_watch(w)
            self.app.poller.wake.set()
            await cb.answer("Сохранено")
            await cb.message.edit_text(
                f"✅ Наблюдение <b>#{w.id} {escape(w.name)}</b> создано.\n"
                "Первый проход «тихий»: запомню текущие объявления и дальше буду присылать только новые.\n"
                + self._budget_text())

        # ------------------------------------------------------------ ссылка без команды
        @r.message(F.text.func(lambda t: is_vinted_url(t) and not t.lstrip().startswith("/")))
        async def url_message(msg: Message, state: FSMContext):
            if not self._allowed(msg.chat.id):
                return
            if re.search(r"/items/\d+", msg.text) and "/catalog" not in msg.text:
                link = escape(msg.text.split()[0][:200])
                await msg.answer("Это ссылка на вещь, а не на поиск. Что можно сделать:\n"
                                 f"• <code>/sell {link}</code> — объявление для перепродажи\n"
                                 "• это ваше объявление — <code>/listed N цена ссылка</code> "
                                 "(N из /stock), замечу продажу\n"
                                 "• следить за поиском — пришлите ссылку страницы поиска с фильтрами")
                return
            await self._add_from_text(msg, state, msg.text)

        # ------------------------------------------------------------ пауза
        @r.message(Command("pause", "resume"))
        async def pause(msg: Message, command: CommandObject):
            if not self._allowed(msg.chat.id):
                return
            on = command.command == "resume"
            arg = (command.args or "all").strip()
            if arg == "all":
                self.app.settings.set("paused", not on)
                if on:
                    self.app.poller.wake.set()
                await msg.answer("▶️ Опрос продолжен" if on else "⏸ Опрос на паузе (/resume — продолжить)")
                return
            try:
                wid = int(arg)
            except ValueError:
                await msg.answer("Укажите номер наблюдения или all")
                return
            db.set_watch_active(wid, on)
            await msg.answer(("▶️ Включено" if on else "⏸ На паузе") + f" #{wid}")

        @r.message(Command("mode"))
        async def mode(msg: Message, command: CommandObject):
            if not self._allowed(msg.chat.id):
                return
            parts = (command.args or "").split()
            if len(parts) != 2 or parts[1] not in DELIVER_MODES:
                await msg.answer("Формат: /mode N instant|silent|digest|off")
                return
            w = db.watch(int(parts[0]))
            if not w:
                await msg.answer("Нет такого наблюдения")
                return
            w.deliver = parts[1]
            db.save_watch(w)
            await msg.answer(f"#{w.id}: {MODE_LABEL[w.deliver]}")

        @r.message(Command("check"))
        async def check(msg: Message, command: CommandObject):
            if not self._allowed(msg.chat.id):
                return
            try:
                w = db.watch(int((command.args or "").strip()))
            except ValueError:
                w = None
            if not w:
                await msg.answer("Формат: /check N")
                return
            await self._check_watch(msg, w)

        # ------------------------------------------------------------ состояние
        @r.message(Command("status"))
        async def status(msg: Message):
            if not self._allowed(msg.chat.id):
                return
            await msg.answer(self.app.status_text())

        @r.message(Command("stats"))
        async def stats(msg: Message):
            if not self._allowed(msg.chat.id):
                return
            await msg.answer(self.app.notifier.summary_text(24) + "\n\n" + self.app.stats_text(7))

        @r.message(Command("deals"))
        async def deals(msg: Message):
            if not self._allowed(msg.chat.id):
                return
            rows = db.q("""SELECT wi.deal_pct, wi.tier, i.* FROM watch_items wi
                           JOIN items i ON i.id=wi.item_id
                           WHERE wi.state='matched' AND wi.created_at>=?
                           ORDER BY COALESCE(wi.deal_pct, -999) DESC, wi.created_at DESC LIMIT 15""",
                        (now() - 86400,))
            if not rows:
                await msg.answer("За сутки ничего не подошло.")
                return
            lines = ["<b>Лучшие находки за сутки</b>"]
            for r_ in rows:
                d = f"−{r_['deal_pct']:.0f}% " if r_["deal_pct"] and r_["deal_pct"] > 0 else ""
                lines.append(f'• {d}<a href="{escape(r_["url"])}">{escape((r_["title"] or "")[:50])}</a>'
                             f" — {fmt_money(r_['total_price'])}")
            await msg.answer("\n".join(lines))

        @r.message(Command("tracked"))
        async def tracked(msg: Message):
            if not self._allowed(msg.chat.id):
                return
            rows = db.q("""SELECT t.*, i.title, i.url, i.price, i.status FROM tracked t
                           LEFT JOIN items i ON i.id=t.item_id ORDER BY t.created_at DESC LIMIT 30""")
            if not rows:
                await msg.answer("Пока ни за чем не слежу. Нажмите ⭐ под карточкой объявления.")
                return
            kb = InlineKeyboardBuilder()
            lines = ["<b>Слежу за вещами</b>"]
            for r_ in rows:
                st = {"sold": " · ПРОДАНО", "reserved": " · резерв", "deleted": " · удалено"}.get(
                    r_["status"] or "", "")
                lines.append(f'• <a href="{escape(r_["url"] or "")}">{escape((r_["title"] or "")[:50])}</a>'
                             f" — {fmt_money(r_['price'])}{st}")
                kb.button(text=f"✖ {(r_['title'] or str(r_['item_id']))[:20]}",
                          callback_data=f"untrk:{r_['item_id']}")
            kb.adjust(2)
            await msg.answer("\n".join(lines), reply_markup=kb.as_markup())

        # ------------------------------------------------------------ блок-лист
        @r.message(Command("block"))
        async def block(msg: Message, command: CommandObject):
            if not self._allowed(msg.chat.id):
                return
            args = (command.args or "").split(maxsplit=1)
            if len(args) == 2 and args[0] in ("word", "seller", "brand"):
                added = db.block(args[0], args[1])
                await msg.answer("🚫 Добавлено" if added else "Уже в блок-листе")
                return
            rows = db.q("SELECT * FROM blocklist ORDER BY kind, value")
            if not rows:
                await msg.answer("Блок-лист пуст.\n/block word СЛОВО · /block seller ЛОГИН · "
                                 "/block brand БРЕНД")
                return
            names = {"seller": "продавец", "word": "слово", "brand": "бренд"}
            lines = ["<b>Блок-лист</b> (/unblock ID)"] + [
                f"{r_['id']}. {names.get(r_['kind'], r_['kind'])}: {escape(r_['value'])}" for r_ in rows]
            await msg.answer("\n".join(lines))

        @r.message(Command("unblock"))
        async def unblock(msg: Message, command: CommandObject):
            if not self._allowed(msg.chat.id):
                return
            try:
                db.unblock(int((command.args or "").strip()))
                await msg.answer("Удалено из блок-листа")
            except ValueError:
                await msg.answer("Формат: /unblock ID (см. /block)")

        # ------------------------------------------------------------ режимы
        @r.message(Command("quiet"))
        async def quiet(msg: Message, command: CommandObject):
            if not self._allowed(msg.chat.id):
                return
            arg = (command.args or "").strip()
            if arg in ("off", "нет", "-"):
                self.app.settings.set("quiet_hours", "")
                await msg.answer("🔔 Тихие часы выключены")
                return
            if not arg:
                cur = self.app.settings["quiet_hours"] or "выключены"
                await msg.answer(f"Тихие часы: {cur}. Режим: {self.app.settings['quiet_mode']}.\n"
                                 "Формат: /quiet 23-07 · /quiet off")
                return
            if not parse_quiet(arg):
                await msg.answer("Формат: /quiet 23-07 или /quiet 23:30-07:00")
                return
            self.app.settings.set("quiet_hours", arg)
            await msg.answer(f"🌙 Тихие часы: {arg}. В это время находки копятся и придут утром.")

        @r.message(Command("digest"))
        async def digest(msg: Message, command: CommandObject):
            if not self._allowed(msg.chat.id):
                return
            arg = (command.args or "").strip()
            if arg == "now":
                n = await self.app.notifier.digest_job(force=True)
                await msg.answer(f"Дайджест отправлен ({n})." if n else "В дайджесте пока пусто.")
                return
            try:
                h = float(arg)
                self.app.settings.set("digest_every_h", h)
                await msg.answer(f"🗞 Дайджест раз в {h:g} ч для наблюдений в режиме «дайджест» "
                                 "(/mode N digest). /digest now — отправить сейчас.")
            except ValueError:
                await msg.answer("Формат: /digest 3 · /digest now")

        @r.message(Command("settings"))
        async def settings(msg: Message, command: CommandObject):
            if not self._allowed(msg.chat.id):
                return
            args = (command.args or "").split(maxsplit=1)
            if len(args) == 2:
                try:
                    self.app.settings.set(args[0], args[1])
                    await msg.answer(f"✅ {args[0]} = {self.app.settings[args[0]]}")
                except Exception as e:  # noqa: BLE001
                    await msg.answer(f"Не получилось: {e}")
                return
            s = self.app.settings
            await msg.answer(
                "<b>Настройки</b> (изменить: /settings ключ значение)\n"
                f"default_interval_min = {s['default_interval_min']}\n"
                f"deal_pct = {s['deal_pct']} · steal_pct = {s['steal_pct']}\n"
                f"quiet_hours = {s['quiet_hours'] or '—'} · quiet_mode = {s['quiet_mode']}\n"
                f"digest_every_h = {s['digest_every_h']}\n"
                f"daily_summary_hour = {s['daily_summary_hour']}\n"
                f"hot_likes_per_hour = {s['hot_likes_per_hour']}\n"
                f"source = {s['source']} · max_pages = {s['max_pages']}\n"
                f"show_photo = {s['show_photo']}\n"
                f"seller_countries = {s['seller_countries'] or '— (любые)'}\n"
                f"ai_provider = {s['ai_provider']} (off · local · claude)\n\n"
                "Остальное — в веб-интерфейсе (/web).")

        @r.message(Command("web"))
        async def web(msg: Message):
            if not self._allowed(msg.chat.id):
                return
            await msg.answer(f"🌐 Веб-интерфейс в домашней сети:\nhttp://{lan_ip()}:{self.app.env.web_port}\n"
                             f"или http://raspberrypi.local:{self.app.env.web_port}")

        # ------------------------------------------------------------ кнопки карточки
        @r.callback_query(F.data.startswith(("trk:", "untrk:", "hid:", "bls:", "wp:")))
        async def item_buttons(cb: CallbackQuery):
            if not self._allowed(cb.message.chat.id):
                return
            action, _, val = cb.data.partition(":")
            if action == "trk":
                it = db.item(int(val))
                db.x("INSERT OR IGNORE INTO tracked(item_id, created_at, last_price, last_check)"
                     " VALUES(?,?,?,?)", (int(val), now(), it["price"] if it else None, now()))
                await cb.answer("⭐ Слежу: сообщу о снижении цены и продаже")
            elif action == "untrk":
                db.x("DELETE FROM tracked WHERE item_id=?", (int(val),))
                await cb.answer("Больше не слежу")
            elif action == "hid":
                db.hide(int(val))
                await cb.answer("Скрыто")
                try:
                    await cb.message.delete()
                except TelegramBadRequest:
                    pass
            elif action == "bls":
                it = db.item(int(val))
                key = (it["seller_login"] or str(it["seller_id"])) if it else None
                if key:
                    db.block("seller", key)
                    await cb.answer(f"🚫 Продавец {key} в блок-листе")
                else:
                    await cb.answer("Не знаю продавца")
            elif action == "wp":
                db.set_watch_active(int(val), False)
                kb = InlineKeyboardBuilder()
                kb.button(text="▶️ Включить обратно", callback_data=f"wa:toggle:{val}")
                await cb.answer("⏸ Наблюдение на паузе")
                await cb.message.answer(f"⏸ Наблюдение #{val} на паузе.", reply_markup=kb.as_markup())

        @r.callback_query(F.data.startswith("sw:"))
        async def seller_watch_button(cb: CallbackQuery):
            if not self._allowed(cb.message.chat.id):
                return
            it = db.item(int(cb.data.split(":", 1)[1]))
            if not it or not it["seller_id"]:
                await cb.answer("Не знаю продавца")
                return
            existing = next((w for w in db.watches() if w.seller_id == it["seller_id"]), None)
            if existing:
                await cb.answer(f"Уже слежу: #{existing.id}")
                return
            w = db.save_watch(Watch.for_seller(it["seller_id"], it["seller_login"] or "",
                                               float(self.app.settings["seller_watch_interval_min"])))
            self.app.poller.wake.set()
            await cb.answer("👤 Слежу за продавцом")
            await cb.message.answer(
                f"👤 Наблюдение #{w.id}: все новые вещи продавца "
                f"<b>{escape(it['seller_login'] or str(it['seller_id']))}</b>, опрос раз в "
                f"{w.interval_min:g} мин. Первый проход тихий. Фильтры: /list → #{w.id}.")

        @r.callback_query(F.data.startswith("ai:"))
        async def ai_button(cb: CallbackQuery):
            if not self._allowed(cb.message.chat.id):
                return
            iid = int(cb.data.split(":", 1)[1])
            await self._ai_reply(cb, iid)

        @r.message(Command("market"))
        async def market(msg: Message, command: CommandObject):
            if not self._allowed(msg.chat.id):
                return
            from ..engine.market import (brands_overview, market_stats, market_text,
                                         overview_text, split_brand_size)
            arg = (command.args or "").strip()
            if not arg:
                await msg.answer(overview_text(brands_overview(db, 7)))
                return
            brand, size = split_brand_size(arg)
            st = market_stats(db, self.app.settings, brand, size, 30)
            if not st.n and size:            # «Stone Island» без размера
                st = market_stats(db, self.app.settings, arg, None, 30)
            await msg.answer(market_text(st))

        @r.message(Command("backup"))
        async def backup(msg: Message):
            if not self._allowed(msg.chat.id):
                return
            await msg.answer("💾 Делаю копию базы…")
            try:
                res = await self.app.send_backup()
            except Exception as e:  # noqa: BLE001
                log.exception("копия базы")
                res = f"Не получилось: {e}"
            if res != "Отправлено":
                await msg.answer(escape(res))

        @r.message(Command("report"))
        async def report(msg: Message):
            if not self._allowed(msg.chat.id):
                return
            from ..engine.market import ai_spent_since, weekly_report_text
            await msg.answer(weekly_report_text(db, self.app.settings,
                                                ai_spent_since(db, now() - 7 * 86400)))

        @r.message(Command("ai"))
        async def ai_cmd(msg: Message, command: CommandObject):
            if not self._allowed(msg.chat.id):
                return
            await msg.answer(self._ai_status_text())

        from .tg_extras import register_extras
        register_extras(self)
        from .tg_stock import register_stock
        register_stock(self)
        from .tg_research import register_research
        register_research(self)

    # ================================================================ помощники
    def _budget_text(self) -> str:
        from ..engine.budget import budget_line, plan
        c = self.app.client
        return budget_line(plan(self.app.db, self.app.settings),
                           float(self.app.settings["requests_per_hour_warn"] or 0),
                           c.requests_last_hour() if hasattr(c, "requests_last_hour") else None)

    def _ai_status_text(self) -> str:
        ai = self.app.ai
        s = self.app.settings
        problem = ai.setup_problem()
        lines = ["<b>🤖 AI (необязательно)</b>"]
        if problem:
            lines.append(escape(problem))
            lines.append("Без модели работает всё остальное: цены (/price), торг, объявление по "
                         "шаблону (/sell), подсказки (/tune), «что в спросе» (/hot).")
            return "\n".join(lines)
        if ai.is_local:
            lines.append(f"Локальная модель: {escape(str(s['ai_local_model']))} · "
                         f"{escape(str(s['ai_local_url']))}")
            lines.append("Бесплатно и без облака; на Raspberry Pi ответ — 1–3 минуты.")
            lines.append("Быстрый режим: " + ("вкл. (1 фото, короткий ответ, объявление по шаблону)"
                                              if ai.fast else "выкл.")
                         + " — /settings ai_local_fast on|off")
        else:
            lines.append(f"Claude: {escape(str(s['ai_model']))} · глубина {escape(str(s['ai_effort']))}")
            lines.append(f"Сегодня потрачено ${ai.spent_today():.2f} из ${float(s['ai_daily_budget_usd']):g}")
        lines.append(f"Автоматически: {escape(str(s['ai_auto']))} (/settings ai_auto off|steal|deals)")
        lines.append("Кнопка «🤖 AI-оценка» под карточкой, фото вещи боту — узнаю, что это.")
        lines.append("Выключить: /settings ai_provider off")
        return "\n".join(lines)

    async def _ai_reply(self, cb: CallbackQuery, iid: int) -> None:
        from ..ai import AiError, review_html
        ai = self.app.ai
        cached = ai.last_review(iid, 3)
        if not cached:
            problem = ai.setup_problem()
            if problem:
                await cb.answer("AI не настроен", show_alert=False)
                await cb.message.reply("🤖 AI не настроен: " + escape(problem))
                return
            await cb.answer("🤖 Локальная модель думает… 1–3 минуты" if ai.is_local
                            else "🤖 Смотрю фото и описание… обычно 15–40 секунд")
        else:
            await cb.answer()
        try:
            res = await ai.review(iid)
        except AiError as e:
            await cb.message.reply("🤖 Не получилось: " + escape(str(e)))
            return
        except Exception as e:  # noqa: BLE001
            log.exception("AI-оценка %s", iid)
            await cb.message.reply("🤖 Ошибка: " + escape(str(e)[:200]))
            return
        await cb.message.reply(review_html(res))

    def _cond_kb(self, chosen: list[int]):
        kb = InlineKeyboardBuilder()
        for cid, label in CONDITIONS.items():
            kb.button(text=("✅ " if cid in chosen else "") + label, callback_data=f"ac:{cid}")
        kb.button(text="Готово ➡️", callback_data="ac:done")
        kb.adjust(1)
        return kb.as_markup()

    async def _add_from_text(self, msg: Message, state: FSMContext, text: str) -> None:
        text = text.strip()
        if is_vinted_url(text):
            try:
                w, domain = parse_vinted_url(text)
            except UrlError as e:
                await msg.answer(f"⚠️ {e}")
                return
            if domain != self.app.settings["domain"]:
                await msg.answer(f"ℹ️ Ссылка с {domain}, бот работает с {self.app.settings['domain']}. "
                                 "Фильтры перенесу, но id категорий/размеров могут отличаться.")
            w.interval_min = float(self.app.settings["default_interval_min"])
            await state.update_data(w=_wd(w))
            await self._add_confirm(msg, state, w)
            return
        if not text:
            await msg.answer("Пришлите ссылку или текст запроса.")
            return
        w = Watch(query=text, interval_min=float(self.app.settings["default_interval_min"]))
        await state.update_data(w=_wd(w))
        brands = []
        try:
            brands = await self.app.client.brands(text.split()[0])
        except VintedError as e:
            log.info("поиск брендов не удался: %s", e)
        except Exception as e:  # noqa: BLE001
            log.info("поиск брендов: %s", e)
        if brands:
            kb = InlineKeyboardBuilder()
            for b in brands[:6]:
                kb.button(text=f"{b['title']}" + (f" ({b['count']})" if b.get("count") else ""),
                          callback_data=f"ab:{b['id']}|{b['title'][:30]}")
            kb.button(text="Без фильтра по бренду", callback_data="ab:none")
            kb.adjust(1)
            await state.set_state(AddFlow.brand)
            await msg.answer("🏷 Это бренд? Выберите, чтобы искать точно по бренду (или пришлите "
                             "название текстом, «-» — без бренда):", reply_markup=kb.as_markup())
        else:
            await state.set_state(AddFlow.brand)
            await msg.answer("🏷 Бренд (точное название, например <i>Carhartt</i>) или «-» без фильтра:")

    async def _add_confirm(self, msg: Message, state: FSMContext, w: Watch) -> None:
        w.normalize()
        await state.update_data(w=_wd(w))
        await state.set_state(AddFlow.confirm)
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Сохранить", callback_data="add:save")
        kb.button(text="❌ Отмена", callback_data="add:cancel")
        await msg.answer("Проверьте наблюдение:\n\n" + watch_summary(w) +
                         "\n\nДоп. настройки (слова, продавец, маржа) — после сохранения в /list.",
                         reply_markup=kb.as_markup())

    async def _send_list(self, msg: Message, edit: bool = False) -> None:
        rows = self.app.db.watch_rows()
        kb = InlineKeyboardBuilder()
        lines = ["<b>Наблюдения</b>" + (" · ⏸ ОПРОС НА ПАУЗЕ" if self.app.settings["paused"] else "")]
        if not rows:
            lines.append("Пока нет. /add — создать.")
        for row in rows:
            w = Watch.from_json(row["data"], row["id"])
            icon = "▶️" if row["active"] else "⏸"
            err = " ⚠️" if row["last_error"] else ""
            lines.append(f"{icon} <b>#{row['id']}</b> {escape(w.name)} — найдено {row['found']}, "
                         f"отправлено {row['sent']}{err}")
            kb.button(text=f"{icon} #{row['id']} {w.name[:24]}", callback_data=f"w:{row['id']}")
        kb.adjust(1)
        text = "\n".join(lines)
        if edit:
            try:
                await msg.edit_text(text, reply_markup=kb.as_markup())
                return
            except TelegramBadRequest:
                pass
        await msg.answer(text, reply_markup=kb.as_markup())

    async def _send_watch_card(self, msg: Message, wid: int, edit: bool = False) -> None:
        row = self.app.db.watch_row(wid)
        if not row:
            await msg.answer("Наблюдение не найдено")
            return
        w = Watch.from_json(row["data"], row["id"])
        w.active = bool(row["active"])
        info = [watch_summary(w), ""]
        info.append(f"Режим: {MODE_LABEL[w.deliver]} · интервал {w.interval_min:g} мин")
        if row["last_run_at"]:
            info.append(f"Последний опрос: {human_age(now() - row['last_run_at'])} назад")
        if row["last_error"]:
            info.append(f"⚠️ {escape(row['last_error'][:200])}")
        info.append(f"Найдено: {row['found']} · отправлено: {row['sent']} · опросов: {row['runs']}")
        kb = InlineKeyboardBuilder()
        kb.button(text="⏸ Пауза" if w.active else "▶️ Включить", callback_data=f"wa:toggle:{wid}")
        kb.button(text=MODE_LABEL[w.deliver], callback_data=f"wa:mode:{wid}")
        kb.button(text="✏️ Изменить", callback_data=f"wa:edit:{wid}")
        kb.button(text="🧪 Проверить", callback_data=f"wa:check:{wid}")
        kb.button(text=("✅" if w.only_deals else "▫️") + " Только выгодные", callback_data=f"wa:deals:{wid}")
        kb.button(text=("✅" if w.skip_fakes else "▫️") + " Без фейков", callback_data=f"wa:fakes:{wid}")
        kb.button(text=("✅" if w.skip_damaged else "▫️") + " Без дефектов", callback_data=f"wa:dmg:{wid}")
        kb.button(text="🙅 Отсеянные", callback_data=f"wa:rej:{wid}")
        kb.button(text="🗑 Удалить", callback_data=f"wa:del:{wid}")
        kb.button(text="⬅️ Список", callback_data="list")
        kb.adjust(2)
        text = "\n".join(info)
        if edit:
            try:
                await msg.edit_text(text, reply_markup=kb.as_markup())
                return
            except TelegramBadRequest:
                pass
        await msg.answer(text, reply_markup=kb.as_markup())

    async def _send_rejected(self, msg: Message, wid: int) -> None:
        rows = self.app.db.q("""SELECT wi.reason, i.title, i.url, i.total_price FROM watch_items wi
                                JOIN items i ON i.id=wi.item_id WHERE wi.watch_id=?
                                AND wi.state='rejected' ORDER BY wi.created_at DESC LIMIT 15""", (wid,))
        if not rows:
            await msg.answer("Отсеянных пока нет.")
            return
        lines = ["<b>Последние отсеянные</b>"]
        for r_ in rows:
            lines.append(f'• <a href="{escape(r_["url"])}">{escape((r_["title"] or "")[:40])}</a> '
                         f"{fmt_money(r_['total_price'])} — <i>{escape(r_['reason'] or '')}</i>")
        await msg.answer("\n".join(lines)[:4000])

    async def _check_watch(self, msg: Message, w: Watch) -> None:
        try:
            res = await self.app.poller.run_watch(w, dry_run=True, force_seed=False)
        except Exception as e:  # noqa: BLE001
            await msg.answer(f"Ошибка: {escape(str(e))}")
            return
        if res.error:
            await msg.answer(f"⚠️ {escape(res.error)}")
            return
        lines = [f"🧪 <b>{escape(w.name)}</b>: получено {res.fetched} ({res.source}), "
                 f"подошло бы {len(res.matched)}, отсеяно {len(res.rejected)}"]
        for m in res.matched[:8]:
            d = f"−{m.score.deal_pct:.0f}% " if m.score.deal_pct and m.score.deal_pct > 0 else ""
            lines.append(f'✅ {d}<a href="{escape(m.item.url)}">{escape(m.item.title[:45])}</a> '
                         f"{fmt_money(m.item.total_price)}")
        reasons: dict[str, int] = {}
        for _, reason in res.rejected:
            key = reason.split(" (")[0].split(":")[0]
            reasons[key] = reasons.get(key, 0) + 1
        if reasons:
            lines.append("Причины отсева: " + ", ".join(f"{k} — {v}" for k, v in
                                                        sorted(reasons.items(), key=lambda x: -x[1])[:6]))
        await msg.answer("\n".join(lines)[:4000])


def watch_summary(w: Watch) -> str:
    parts = [f"<b>{escape(w.name)}</b>"]
    if w.seller_id:
        parts.append(f"👤 Все новые вещи продавца {escape(w.seller_login or str(w.seller_id))}")
    if w.query:
        parts.append(f"Поиск: «{escape(w.query)}»")
    if w.brand_names or w.brand_ids:
        parts.append("Бренд: " + escape(", ".join(w.brand_names) or ", ".join(map(str, w.brand_ids))))
    if w.catalog_ids:
        parts.append("Категории (id): " + ", ".join(map(str, w.catalog_ids)))
    price = []
    if w.price_from is not None:
        price.append(f"от {w.price_from:g}")
    if w.price_to is not None:
        price.append(f"до {w.price_to:g}")
    if price:
        parts.append("Цена: " + " ".join(price) + " €")
    if w.max_total is not None:
        parts.append(f"С защитой не дороже {w.max_total:g} €")
    if w.size_labels or w.size_ids:
        parts.append("Размеры: " + escape(", ".join(w.size_labels) or ", ".join(map(str, w.size_ids))))
    if w.status_ids:
        parts.append("Состояние: " + ", ".join(CONDITIONS.get(i, str(i)) for i in w.status_ids))
    if w.include:
        parts.append("Слова: " + escape(", ".join(w.include)))
    if w.exclude:
        parts.append("Без слов: " + escape(", ".join(w.exclude)))
    if w.only_deals:
        parts.append("Только выгодные (ниже рынка)")
    if w.resale_price:
        parts.append(f"Перепродажа: {w.resale_price:g} €")
    return "\n".join(parts)


def _wd(w: Watch) -> dict:
    import json
    return json.loads(w.to_json())
