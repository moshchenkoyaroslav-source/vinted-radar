"""Наблюдение за продавцом, здоровье Pi, копия базы в Telegram, установка на телефон."""
import asyncio
import gzip
import json
import os
import sqlite3

from aiohttp import web

from tests.conftest import SAMPLE_ROWS, make_catalog_html
from vinted_radar import health
from vinted_radar.engine.watch import Watch
from vinted_radar.vinted.url_parser import parse_vinted_url

from .test_client import make_client
from .test_poller import mk, run, setup


# ------------------------------------------------------------------ продавец
def test_member_url_becomes_seller_watch():
    w, domain = parse_vinted_url("https://www.vinted.de/member/12345678-anna_k?tab=closet")
    assert domain == "vinted.de" and w.seller_id == 12345678 and w.seller_login == "anna_k"
    assert w.name == "👤 anna_k" and w.max_age_hours is None and w.is_searchable()
    assert Watch.from_json(w.to_json()).seller_id == 12345678


def test_seller_items_json_then_html_fallback():
    async def go():
        state = {"wardrobe": 0, "member": 0, "status": 200}

        async def home(request):
            resp = web.Response(text="<html>home</html>", content_type="text/html")
            resp.set_cookie("access_token_web", "tok")
            return resp

        async def wardrobe(request):
            state["wardrobe"] += 1
            state["q"] = dict(request.query)
            if state["status"] != 200:
                return web.Response(status=state["status"], text="{}")
            return web.json_response({"items": [
                {"id": 5, "title": "Old", "price": "5.0", "brand_title": "Nike"},
                {"id": 9, "title": "New", "price": "7.0", "brand_title": "Nike"}]})

        async def member(request):
            state["member"] += 1
            return web.Response(text=make_catalog_html(SAMPLE_ROWS), content_type="text/html")

        app = web.Application()
        app.router.add_get("/", home)
        app.router.add_get("/api/v2/wardrobe/{sid}/items", wardrobe)
        app.router.add_get("/member/{rest}", member)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        c = make_client(base)
        try:
            items = await c.seller_items(42, "anna")
            assert [i.id for i in items] == [9, 5]              # новые сверху
            assert items[0].seller_id == 42 and items[0].seller_login == "anna"
            assert state["q"]["order"] == "newest_first" and c.last_source == "wardrobe"
            state["status"] = 403                               # JSON закрыт — это не блокировка
            c.wardrobe_bad_until = 0
            items = await c.seller_items(42, "anna")
            assert state["member"] == 1 and len(items) == 4 and c.last_source == "member"
            assert c.blocked_until == 0
            await c.seller_items(42, "anna")                    # 6 ч сразу HTML
            assert state["wardrobe"] == 2 and state["member"] == 2
        finally:
            await c.close()
            await runner.cleanup()
    asyncio.run(go())


def test_wardrobe_item_shape():
    """Форма ответа /api/v2/wardrobe/{id}/items (проверено на vinted.de 12.2026)."""
    from vinted_radar.vinted.catalog_api import parse_api_response
    data = {"code": 0, "pagination": {}, "items": [
        {"id": 11, "title": "Converse", "brand": "Converse", "size": "40", "status": "Gut",
         "price": {"amount": "7.5", "currency_code": "EUR"}, "total_item_price": {"amount": "8.58"},
         "favourite_count": 2, "user_id": 42, "path": "/items/11-converse", "is_closed": False,
         "is_reserved": False, "photos": [{"url": "https://images1.vinted.net/t/a/f800/1.jpg", "is_main": False},
                                         {"full_size_url": "https://images1.vinted.net/t/a/full/2.jpg", "is_main": True}]},
        {"id": 12, "title": "Sold", "price": "5", "is_closed": True, "photos": []}]}
    a, b = parse_api_response(data, "https://www.vinted.de")
    assert a.photo.endswith("/2.jpg") and a.price == 7.5 and a.total_price == 8.58
    assert a.size == "40" and a.condition == "Gut" and a.favourites == 2
    assert a.url == "https://www.vinted.de/items/11-converse"
    assert b.extra["status"] == "sold" and "status" not in a.extra


def test_poller_runs_seller_watch(db):
    s, client, sender, notifier, poller, w0 = setup(db)
    calls = []

    async def seller_items(sid, login="", page=1):
        calls.append((sid, login, page))
        return list(client.seller_pages)
    client.seller_items = seller_items
    w = db.save_watch(Watch.for_seller(77, "anna"))
    client.seller_pages = [mk(100, title="Levi's 501", brand="Levi's")]
    res = run(poller.run_watch(db.watch(w.id)))
    assert res.seeded and calls == [(77, "anna", 1)]
    client.seller_pages = [mk(101, title="Arc'teryx Beta", brand="Arc'teryx", price=150),
                           mk(100, title="Levi's 501", brand="Levi's")]
    res = run(poller.run_watch(db.watch(w.id)))
    assert [m.item.id for m in res.matched] == [101]           # любые бренды, без фильтра по тексту


# ------------------------------------------------------------------ здоровье Pi
def test_health_reads_sys_files(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    temp.write_text("83456\n")
    thr = tmp_path / "throttled"
    thr.write_text("50005\n")                                   # просадка сейчас + была
    monkeypatch.setattr(health, "THERMAL", str(temp))
    monkeypatch.setattr(health, "THROTTLED_FILES", (str(thr),))
    db_file = tmp_path / "radar.db"
    db_file.write_bytes(b"x" * 2 * 2**20)
    h = health.system_health(str(tmp_path), str(db_file))
    assert h["temp_c"] == 83.5 and h["undervoltage_now"] and h["undervoltage_ever"]
    assert h["db_mb"] == 2.0 and h["disk_free_mb"] > 0
    keys = [k for k, _ in health.problems(h)]
    assert "temp" in keys and "power" in keys
    assert "84 °C" in health.health_line(h) and "ПИТАНИЯ" in health.health_line(h)
    h2 = dict(h, temp_c=50, undervoltage_now=False, disk_free_mb=300)
    assert [k for k, _ in health.problems(h2)] == ["disk"]


def test_health_alerts_and_status(tmp_path, monkeypatch):
    from vinted_radar.app import App
    from vinted_radar.config import Env
    from vinted_radar.db import Database
    env = Env(telegram_token="", telegram_chat_id="", web_host="127.0.0.1", web_port=0,
              data_dir=str(tmp_path), log_level="INFO", proxy=None)
    app = App(env, Database(":memory:"))
    app.db.pair_chat(1, "me")
    temp = tmp_path / "temp"
    temp.write_text("90000")
    monkeypatch.setattr(health, "THERMAL", str(temp))
    asyncio.run(app.check_health())
    asyncio.run(app.check_health())                             # не чаще раза в 6 ч
    alerts = app.db.q("SELECT payload FROM outbox WHERE kind='system'")
    assert len(alerts) == 1 and "перегрева" in json.loads(alerts[0]["payload"])["text"]
    assert "🌡 90 °C" in app.status_text()
    app.settings.set("health_alerts", False)
    app.db.set_setting("alert_ts_health_temp", 0)
    asyncio.run(app.check_health())
    assert len(app.db.q("SELECT 1 FROM outbox WHERE kind='system'")) == 1


# ------------------------------------------------------------------ копия базы
def test_backup_to_telegram(tmp_path):
    from vinted_radar.app import App
    from vinted_radar.config import Env
    from vinted_radar.db import Database
    env = Env(telegram_token="", telegram_chat_id="", web_host="127.0.0.1", web_port=0,
              data_dir=str(tmp_path), log_level="INFO", proxy=None)
    app = App(env, Database(str(tmp_path / "radar.db")))
    app.db.pair_chat(5, "me")
    app.db.upsert_item(mk(1))
    sent = []

    class FakeTg:
        async def send_document(self, chat, path, caption=""):
            with gzip.open(path) as f:
                data = f.read()
            restored = tmp_path / "restored.db"
            restored.write_bytes(data)
            n = sqlite3.connect(restored).execute("SELECT COUNT(*) FROM items").fetchone()[0]
            sent.append((chat, n, caption))
    assert "не настроен" in asyncio.run(app.send_backup())
    app.telegram = FakeTg()
    assert asyncio.run(app.send_backup()) == "Отправлено"
    assert sent and sent[0][0] == 5 and sent[0][1] == 1 and "Копия базы" in sent[0][2]
    assert not [f for f in os.listdir(tmp_path / "backups") if f.endswith(".gz")]
    # недельный отчёт запускает копию
    app.settings.set("weekly_report_day", -1)
    asyncio.run(app.notifier.weekly_job(force=True))
    assert len(sent) == 2
    app.settings.set("backup_to_telegram", False)
    asyncio.run(app.notifier.weekly_job(force=True))
    assert len(sent) == 2
    app.db.close()


# ------------------------------------------------------------------ веб: продавец и PWA
def test_web_seller_watch_and_manifest(tmp_path):
    from fastapi.testclient import TestClient

    from vinted_radar.app import App
    from vinted_radar.config import Env
    from vinted_radar.db import Database
    from vinted_radar.web.app import create_app
    env = Env(telegram_token="", telegram_chat_id="", web_host="127.0.0.1", web_port=0,
              data_dir=str(tmp_path), log_level="INFO", proxy=None)
    app = App(env, Database(":memory:"))
    web_ = TestClient(create_app(app))
    app.db.upsert_item(mk(10, seller="anna"))
    sid = app.db.item(10)["seller_id"]
    assert "Следить за продавцом" in web_.get("/items/10").text
    r = web_.post("/items/10/watch-seller")
    assert "Слежу за продавцом" in r.text
    ws = [w for w in app.db.watches() if w.seller_id == sid]
    assert len(ws) == 1 and ws[0].interval_min == 30
    web_.post("/items/10/watch-seller")
    assert len([w for w in app.db.watches() if w.seller_id == sid]) == 1
    r = web_.post("/api/watches", json={"seller_id": sid, "seller_login": "anna"})
    assert r.json()["existing"] is True
    r = web_.post("/api/watches", json={"seller_id": 999, "seller_login": "bob"})
    assert r.json()["name"] == "👤 bob"
    form = web_.get(f"/watches/{ws[0].id}/edit").text
    assert 'name="seller_id" value="%d"' % sid in form and "Наблюдение за продавцом" in form
    r = web_.post("/watches/save", data={"id": ws[0].id, "seller_id": sid, "seller_login": "anna",
                                         "name": "Анна", "interval_min": "20", "active": "on",
                                         "deliver": "instant"}, follow_redirects=False)
    assert r.status_code in (200, 303)
    assert app.db.watch(ws[0].id).seller_id == sid and app.db.watch(ws[0].id).name == "Анна"
    # установка на телефон
    page = web_.get("/").text
    assert 'rel="manifest"' in page and "apple-touch-icon" in page and "Raspberry Pi" in page
    m = web_.get("/static/manifest.webmanifest")
    assert m.status_code == 200 and json.loads(m.text)["display"] == "standalone"
    assert web_.get("/static/icon-512.png").status_code == 200
    assert web_.get("/api/health").json()["system"]["db_mb"] == 0.0
