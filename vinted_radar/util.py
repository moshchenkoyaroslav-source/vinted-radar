"""Мелкие общие функции: деньги, текст, время."""
from __future__ import annotations

import re
import time
import unicodedata

_MONEY_RE = re.compile(r"-?\d[\d.,\s  ]*")


def now() -> float:
    return time.time()


def parse_money(value) -> float | None:
    """'7.00', '12,50', '1.234,56 €', '1,234.56', {'amount': '3.5'} -> float."""
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("amount", value.get("value"))
        if value is None:
            return None
    if isinstance(value, (int, float)):
        return float(value)
    m = _MONEY_RE.search(str(value))
    if not m:
        return None
    s = re.sub(r"[\s  ]", "", m.group(0))
    if "," in s and "." in s:
        # последний разделитель — десятичный
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = (head.replace(",", "") + "." + tail) if len(tail) <= 2 else s.replace(",", "")
    elif s.count(".") > 1:
        head, _, tail = s.rpartition(".")
        s = head.replace(".", "") + "." + tail
    try:
        return float(s)
    except ValueError:
        return None


def fmt_money(v: float | None, cur: str = "€") -> str:
    if v is None:
        return "—"
    s = f"{v:,.2f}".replace(",", " ").replace(".", ",")
    return f"{s} {cur}"


def norm_text(s: str | None) -> str:
    """Нижний регистр, без диакритики, только буквы/цифры через пробел."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.lower().replace("ß", "ss")
    s = re.sub(r"[^\w]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def human_age(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} с"
    if seconds < 3600:
        return f"{seconds // 60} мин"
    if seconds < 86400:
        return f"{seconds // 3600} ч {seconds % 3600 // 60} мин"
    return f"{seconds // 86400} д"


def median(values):
    vals = sorted(v for v in values if v is not None)
    n = len(vals)
    if not n:
        return None
    mid = n // 2
    return vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2
