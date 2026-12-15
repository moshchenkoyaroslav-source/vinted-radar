"""Самопроверка установки (doctor): без сети — Telegram, Ollama и git подменены."""
import asyncio

from vinted_radar import doctor
from vinted_radar.app import App
from vinted_radar.config import Env
from vinted_radar.db import Database

from .test_poller import FakeClient, mk

TOKEN = "123456789:" + "A" * 35


def make_app(tmp_path, token=TOKEN):
    env = Env(telegram_token="", telegram_chat_id="", web_host="127.0.0.1", web_port=8000,
              data_dir=str(tmp_path), log_level="INFO", proxy=None)
    app = App(env, Database(":memory:"))
    app.env.telegram_token = token
    fake = FakeClient()

    async def search_html(w, page=1):
        return [mk(1), mk(2)]

    async def close():
        pass
    fake.search_html, fake.close = search_html, close
    app.client = fake
    return app


def test_storage_detection():
    mounts = "proc /proc proc rw 0 0\n/dev/mmcblk0p2 / ext4 rw,noatime 0 0\n/dev/mmcblk0p1 /boot/firmware vfat rw 0 0"
    assert doctor.root_device(mounts) == "/dev/mmcblk0p2"
    assert doctor.storage_kind("/dev/mmcblk0p2") == "sd"
    assert doctor.storage_kind("/dev/nvme0n1p2") == "nvme"
    assert doctor.storage_kind("/dev/sda2") == "usb"
    assert doctor.storage_kind("overlay") == "other" and doctor.root_device("") is None


def test_doctor_reports_problems_and_hints(tmp_path, monkeypatch):
    app = make_app(tmp_path)

    async def bad_token(token):
        assert token == TOKEN
        return {"ok": False, "status": 401}

    async def no_ollama(url):
        raise OSError("connection refused")

    async def git_fail(root):
        return {"ok": False, "error": "git fetch не удался: fatal: could not read Username for "
                                      "'https://ghp_" + "x" * 36 + "@github.com'"}
    monkeypatch.setattr(doctor, "telegram_me", bad_token)
    monkeypatch.setattr(doctor, "ollama_models", no_ollama)
    monkeypatch.setattr("vinted_radar.ops.check_updates", git_fail)
    monkeypatch.setattr(doctor.os.path, "isdir", lambda p: True)
    app.settings.set("ai_provider", "local")
    checks = asyncio.run(doctor.run_checks(app))
    text, code = doctor.report(checks)
    assert code == 1
    assert "❌ Telegram: Telegram не принял токен (HTTP 401)" in text
    assert "/start " + app.db.secret("pairing_code", 4) in text          # как привязать чат
    assert "✅ Vinted: поиск работает: 2 объявлений" in text
    assert "❌ Модель: нет связи с Ollama" in text
    assert "ключ SSH" in text and "ghp_" not in text and TOKEN not in text  # секреты скрыты
    assert "без пароля" in text


def test_doctor_all_good(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    app.db.pair_chat(1, "me")
    app.db.set_setting("web_password_hash", "x")

    async def good_token(token):
        return {"ok": True, "status": 200, "username": "my_radar_bot"}

    async def models(url):
        return ["gemma3:4b", "qwen3-vl:2b"]

    async def git_ok(root):
        return {"ok": True, "branch": "main", "current": "abc1234", "remote": "abc1234",
                "commits": [], "dirty": False}
    monkeypatch.setattr(doctor, "telegram_me", good_token)
    monkeypatch.setattr(doctor, "ollama_models", models)
    monkeypatch.setattr("vinted_radar.ops.check_updates", git_ok)
    monkeypatch.setattr(doctor.os.path, "isdir", lambda p: True)
    app.settings.set("ai_provider", "local")
    text, code = doctor.report(asyncio.run(doctor.run_checks(app, vinted=False)))
    assert code == 0, text
    assert "✅ Telegram: бот @my_radar_bot" in text and "✅ Чат: привязано: 1" in text
    assert "✅ Модель: Ollama · gemma3:4b · быстрый режим" in text
    assert "последняя версия" in text and "не проверял" in text
    # токен в неверном формате даже не отправляем в Telegram
    app.env.telegram_token = "abc"
    text, _ = doctor.report(asyncio.run(doctor.run_checks(app, vinted=False)))
    assert "не похож на токен" in text
