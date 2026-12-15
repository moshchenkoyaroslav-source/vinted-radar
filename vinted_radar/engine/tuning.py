"""Подсказки по настройке наблюдений: сколько находит и присылает, почему отсеивает,
и что поменять (цена, интервал, «только выгодные») — с кнопкой «применить»."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from html import escape

from ..util import fmt_money, now
from .market import quantile
from .watch import Watch

TOO_MANY_PER_DAY = 25        # больше — уведомления начинают раздражать
FEW_PER_DAY = 4              # меньше — можно опрашивать реже
PAGE_SIZE = 90               # примерно столько объявлений на одной странице выдачи


@dataclass
class Suggestion:
    code: str                # p45 — цена до 45 €, i15 — интервал 15 мин, od — только выгодные, d20
    text: str

    @property
    def button(self) -> str:
        """Подпись кнопки «применить»; пусто — подсказка без действия."""
        if not self.code:
            return ""
        key = "od" if self.code == "od" else self.code[0]
        return BUTTONS.get(key, "Применить").format(v=self.code[1:])


BUTTONS = {"p": "💶 Цена до {v} €", "i": "⏱ Интервал {v} мин", "od": "💰 Только выгодные",
           "d": "💰 Скидка к рынку ≥ {v} %"}


@dataclass
class WatchReport:
    wid: int
    name: str
    active: bool
    days: float = 0.0                 # за сколько дней данные (не больше окна)
    seen: int = 0                     # новых объявлений (подошло + отсеяно)
    matched: int = 0
    rejected: int = 0
    sent: int = 0
    per_day_seen: float = 0.0
    per_day_matched: float = 0.0
    per_day_sent: float = 0.0
    new_per_run: float = 0.0
    reasons: list = field(default_factory=list)          # [(причина, n)]
    price_q1: float | None = None
    price_median: float | None = None
    price_q3: float | None = None
    error: str | None = None
    suggestions: list[Suggestion] = field(default_factory=list)


def reason_key(reason: str) -> str:
    """«цена 80 > 50» → «цена выше предела»; остальное — без чисел и деталей."""
    r = (reason or "").split(";")[0].strip()
    if re.match(r"цена [\d.,]+ >", r) or r.startswith("с защитой"):
        return "цена выше предела"
    if re.match(r"цена [\d.,]+ <", r):
        return "цена ниже предела"
    if r.startswith("старое объявление"):
        return "старое объявление, поднято в выдаче"
    if r.startswith("скидка к рынку") or r.startswith("не выгодно"):
        return "не выгодно (не ниже рынка)"
    r = r.split(" (")[0].split(":")[0]
    r = re.sub(r"«[^»]*»", "«…»", r)
    return re.sub(r"\d+(?:[.,]\d+)?", "N", r).strip() or "другое"


def watch_report(db, settings, wid: int, days: int = 7) -> WatchReport | None:
    row = db.watch_row(wid)
    if not row:
        return None
    w = Watch.from_json(row["data"], wid)
    rep = WatchReport(wid=wid, name=w.name, active=bool(row["active"]))
    t = now()
    since = t - days * 86400
    first = db.q1("SELECT MIN(created_at) FROM watch_items WHERE watch_id=?", (wid,))[0]
    start = max(since, first or t, row["created_at"] or since)
    rep.days = max((t - start) / 86400, 1 / 24)
    rows = db.q("""SELECT wi.state, wi.reason, COALESCE(i.total_price, i.price) p FROM watch_items wi
                   LEFT JOIN items i ON i.id=wi.item_id
                   WHERE wi.watch_id=? AND wi.created_at>=? AND wi.state IN ('matched','rejected')""",
                (wid, since))
    reasons: dict[str, int] = {}
    over_price: list[float] = []
    matched_prices: list[float] = []
    for r in rows:
        if r["state"] == "matched":
            rep.matched += 1
            if r["p"]:
                matched_prices.append(r["p"])
        else:
            rep.rejected += 1
            k = reason_key(r["reason"])
            reasons[k] = reasons.get(k, 0) + 1
            if k == "цена выше предела" and r["p"]:
                over_price.append(r["p"])
    rep.seen = rep.matched + rep.rejected
    rep.reasons = sorted(reasons.items(), key=lambda x: -x[1])[:5]
    rep.sent = db.q1("""SELECT COUNT(DISTINCT item_id) FROM outbox WHERE watch_id=? AND status='sent'
                        AND created_at>=? AND item_id IS NOT NULL""", (wid, since))[0] or 0
    rep.per_day_seen = rep.seen / rep.days
    rep.per_day_matched = rep.matched / rep.days
    rep.per_day_sent = rep.sent / rep.days
    runs_per_day = 1440 / max(w.interval_min, 1)
    rep.new_per_run = rep.per_day_seen / runs_per_day
    allp = sorted(matched_prices)
    if allp:
        rep.price_q1 = round(quantile(allp, 0.25), 2)
        rep.price_median = round(quantile(allp, 0.5), 2)
        rep.price_q3 = round(quantile(allp, 0.75), 2)
    if row["last_error"]:
        rep.error = row["last_error"]
    rep.suggestions = _suggest(w, rep, settings, sorted(over_price), allp, row)
    return rep


def _suggest(w: Watch, rep: WatchReport, settings, over_price: list[float],
             matched_prices: list[float], row) -> list[Suggestion]:
    out: list[Suggestion] = []
    young = rep.days < 1          # меньше суток данных — выводы рано
    if rep.error and (not row["last_ok_at"] or now() - row["last_ok_at"] > 3600):
        out.append(Suggestion("", f"последний опрос с ошибкой: {rep.error[:120]}"))
    if w.seller_id:
        return out                # для продавца фильтры по цене не советуем
    if young:
        return out
    if rep.per_day_sent > TOO_MANY_PER_DAY or (rep.per_day_matched > TOO_MANY_PER_DAY
                                               and not rep.sent):
        if len(matched_prices) >= 10:
            p = math.floor(quantile(matched_prices, 0.4))
            if p > 0 and (w.price_to is None or p < w.price_to):
                out.append(Suggestion(f"p{p}", f"много уведомлений (~{rep.per_day_matched:.0f} в день): "
                                               f"цена до {p} € оставит ~40 % самых дешёвых"))
        if not w.only_deals:
            out.append(Suggestion("od", "или присылать только то, что дешевле рынка на "
                                        f"{settings['deal_pct']} % и больше"))
    elif rep.seen and not rep.matched and rep.days >= 2 and rep.reasons:
        top, n = rep.reasons[0]
        text = f"за {rep.days:.0f} дн. ничего не подошло, чаще всего: «{top}» ({n})"
        if top == "цена выше предела" and len(over_price) >= 4 and w.price_to:
            p = math.ceil(quantile(over_price, 0.25))
            out.append(Suggestion(f"p{p}", text + f"; с ценой до {p} € прошла бы четверть отсеянных"))
        else:
            out.append(Suggestion("", text))
    if not rep.seen and rep.days >= 2:
        out.append(Suggestion("", f"за {rep.days:.0f} дн. ни одного нового объявления — "
                                  "проверьте запрос кнопкой «🧪 Проверить»"))
    if rep.new_per_run >= PAGE_SIZE * 0.6 and w.interval_min > 3:
        iv = max(2, int(w.interval_min // 2))
        out.append(Suggestion(f"i{iv}", f"за один опрос приходит ~{rep.new_per_run:.0f} новых — "
                                        f"часть может теряться; интервал {iv} мин надёжнее"))
    elif rep.per_day_seen < FEW_PER_DAY and w.interval_min < 15 and rep.days >= 2:
        out.append(Suggestion("i15", f"новых мало (~{rep.per_day_seen:.1f} в день): опрос раз в "
                                     "15 мин ничего не пропустит и меньше нагружает Vinted"))
    return out


def apply(w: Watch, code: str) -> str:
    """Применить подсказку к наблюдению. Возвращает описание изменения."""
    if code == "od":
        w.only_deals = True
        return "только выгодные — включено"
    kind, val = code[:1], code[1:]
    try:
        v = float(val)
    except ValueError as e:
        raise ValueError("неизвестная подсказка") from e
    if kind == "p" and v > 0:
        w.price_to = v
        return f"цена до {v:g} €"
    if kind == "i" and v >= 2:
        w.interval_min = v
        return f"интервал {v:g} мин"
    if kind == "d" and 0 < v < 100:
        w.min_deal_pct = v
        return f"скидка к рынку от {v:g} %"
    raise ValueError("неизвестная подсказка")


# ================================================================ оформление
def report_html(rep: WatchReport, short: bool = False) -> str:
    icon = "▶️" if rep.active else "⏸"
    head = f"{icon} <b>#{rep.wid} {escape(rep.name)}</b>"
    if not rep.seen and not rep.suggestions:
        return head + f"\nПока нет данных за {rep.days:.0f} дн."
    lines = [head, f"За {_days(rep.days)}: новых {rep.seen} (~{rep.per_day_seen:.0f}/день), "
                   f"подошло {rep.matched}, отправлено {rep.sent}"]
    if not short:
        if rep.price_median:
            lines.append(f"Цены подошедших: {fmt_money(rep.price_q1)} – {fmt_money(rep.price_q3)}, "
                         f"медиана {fmt_money(rep.price_median)}")
        if rep.reasons:
            lines.append("Отсеяно: " + ", ".join(f"{escape(k)} — {n}" for k, n in rep.reasons[:4]))
    if rep.suggestions:
        lines += [f"💡 {escape(s.text)}" for s in rep.suggestions]
    elif rep.seen:
        lines.append("✅ Настроено нормально")
    return "\n".join(lines)


def _days(d: float) -> str:
    if d < 1:
        return f"{d * 24:.0f} ч"
    return f"{d:.0f} дн." if d >= 2 else "сутки"
