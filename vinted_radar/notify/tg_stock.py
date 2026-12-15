"""Telegram: склад флипа — /stock, /bought, /listed, /sold, кнопка «💸 Купил» под находкой
и готовые наблюдения для флипа (/presets)."""
from __future__ import annotations

from html import escape

from aiogram import F
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..engine.inventory import deal_html, parse_listed_args, stock_html
from ..util import fmt_money, parse_money

STOCK_HELP = ("📦 <b>Склад</b>\n"
              "/bought 25 Carhartt Jacke L — записать покупку (или кнопка «💸 Купил» под находкой)\n"
              "/listed N 45 ссылка — выложил на Vinted: буду раз в сутки смотреть лайки и замечу продажу\n"
              "/sold N 48 — продал за 48 € · /stock — весь склад · /stock N — подсказки по вещи")


def register_stock(svc) -> None:
    r = svc.router
    app = svc.app
    db = app.db

    def deal_id(text: str) -> tuple[int | None, str]:
        parts = (text or "").strip().lstrip("#").split(maxsplit=1)
        if not parts or not parts[0].lstrip("#").isdigit():
            return None, text or ""
        return int(parts[0].lstrip("#")), parts[1] if len(parts) > 1 else ""

    @r.message(Command("stock"))
    async def stock(msg: Message, command: CommandObject):
        if not svc._allowed(msg.chat.id):
            return
        did, _ = deal_id(command.args or "")
        if did is not None:
            d = db.deal(did)
            if not d:
                await msg.answer(f"Нет записи #{did}. /stock — список.")
                return
            await msg.answer(deal_html(d, db.listing_likes(did), app.deal_market(d)))
            return
        if (command.args or "").strip() in ("help", "?"):
            await msg.answer(STOCK_HELP)
            return
        await msg.answer(stock_html(db.deals(), float(app.settings["stock_stale_days"] or 14)))

    @r.message(Command("bought"))
    async def bought(msg: Message, command: CommandObject):
        if not svc._allowed(msg.chat.id):
            return
        args = (command.args or "").strip()
        parts = args.split(maxsplit=1)
        price = parse_money(parts[0]) if parts else None
        if price is None or len(parts) < 2:
            await msg.answer("Например: <code>/bought 25 Carhartt Detroit Jacke L</code> — цена и что купили.\n"
                             "Покупку с карточки находки записывает кнопка «💸 Купил».")
            return
        did = db.add_deal(parts[1][:120], price)
        await msg.answer(f"📦 Записал #{did}: {escape(parts[1][:60])} за {fmt_money(price)}.\n"
                         f"Выложите на Vinted и пришлите <code>/listed {did} цена ссылка</code> — "
                         "буду следить за лайками и замечу продажу.")

    @r.message(Command("listed"))
    async def listed(msg: Message, command: CommandObject):
        if not svc._allowed(msg.chat.id):
            return
        did, rest = deal_id(command.args or "")
        price, url = parse_listed_args(rest)
        if did is None or (price is None and url is None):
            await msg.answer("Например: <code>/listed 5 45 https://www.vinted.de/items/123…</code>\n"
                             "N — номер из /stock, потом ваша цена и ссылка на объявление (можно что-то одно).")
            return
        try:
            db.mark_listed(did, price, url)
        except KeyError:
            await msg.answer(f"Нет записи #{did}. /stock — список.")
            return
        d = db.deal(did)
        text = f"🏷 #{did} выложено" + (f" за {fmt_money(d['listed_price'])}" if d["listed_price"] else "")
        if d["listing_url"]:
            text += ("\nРаз в сутки проверяю объявление (как обычный покупатель, без входа): лайки, "
                     "цена, продано ли. О продаже напишу сам.")
        else:
            text += "\nПришлите ссылку на объявление — тогда замечу продажу сам."
        if d["listed_price"] and d["bought_price"] is not None:
            from ..engine.inventory import cost
            c = cost(d)
            text += f"\nПри продаже по этой цене прибыль ≈ {fmt_money(d['listed_price'] - c)}"
        await msg.answer(text)

    @r.message(Command("sold"))
    async def sold(msg: Message, command: CommandObject):
        if not svc._allowed(msg.chat.id):
            return
        did, rest = deal_id(command.args or "")
        price = parse_money(rest.split()[0]) if rest.split() else None
        if did is None:
            await msg.answer("Например: <code>/sold 5 48</code> — продал вещь #5 за 48 €.")
            return
        try:
            db.mark_sold(did, price)
        except KeyError:
            await msg.answer(f"Нет записи #{did}. /stock — список.")
            return
        d = db.deal(did)
        from ..engine.inventory import days_held, profit
        p = profit(d)
        days = days_held(d)
        if d["sold_price"] is None:
            await msg.answer(f"✅ #{did} отмечено проданным. Цену можно дописать: <code>/sold {did} 48</code>")
            return
        await msg.answer(f"✅ #{did} продано за {fmt_money(d['sold_price'])}"
                         + (f" · прибыль <b>{fmt_money(p)}</b>" if p is not None else "")
                         + (f" · {days:.0f} дн. от покупки" if days is not None else ""))

    @r.callback_query(F.data.startswith("buy:"))
    async def bought_button(cb: CallbackQuery):
        if not svc._allowed(cb.message.chat.id):
            return
        iid = int(cb.data[4:])
        old = db.q1("SELECT id FROM deals WHERE item_id=?", (iid,))
        if old:
            await cb.answer(f"Уже на складе: #{old[0]}")
            return
        it = db.item(iid)
        if not it:
            await cb.answer("Вещи нет в базе")
            return
        did = db.add_deal(it["title"] or "?", it["total_price"] or it["price"], it["brand"], item_id=iid)
        await cb.answer(f"💸 Записал на склад #{did}")
        await cb.message.reply(
            f"💸 #{did} на складе: {escape((it['title'] or '')[:60])} за {fmt_money(it['total_price'] or it['price'])}"
            " (с защитой покупателя; доставку можно дописать в вебе, «Расходы»).\n"
            f"Текст для перепродажи: <code>/sell {iid}</code> · выложили — "
            f"<code>/listed {did} цена ссылка</code>")

    # ------------------------------------------------------------ /presets
    def budget_text() -> str:
        return svc._budget_text()

    @r.message(Command("presets"))
    async def presets(msg: Message):
        if not svc._allowed(msg.chat.id):
            return
        from ..engine.presets import PRESETS, existing_preset_watch
        lines = ["⭐ <b>Готовые наблюдения для флипа</b>",
                 "Только выгодные (дешевле медианы поиска), без детских вещей, опрос раз в 10 мин "
                 "(≈6 запросов в час на каждое). Потом /tune подскажет, что подкрутить.\n"]
        kb = InlineKeyboardBuilder()
        for p in PRESETS:
            have = existing_preset_watch(db, p)
            mark = f" — уже есть #{have.id}" if have else ""
            lines.append(f"• <b>{escape(p.title)}</b> до {p.price_to:g} €: {escape(p.why)}{mark}")
            if not have:
                kb.button(text=f"➕ {p.title.split(':')[0]}", callback_data=f"pre:{p.key}")
        kb.adjust(2)
        lines.append("\n" + budget_text())
        await msg.answer("\n".join(lines), reply_markup=kb.as_markup())

    @r.callback_query(F.data.startswith("pre:"))
    async def preset_add(cb: CallbackQuery):
        if not svc._allowed(cb.message.chat.id):
            return
        from ..engine.presets import BY_KEY, existing_preset_watch
        p = BY_KEY.get(cb.data[4:])
        if p is None:
            await cb.answer("Нет такого пресета")
            return
        have = existing_preset_watch(db, p)
        if have:
            await cb.answer(f"Уже есть: #{have.id}")
            return
        w = db.save_watch(p.watch())
        app.poller.wake.set()
        await cb.answer(f"Создано #{w.id}")
        await cb.message.answer(
            f"✅ Наблюдение <b>#{w.id} {escape(w.name)}</b> создано: {escape(p.query)}, до {p.price_to:g} €, "
            "только выгодные. Первый проход тихий — дальше присылаю только новые.\n"
            f"Изменить: /list → #{w.id}\n" + budget_text())
