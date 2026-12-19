"""Настройки: .env (секреты и запуск) + таблица settings (всё остальное)."""
from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULTS: dict = {
    "domain": "vinted.de",
    "source": "auto",                 # auto | api | html
    "paused": False,                  # глобальная пауза опроса
    "default_interval_min": 5,
    "jitter": 0.3,                    # ±30 % к интервалу
    "min_gap_s": 3.0,                 # минимум между любыми запросами к Vinted
    "max_pages": 2,                   # догрузка, если пропустили много новых
    "session_rotate_min": 60,
    "first_run": "silent",            # silent | newest
    "seller_lookups_per_run": 5,
    # --- продавец: страна и активность (для быстрого оборота)
    "seller_countries": "",           # для всех наблюдений: «DE» или «DE, AT»; пусто — любые
    "skip_seller_holiday": True,      # продавец в режиме отпуска — не присылать
    "seller_max_offline_days": 0,     # не заходил на Vinted дольше N дней — не присылать (0 — не важно)
    "seller_info_on_cards": True,     # узнавать город и страну продавца для присылаемых находок
    "seller_wait_min": 60,            # находка ждёт проверки продавца (лимит запросов) до N минут
    "quiet_hours": "",                # "23:00-07:00"
    "quiet_mode": "hold",             # hold | silent | drop
    "digest_every_h": 3,
    "deal_pct": 20,
    "steal_pct": 40,
    "median_days": 14,
    "median_min_count": 15,
    "default_shipping": 4.5,
    "hot_likes_per_hour": 4,
    "hot_min_likes": 5,
    "daily_summary_hour": 21,
    "stall_alert_hours": 6,
    "track_check_hours": 3,
    "keep_days": 60,
    "timezone": "Europe/Berlin",
    "show_photo": True,
    # --- дополнительные функции
    "use_synonyms": True,
    "synonyms": "",                   # «af1 = air force 1; tnf = the north face»
    "notify_price_drops": True,       # подешевело и теперь подходит / ещё дешевле
    "rematch_drop_pct": 10,           # «ещё дешевле» для уже присланных, если цена упала на N %
    "relist_detect": True,            # узнавать перевыложенные объявления
    "skip_relists": True,             # не присылать повторно перевыложенное (тот же продавец)
    "deep_check": "steal",            # off | steal | deals | all — читать страницу лучших находок
    "deep_checks_per_hour": 10,
    "ai_provider": "off",             # off | local (Ollama) | claude — модель по желанию
    "ai_local_url": "http://127.0.0.1:11434",
    "ai_local_model": "gemma3:4b",    # любая модель Ollama, понимающая фото (лёгкая: qwen3-vl:2b)
    "ai_local_fast": True,            # быстрый режим для Pi: 1 фото, короткий ответ, объявление по шаблону
    "ai_local_keep_alive": "30m",     # сколько держать модель в памяти после запроса (0 — сразу выгружать)
    "ai_auto": "off",                 # off | steal | deals — автоматическая AI-оценка
    "ai_model": "claude-opus-5-5",    # только для ai_provider = claude
    "ai_effort": "medium",            # low | medium | high — глубина размышлений модели
    "ai_daily_budget_usd": 1.0,
    "weekly_report_day": 6,           # 0 = понедельник … 6 = воскресенье, -1 = выкл.
    "weekly_report_hour": 19,
    "backup_to_telegram": True,       # раз в неделю присылать копию базы в Telegram
    "health_alerts": True,            # тревога: перегрев Pi, мало места
    "seller_watch_interval_min": 30,
    "price_checks_per_hour": 20,      # /price и фото: каждая проверка — 1 запрос к Vinted
    "flip_markup_pct": 50,            # «выгодно брать до»: наценка при перепродаже
    "photo_check": "matched",         # off | deals | matched — сравнивать фото с другими объявлениями
    "photo_checks_per_hour": 60,
    # --- склад и свои объявления
    "listing_check_hours": 24,        # раз в N часов читать страницы ваших объявлений (0 — не следить)
    "stock_stale_days": 14,           # напоминать о вещах, которые лежат дольше N дней (0 — не напоминать)
    # --- бюджет запросов
    "requests_per_hour_warn": 300,     # предупреждать, если наблюдения тратят больше запросов в час
    # --- данные о рынке (📊 аналитика)
    "research_sample_per_day": 100,   # сколько новых вещей в день брать в выборку (перепроверять)
    "research_checks_per_hour": 25,   # перепроверок выборки в час (каждая — 1 запрос к Vinted)
    "research_track_finds": True,     # находки обычных наблюдений тоже перепроверять (до 40 в день)
    "research_interval_min": 60,      # 📊-наблюдение опрашивает бренд раз в N мин
    "research_max_per_hour": 100,     # 📊: в базу не больше N новых объявлений бренда в час
    # 📊 набор брендов: выбран 16.12.2026 по живому срезу vinted.de; /research start
    "research_starter": "Stone Island, Dr. Martens, Barbour, Arc'teryx, Carhartt, The North Face, "
                        "Ralph Lauren, Levi's",
    "research_keep_days": 90,         # сколько хранить все объявления 📊-наблюдений (выборка — всегда)
    # --- экономика перепродажи (для вывода «стоит ли»)
    "flip_minutes": 40,               # ваше время на одну вещь: поиск, переписка, фото, упаковка, почта
    "hourly_target": 15,              # сколько хотите зарабатывать в час, €
    "hours_per_week": 5,              # сколько часов в неделю готовы тратить
    "haggle_pct": 5,                  # насколько обычно сбивают цену при продаже, %
    "packaging_cost": 0.5,            # упаковка на одну вещь, €
    # --- обновления с GitHub
    "auto_update": "notify",          # off | notify — сообщить о новой версии | auto — обновиться самому
    "auto_update_hour": 10,           # в котором часу проверять (для auto лучше ночью, например 4)
}


@dataclass
class Env:
    telegram_token: str
    telegram_chat_id: str
    web_host: str
    web_port: int
    data_dir: str
    log_level: str
    proxy: str | None

    @property
    def db_path(self) -> str:
        return os.path.join(self.data_dir, "radar.db")


def load_env(path: str | None = None) -> Env:
    try:
        from dotenv import load_dotenv
        load_dotenv(path or os.path.join(os.getcwd(), ".env"))
    except ImportError:
        pass
    return Env(
        telegram_token=os.getenv("TELEGRAM_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        web_host=os.getenv("WEB_HOST", "0.0.0.0"),
        web_port=int(os.getenv("WEB_PORT", "8000")),
        data_dir=os.path.abspath(os.getenv("DATA_DIR", "./data")),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        proxy=os.getenv("PROXY") or None,
    )


class Settings:
    """Доступ к настройкам в БД с подстановкой значений по умолчанию."""

    def __init__(self, db):
        self.db = db

    def __getitem__(self, key: str):
        return self.db.get_setting(key, DEFAULTS.get(key))

    def get(self, key: str, default=None):
        return self.db.get_setting(key, DEFAULTS.get(key, default))

    def set(self, key: str, value) -> None:
        if key in DEFAULTS and DEFAULTS[key] is not None and value is not None:
            t = type(DEFAULTS[key])
            if t is bool and isinstance(value, str):
                value = value.lower() in ("1", "true", "on", "yes", "да")
            elif t in (int, float) and isinstance(value, str):
                value = t(float(value.replace(",", ".")))
        self.db.set_setting(key, value)

    def all(self) -> dict:
        return {k: self[k] for k in DEFAULTS}
