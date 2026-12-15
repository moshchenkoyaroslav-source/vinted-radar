"""Склад флипа: купил → выложил → продал.

Записи живут в таблице deals (это и есть «Мои сделки»). Здесь — состояние вещи, сводка
(сколько денег заморожено в вещах, сколько дней уходит на продажу, прибыль) и подсказки,
что сделать с вещью, которая не продаётся. Подсказки — только текст: радар ничего не меняет
на Vinted сам и не пишет покупателям.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import escape

from ..util import fmt_money, median, now, parse_money

DAY = 86400.0
STATE_LABEL = {"bought": "📦 не выложено", "listed": "🏷 выложено", "sold": "✅ продано"}
ITEM_ID_RE = re.compile(r"/items/(\d+)")


def state(r) -> str:
    if r["sold_price"] is not None or r["sold_at"]:
        return "sold"
    if r["listed_at"] or r["listing_url"] or r["listed_price"] is not None:
        return "listed"
    return "bought"


def cost(r) -> float:
    return float(r["bought_price"] or 0) + float(r["costs"] or 0)


def profit(r) -> float | None:
    return None if r["sold_price"] is None else float(r["sold_price"]) - cost(r)


def days_held(r, t: float | None = None) -> float | None:
    """Сколько дней вещь у вас: от покупки до продажи (или до сегодня)."""
    start = r["bought_at"] or r["listed_at"]
    if not start:
        return None
    end = r["sold_at"] or t or now()
    return max(0.0, (end - start) / DAY)


def days_listed(r, t: float | None = None) -> float | None:
    if not r["listed_at"]:
        return None
    return max(0.0, ((r["sold_at"] or t or now()) - r["listed_at"]) / DAY)


def listing_id(url: str | None) -> int | None:
    m = ITEM_ID_RE.search(url or "")
    return int(m.group(1)) if m else None


def parse_listed_args(text: str) -> tuple[float | None, str | None]:
    """«45 https://www.vinted.de/items/123-jacke» → (45.0, url). Порядок любой, оба необязательны."""
    url = None
    m = re.search(r"(?:https?://)?(?:www\.)?vinted\.[a-z.]+/items/\d+[^\s]*", text or "")
    if m:
        url = m.group(0)
        if not url.startswith("http"):
            url = "https://" + url
        url = url.split("?")[0]
        text = text.replace(m.group(0), " ")
    price = None
    for tok in (text or "").split():
        v = parse_money(tok)
        if v is not None and v > 0:
            price = v
            break
    return price, url


# ================================================================ сводка
@dataclass
class StockSummary:
    bought: int = 0
    listed: int = 0
    sold: int = 0
    capital: float = 0.0          # вложено в непроданные вещи (цена + расходы)
    expected: float = 0.0         # выручка, если всё выложенное продастся по своей цене
    profit: float = 0.0           # прибыль по проданным
    profit_30d: float = 0.0
    sold_30d: int = 0
    invested_sold: float = 0.0
    avg_days_to_sell: float | None = None
    stale: list = field(default_factory=list)   # [(row, days)] — давно лежат

    @property
    def roi(self) -> float:
        return self.profit / self.invested_sold * 100 if self.invested_sold else 0.0


def summarize(rows, stale_days: float = 14, t: float | None = None) -> StockSummary:
    t = t or now()
    s = StockSummary()
    sell_days = []
    for r in rows:
        st = state(r)
        if st == "sold":
            s.sold += 1
            p = profit(r) or 0.0
            s.profit += p
            s.invested_sold += cost(r)
            if r["sold_at"] and r["sold_at"] >= t - 30 * DAY:
                s.profit_30d += p
                s.sold_30d += 1
            d = days_held(r, t)
            if d is not None and r["sold_at"]:
                sell_days.append(d)
            continue
        s.capital += cost(r)
        if st == "listed":
            s.listed += 1
            s.expected += float(r["listed_price"] or 0)
        else:
            s.bought += 1
        d = days_held(r, t) or 0.0
        if d >= stale_days:
            s.stale.append((r, d))
    s.avg_days_to_sell = median(sell_days) if sell_days else None
    s.stale.sort(key=lambda x: -x[1])
    return s


# ================================================================ подсказки
def advice(r, likes: list[tuple[float, int]] | None = None, market: float | None = None,
           t: float | None = None) -> list[str]:
    """Что сделать с непроданной вещью. likes — история лайков [(время, лайков)]."""
    t = t or now()
    tips: list[str] = []
    st = state(r)
    c = cost(r)
    if st == "sold":
        return tips
    held = days_held(r, t) or 0
    if st == "bought":
        if held >= 3:
            tips.append(f"📸 Лежит {held:.0f} дн. и ещё не выложено — в вещи заморожено "
                        f"{fmt_money(c)}. Текст объявления: /sell ссылка_на_покупку.")
        return tips
    price = r["listed_price"]
    listed = days_listed(r, t) or held
    cur = likes[-1][1] if likes else r["likes"]
    week_ago = None
    for ts, n in likes or []:
        if ts <= t - 7 * DAY:
            week_ago = n
    if price is not None and c and price < c:
        tips.append(f"⚠️ Цена {fmt_money(price)} ниже ваших затрат {fmt_money(c)} — продажа будет в минус.")
    if market and price and price > market * 1.15:
        tips.append(f"💶 Ваша цена {fmt_money(price)} выше медианы рынка {fmt_money(market)} "
                    "— похожие вещи дешевле.")
    if listed >= 7 and not cur:
        new = _cut(price, 0.12, c, market)
        tips.append(f"🙈 За {listed:.0f} дн. ни одного лайка — объявление не цепляет. Смените главное "
                    "фото (вещь целиком, при дневном свете) и заголовок (бренд, модель, размер)"
                    + (f", снизьте цену до ≈{fmt_money(new)}" if new else "") + ".")
    elif listed >= 7 and cur and cur >= 5:
        new = _cut(price, 0.07, c, market)
        tips.append(f"❤️ {cur} лайков, но не купили — интерес есть, цена чуть высоковата."
                    + (f" Снизьте до ≈{fmt_money(new)}: Vinted обычно уведомляет лайкнувших о снижении."
                       if new else ""))
    elif week_ago is not None and cur is not None and cur == week_ago and listed >= 10:
        tips.append("📉 Лайков за неделю не прибавилось — объявление ушло вниз выдачи.")
    if listed >= 21:
        tips.append("🔁 Больше 3 недель без продажи: перевыложите вещь новым объявлением — "
                    "новые показываются выше (не чаще раза в пару недель).")
    if not tips and listed >= 14:
        new = _cut(price, 0.10, c, market)
        if new:
            tips.append(f"⏳ {listed:.0f} дн. без продажи — снизьте цену до ≈{fmt_money(new)}.")
    return tips


def _cut(price: float | None, pct: float, floor: float, market: float | None = None) -> float | None:
    """Новая цена со скидкой pct (или до медианы рынка, если она ниже), округлённая вниз
    до целого евро; не ниже затрат."""
    if not price:
        return None
    new = float(int(price * (1 - pct)))
    if market and market < new:
        new = float(int(market))
    if floor and new < floor:
        new = float(int(floor + 0.999))
    return new if new < price else None


# ================================================================ оформление
def stock_html(rows, stale_days: float = 14, limit: int = 15, t: float | None = None) -> str:
    t = t or now()
    s = summarize(rows, stale_days, t)
    out = ["📦 <b>Склад</b>"]
    if not rows:
        out.append("Пусто. Кнопка «💸 Купил» под находкой или /bought 25 Carhartt Jacke L — "
                   "записать покупку. Потом /listed и /sold.")
        return "\n".join(out)
    out.append(f"В наличии: {s.bought + s.listed} (не выложено {s.bought}, выложено {s.listed}) · "
               f"продано {s.sold}")
    out.append(f"💰 Заморожено в вещах: <b>{fmt_money(s.capital)}</b>"
               + (f" · выставлено на {fmt_money(s.expected)}" if s.expected else ""))
    if s.sold:
        out.append(f"📈 Прибыль: {fmt_money(s.profit)} (ROI {s.roi:.0f} %) · за 30 дн.: "
                   f"{fmt_money(s.profit_30d)} ({s.sold_30d} шт.)")
    if s.avg_days_to_sell is not None:
        out.append(f"⏱ Вещь уходит в среднем за {s.avg_days_to_sell:.0f} дн. от покупки")
    unsold = [r for r in rows if state(r) != "sold"]
    unsold.sort(key=lambda r: -(days_held(r, t) or 0))
    if unsold:
        out.append("")
    for r in unsold[:limit]:
        d = days_held(r, t)
        bits = [STATE_LABEL[state(r)]]
        if d is not None:
            bits.append(f"{d:.0f} дн.")
        bits.append(f"покупка {fmt_money(r['bought_price'])}")
        if r["listed_price"] is not None:
            bits.append(f"цена {fmt_money(r['listed_price'])}")
        if r["likes"] is not None:
            bits.append(f"❤️ {r['likes']}")
        title = escape((r["title"] or "?")[:40])
        if r["listing_url"]:
            title = f'<a href="{escape(r["listing_url"])}">{title}</a>'
        warn = " ⚠️" if d is not None and d >= stale_days else ""
        out.append(f"#{r['id']} {title}{warn}\n   " + " · ".join(bits))
    if len(unsold) > limit:
        out.append(f"…и ещё {len(unsold) - limit} — все в веб-интерфейсе, «Сделки»")
    out.append("\n/listed N цена ссылка — выложил · /sold N цена — продал · /stock N — подсказки")
    return "\n".join(out)


def deal_html(r, likes=None, market: float | None = None, t: float | None = None) -> str:
    t = t or now()
    st = state(r)
    out = [f"#{r['id']} <b>{escape(r['title'] or '?')}</b> — {STATE_LABEL[st]}"]
    line = [f"куплено {fmt_money(r['bought_price'])}"]
    if r["costs"]:
        line.append(f"расходы {fmt_money(r['costs'])}")
    if r["listed_price"] is not None:
        line.append(f"цена {fmt_money(r['listed_price'])}")
    if r["sold_price"] is not None:
        p = profit(r)
        line.append(f"продано {fmt_money(r['sold_price'])} → прибыль {fmt_money(p)}")
    out.append(" · ".join(line))
    d = days_held(r, t)
    if d is not None:
        out.append(f"У вас {d:.0f} дн." + (f", выложено {days_listed(r, t):.0f} дн." if r["listed_at"] else ""))
    if likes:
        out.append(f"❤️ Лайков: {likes[-1][1]}" + (f" (было {likes[0][1]})" if likes[0][1] != likes[-1][1] else ""))
    if r["listing_url"]:
        out.append(f'<a href="{escape(r["listing_url"])}">Ваше объявление</a>'
                   + (f" · проверено {_ago(r['last_check'], t)}" if r["last_check"] else ""))
    if market:
        out.append(f"Медиана похожих на Vinted: {fmt_money(market)}")
    tips = advice(r, likes, market, t)
    if tips:
        out.append("")
        out.extend(tips)
    elif st != "sold":
        out.append("👍 Пока всё нормально.")
    return "\n".join(out)


def _ago(ts: float, t: float) -> str:
    from ..util import human_age
    return human_age(t - ts) + " назад"
