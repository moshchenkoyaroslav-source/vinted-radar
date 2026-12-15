"""Признаки мошенничества в описании и карточке (для глубокой проверки лучших находок)."""
from __future__ import annotations

import re

from ..util import norm_text

# Уход из Vinted: контакты и оплата мимо защиты покупателя
CONTACT_TERMS = ["whatsapp", "whats app", "telegram", "signal", "viber", "snapchat",
                 "instagram dm", "schreib mir per", "schreibt mir per", "kontakt per",
                 "contact me on", "write me on", "ecris moi sur", "scrivimi su"]
PAYMENT_TERMS = ["paypal freunde", "paypal friends", "friends and family", "freunde und familie",
                 "uberweisung", "ueberweisung", "bank transfer", "vorkasse", "virement",
                 "bonifico", "transferencia", "western union", "moneygram", "przelew",
                 "ausserhalb von vinted", "outside vinted", "hors vinted", "fuori da vinted"]
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]{2,}")
PHONE_RE = re.compile(r"(?<!\d)(?:\+|00)?\d[\d ()/.-]{8,}\d(?!\d)")


def _has(terms: list[str], text_norm: str) -> list[str]:
    return [t for t in terms if re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", text_norm)]


def scam_signals(description: str | None, *, seller_reviews: int | None = None,
                 deal_pct: float | None = None) -> list[str]:
    """Короткие причины «⚠️ подозрительно» на русском; пустой список — признаков нет."""
    out: list[str] = []
    desc = description or ""
    n = norm_text(desc)
    contacts = _has(CONTACT_TERMS, n)
    if contacts:
        out.append("зовёт общаться вне Vinted (" + ", ".join(contacts[:2]) + ")")
    if EMAIL_RE.search(desc):
        out.append("в описании e-mail")
    digits = [p for p in PHONE_RE.findall(desc) if len(re.sub(r"\D", "", p)) >= 9]
    if digits:
        out.append("в описании номер телефона")
    pay = _has(PAYMENT_TERMS, n)
    if pay:
        out.append("оплата мимо Vinted (" + ", ".join(pay[:2]) + ")")
    if deal_pct is not None and deal_pct >= 60 and seller_reviews == 0:
        out.append(f"на {deal_pct:.0f}% дешевле рынка у продавца без отзывов")
    return out
