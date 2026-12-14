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
