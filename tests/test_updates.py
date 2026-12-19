"""Обновления с GitHub: автопроверка, обновление из веба, откат неудачной версии."""
import asyncio
import json
import os
import shutil
import subprocess

import pytest

from vinted_radar import ops
from vinted_radar.ops import apply_update, confirm_update, mark_pending, take_rollback_note

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
need_git = pytest.mark.skipif(not shutil.which("git") or not shutil.which("bash"),
                              reason="нужны git и bash")


def git(*a, cwd):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e",
                                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e")).stdout.strip()


@pytest.fixture
def repos(tmp_path):
    """remote (как GitHub), dev (где пишут код) и pi (копия на Raspberry Pi)."""
    remote, dev, pi = tmp_path / "remote.git", tmp_path / "dev", tmp_path / "pi"
    git("init", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    git("clone", str(remote), str(dev), cwd=tmp_path)
    (dev / "requirements.txt").write_text("")
    (dev / "a.txt").write_text("1")
    (dev / "deploy").mkdir()
    shutil.copy(os.path.join(ROOT, "deploy", "guard.sh"), dev / "deploy" / "guard.sh")
    (dev / ".gitignore").write_text("data/\n.venv/\n")
    git("add", ".", cwd=dev)
    git("commit", "-m", "first", cwd=dev)
    git("push", "origin", "HEAD:main", cwd=dev)
    git("clone", str(remote), str(pi), cwd=tmp_path)
    return remote, dev, pi


def push_change(dev, text="2", msg="Новая функция"):
    (dev / "a.txt").write_text(text)
    git("commit", "-am", msg, cwd=dev)
    git("push", "origin", "HEAD:main", cwd=dev)


# ------------------------------------------------------------------ пометки
def test_pending_confirm_and_rollback_notes(tmp_path):
    d = str(tmp_path / "data")
    assert confirm_update(d) is None and take_rollback_note(d) is None
    mark_pending(d, "a" * 40, "bbbbbbb")
    (tmp_path / "data" / "update_attempts").write_text("2")
    info = confirm_update(d)
    assert info["from"] == "a" * 40 and info["to"] == "bbbbbbb"
    assert not os.listdir(d)                              # обе пометки сняты
    (tmp_path / "data" / "update_rolled_back.json").write_text('{"from": "abc1234", "to": "x"}')
    assert take_rollback_note(d)["from"] == "abc1234"
    assert take_rollback_note(d) is None


@need_git
def test_apply_update_marks_pending(repos, tmp_path):
    _, dev, pi = repos
    old = git("rev-parse", "HEAD", cwd=pi)
    push_change(dev)
    data = tmp_path / "pidata"
    res = asyncio.run(apply_update(str(pi), data_dir=str(data)))
    assert res["ok"]
    pending = json.loads((data / "update_pending.json").read_text())
    assert pending["from"] == old and pending["to"] == res["version"]
    # обновлять нечего — пометка не появляется заново
    confirm_update(str(data))
    assert asyncio.run(apply_update(str(pi), data_dir=str(data)))["ok"]
    assert not (data / "update_pending.json").exists()


@need_git
def test_guard_rolls_back_after_three_failed_starts(repos):
    _, dev, pi = repos
    old = git("rev-parse", "HEAD", cwd=pi)
    push_change(dev, "сломано", "Сломанная версия")
    data = pi / "data"
    assert asyncio.run(apply_update(str(pi), data_dir=str(data)))["ok"]
    assert (pi / "a.txt").read_text() == "сломано"
    guard = ["bash", str(pi / "deploy" / "guard.sh")]
    for n in (1, 2, 3):                                   # systemd перезапускает упавшую версию
        assert subprocess.run(guard, capture_output=True).returncode == 0
        assert (data / "update_attempts").read_text().strip() == str(n)
        assert (pi / "a.txt").read_text() == "сломано"
    r = subprocess.run(guard, capture_output=True, text=True)   # 4-й запуск — откат
    assert r.returncode == 0
    assert git("rev-parse", "HEAD", cwd=pi) == old
    assert (pi / "a.txt").read_text() == "1"
    assert not (data / "update_pending.json").exists() and not (data / "update_attempts").exists()
    note = take_rollback_note(str(data))
    assert note["from"] == old


@need_git
def test_guard_does_nothing_without_pending(repos):
    _, _, pi = repos
    r = subprocess.run(["bash", str(pi / "deploy" / "guard.sh")], capture_output=True)
    assert r.returncode == 0 and not (pi / "data").exists()


def test_service_runs_guard_before_start():
    unit = open(os.path.join(ROOT, "deploy", "vinted-radar.service"), encoding="utf-8").read()
    assert "ExecStartPre=-/bin/bash __DIR__/deploy/guard.sh" in unit


# ------------------------------------------------------------------ автопроверка в приложении
@pytest.fixture
def app(tmp_path):
    from vinted_radar.app import App
    from vinted_radar.config import Env
    from vinted_radar.db import Database
    env = Env(telegram_token="", telegram_chat_id="", web_host="127.0.0.1", web_port=0,
              data_dir=str(tmp_path), log_level="INFO", proxy=None)
    a = App(env, Database(":memory:"))
    a.db.pair_chat(1, "я")
    yield a
    a.db.close()


def texts(app):
    return [json.loads(r["payload"])["text"] for r in app.db.q("SELECT payload FROM outbox")]


INFO = {"ok": True, "branch": "main", "current": "aaa1111", "remote": "bbb2222",
        "commits": ["bbb2222 Новая функция", "ccc3333 Исправление"], "dirty": False}


def test_auto_update_notify_once_per_version(app, monkeypatch):
    async def check():
        return dict(INFO)
    monkeypatch.setattr(ops, "check_updates", check)
    assert asyncio.run(app.check_auto_update()) in ("not now", "done", "notified")  # зависит от часа
    app.db.set_setting("update_checked_day", None)
    app.db.set_setting("update_notified", None)
    app.db.x("DELETE FROM outbox")
    assert asyncio.run(app.check_auto_update(force=True)) == "notified"
    assert "Новая функция" in texts(app)[0] and "/update" in texts(app)[0]
    assert asyncio.run(app.check_auto_update(force=True)) == "already notified"
    assert len(texts(app)) == 1


def test_auto_update_off_and_hour(app, monkeypatch):
    called = []

    async def check():
        called.append(1)
        return dict(INFO)
    monkeypatch.setattr(ops, "check_updates", check)
    app.settings.set("auto_update", "off")
    assert asyncio.run(app.check_auto_update(force=True)) == "off"
    app.settings.set("auto_update", "notify")
    from datetime import datetime

    from vinted_radar.notify.schedule import tz
    hour = datetime.now(tz(app.settings["timezone"])).hour
    if hour < 23:                                   # час ещё не наступил — не проверяю
        app.settings.set("auto_update_hour", hour + 1)
        assert asyncio.run(app.check_auto_update()) == "not now"
    app.settings.set("auto_update_hour", hour)
    assert asyncio.run(app.check_auto_update()) == "notified"
    assert asyncio.run(app.check_auto_update()) == "done"           # раз в день
    assert called == [1]


def test_auto_update_auto_applies_and_restarts(app, monkeypatch):
    async def check():
        return dict(INFO)
    applied = []

    async def apply(root=ops.ROOT, data_dir=None):
        applied.append(data_dir)
        return {"ok": True, "log": "", "version": "bbb2222"}
    monkeypatch.setattr(ops, "check_updates", check)
    monkeypatch.setattr(ops, "apply_update", apply)
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    restarts = []
    app.request_restart = lambda delay=2.0: restarts.append(delay)
    app.settings.set("auto_update", "auto")
    assert asyncio.run(app.check_auto_update(force=True)) == "updated"
    assert applied == [app.env.data_dir] and restarts
    assert "Автообновление" in texts(app)[0]


def test_auto_update_reports_errors(app, monkeypatch):
    async def check():
        return {"ok": False, "error": "git fetch не удался: Permission denied (publickey)"}
    monkeypatch.setattr(ops, "check_updates", check)
    assert asyncio.run(app.check_auto_update(force=True)) == "error"
    assert "publickey" in texts(app)[0]


def test_rollback_reported_on_start(app, tmp_path):
    (tmp_path / "update_rolled_back.json").write_text('{"from": "abc1234def", "to": "fff9999"}')
    asyncio.run(app.report_rollback())
    t = texts(app)[0]
    assert "fff9999" in t and "abc1234" in t and "не запустилась" in t
    asyncio.run(app.report_rollback())
    assert len(texts(app)) == 1                           # только один раз


async def _no_sleep(*_a, **_k):
    return None


# ------------------------------------------------------------------ обновление из веб-интерфейса
def test_web_update_check_and_apply(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from vinted_radar.web.app import create_app

    from .test_web import WebFakeClient
    from vinted_radar.app import App
    from vinted_radar.config import Env
    from vinted_radar.db import Database
    env = Env(telegram_token="", telegram_chat_id="", web_host="127.0.0.1", web_port=0,
              data_dir="/nonexistent-radar", log_level="INFO", proxy=None)
    a = App(env, Database(":memory:"))
    a.client = WebFakeClient()

    async def check():
        return dict(INFO)

    async def apply(root=ops.ROOT, data_dir=None):
        return {"ok": True, "log": "$ git pull --ff-only\nok", "version": "bbb2222"}
    monkeypatch.setattr(ops, "check_updates", check)
    monkeypatch.setattr(ops, "apply_update", apply)
    restarts = []
    a.request_restart = lambda delay=2.0: restarts.append(delay)
    web = TestClient(create_app(a))
    page = web.get("/settings").text
    assert "Проверить обновления" in page and "сообщать о новой версии" in page
    r = web.post("/settings/update/check").text
    assert "Доступно обновлений: 2" in r and "Новая функция" in r and "/settings/update/apply" in r
    r = web.post("/settings/update/apply").text
    assert "Обновлено до bbb2222" in r and restarts == [3.0]

    async def bad():
        return {"ok": False, "error": "это не Git-копия"}
    monkeypatch.setattr(ops, "check_updates", bad)
    assert "не Git-копия" in web.post("/settings/update/check").text
    a.db.close()
