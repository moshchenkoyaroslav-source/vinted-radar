"""Telegram: 📊 сбор данных о рынке и вывод «стоит ли перепродавать» — /research."""
from __future__ import annotations

from html import escape

from aiogram.filters import Command, CommandObject
from aiogram.types import Message

RESEARCH_HELP = ("📊 <b>Данные о рынке</b>\n"
                 "/research — вывод: стоит ли перепродавать, что брать, сколько в час\n"
                 "/research add Carhartt — собирать данные по бренду (без уведомлений)\n"
                 "/research stop Carhartt · /research stop — остановить сбор\n"
                 "/research status — сколько собрано и сколько запросов уходит\n"
                 "Подробнее с графиками — «Аналитика» в веб-интерфейсе.")


def status_html(st: dict, settings) -> str:
    by = st["by"]
    names = ", ".join(escape(w.name) for w in st["watches"]) or "нет — /research add Бренд"
    return (f"📊 <b>Сбор данных</b>: {names}\n"
            f"В выборке {st['total']} (висит {by.get('active', 0) + by.get('reserved', 0)}, "
            f"продано {by.get('sold', 0)}, удалено {by.get('deleted', 0)}), "
            f"за {st['days']:.0f} дн.\n"
            f"За сутки взято {st['enrolled_24h']} из {settings['research_sample_per_day']}, "
            f"перепроверок за час {st['checks_last_hour']} (лимит {settings['research_checks_per_hour']}), "
            f"ждут проверки {st['due']}.")


def register_research(svc) -> None:
    r = svc.router
    app = svc.app
    db = app.db

    @r.message(Command("research"))
    async def research(msg: Message, command: CommandObject):
        if not svc._allowed(msg.chat.id):
            return
        from ..engine.analytics import summary_text
        from ..engine.research import add_research, stop_research
        args = (command.args or "").strip()
        verb, _, rest = args.partition(" ")
        verb = verb.lower()
        rest = rest.strip()
        if verb in ("help", "?"):
            await msg.answer(RESEARCH_HELP)
        elif verb in ("add", "start", "+"):
            if not rest:
                await msg.answer("Какой бренд? Например: <code>/research add Carhartt</code>")
                return
            w, created = await add_research(db, app.settings, app.client, rest)
            app.poller.wake.set()
            how = "по id бренда на Vinted" if w.brand_ids else "по названию"
            await msg.answer((f"📊 Собираю данные: <b>{escape(w.name)}</b> (поиск {how}, раз в "
                              f"{w.interval_min:g} мин, уведомлений нет).\n"
                              if created else f"📊 {escape(w.name)} — уже собираю.\n") +
                             "Первые выводы — через 1–2 недели: /research.\n" + svc._budget_text())
        elif verb in ("stop", "off", "-"):
            stopped = stop_research(db, rest or None)
            if not stopped:
                await msg.answer("Нечего останавливать. /research status — что собирается.")
                return
            await msg.answer("⏸ Остановил: " + ", ".join(escape(w.name) for w in stopped) +
                             ". Собранное остаётся, вещи из выборки ещё досматриваю.")
        elif verb in ("status", "st"):
            await msg.answer(status_html(app.research.status(), app.settings) + "\n" + svc._budget_text())
        else:
            segs, summary, finds = app.analytics()
            text = summary_text(summary, segs)
            if finds and finds.n >= 10 and finds.p30 is not None:
                text += (f"\n\nНаходки радара: из {finds.n} продано {finds.sold}, "
                         f"за 30 дн. — {100 * finds.p30:.0f} %.")
            if not app.research.research_watches():
                text += "\n\nСбор не включён: <code>/research add Carhartt</code> — по 3–5 брендам."
            await msg.answer(text[:4000])
