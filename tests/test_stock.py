"""Склад флипа: состояния, сводка, подсказки, команды Telegram и слежение за своими объявлениями."""
import asyncio
import time

import pytest

from vinted_radar.engine.inventory import (advice, parse_listed_args, state, stock_html,
                                           summarize)

DAY = 86400.0


def row(**kw):
    base = {"id": 1, "item_id": None, "title": "Carhartt Jacke", "brand": "Carhartt",
            "bought_price": 30.0, "bought_at": None, "sold_price": None, "sold_at": None,
            "costs": None, "note": None, "listed_price": None, "listed_at": None,
            "listing_url": None, "listing_id": None, "listing_status": None, "likes": None,
            "last_check": None, "reminded_at": None}
    base.update(kw)
    return base


def test_states_and_summary():
    t = 1_000_000_000.0
    rows = [row(id=1, bought_at=t - 20 * DAY),                                            # не выложено
            row(id=2, bought_at=t - 5 * DAY, listed_price=55, listed_at=t - 4 * DAY, costs=5),  # выложено
            row(id=3, bought_at=t - 12 * DAY, sold_price=60, sold_at=t - 2 * DAY),        # продано
            row(id=4, bought_at=t - 70 * DAY, sold_price=20, sold_at=t - 60 * DAY)]       # в минус, давно
    assert [state(r) for r in rows] == ["bought", "listed", "sold", "sold"]
    s = summarize(rows, stale_days=14, t=t)
    assert (s.bought, s.listed, s.sold) == (1, 1, 2)
    assert s.capital == pytest.approx(30 + 35)
    assert s.expected == 55
    assert s.profit == pytest.approx(30 - 10)
    assert s.profit_30d == pytest.approx(30) and s.sold_30d == 1
    assert s.roi == pytest.approx(20 / 60 * 100)
    assert s.avg_days_to_sell == pytest.approx(10)
    assert [r["id"] for r, _ in s.stale] == [1]
    text = stock_html(rows, 14, t=t)
    assert "Заморожено в вещах" in text and "#1" in text and "⚠️" in text and "#3" not in text


def test_parse_listed_args():
    assert parse_listed_args("45 https://www.vinted.de/items/123-jacke?ref=x") == \
        (45.0, "https://www.vinted.de/items/123-jacke")
    assert parse_listed_args("vinted.de/items/9-a 39,50") == (39.5, "https://vinted.de/items/9-a")
    assert parse_listed_args("49") == (49.0, None)
    assert parse_listed_args("") == (None, None)


def test_advice():
    t = 1_000_000_000.0
    # купил давно, не выложил
    tips = advice(row(bought_at=t - 5 * DAY), t=t)
    assert tips and "не выложено" in tips[0]
    # выложено 10 дней, ноль лайков → смена фото и цена со скидкой, не ниже затрат
    r = row(bought_at=t - 12 * DAY, listed_at=t - 10 * DAY, listed_price=60, likes=0)
    tips = advice(r, [(t - 9 * DAY, 0), (t - DAY, 0)], t=t)
    assert any("ни одного лайка" in x and "52" in x for x in tips), tips
    # медиана рынка ниже обычной скидки — предлагаем до медианы, но не ниже затрат
    r = row(bought_at=t - 12 * DAY, listed_at=t - 10 * DAY, listed_price=80, likes=0)
    assert any("≈55,00" in x for x in advice(r, [(t - DAY, 0)], market=55.4, t=t))
    assert any("≈30,00" in x for x in advice(r, [(t - DAY, 0)], market=12, t=t))
    # много лайков, но не купили
    r = row(bought_at=t - 12 * DAY, listed_at=t - 10 * DAY, listed_price=60, likes=8)
    assert any("8 лайков" in x for x in advice(r, [(t - DAY, 8)], t=t))
    # цена выше рынка и ниже затрат
    r = row(bought_at=t - 2 * DAY, listed_at=t - DAY, listed_price=80, likes=1)
    assert any("выше медианы" in x for x in advice(r, market=50, t=t))
    r = row(bought_at=t - 2 * DAY, listed_at=t - DAY, listed_price=25, likes=1)
    assert any("в минус" in x for x in advice(r, t=t))
    # проданное — без подсказок
    assert advice(row(sold_price=50, sold_at=t), t=t) == []


def test_db_flow(db):
    did = db.add_deal("Nike Jacke", 20, "Nike")
    db.mark_listed(did, 45, None)
    d = db.deal(did)
    assert d["listed_price"] == 45 and d["listed_at"] and d["listing_id"] is None
    db.mark_listed(did, None, "https://www.vinted.de/items/555-nike")
    d = db.deal(did)
    assert d["listed_price"] == 45 and d["listing_id"] == 555
    db.mark_sold(did, None)                       # без цены — берём выставленную
    assert db.deal(did)["sold_price"] == 45
    with pytest.raises(KeyError):
        db.mark_listed(999, 1, None)
    assert db.deals(unsold_only=True) == []


# ---------------------------------------------------------------- Telegram и фоновые проверки
pytest.importorskip("aiogram")
from .test_telegram import feed  # noqa: E402


def test_stock_commands(tg):
    from .test_ai import add_item
    app, svc, s = tg
    feed(svc, "/stock")
    assert "Пусто" in s.texts()[-1]
    feed(svc, "/bought 25 Carhartt Detroit Jacke L")
    assert "Записал #1" in s.texts()[-1]
    feed(svc, "/listed 1 59 https://www.vinted.de/items/4242-carhartt")
    assert "выложено за 59" in s.texts()[-1] and "прибыль ≈ 34" in s.texts()[-1]
    d = app.db.deal(1)
    assert d["listing_id"] == 4242 and d["listed_price"] == 59
    feed(svc, "/stock")
    assert "#1" in s.texts()[-1] and "выложено" in s.texts()[-1]
    feed(svc, "/stock 1")
    assert "Carhartt Detroit Jacke L" in s.texts()[-1]
    feed(svc, "/sold 1 55")
    assert "прибыль <b>30" in s.texts()[-1]
    feed(svc, "/sold 77 10")
    assert "Нет записи #77" in s.texts()[-1]
    # кнопка «💸 Купил» под находкой
    add_item(app.db)
    feed(svc, cb="buy:500")
    assert "на складе" in s.texts()[-1]
    assert app.db.q1("SELECT COUNT(*) FROM deals WHERE item_id=500")[0] == 1
    feed(svc, cb="buy:500")                      # повторно — не дублирует
    assert app.db.q1("SELECT COUNT(*) FROM deals WHERE item_id=500")[0] == 1


def test_card_has_bought_button(tg):
    from vinted_radar.vinted.models import Item
    app, svc, s = tg
    kb = svc._item_kb(Item(id=5, title="x", url="https://www.vinted.de/items/5", price=10).finalize(), None)
    assert ("💸 Купил", "buy:5") in [(b.text, b.callback_data) for row_ in kb.inline_keyboard for b in row_]


def test_listing_check_detects_sale(tg):
    app, svc, s = tg
    did = app.db.add_deal("Carhartt Jacke", 25)
    app.db.mark_listed(did, 59, "https://www.vinted.de/items/4242-carhartt")
    app.client.page_info = {"status": "active", "favourites": 3, "price": 55.0}
    asyncio.run(app.check_listings())
    d = app.db.deal(did)
    assert d["likes"] == 3 and d["listed_price"] == 55 and d["last_check"]
    assert app.client.item_pages == ["https://www.vinted.de/items/4242-carhartt"]
    asyncio.run(app.check_listings())            # раньше чем через сутки — не читаем
    assert len(app.client.item_pages) == 1
    app.db.x("UPDATE deals SET last_check=? WHERE id=?", (time.time() - 2 * DAY, did))
    app.client.page_info = {"status": "sold", "favourites": 4, "price": 55.0}
    asyncio.run(app.check_listings())
    d = app.db.deal(did)
    assert d["sold_price"] == 55 and d["sold_at"]
    out = [r["payload"] for r in app.db.q("SELECT payload FROM outbox WHERE kind='text'")]
    assert any("Продано" in p and "прибыль ≈30" in p for p in out), out
    assert len(app.db.listing_likes(did)) == 2
    # проданное больше не проверяем
    app.db.x("UPDATE deals SET last_check=? WHERE id=?", (time.time() - 2 * DAY, did))
    asyncio.run(app.check_listings())
    assert len(app.client.item_pages) == 2


def test_listing_check_off_and_blocked(tg):
    app, svc, s = tg
    did = app.db.add_deal("x", 1)
    app.db.mark_listed(did, 5, "https://www.vinted.de/items/1-x")
    app.settings.set("listing_check_hours", 0)
    asyncio.run(app.check_listings())
    assert app.client.item_pages == []
    app.settings.set("listing_check_hours", 24)
    app.client.blocked_until = time.time() + 600
    asyncio.run(app.check_listings())
    assert app.client.item_pages == []


def test_stock_reminder_once_a_week(tg):
    app, svc, s = tg
    did = app.db.add_deal("Alte Jacke", 30, bought_at=time.time() - 20 * DAY)
    app.db.x("UPDATE deals SET listed_price=60, listed_at=?, likes=0 WHERE id=?",
             (time.time() - 15 * DAY, did))
    fresh = app.db.add_deal("Neue Jacke", 30)
    assert asyncio.run(app.remind_stock(force=True)) == 1
    out = app.db.q("SELECT payload FROM outbox WHERE kind='text'")
    assert "Alte Jacke" in out[-1]["payload"] and "Neue Jacke" not in out[-1]["payload"]
    assert "ни одного лайка" in out[-1]["payload"]
    assert asyncio.run(app.remind_stock(force=True)) == 0          # неделю молчим
    app.settings.set("stock_stale_days", 0)
    app.db.x("UPDATE deals SET reminded_at=NULL")
    assert asyncio.run(app.remind_stock(force=True)) == 0
    assert fresh


def test_web_deals_page(tg):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from vinted_radar.web.app import create_app
    app, svc, s = tg
    app.db.add_deal("Carhartt Jacke", 25, "Carhartt")
    client = TestClient(create_app(app))
    r = client.get("/deals")
    assert r.status_code == 200 and "заморожено в вещах" in r.text
    r = client.post("/deals/save", data={"id": "1", "title": "Carhartt Jacke", "bought_price": "25",
                                         "listed_price": "49", "listing_url":
                                         "https://www.vinted.de/items/9-x?ref=1"},
                    follow_redirects=False)
    assert r.status_code == 303
    d = app.db.deal(1)
    assert d["listed_price"] == 49 and d["listing_id"] == 9 and d["listed_at"]
    assert d["listing_url"] == "https://www.vinted.de/items/9-x"
    assert "🏷 выложено" in client.get("/deals?show=listed").text
    assert "Carhartt Jacke" not in client.get("/deals?show=sold").text
    csv = client.get("/export/deals.csv").text
    assert "Выставлено за" in csv and "https://www.vinted.de/items/9-x" in csv
