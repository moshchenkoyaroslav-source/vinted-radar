import asyncio
import json

from vinted_radar.config import Settings
from vinted_radar.engine.poller import Poller
from vinted_radar.engine.watch import Watch
from vinted_radar.notify.outbox import Notifier
from vinted_radar.vinted.errors import Blocked
from vinted_radar.vinted.models import Item


def mk(iid, title="Carhartt Jacket", brand="Carhartt", price=40.0, likes=0, seller="s1"):
    return Item(id=iid, title=title, brand=brand, size="L", condition="Good", price=price,
                total_price=price + 2, url=f"https://www.vinted.de/items/{iid}",
                favourites=likes, seller_login=seller, seller_id=iid % 7 + 1).finalize()


class FakeClient:
    def __init__(self):
        self.pages = {1: []}
        self.blocked_until = 0.0
        self.last_source = "html"
        self.calls = []
        self.raise_exc = None
        self.item_pages = []
        self.page_info = {}
        self.requests_made = 0
        self.last_ok_at = None
        self.last_error = None

    def requests_last_hour(self):
        return len(self.calls) + len(self.item_pages)

    async def search(self, w, page=1):
        self.calls.append(page)
        if self.raise_exc:
            raise self.raise_exc
        return list(self.pages.get(page, []))

    async def search_html(self, w, page=1):
        return []

    async def item_page(self, url):
        self.item_pages.append(url)
        return dict(self.page_info)

    async def user(self, uid):
        return {"id": uid, "login": f"u{uid}", "feedback_reputation": 0.9, "feedback_count": 3,
                "country_iso_code": "DE"}


class FakeSender:
    def __init__(self):
        self.items, self.texts = [], []

    async def send_item(self, chat, it, payload, silent=False, watch_id=None):
        self.items.append((chat, it.id, payload, silent))
        return len(self.items)

    async def send_text(self, chat, text, silent=False):
        self.texts.append((chat, text))
        return 1


def setup(db, **wkw):
    s = Settings(db)
    s.set("quiet_hours", "")
    client = FakeClient()
    sender = FakeSender()
    notifier = Notifier(db, s, sender)
    poller = Poller(db, client, s, notifier)
    db.pair_chat(100, "me")
    w = db.save_watch(Watch(query="carhartt", brand_names=["Carhartt"], **wkw))
    return s, client, sender, notifier, poller, w


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


def test_seed_then_new(db):
    s, client, sender, notifier, poller, w = setup(db, price_to=50)
    client.pages[1] = [mk(i) for i in range(100, 110)]
    res = run(poller.run_watch(db.watch(w.id)))
    assert res.seeded and not res.matched
    assert db.watch_row(w.id)["seeded"] == 1
    # новые: одна подходит, одна другого бренда, одна дорогая
    client.pages[1] = [mk(200), mk(201, brand="Dickies"), mk(202, price=80)] + client.pages[1]
    res = run(poller.run_watch(db.watch(w.id)))
    assert [m.item.id for m in res.matched] == [200]
    reasons = {it.id: r for it, r in res.rejected}
    assert "другой бренд" in reasons[201] and "цена" in reasons[202]
    run(notifier.flush())
    assert [x[1] for x in sender.items] == [200]
    # повтор не шлёт дважды
    res = run(poller.run_watch(db.watch(w.id)))
    assert res.new == 0
    run(notifier.flush())
    assert len(sender.items) == 1
    assert db.watch_row(w.id)["sent"] == 1


def test_catch_up_page2(db):
    s, client, sender, notifier, poller, w = setup(db)
    client.pages[1] = [mk(i) for i in range(100, 105)]
    run(poller.run_watch(db.watch(w.id)))
    client.pages[1] = [mk(i) for i in range(300, 305)]
    client.pages[2] = [mk(i) for i in range(200, 203)] + [mk(104)]
    client.calls.clear()
    res = run(poller.run_watch(db.watch(w.id)))
    assert client.calls == [1, 2]
    assert len(res.matched) == 8


def test_blocked_sets_error_and_alert(db):
    s, client, sender, notifier, poller, w = setup(db)
    client.raise_exc = Blocked("HTTP 403")
    res = run(poller.run_watch(db.watch(w.id)))
    assert "защита" in res.error
    assert db.watch_row(w.id)["last_error"]
    run(notifier.flush())
    assert sender.texts and "Vinted" in sender.texts[0][1]


def test_dry_run_writes_nothing(db):
    s, client, sender, notifier, poller, w = setup(db)
    client.pages[1] = [mk(i) for i in range(100, 103)]
    res = run(poller.run_watch(db.watch(w.id), dry_run=True, force_seed=False))
    assert len(res.matched) == 3
    assert db.q1("SELECT COUNT(*) FROM watch_items")[0] == 0
    assert db.q1("SELECT COUNT(*) FROM outbox")[0] == 0


def test_seller_lookup(db):
    s, client, sender, notifier, poller, w = setup(db, seller_min_reviews=5)
    client.pages[1] = [mk(100)]
    run(poller.run_watch(db.watch(w.id)))
    client.pages[1] = [mk(101), mk(100)]
    res = run(poller.run_watch(db.watch(w.id)))
    assert not res.matched and "отзывов 3 < 5" in res.rejected[0][1]
    assert db.seller(101 % 7 + 1)["country"] == "DE"


def test_deals_and_median(db):
    s, client, sender, notifier, poller, w = setup(db, only_deals=True)
    s.set("median_min_count", 5)
    client.pages[1] = [mk(i, price=50.0) for i in range(100, 110)]
    run(poller.run_watch(db.watch(w.id)))
    client.pages[1] = [mk(200, price=20.0), mk(201, price=49.0)] + client.pages[1]
    res = run(poller.run_watch(db.watch(w.id)))
    assert [m.item.id for m in res.matched] == [200]
    m = res.matched[0]
    assert m.score.tier == "steal" and m.score.deal_pct > 50
    assert "не выгодно" in res.rejected[0][1]


def test_hot_items(db):
    s, client, sender, notifier, poller, w = setup(db)
    client.pages[1] = [mk(100)]
    run(poller.run_watch(db.watch(w.id)))
    client.pages[1] = [mk(200, likes=0), mk(100)]
    run(poller.run_watch(db.watch(w.id)))
    # имитируем прошедший час
    db.x("UPDATE like_points SET ts = ts - 3600 WHERE item_id=200")
    client.pages[1] = [mk(200, likes=9), mk(100)]
    run(poller.run_watch(db.watch(w.id)))
    kinds = [r["kind"] for r in db.q("SELECT kind FROM outbox")]
    assert "hot" in kinds
    flags = json.loads(db.q1("SELECT flags FROM watch_items WHERE item_id=200")[0])
    assert "hot" in flags


def test_quiet_hours_hold_and_digest(db):
    s, client, sender, notifier, poller, w = setup(db)
    s.set("quiet_hours", "00:00-23:59")
    client.pages[1] = [mk(100)]
    run(poller.run_watch(db.watch(w.id)))
    client.pages[1] = [mk(200), mk(100)]
    run(poller.run_watch(db.watch(w.id)))
    run(notifier.flush())
    assert sender.items == []  # отложено до конца тихих часов
    row = db.q1("SELECT * FROM outbox WHERE item_id=200")
    assert row["send_after"] > 0
    # режим дайджеста
    s.set("quiet_hours", "")
    w2 = db.watch(w.id)
    w2.deliver = "digest"
    db.save_watch(w2)
    client.pages[1] = [mk(300), mk(200), mk(100)]
    run(poller.run_watch(db.watch(w.id)))
    n = run(notifier.digest_job(force=True))
    assert n == 1 and "Дайджест" in sender.texts[-1][1]


def test_same_item_in_two_watches_sends_one_card(db):
    s, client, sender, notifier, poller, w = setup(db, name="Carhartt")
    w2 = db.save_watch(Watch(name="Куртки", query="jacket", deliver="digest"))
    asyncio.run(poller.run_watch(w))                       # тихие первые проходы
    asyncio.run(poller.run_watch(w2))
    client.pages[1] = [mk(300, price=25)]
    asyncio.run(poller.run_watch(db.watch(w2.id)))         # сначала дайджест…
    asyncio.run(poller.run_watch(db.watch(w.id)))          # …потом «сразу»
    rows = db.q("SELECT * FROM outbox WHERE item_id=300")
    assert len(rows) == 1
    assert json.loads(rows[0]["payload"])["watch_name"] == "Куртки + Carhartt"
    assert rows[0]["status"] == "pending"                  # «сразу» важнее дайджеста
    asyncio.run(notifier.flush())
    assert [i[1] for i in sender.items] == [300]
    asyncio.run(poller.run_watch(db.watch(w.id)))          # повторный проход ничего не шлёт
    assert db.q1("SELECT COUNT(*) FROM outbox WHERE item_id=300")[0] == 1
