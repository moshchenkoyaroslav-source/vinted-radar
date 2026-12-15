"""Текст карточки объявления для Telegram (HTML) и общие подписи."""
from __future__ import annotations

from html import escape

from ..util import fmt_money, human_age
from ..vinted.models import CONDITIONS

FLAG_LABELS = {
    "damaged": "⚠️ возможен дефект — проверьте фото и описание",
    "fake?": "❓ слова, похожие на фейк — проверьте оригинальность",
    "seller?": "ℹ️ продавец не проверен",
    "hot": "🔥 быстро набирает лайки",
    "relist": "♻️ похоже, перевыложенное объявление",
    "cheaper": "📉 подешевело",
    "reserved": "⏳ уже зарезервировано",
    "sold": "✅ уже продано",
}


def country_flag(code: str | None) -> str:
    if not code or len(code) != 2 or not code.isalpha():
        return ""
    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in code.upper())


def item_caption(it, *, watch_name: str = "", score: dict | None = None,
                 flags: list[str] | None = None, age_s: float | None = None,
                 header: str = "", notes: list[str] | None = None) -> str:
    score = score or {}
    flags = flags or []
    badge = {"steal": "🔥 ", "deal": "💰 "}.get(score.get("tier") or "", "")
    lines = []
    if header:
        lines.append(header)
    deal = score.get("deal_pct")
    title = escape((it.title or "Без названия")[:120])
    lines.append(f"{badge}<b>{title}</b>" + (f"  <b>−{deal:.0f}%</b>" if deal and deal > 0 else ""))
    price = f"<b>{fmt_money(it.price)}</b>"
    if it.total_price and it.price and abs(it.total_price - it.price) > 0.009:
        price += f" (с защитой {fmt_money(it.total_price)})"
    if score.get("median"):
        price += f" · рынок ≈ {fmt_money(score['median'])}"
    lines.append(price)
    cond = CONDITIONS.get(it.condition_id) if it.condition_id else it.condition
    meta = " · ".join(escape(str(x)) for x in (it.brand, it.size and f"р. {it.size}", cond) if x)
    if meta:
        lines.append(meta)
    stats = []
    if it.favourites is not None:
        stats.append(f"♥ {it.favourites}")
    if it.views is not None:
        stats.append(f"👁 {it.views}")
    if age_s is not None and age_s < 7 * 86400:
        stats.append(f"≈{human_age(age_s)} назад")
    if stats:
        lines.append(" · ".join(stats))
    seller = []
    if it.seller_login:
        seller.append(escape(it.seller_login))
    if it.seller_rating:
        seller.append(f"⭐{it.seller_rating:.1f}" + (f" ({it.seller_reviews})"
                                                    if it.seller_reviews is not None else ""))
    elif it.seller_reviews == 0:
        seller.append("без отзывов")
    flag = country_flag(it.extra.get("seller_country") if it.extra else None)
    if flag:
        seller.append(flag)
    if it.seller_business:
        seller.append("бизнес")
    if seller:
        lines.append("Продавец: " + " ".join(seller))
    if score.get("margin") is not None:
        lines.append(f"💶 Маржа при перепродаже ≈ {fmt_money(score['margin'])}")
    for f in flags:
        if f in FLAG_LABELS and f != "hot" and not (f in ("relist", "cheaper") and header):
            lines.append(FLAG_LABELS[f])
    for n in notes or []:
        lines.append(escape(n))
    if watch_name:
        lines.append(f"🔎 {escape(watch_name)}")
    text = "\n".join(lines)
    return text[:1020]


def digest_line(it, score: dict | None) -> str:
    score = score or {}
    deal = score.get("deal_pct")
    badge = {"steal": "🔥", "deal": "💰"}.get(score.get("tier") or "", "•")
    d = f" −{deal:.0f}%" if deal and deal > 0 else ""
    return (f'{badge}{d} <a href="{escape(it.url)}">{escape((it.title or "")[:60])}</a> — '
            f"{fmt_money(it.total_price or it.price)}"
            + (f" · {escape(it.size)}" if it.size else ""))
