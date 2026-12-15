"""Готовые наблюдения (/presets) и бюджет запросов к Vinted."""
import pytest

from vinted_radar.config import Settings
from vinted_radar.engine.budget import budget_line, plan
from vinted_radar.engine.presets import BY_KEY, PRESETS, existing_preset_watch
from vinted_radar.engine.watch import Watch


def test_presets_are_valid():
    keys = [p.key for p in PRESETS]
    assert len(keys) == len(set(keys)) >= 8
    for p in PRESETS:
        w = p.watch()
        assert w.query and w.brand_names and w.price_to and w.only_deals
        assert w.interval_min == 10 and "kinder" in w.exclude and w.is_searchable()


def test_budget_plan_and_warning(db):
    s = Settings(db)
    assert plan(db, s).total == 0
    db.save_watch(Watch(query="a", interval_min=5))
    db.save_watch(Watch(query="b", interval_min=2))
    off = db.save_watch(Watch(query="c", interval_min=5))
    db.set_watch_active(off.id, False)
    did = db.add_deal("x", 1)
    db.mark_listed(did, 5, "https://www.vinted.de/items/1-x")
    b = plan(db, s)
    assert b.searches == pytest.approx(12 + 30) and b.watches == 2
    assert b.listings == pytest.approx(1 / 24)
    assert b.heavy[0][2] == pytest.approx(30)
    assert "⚠️" not in budget_line(b, 90, 7) and "за последний час: 7" in budget_line(b, 90, 7)
    warn = budget_line(b, 30)
    assert "⚠️" in warn and "самое частое: #2" in warn


def test_requests_last_hour_counter():
    from vinted_radar.vinted.client import VintedClient
    c = VintedClient()
    import time
    c.req_times.extend([time.time() - 7200, time.time() - 10, time.time()])
    assert c.requests_last_hour() == 2


pytest.importorskip("aiogram")
from .test_telegram import feed  # noqa: E402


def test_presets_command(tg):
    app, svc, s = tg
    feed(svc, "/presets")
    assert "Готовые наблюдения" in s.texts()[-1] and "Запросов к Vinted" in s.texts()[-1]
    assert ("➕ Carhartt", "pre:carhartt") in s.buttons()
    feed(svc, cb="pre:carhartt")
    ws = app.db.watches()
    assert len(ws) == 1 and ws[0].query == "carhartt" and ws[0].only_deals
    assert "создано" in s.texts()[-1]
    feed(svc, cb="pre:carhartt")                               # второй раз — не дублирует
    assert len(app.db.watches()) == 1
    assert existing_preset_watch(app.db, BY_KEY["carhartt"]).id == ws[0].id
    feed(svc, "/presets")
    assert "уже есть #1" in s.texts()[-1]
    feed(svc, "/status")
    assert "Запросов к Vinted ≈ 6 в час" in s.texts()[-1]


def test_web_presets_and_budget(tg):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from vinted_radar.web.app import create_app
    app, svc, s = tg
    client = TestClient(create_app(app))
    r = client.get("/watches")
    assert r.status_code == 200 and "Готовые наблюдения" in r.text and "Запросов к Vinted" in r.text
    r = client.post("/watches/preset/levis", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/watches/")
    assert app.db.watches()[0].query == "levis 501"
    client.post("/watches/preset/levis", follow_redirects=False)
    assert len(app.db.watches()) == 1
    assert "уже есть #" in client.get("/watches").text
