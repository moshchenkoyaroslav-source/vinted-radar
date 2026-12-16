"""Telegram: 📊 сбор данных о рынке и вывод «стоит ли перепродавать» — /research."""
from __future__ import annotations

from html import escape

from aiogram.filters import Command, CommandObject
from aiogram.types import Message

RESEARCH_HELP = ("📊 <b>Данные о рынке</b>\n"
                 "/research — вывод: стоит ли перепродавать, что брать, сколько в час\n"
                 "/research start — включить набор брендов (настройка research_starter)\n"
                 "/research add Carhartt, Levi's — собирать данные по брендам (без уведомлений)\n"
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
            f"ждут проверки {st['due']}." + coverage_line(st))


def coverage_line(st: dict) -> str:
    """Каких брендов за опрос выкладывают больше, чем видно на странице выдачи."""
    names = {w.id: w.name for w in st["watches"]}
    low = [(names[wid], c) for wid, c in (st.get("coverage") or {}).items()
           if wid in names and c < 0.9]
    if not low:
        return ""
    return ("\nВ базе часть новых (остальные посчитаны по номерам, в выводах учтено): " +
            ", ".join(f"{escape(n)} ≈ {100 * c:.0f} %" for n, c in low))


def added_html(res) -> str:
    new = [w for w, created in res if created]
    old = [w for w, created in res if not created]
    lines = []
    if new:
        lines.append("📊 Собираю данные (уведомлений нет):")
        lines += [f"• <b>{escape(w.name)}</b> — поиск {'по id бренда' if w.brand_ids else 'по названию'}"
                  f", раз в {w.interval_min:g} мин" for w in new]
    if old:
        lines.append("Уже собираю: " + ", ".join(escape(w.name) for w in old))
    return "\n".join(lines)


def register_research(svc) -> None:
    r = svc.router
    app = svc.app
    db = app.db

    @r.message(Command("research"))
    async def research(msg: Message, command: CommandObject):
        if not svc._allowed(msg.chat.id):
            return
        from ..engine.analytics import summary_text
        from ..engine.research import add_many, parse_brands, starter_brands, stop_research
        args = (command.args or "").strip()
        verb, _, rest = args.partition(" ")
        verb = verb.lower()
        rest = rest.strip()
        if verb in ("help", "?"):
            await msg.answer(RESEARCH_HELP)
        elif verb in ("add", "start", "+"):
            brands = parse_brands(rest) if rest else (starter_brands(app.settings)
                                                      if verb == "start" else [])
            if not brands:
                await msg.answer("Какой бренд? Например: <code>/research add Carhartt, Levi's</code> "
                                 "или <code>/research start</code> — готовый набор.")
                return
            res = await add_many(db, app.settings, app.client, brands)
            app.poller.wake.set()
            await msg.answer(added_html(res) + "\nПервые выводы — через 1–2 недели: /research.\n"
                             + svc._budget_text())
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
                text += ("\n\nСбор не включён: <code>/research start</code> — набор из "
                         f"{len(starter_brands(app.settings))} брендов, "
                         "или <code>/research add Бренд</code>.")
            await msg.answer(text[:4000])
