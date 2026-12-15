"""Подсказка для торга: какую цену предложить продавцу и готовый текст на немецком.

Ничего не отправляет — пользователь сам нажимает «Preis vorschlagen» на Vinted."""
from __future__ import annotations

import math

from ..util import fmt_money, now


def round_offer(v: float) -> float:
    if v < 20:
        return max(1.0, math.floor(v * 2) / 2)     # шаг 0,50 €
    if v < 100:
        return float(math.floor(v))
    return float(math.floor(v / 5) * 5)


def suggest_offer(row, median: float | None = None, deal_pct: float | None = None,
                  tier: str | None = None) -> dict | None:
    """row — строка items. Возвращает {offer, discount, reasons, advice, message_de} или None."""
    price = row["price"] if row["price"] is not None else row["total_price"]
    if not price or price <= 0:
        return None
    age_days = None
    if row["first_seen"]:
        age_days = (now() - row["first_seen"] + (row["est_age_s"] or 0)) / 86400
    likes = row["favourites"]
    reasons: list[str] = []
    if tier == "steal" or (deal_pct is not None and deal_pct >= 35):
        return {"offer": price, "discount": 0, "reasons": ["цена и так намного ниже рынка"],
                "advice": "Лучше купить сразу: торг даёт другим время перехватить.",
                "message_de": ""}
    disc = 10.0
    if age_days is not None:
        if age_days >= 14:
            disc += 10
            reasons.append(f"висит ~{age_days:.0f} дн.")
        elif age_days >= 5:
            disc += 5
            reasons.append(f"висит ~{age_days:.0f} дн.")
    if likes is not None:
        if likes <= 2 and (age_days or 0) >= 3:
            disc += 5
            reasons.append(f"мало лайков ({likes})")
        elif likes >= 10:
            disc -= 5
            reasons.append(f"много лайков ({likes}) — есть конкуренты")
    if median:
        if price > median * 1.05:
            over = (price / median - 1) * 100
            disc += min(15.0, over / 2)
            reasons.append(f"дороже медианы рынка на {over:.0f} %")
        elif price < median * 0.85:
            disc -= 5
            reasons.append("уже ниже рынка")
    disc = max(5.0, min(30.0, disc))
    offer = round_offer(price * (1 - disc / 100))
    if offer >= price:
        offer = round_offer(price * 0.95)
    real_disc = round((1 - offer / price) * 100)
    title = (row["title"] or "Artikel").strip()
    if len(title) > 45:
        title = title[:44].rstrip() + "…"
    price_de = f"{offer:.2f}".replace(".", ",").replace(",00", "")
    msg = (f"Hallo! Mir gefällt dein Artikel „{title}“ sehr. Wäre {price_de} € für dich in Ordnung? "
           "Dann würde ich direkt kaufen. Liebe Grüße")
    advice = (f"Предложите {fmt_money(offer)} (−{real_disc} %) кнопкой «Preis vorschlagen». "
              "Если откажет — можно встретиться посередине.")
    return {"offer": offer, "discount": real_disc, "reasons": reasons or ["обычный торг"],
            "advice": advice, "message_de": msg}


def offer_for(db, scorer, iid: int):
    """(подсказка для торга, строка items) — или (None, строка)."""
    row = db.item(iid)
    if not row:
        return None, None
    hit = db.q1("SELECT MAX(deal_pct) d, MAX(median) m, MAX(tier) t FROM watch_items WHERE item_id=?",
                (iid,))
    med = hit["m"] if hit else None
    if not med and row["brand"] and scorer is not None:
        scorer.reset_cache()
        m2, n2 = scorer.group_median(row["brand"], row["size"])
        if m2 and n2 >= 5:
            med = m2
    # медиана — по цене с защитой покупателя; переводим в цену продавца, чтобы сравнивать с ней
    if med and row["total_price"] and row["price"] and row["total_price"] > row["price"]:
        med = med * row["price"] / row["total_price"]
    return suggest_offer(row, med, hit["d"] if hit else None, hit["t"] if hit else None), row


def offer_html(res: dict, row=None) -> str:
    from html import escape
    head = "💬 <b>Торг</b>" + (f": {escape((row['title'] or '')[:50])}" if row is not None else "")
    out = [head, escape(res["advice"])]
    out.append("Почему: " + escape("; ".join(res["reasons"])))
    if res.get("message_de"):
        out.append("\nСообщение (нажмите, чтобы скопировать):\n<code>" + escape(res["message_de"])
                   + "</code>")
    return "\n".join(out)
