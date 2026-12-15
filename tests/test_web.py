"""Веб-интерфейс и REST API: рендер всех страниц и основные сценарии."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from vinted_radar.app import App  # noqa: E402
from vinted_radar.config import Env  # noqa: E402
from vinted_radar.db import Database  # noqa: E402
from vinted_radar.engine.watch import Watch  # noqa: E402
from vinted_radar.web.app import create_app  # noqa: E402

from .test_poller import FakeClient, mk  # noqa: E402


class WebFakeClient(FakeClient):
    requests_made = 0
    last_error = None
    last_ok_at = 0.0
    min_gap = 3.0
    source = "auto"

    async def brands(self, q):
        return [{"id": 362, "title": "Carhartt", "item_count": 1000}]


@pytest.fixture
def ctx(tmp_path):
    env = Env(telegram_token="", telegram_chat_id="", web_host="127.0.0.1", web_port=0,
              data_dir=str(tmp_path), log_level="INFO", proxy=None)
    app = App(env, Database(":memory:"))
    fake = WebFakeClient()
    fake.pages = {1: [mk(1003, price=20), mk(1002, title="Carhartt Kids", price=15), mk(1001)]}
    app.client = fake
    app.poller.client = fake
    app.ai.vinted = fake
    app.prices.client = fake
    app.settings.set("quiet_hours", "")
    yield app
    app.db.close()


@pytest.fixture
def web(ctx):
    return TestClient(create_app(ctx))


def seed(ctx):
    w = ctx.db.save_watch(Watch(name="Carhartt", query="carhartt", exclude=["kids"], price_to=50))
    import asyncio
    asyncio.run(ctx.poller.run_watch(w))           # тихий первый проход
    ctx.client.pages[1].insert(0, mk(1004, price=19, likes=3))
    ctx.client.pages[1].insert(0, mk(1005, title="Carhartt Kids Jacke"))
    asyncio.run(ctx.poller.run_watch(ctx.db.watch(w.id)))
    return w


PAGES = ["/", "/feed", "/feed?state=rejected", "/feed?tier=deal", "/watches", "/watches/new",
         "/tracked", "/blocklist", "/deals", "/stats", "/stats?days=30", "/logs", "/settings",
         "/login"]


@pytest.mark.parametrize("path", PAGES)
def test_pages_render_empty(web, path):
    r = web.get(path)
    assert r.status_code == 200, r.text[:500]
    assert "<html" in r.text


def test_pages_render_with_data(ctx, web):
    w = seed(ctx)
    for path in PAGES + [f"/watches/{w.id}/edit", "/items/1004", f"/feed?watch={w.id}",
                         "/feed?q=jacket"]:
        r = web.get(path)
        assert r.status_code == 200, (path, r.text[:800])
    r = web.get("/feed")
    assert "1004" in r.text
    r = web.get("/feed?state=rejected")
    assert "kids" in r.text.lower()
    assert web.get("/items/999").status_code == 200   # «не найдено»


def test_feed_partial_for_htmx(ctx, web):
    seed(ctx)
    r = web.get("/feed?page_no=1", headers={"HX-Request": "true", "HX-Target": "feed-grid"})
    assert r.status_code == 200
    assert "<html" not in r.text


def test_watch_form_save_edit_delete(ctx, web):
    r = web.post("/watches/save", data={"name": "Levi's", "query": "levis 501", "price_to": "35",
                                         "size_labels": "W32, W33", "status_ids": ["2", "3"],
                                         "interval_min": "7", "deliver": "silent", "active": "on",
                                         "exclude": "kids, damen"}, follow_redirects=False)
    assert r.status_code == 303
    w = ctx.db.watches()[0]
    assert (w.query, w.price_to, w.size_labels, w.status_ids) == ("levis 501", 35.0, ["W32", "W33"], [2, 3])
    assert w.deliver == "silent" and w.interval_min == 7 and w.exclude == ["kids", "damen"]
    r = web.post("/watches/save", data={"id": str(w.id), "name": "Levi's", "query": "levis 501",
                                         "price_to": "30", "interval_min": "5", "deliver": "instant"},
                 follow_redirects=False)
    assert r.status_code == 303
    w2 = ctx.db.watch(w.id)
    assert w2.price_to == 30 and not ctx.db.watch_row(w.id)["active"]
    for action in ("toggle", "mode", "duplicate", "reseed"):
        assert web.post(f"/watches/{w.id}/{action}", data={"deliver": "digest"},
                        follow_redirects=False).status_code in (200, 303)
    assert len(ctx.db.watches()) == 2
    web.post(f"/watches/{w.id}/delete")
    assert ctx.db.watch(w.id) is None


def test_watch_from_url_prefills_form(web):
    r = web.get("/watches/new", params={"url": "https://www.vinted.de/catalog?search_text=carhartt"
                                               "&brand_ids[]=362&price_to=40&order=newest_first"})
    assert r.status_code == 200
    assert 'value="carhartt"' in r.text and "362" in r.text


def test_preview_and_run(ctx, web):
    r = web.post("/watches/preview", data={"query": "carhartt", "exclude": "kids"})
    assert r.status_code == 200
    assert "подошло бы 2" in r.text and "kids" in r.text.lower()
    r = web.post("/watches/preview", data={"name": "x"})
    assert "Нужен текст поиска" in r.text
    assert ctx.db.watches() == []      # предпросмотр ничего не сохраняет
    w = ctx.db.save_watch(Watch(query="carhartt"))
    r = web.post(f"/watches/{w.id}/run", follow_redirects=False)
    assert r.status_code in (200, 303)
    assert ctx.db.watch_row(w.id)["next_run_at"] == 0 and ctx.poller.wake.is_set()


def test_item_actions(ctx, web):
    seed(ctx)
    for action in ("track", "hide", "bought", "block-seller"):
        r = web.post(f"/items/1004/{action}")
        assert r.status_code == 200, action
    assert ctx.db.q1("SELECT COUNT(*) FROM tracked")[0] == 1
    assert 1004 in ctx.db.hidden_ids()
    assert ctx.db.q1("SELECT COUNT(*) FROM deals")[0] == 1
    assert "s1" in ctx.db.blocklist().sellers
    web.post("/items/1004/untrack")
    assert ctx.db.q1("SELECT COUNT(*) FROM tracked")[0] == 0


def test_blocklist_and_deals_forms(ctx, web):
    web.post("/blocklist/add", data={"kind": "word", "value": "replica, fake", "note": ""})
    assert set(ctx.db.blocklist().words) >= {"replica", "fake"}
    bid = ctx.db.q1("SELECT id FROM blocklist")[0]
    web.post(f"/blocklist/{bid}/delete")
    web.post("/deals/save", data={"title": "Carhartt Detroit", "brand": "Carhartt",
                                  "bought_price": "40", "bought_at": "2026-12-01",
                                  "sold_price": "85,50", "sold_at": "2026-12-10", "costs": "5"})
    r = web.get("/deals")
    assert "40,50" in r.text or "40.50" in r.text   # прибыль 85.5 − 45
    did = ctx.db.q1("SELECT id FROM deals")[0]
    web.post("/deals/save", data={"id": str(did), "title": "Carhartt Detroit", "bought_price": "40",
                                  "sold_price": ""})
    assert ctx.db.q1("SELECT sold_price FROM deals")[0] is None
    web.post(f"/deals/{did}/delete")
    assert ctx.db.q1("SELECT COUNT(*) FROM deals")[0] == 0


def test_settings_save_export_import(ctx, web):
    r = web.post("/settings/save", data={"deal_pct": "25", "quiet_hours": "23-07", "min_gap_s": "4",
                                         "domain": "vinted.de"}, follow_redirects=False)
    assert r.status_code == 303
    assert ctx.settings["deal_pct"] == 25 and ctx.client.min_gap == 4.0
    assert ctx.settings["show_photo"] is False          # чекбокс не отмечен
    ctx.db.save_watch(Watch(name="A", query="nike"))
    ctx.db.block("seller", "bad_guy")
    y = web.get("/settings/export")
    assert y.status_code == 200 and "nike" in y.text
    ctx.db.delete_watch(ctx.db.watches()[0].id)
    r = web.post("/settings/import", files={"file": ("r.yaml", y.content)},
                 data={"with_settings": "on"}, follow_redirects=False)
    assert r.status_code == 303
    assert [w.query for w in ctx.db.watches()] == ["nike"]
    b = web.get("/settings/backup")
    assert b.status_code == 200 and b.content[:15] == b"SQLite format 3"
    web.post("/settings/pause")
    assert ctx.settings["paused"] is True


def test_password_protects_ui(ctx, web):
    web.post("/settings/password", data={"password": "geheim"})
    fresh = TestClient(create_app(ctx))
    r = fresh.get("/watches", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert fresh.get("/api/health").status_code == 200
    assert fresh.get("/api/watches").status_code == 401
    r = fresh.post("/login", data={"password": "nope", "next": "/"}, follow_redirects=False)
    assert r.status_code == 401 and "Неверный" in r.text
    r = fresh.post("/login", data={"password": "geheim", "next": "//evil.example"},
                   follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert fresh.get("/watches").status_code == 200
    token = ctx.db.secret("api_token", 24)
    other = TestClient(create_app(ctx))
    assert other.get("/api/watches", headers={"X-Radar-Token": token}).status_code == 200
    assert other.get("/api/watches", params={"token": token}).status_code == 200


def test_api_for_extension(ctx, web):
    assert web.get("/api/health").json()["ok"] is True
    r = web.post("/api/watches", json={"url": "https://www.vinted.de/catalog?search_text=stone%20island"
                                              "&price_to=80", "interval_min": 6})
    assert r.status_code == 200, r.text
    wid = r.json()["id"]
    w = ctx.db.watch(wid)
    assert w.query == "stone island" and w.price_to == 80 and w.interval_min == 6
    assert web.post("/api/watches", json={"url": "https://example.com/x"}).status_code == 400
    assert web.patch(f"/api/watches/{wid}", json={"price_to": 60, "active": False}).json()["ok"]
    assert ctx.db.watch(wid).price_to == 60 and not ctx.db.watch_row(wid)["active"]
    lst = web.get("/api/watches").json()
    assert lst[0]["id"] == wid and lst[0]["active"] is False
    p = web.post("/api/parse-url", json={"url": "https://www.vinted.de/brand/362-carhartt"}).json()
    assert p["watch"]["brand_ids"] == [362]
    assert web.get("/api/brands", params={"q": "carh"}).json()[0]["id"] == 362
    assert web.get("/api/brands", params={"q": "c"}).json() == []
    assert web.delete(f"/api/watches/{wid}").json()["ok"] and ctx.db.watch(wid) is None


def test_api_score_track_block_hide(ctx, web):
    seed(ctx)
    ctx.settings.set("median_min_count", 2)
    for i in range(10):
        ctx.db.upsert_item(mk(2000 + i, price=60), "html")
    r = web.post("/api/score", json={"items": [{"id": 1004}, {"id": 777, "brand": "Carhartt",
                                                                "size": "L", "price": 20},
                                               {"id": "bad"}]}).json()
    assert r["1004"]["known"] is True
    assert r["777"]["known"] is False and r["777"]["tier"] == "steal"
    assert "bad" not in r
    web.post("/api/track", json={"id": 888, "title": "Ext item", "price": 12.5})
    assert ctx.db.item(888)["title"] == "Ext item"
    assert web.post("/api/score", json={"items": [{"id": 888}]}).json()["888"]["tracked"] is True
    assert web.post("/api/block", json={"kind": "seller", "value": "Spammer"}).json()["ok"]
    assert web.post("/api/block", json={"kind": "nope", "value": "x"}).status_code == 400
    feed = web.get("/api/feed").json()
    assert 1004 in {x["id"] for x in feed}
    web.post("/api/hide", json={"id": 1004})
    assert web.post("/api/score", json={"items": [{"id": 1004}]}).json()["1004"]["hidden"] is True
    assert 1004 not in {x["id"] for x in web.get("/api/feed").json()}
    st = web.get("/api/status").json()
    assert st["today"]["matched"] >= 1


def test_cors_for_extension(web):
    r = web.options("/api/health", headers={"Origin": "chrome-extension://abcdef",
                                            "Access-Control-Request-Method": "GET"})
    assert r.headers.get("access-control-allow-origin") == "chrome-extension://abcdef"


def test_pause_api(ctx, web):
    assert web.post("/api/pause").json()["paused"] is True
    assert web.post("/api/pause", json={"paused": False}).json()["paused"] is False
    assert ctx.settings["paused"] is False


def test_extension_zip_is_preconfigured(ctx, web):
    import io
    import json
    import zipfile
    r = web.get("/extension.zip")
    assert r.status_code == 200
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = z.namelist()
    assert "vinted-radar-extension/manifest.json" in names
    d = json.loads(z.read("vinted-radar-extension/defaults.json"))
    assert d["botUrl"] == "http://testserver" and d["token"] == ctx.db.secret("api_token", 24)


def test_item_refresh_shows_description_photos_and_risk(ctx, web):
    seed(ctx)
    ctx.client.page_info = {"description": "Top! Zahlung nur per Überweisung bitte",
                            "photos": ["https://images1.vinted.net/t/a/f800/1.jpeg",
                                       "https://images1.vinted.net/t/a/f800/2.jpeg"],
                            "views": 12, "favourites": 3, "status": "reserved"}
    r = web.post("/items/1004/refresh")
    assert r.status_code == 200 and r.headers.get("HX-Refresh") == "true"
    page = web.get("/items/1004").text
    assert "Überweisung" in page and "Осторожно" in page and "f800/2.jpeg" in page
    assert ctx.db.item(1004)["status"] == "reserved"
    assert "⏳ зарезервировано" in web.get("/feed").text


def test_ai_on_item_page_and_api(ctx, web, monkeypatch):
    from .test_ai import FakeAnthropic
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    seed(ctx)
    r = web.get("/items/1004")                  # по умолчанию модели нет — блока AI нет
    assert r.status_code == 200 and "AI-оценка" not in r.text
    assert web.post("/api/score", json={"items": [{"id": 1004}]}).json()["1004"]["ai"] is False
    ctx.settings.set("ai_provider", "claude")
    r = web.get("/items/1004")
    assert r.status_code == 200 and "AI-оценка не настроена" in r.text
    assert web.post("/items/1004/ai").status_code == 200
    assert "не настроен" in web.post("/api/ai", json={"id": 1004}).json()["error"]
    fake = FakeAnthropic()
    ctx.ai._factory = lambda: fake
    r = web.post("/items/1004/ai")
    assert "✅ брать" in r.text and "Hallo!" in r.text and "Оценить заново" in r.text
    r = web.get("/items/1004")
    assert "✅ брать" in r.text and "Копировать" in r.text
    # расширение: вещи ещё нет в базе — добавится и оценится
    r = web.post("/api/ai", json={"id": 777, "title": "Stone Island Jacke", "brand": "Stone Island",
                                  "url": "https://www.vinted.de/items/777", "price": 120})
    d = r.json()
    assert d["ok"] and d["verdict"]["verdict"] == "buy" and d["spent_today"] > 0
    assert ctx.db.item(777)["source"] == "extension"
    assert len(fake.calls) == 2
    assert web.get("/api/health").json()["ai"] is True
    assert web.post("/api/score", json={"items": [{"id": 1004}]}).json()["1004"]["ai"] is True


def test_listing_without_model_on_item_page(ctx, web):
    seed(ctx)
    r = web.get("/items/1004")
    assert "📝 Объявление для перепродажи" in r.text and "без модели" in r.text
    r = web.post("/items/1004/listing")
    assert r.status_code == 200
    assert "Carhartt Jacket Gr. L" in r.text and "Größe: L" in r.text and "Написать заново" in r.text
    assert web.post("/items/99999/listing").status_code == 200       # нет вещи — сообщение, не 500
    assert "нет в базе" in web.post("/items/99999/listing").text
