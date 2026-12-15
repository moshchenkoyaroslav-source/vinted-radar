"""Telegram: проверка цены (/price и фото вещи), объявление для перепродажи (/sell),
что в спросе (/hot), подсказки по наблюдениям (/tune), торг, журнал (/logs) и обновление (/update)."""
from __future__ import annotations

import asyncio
import io
import logging
import re
import secrets
from html import escape

from aiogram import F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..engine.watch import Watch
from ..util import fmt_money, norm_text
from ..vinted.errors import VintedError

log = logging.getLogger("telegram")
ITEM_URL_RE = re.compile(r"/items/(\d+)")
MAX_PENDING = 30


def _kb_price(token: str, pc) -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    if pc is not None and pc.n and pc.max_buy:
        kb.button(text=f"➕ Следить: до {pc.max_buy:g} €", callback_data=f"pcw:{token}")
    if pc is not None and pc.url:
        kb.button(text="🔎 На Vinted", url=pc.url)
    return kb


def register_extras(svc) -> None:  # noqa: C901 — регистрация обработчиков
    r = svc.router
    app = svc.app
    db = app.db
    pending: dict[str, dict] = {}
    albums: dict[str, list[Message]] = {}

    def remember(data: dict) -> str:
        token = secrets.token_urlsafe(6)
        pending[token] = data
        while len(pending) > MAX_PENDING:
            pending.pop(next(iter(pending)))
        return token

    async def edit(msg: Message, text: str, kb=None) -> None:
        markup = kb.as_markup() if kb is not None else None
        try:
            await msg.edit_text(text[:4096], reply_markup=markup)
        except TelegramBadRequest:
            await msg.answer(text[:4096], reply_markup=markup)

    # ------------------------------------------------------------ /price
    @r.message(Command("price"))
    async def price(msg: Message, command: CommandObject):
        if not svc._allowed(msg.chat.id):
            return
        arg = (command.args or "").strip()
        if not arg:
            await msg.answer("💶 <b>Сколько стоит на Vinted?</b>\n/price carhartt detroit jacket L\n"
                             "Удобно на блошином рынке: медиана, обычный диапазон и до какой цены "
                             "брать на перепродажу. С локальной моделью можно прислать и фото вещи.")
            return
        from ..engine.pricecheck import price_html
        wait = await msg.answer("🔎 Смотрю цены на Vinted…")
        try:
            pc = await app.prices.check(arg)
        except ValueError as e:
            await edit(wait, "⚠️ " + escape(str(e)))
            return
        except VintedError as e:
            await edit(wait, "⚠️ Vinted не ответил: " + escape(str(e)[:200]))
            return
        await edit(wait, price_html(pc), _kb_price(remember({"pc": pc}), pc))

    @r.callback_query(F.data.startswith("pcw:"))
    async def price_watch(cb: CallbackQuery):
        if not svc._allowed(cb.message.chat.id):
            return
        data = pending.get(cb.data[4:])
        pc = data and data.get("pc")
        if not pc:
            await cb.answer("Устарело — проверьте цену ещё раз")
            return
        for w in db.watches():
            if norm_text(w.query) == norm_text(pc.query) and w.price_to == pc.max_buy:
                await cb.answer(f"Уже есть: #{w.id}")
                return
        w = Watch(query=pc.query, price_to=float(pc.max_buy),
                  size_labels=[pc.size] if pc.size and not pc.size_ignored else [],
                  interval_min=float(app.settings["default_interval_min"])).normalize()
        w = db.save_watch(w)
        app.poller.wake.set()
        await cb.answer("➕ Наблюдение создано")
        await cb.message.answer(f"➕ Наблюдение <b>#{w.id} {escape(w.name)}</b>: пришлю новые "
                                f"объявления до {pc.max_buy:g} €. Настройки: /list → #{w.id}.")

    # ------------------------------------------------------------ фото вещи
    @r.message(F.photo)
    async def photo(msg: Message, state: FSMContext):
        if not svc._allowed(msg.chat.id) or await state.get_state() is not None:
            return
        if msg.media_group_id:
            group = albums.setdefault(msg.media_group_id, [])
            group.append(msg)
            if len(group) == 1:
                async def later(gid: str):
                    await asyncio.sleep(1.5)        # остальные фото альбома приходят следом
                    await photo_check(albums.pop(gid, []))
                asyncio.create_task(later(msg.media_group_id))
            return
        await photo_check([msg])

    async def photo_check(msgs: list[Message]) -> None:
        if not msgs:
            return
        from ..ai import MAX_PHOTOS, AiError, _cost_tail, identify_html
        from ..engine.pricecheck import SIZE_RE, price_html
        first = msgs[0]
        if not app.ai.available:
            await first.reply("📸 Узнавать вещь по фото умеет только модель, а она выключена.\n"
                              "Без модели: <code>/price бренд модель размер</code> — цены, медиана и "
                              "«выгодно брать до».\nЛокальную модель (бесплатно, без облака) можно "
                              "подключить: README → «Локальная модель».")
            return
        hint = next((m.caption for m in msgs if m.caption), "") or ""
        wait = await first.reply("📸 Локальная модель смотрит фото… на Raspberry Pi это 1–3 минуты"
                                 if app.ai.is_local else "📸 Смотрю на фото… обычно 15–40 секунд")
        images: list[bytes] = []
        try:
            for m in msgs[:MAX_PHOTOS]:
                ph = _pick_size(m.photo)
                buf = io.BytesIO()
                await svc.bot.download(ph, destination=buf)
                images.append(buf.getvalue())
        except Exception as e:  # noqa: BLE001
            await edit(wait, "⚠️ Не удалось скачать фото: " + escape(str(e)[:150]))
            return
        try:
            ident = await app.ai.identify(images, hint)
        except AiError as e:
            await edit(wait, "📸 Не получилось: " + escape(str(e)))
            return
        except Exception as e:  # noqa: BLE001
            log.exception("распознавание фото")
            await edit(wait, "📸 Ошибка: " + escape(str(e)[:200]))
            return
        v = ident["verdict"]
        if not v.get("is_item"):
            await edit(wait, identify_html(ident) + "\n\nНе похоже на вещь для продажи.")
            return
        size = v.get("size_on_label") or None
        if size and not SIZE_RE.match(size.strip()):
            size = None
        pc, err = None, None
        try:
            pc = await app.prices.check(v["search_query"], size=size)
            broad = v.get("broad_query") or ""
            if pc.n < 5 and broad and norm_text(broad) != norm_text(v["search_query"]):
                pc2 = await app.prices.check(broad, size=size)
                if pc2.n > pc.n:
                    pc = pc2
        except (ValueError, VintedError) as e:
            err = str(e)
        text = identify_html(ident)
        if pc is not None:
            text += "\n\n" + price_html(pc, title=f"💶 <b>На Vinted</b> («{escape(pc.query)}»)")
        elif err:
            text += "\n\n⚠️ Поиск на Vinted не удался: " + escape(err[:200])
        if v.get("estimated_resale_eur") and (pc is None or not pc.n):
            text += f"\n🤖 Оценка AI: перепродать ≈ {fmt_money(v['estimated_resale_eur'])}"
        text += f"\n<i>{escape(_cost_tail(ident))}</i>"
        if len(text) > 4000:
            text = text[:3990] + "…"
        token = remember({"pc": pc, "images": images, "ident": ident, "hint": hint})
        kb = _kb_price(token, pc)
        kb.button(text="📝 Объявление для продажи", callback_data=f"pcl:{token}")
        kb.adjust(1)
        await edit(wait, text, kb)

    @r.callback_query(F.data.startswith("pcl:"))
    async def photo_listing(cb: CallbackQuery):
        if not svc._allowed(cb.message.chat.id):
            return
        from ..ai import AiError, listing_html
        data = pending.get(cb.data[4:])
        if not data or not data.get("images"):
            await cb.answer("Устарело — пришлите фото ещё раз")
            return
        await cb.answer("📝 Пишу объявление…")
        try:
            res = await app.ai.listing_from_photo(data["images"], data.get("ident"), data.get("pc"),
                                                  data.get("hint", ""))
        except AiError as e:
            await cb.message.reply("📝 Не получилось: " + escape(str(e)))
            return
        await cb.message.reply(listing_html(res))

    # ------------------------------------------------------------ /sell — объявление по вещи с Vinted
    @r.message(Command("sell"))
    async def sell(msg: Message, command: CommandObject):
        if not svc._allowed(msg.chat.id):
            return
        arg = (command.args or "").strip()
        if not arg:
            await msg.answer("📝 <b>Объявление для перепродажи</b>\n"
                             "/sell ссылка_на_вещь_Vinted — заголовок и описание на немецком, "
                             "хэштеги и цена по рынку. Без модели — по шаблону, с локальной "
                             "моделью — с учётом фото.")
            return
        await sell_item(msg, arg)

    async def sell_item(msg: Message, arg: str, force: bool = False) -> None:
        from ..ai import AiError, listing_html
        m = ITEM_URL_RE.search(arg)
        iid = int(m.group(1)) if m else (int(arg) if arg.isdigit() else None)
        if not iid:
            await msg.answer("Нужна ссылка на вещь Vinted (…/items/123…) или её номер.")
            return
        wait = await msg.answer("📝 Пишу объявление…" + (
            " локальная модель на Pi думает 1–3 минуты" if app.ai.available and app.ai.is_local
            else " 15–40 секунд" if app.ai.available else ""))
        if not db.item(iid):
            if not m:
                await edit(wait, "Этой вещи нет в базе — пришлите ссылку целиком.")
                return
            try:
                await _import_item(app, iid, arg.split()[0])
            except VintedError as e:
                await edit(wait, "⚠️ Vinted не ответил: " + escape(str(e)[:200]))
                return
        try:
            res = await app.ai.listing(iid, force=force)
        except AiError as e:
            await edit(wait, "📝 Не получилось: " + escape(str(e)))
            return
        kb = InlineKeyboardBuilder()
        kb.button(text="🔄 Написать заново", callback_data=f"lst:{iid}")
        await edit(wait, listing_html(res, db.item(iid)), kb)

    @r.callback_query(F.data.startswith("lst:"))
    async def listing_again(cb: CallbackQuery):
        if not svc._allowed(cb.message.chat.id):
            return
        await cb.answer("📝 Пишу заново…")
        await sell_item(cb.message, cb.data[4:], force=True)

    # ------------------------------------------------------------ торг
    @r.callback_query(F.data.startswith("of:"))
    async def offer(cb: CallbackQuery):
        if not svc._allowed(cb.message.chat.id):
            return
        from ..engine.offer import offer_for, offer_html
        iid = int(cb.data[3:])
        res, row = offer_for(db, app.poller.scorer, iid)
        if not res:
            await cb.answer("Не знаю цену этой вещи")
            return
        await cb.answer()
        await cb.message.reply(offer_html(res, row))

    # ------------------------------------------------------------ /hot
    @r.message(Command("hot"))
    async def hot(msg: Message, command: CommandObject):
        if not svc._allowed(msg.chat.id):
            return
        from ..engine.trends import hot_html, hot_keywords
        brand = (command.args or "").strip() or None
        items, base = hot_keywords(db, 14, brand=brand)
        await msg.answer(hot_html(items, base, brand, 14)[:4096])

    # ------------------------------------------------------------ /tune
    @r.message(Command("tune"))
    async def tune(msg: Message, command: CommandObject):
        if not svc._allowed(msg.chat.id):
            return
        from ..engine.tuning import report_html, watch_report
        arg = (command.args or "").strip()
        rows = db.watch_rows()
        if arg.isdigit():
            rows = [x for x in rows if x["id"] == int(arg)]
        if not rows:
            await msg.answer("Наблюдений нет. /add — создать.")
            return
        sent_any = False
        for row in rows[:15]:
            rep = watch_report(db, app.settings, row["id"], 7)
            if not rep:
                continue
            if not arg and not rep.suggestions and len(rows) > 3:
                continue                 # в общем списке — только где есть что улучшить
            kb = InlineKeyboardBuilder()
            for s in rep.suggestions:
                if s.button:
                    kb.button(text=s.button, callback_data=f"tn:{rep.wid}:{s.code}")
            kb.adjust(1)
            await msg.answer(report_html(rep, short=not arg), reply_markup=kb.as_markup())
            sent_any = True
        if not sent_any:
            await msg.answer("✅ Все наблюдения настроены нормально. Подробно: /tune N")

    @r.callback_query(F.data.startswith("tn:"))
    async def tune_apply(cb: CallbackQuery):
        if not svc._allowed(cb.message.chat.id):
            return
        from ..engine.tuning import apply
        _, wid, code = cb.data.split(":", 2)
        w = db.watch(int(wid))
        if not w:
            await cb.answer("Наблюдение не найдено")
            return
        try:
            what = apply(w, code)
        except ValueError as e:
            await cb.answer(str(e))
            return
        db.save_watch(w)
        await cb.answer("✅ " + what)
        await cb.message.answer(f"✅ #{w.id} {escape(w.name)}: {escape(what)}")

    # ------------------------------------------------------------ /logs
    @r.message(Command("logs"))
    async def logs(msg: Message, command: CommandObject):
        if not svc._allowed(msg.chat.id):
            return
        from ..ops import LOGS
        arg = (command.args or "").strip().lower()
        level = logging.WARNING if arg in ("err", "errors", "warn", "ошибки") else logging.INFO
        n = int(arg) if arg.isdigit() else 30
        lines = LOGS.tail(min(n, 80), level)
        if not lines:
            await msg.answer("Журнал пуст." if level == logging.INFO else "Ошибок нет 👍")
            return
        text = "\n".join(lines)
        if len(text) > 3900:
            text = "…" + text[-3900:]
        await msg.answer("<pre>" + escape(text) + "</pre>")

    # ------------------------------------------------------------ /update
    @r.message(Command("update"))
    async def update(msg: Message):
        if not svc._allowed(msg.chat.id):
            return
        from ..ops import check_updates
        wait = await msg.answer("🔄 Проверяю обновления…")
        info = await check_updates()
        if not info["ok"]:
            await edit(wait, "⚠️ " + escape(info["error"]))
            return
        if not info["commits"]:
            await edit(wait, f"✅ Уже последняя версия ({escape(info['current'])}, "
                             f"ветка {escape(info['branch'])}).")
            return
        lines = [f"🆕 Доступно обновлений: {len(info['commits'])} "
                 f"({escape(info['current'])} → {escape(info['remote'])})"]
        lines += [f"• {escape(c[8:] if len(c) > 8 else c)}" for c in info["commits"][:10]]
        if info["dirty"]:
            lines.append("⚠️ На Pi есть локальные правки в коде — обновление может не пройти.")
        kb = InlineKeyboardBuilder()
        kb.button(text="⬆️ Обновить и перезапустить", callback_data="upd:go")
        kb.button(text="Не сейчас", callback_data="upd:no")
        kb.adjust(1)
        await edit(wait, "\n".join(lines), kb)

    @r.callback_query(F.data.startswith("upd:"))
    async def update_go(cb: CallbackQuery):
        if not svc._allowed(cb.message.chat.id):
            return
        if cb.data == "upd:no":
            await cb.answer("Хорошо")
            await edit(cb.message, "Обновление отложено. /update — когда будет удобно.")
            return
        from ..ops import apply_update
        await cb.answer("Обновляю…")
        await edit(cb.message, "⬆️ Обновляю: git pull и зависимости (до нескольких минут)…")
        res = await apply_update(data_dir=app.env.data_dir)
        if not res["ok"]:
            await edit(cb.message, "⚠️ " + escape(res["error"]) + "\n<pre>"
                       + escape(res["log"][-1500:]) + "</pre>")
            return
        db.log_event("info", "update", f"обновлено до {res['version']}")
        await edit(cb.message, f"✅ Обновлено до {escape(res['version'])}. Перезапускаюсь — "
                               "через полминуты пришлю «vinted-radar запущен».")
        app.request_restart()


# ================================================================ помощники
def _pick_size(sizes):
    """Самое большое фото не больше ~1600 px (больше модели не нужно, а токены дороже)."""
    best = sizes[0]
    for p in sizes:
        if max(p.width, p.height) <= 1600:
            best = p
    return best


async def _import_item(app, iid: int, url: str) -> None:
    """Вещи нет в базе: читаем её страницу и сохраняем (для /sell)."""
    from ..vinted.models import Item
    if not url.startswith("http"):
        url = "https://" + url
    info = await app.client.item_page(url)
    it = Item(id=iid, title=info.get("title") or "", url=url.split("?")[0], brand=info.get("brand"),
              size=info.get("size"), price=info.get("price"), photo=info.get("photo"),
              condition=info.get("condition"), condition_id=info.get("condition_id"),
              seller_id=info.get("seller_id"), source="page").finalize()
    app.db.upsert_item(it)
    app.db.save_item_page(iid, info)
