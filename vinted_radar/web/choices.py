"""Готовые варианты для полей веб-форм: размеры, страны, слова, значения настроек.

Поле со списком через запятую остаётся редактируемым — варианты лишь добавляют/убирают
значения кликом. Ничего из этого не требует запросов к Vinted.
"""
from __future__ import annotations

from ..engine.presets import PRESETS
from ..notify.formatter import COUNTRY_RU, country_flag

SIZE_GROUPS: list[tuple[str, list[str]]] = [
    ("Одежда", ["XXS", "XS", "S", "M", "L", "XL", "XXL", "XXXL"]),
    ("EU", ["34", "36", "38", "40", "42", "44", "46", "48", "50", "52", "54"]),
    ("Джинсы", ["W26", "W27", "W28", "W29", "W30", "W31", "W32", "W33", "W34", "W36", "W38"]),
    ("Обувь", ["36", "37", "38", "39", "40", "41", "42", "43", "44", "45", "46", "47"]),
]

_COUNTRY_CODES = ["DE", "AT", "NL", "BE", "LU", "FR", "IT", "ES", "PL", "CZ"]
COUNTRIES: list[tuple[str, str]] = [
    (c, f"{country_flag(c)} {c}") for c in _COUNTRY_CODES
]
COUNTRY_TITLES = {c: COUNTRY_RU.get(c, c) for c in _COUNTRY_CODES}

# (термин для фильтра, подпись). Термины понимают «a|b» (любое) и «слово*» (начало слова).
EXCLUDE_QUICK: list[tuple[str, str]] = [
    ("kinder|kids|junior", "детское"),
    ("damen|women", "женское"),
    ("herren|men", "мужское"),
    ("defekt|kaputt|loch|fleck*", "дефекты"),
    ("fake|replica|rep|inspired", "реплики"),
    ("style", "«в стиле …»"),
    ("suche|tausch", "«ищу» / обмен"),
    ("paket|konvolut|bundle", "наборы"),
]
INCLUDE_QUICK: list[tuple[str, str]] = [
    ("jacke|jacket", "куртки"),
    ("hoodie|kapuze*", "худи"),
    ("pullover|sweater|sweatshirt", "свитеры"),
    ("jeans", "джинсы"),
    ("weste|vest", "жилеты"),
    ("vintage", "винтаж"),
]

INTERVALS = [3, 5, 10, 15, 30, 60]
MAX_AGES = [1, 3, 6, 12, 24, 72]


def popular_brands() -> list[str]:
    """Бренды из пресетов для перепродажи — в порядке пресетов, без повторов."""
    out: list[str] = []
    for p in PRESETS:
        for b in p.brands[:1]:
            if b not in out:
                out.append(b)
    return out


WEEKDAYS_RU = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
_TIER_MODES = [("off", "выкл."), ("steal", "только 🔥 очень выгодные"), ("deals", "💰 и 🔥"),
               ("all", "все находки")]
TIMEZONES = ["Europe/Berlin", "Europe/Vienna", "Europe/Zurich", "Europe/Amsterdam",
             "Europe/Brussels", "Europe/Paris", "Europe/Rome", "Europe/Madrid", "Europe/Warsaw",
             "Europe/Prague", "Europe/Stockholm", "Europe/London", "Europe/Kyiv", "UTC"]
VINTED_DOMAINS = ["vinted.de", "vinted.at", "vinted.fr", "vinted.it", "vinted.es", "vinted.nl",
                  "vinted.be", "vinted.lu", "vinted.pl", "vinted.cz", "vinted.co.uk"]

# Настройки с фиксированным набором значений → выпадающий список.
SETTING_CHOICES: dict[str, list[tuple[object, str]]] = {
    "domain": [(d, d) for d in VINTED_DOMAINS],
    "source": [("auto", "auto — JSON API, при сбое страница поиска"),
               ("api", "api — только JSON API"), ("html", "html — только страница поиска")],
    "first_run": [("silent", "тихо — только запомнить текущие"),
                  ("newest", "прислать 1 самое новое")],
    "quiet_mode": [("hold", "прислать утром"), ("silent", "присылать без звука"),
                   ("drop", "не присылать")],
    "deep_check": _TIER_MODES,
    "ai_provider": [("off", "без модели"), ("local", "локальная (Ollama)"),
                    ("claude", "Claude API (облако)")],
    "ai_auto": _TIER_MODES,
    "ai_effort": [("low", "low — быстро"), ("medium", "medium"), ("high", "high — глубже")],
    "photo_check": [("off", "выкл."), ("deals", "только выгодные"),
                    ("matched", "все присланные находки")],
    "weekly_report_day": [(-1, "выкл.")] + [(i, d) for i, d in enumerate(WEEKDAYS_RU)],
    "weekly_report_hour": [(h, f"{h:02d}:00") for h in range(24)],
    "daily_summary_hour": [(-1, "выкл.")] + [(h, f"{h:02d}:00") for h in range(24)],
    "timezone": [(z, z) for z in TIMEZONES],
    "auto_update": [("notify", "сообщать о новой версии"), ("auto", "обновляться самому"),
                    ("off", "выкл.")],
    "auto_update_hour": [(h, f"{h:02d}:00") for h in range(24)],
}

# Свободный ввод с подсказками (выпадают при вводе).
SETTING_SUGGEST: dict[str, list[str]] = {
    "quiet_hours": ["23:00-07:00", "22:00-08:00", "00:00-08:00", "01:00-07:00"],
    "ai_local_model": ["qwen3-vl:2b", "gemma3:4b"],
    "ai_local_url": ["http://127.0.0.1:11434"],
    "ai_local_keep_alive": ["0", "5m", "30m", "2h", "-1"],
    "ai_model": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
    "default_interval_min": [str(x) for x in INTERVALS],
    "seller_watch_interval_min": ["15", "30", "60"],
}

# Списки через запятую с кнопками-вариантами.
SETTING_CHIPS: dict[str, list[tuple[str, str]]] = {
    "seller_countries": COUNTRIES,
}


def choice_options(key: str, current) -> list[tuple[str, str]]:
    """Варианты для <select>; текущее значение не теряется, даже если его нет в списке."""
    opts = [(str(v), lab) for v, lab in SETTING_CHOICES.get(key, [])]
    cur = str(current)
    if opts and cur not in {v for v, _ in opts}:
        opts.insert(0, (cur, f"{cur} (текущее)"))
    return opts


def choice_label(key: str, value) -> str:
    """Подпись текущего значения настройки («notify» → «сообщать о новой версии»)."""
    return dict(choice_options(key, value)).get(str(value), str(value))
