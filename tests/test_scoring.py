"""Оценка выгодности, маржа и слежка за вещами (M4)."""
import asyncio

from vinted_radar.app import App
from vinted_radar.config import Env, Settings
from vinted_radar.db import Database
from vinted_radar.engine.scoring import Scorer, likes_per_hour
from vinted_radar.engine.watch import Watch

from .test_poller import mk


def scorer_with_market(db, prices, brand="Carhartt", size="L"):
    s = Settings(db)
    s.set("median_min_count", 5)
    for i, p in enumerate(prices):
        it = mk(5000 + i, brand=brand, price=p - 2)      # total_price = p
        it.size = size
        db.upsert_item(it, "html")
    return s, Scorer(db, s)


def test_tiers_and_margin(db):
    s, sc = scorer_with_market(db, [50, 52, 48, 50, 55, 45, 50])
    w = db.save_watch(Watch(query="carhartt"))
    steal = sc.score(mk(1, price=26), w)          # total 28 → −44 %
    assert steal.tier == "steal" and steal.median == 50 and steal.basis == "бренд+размер"
    assert steal.margin == round(50 - 28 - 4.5, 2)  # медиана − цена − доставка по умолчанию
    deal = sc.score(mk(2, price=36), w)           # total 38 → −24 %
    assert deal.tier == "deal"
    fair = sc.score(mk(3, price=47), w)
    assert fair.tier is None and fair.margin is None   # без своей цены перепродажи маржа не считается
    w.resale_price, w.shipping_cost = 80.0, 6.0
    assert sc.score(mk(3, price=47), w).margin == 80 - 49 - 6


def test_too_little_data_gives_no_score(db):
    s, sc = scorer_with_market(db, [50, 60])
    r = sc.score(mk(1, price=10), db.save_watch(Watch(query="x")))
    assert r.median is None and r.tier is None and r.deal_pct is None


def test_likes_per_hour():
    assert likes_per_hour([(0, 1)]) is None
    assert likes_per_hour([(0, 1), (600, 5)]) is None           # меньше 15 минут
    assert likes_per_hour([(0, 2), (3600, 10)]) == 8


class PageClient:
    blocked_until = 0.0

    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    async def item_page(self, url):
        self.calls += 1
        return self.pages.pop(0)


def make_app(tmp_path):
    env = Env("", "", "127.0.0.1", 0, str(tmp_path), "INFO", None)
    app = App(env, Database(":memory:"))
    app.settings.set("quiet_hours", "")
    app.db.pair_chat(42, "me")
    return app


def test_tracked_price_drop_and_sold(tmp_path):
    app = make_app(tmp_path)
    db = app.db
    db.upsert_item(mk(777, price=40), "html")
    db.x("INSERT INTO tracked(item_id, created_at, last_price, last_check) VALUES(777, 0, 40, 0)")
    app.client = PageClient([{"status": "active", "price": 35.0, "favourites": 7},
                             {"status": "sold", "price": 35.0}])
    asyncio.run(app.check_tracked())
    kinds = [r[0] for r in db.q("SELECT kind FROM outbox WHERE chat_id=42")]
    assert any(k.startswith("price_drop") for k in kinds)
    assert db.q1("SELECT last_price FROM tracked")[0] == 35
    assert db.item(777)["favourites"] == 7
    asyncio.run(app.check_tracked())             # не прошло 3 часа — не проверяем
    assert app.client.calls == 1
    db.x("UPDATE tracked SET last_check=0")
    asyncio.run(app.check_tracked())
    assert db.item(777)["status"] == "sold"
    assert "status_sold" in [r[0] for r in db.q("SELECT kind FROM outbox")]
    db.x("UPDATE tracked SET last_check=0")
    asyncio.run(app.check_tracked())             # проданное больше не проверяем
    assert app.client.calls == 2
    db.close()
