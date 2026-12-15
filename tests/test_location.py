"""Где продавец: страна и город из профиля, общий фильтр стран, отпуск, давно не заходил,
подписи в карточке."""
from datetime import datetime, timedelta, timezone

from vinted_radar.db import _ts, apply_seller
from vinted_radar.engine.filters import effective_countries, evaluate, parse_countries
from vinted_radar.engine.watch import Watch
from vinted_radar.notify.formatter import home_country, item_caption, seller_place
from vinted_radar.util import now

from .test_poller import mk, run, setup

# поля как в ответе /api/v2/users/{id} (проверено на vinted.de, 12.2026)
PROFILE = {"login": "anna", "feedback_reputation": 0.94, "feedback_count": 43, "business": False,
           "item_count": 12, "country_iso_code": "IT", "country_code": "IT",
           "country_title": "Italien", "city": "Velletri", "city_id": 173241,
           "expose_location": True, "is_on_holiday": False}


def profile(uid, **kw):
    last = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    return {**PROFILE, "id": uid, "login": f"u{uid}", "last_loged_on_ts": last, **kw}


def test_save_seller_city_holiday_last_login(db):
    db.save_seller(profile(5))
    s = db.seller(5)
    assert s["country"] == "IT" and s["city"] == "Velletri" and not s["holiday"]
    assert abs(now() - s["last_login"] - 3 * 3600) < 60
    it = mk(100)
    apply_seller(it, s)
    assert it.extra["seller_country"] == "IT" and it.extra["seller_city"] == "Velletri"
    assert it.extra["seller_known"] and it.seller_rating == 4.7
    db.save_seller(profile(6, expose_location=False, is_on_holiday=True))
    assert db.seller(6)["city"] is None and db.seller(6)["holiday"] == 1   # город скрыт продавцом
    assert _ts("2026-12-15T10:00:00+01:00") == datetime(2026, 12, 15, 9, tzinfo=timezone.utc).timestamp()
    assert _ts(1_700_000_000_000) == 1_700_000_000 and _ts("вчера") is None and _ts(None) is None


def test_country_rules():
    assert parse_countries("de, at;nl") == ["DE", "AT", "NL"] and parse_countries("") == []
    w = Watch(query="carhartt").normalize()
    assert effective_countries(w, ["DE"]) == ["DE"]
    assert effective_countries(Watch(query="x", seller_countries=["at"]).normalize(), ["DE"]) == ["AT"]
    assert effective_countries(Watch(query="x", seller_countries=["*"]).normalize(), ["DE"]) == []
    assert effective_countries(Watch(seller_id=7).normalize(), ["DE"]) == []   # любимый продавец
    it = mk(100)
    v = evaluate(it, w, countries=["DE"])
    assert v.ok and v.needs_seller                          # страна неизвестна — спросим профиль
    it.extra.update(seller_country="IT", seller_known=True)
    v = evaluate(it, w, countries=["DE"])
    assert not v.ok and "другой страны (IT)" in v.reasons[0]
    it.extra["seller_country"] = "DE"
    assert evaluate(it, w, countries=["DE"]).ok
    it.extra["seller_holiday"] = True
    assert "отпуска" in evaluate(it, w, countries=["DE"], skip_holiday=True).reasons[0]
    assert evaluate(it, w, countries=["DE"]).ok             # правило выключено
    del it.extra["seller_holiday"]
    it.extra["seller_last_login"] = now() - 20 * 86400
    v = evaluate(it, w, max_offline_days=14)
    assert not v.ok and "не заходил 20 дн." in v.reasons[0]
    assert evaluate(it, w, max_offline_days=30).ok


class ProfileClient:
    """Профили продавцов по id: mk(iid) → seller_id = iid % 7 + 1."""

    def __init__(self, client, profiles):
        self.client, self.profiles, self.asked = client, profiles, []

    async def user(self, uid):
        self.asked.append(uid)
        return profile(uid, **self.profiles.get(uid, {}))


def test_poller_only_german_sellers(db):
    s, client, sender, notifier, poller, w = setup(db)
    s.set("seller_countries", "DE")
    pc = ProfileClient(client, {101 % 7 + 1: {"country_iso_code": "DE", "city": "Berlin"},
                                102 % 7 + 1: {"country_iso_code": "IT"},
                                103 % 7 + 1: {"country_iso_code": "DE", "is_on_holiday": True}})
    client.user = pc.user
    client.pages[1] = [mk(100)]
    run(poller.run_watch(db.watch(w.id)))                   # тихий первый проход — без запросов
    assert pc.asked == []
    client.pages[1] = [mk(103), mk(102), mk(101), mk(100)]
    res = run(poller.run_watch(db.watch(w.id)))
    assert [m.item.id for m in res.matched] == [101]
    reasons = {it.id: r for it, r in res.rejected}
    assert "другой страны (IT)" in reasons[102] and "отпуска" in reasons[103]
    assert sorted(pc.asked) == sorted({101 % 7 + 1, 102 % 7 + 1, 103 % 7 + 1})
    run(notifier.flush())
    payload = sender.items[0][2]
    assert sender.items[0][1] == 101
    # профиль запоминается на неделю: новая вещь того же продавца — без запроса
    pc.asked.clear()
    client.pages[1] = [mk(108, title="Carhartt Hoodie", price=30)] + client.pages[1]  # тот же продавец
    res = run(poller.run_watch(db.watch(w.id)))
    assert [m.item.id for m in res.matched] == [108] and pc.asked == []
    assert payload["watch_name"]


def test_unverified_seller_waits_instead_of_sending(db):
    """Лимит запросов кончился — находка ждёт проверки продавца, а не приходит наугад."""
    s, client, sender, notifier, poller, w = setup(db)
    s.set("seller_countries", "DE")
    s.set("seller_lookups_per_run", 1)
    client.pages[1] = [mk(100)]
    run(poller.run_watch(db.watch(w.id)))
    client.pages[1] = [mk(102), mk(101), mk(100)]
    res = run(poller.run_watch(db.watch(w.id)))
    assert [m.item.id for m in res.matched] == [102] and res.pending == 1
    assert db.pending_items(w.id).keys() == {101}
    run(notifier.flush())
    assert [x[1] for x in sender.items] == [102]
    # следующий проход: 101 уже не на первой странице — проверяем её по базе
    client.pages[1] = [mk(103, title="Carhartt Hoodie", price=30)] + client.pages[1][:1]
    s.set("seller_lookups_per_run", 2)
    res = run(poller.run_watch(db.watch(w.id)))
    assert sorted(m.item.id for m in res.matched) == [101, 103] and res.pending == 0
    assert res.matched[0].item.id == 103                       # порядок — свежие первыми
    assert not db.pending_items(w.id)
    run(notifier.flush())
    assert sorted(x[1] for x in sender.items) == [101, 102, 103]


def test_wait_timeout(db):
    s, client, sender, notifier, poller, w = setup(db)
    s.set("seller_lookups_per_run", 0)                         # профили вообще не запрашиваем
    s.set("seller_countries", "DE")
    client.pages[1] = [mk(100)]
    run(poller.run_watch(db.watch(w.id)))
    client.pages[1] = [mk(101), mk(100)]
    assert run(poller.run_watch(db.watch(w.id))).pending == 1
    db.x("UPDATE watch_items SET created_at = created_at - 7200 WHERE item_id=101")
    res = run(poller.run_watch(db.watch(w.id)))
    assert not res.matched and "не успел проверить" in res.rejected[0][1]   # страна — не шлём
    # правило про рейтинг (не страна): по истечении ожидания приходит с пометкой
    s2, client2, sender2, notifier2, poller2, w2 = setup(db, seller_min_reviews=1)
    s2.set("seller_countries", "")
    client2.pages[1] = [mk(200)]
    run(poller2.run_watch(db.watch(w2.id)))
    client2.pages[1] = [mk(201), mk(200)]
    run(poller2.run_watch(db.watch(w2.id)))
    db.x("UPDATE watch_items SET created_at = created_at - 7200 WHERE item_id=201")
    res = run(poller2.run_watch(db.watch(w2.id)))
    assert [m.item.id for m in res.matched] == [201] and "seller?" in res.matched[0].flags


def test_lookups_go_to_best_deals_first(db):
    s, client, sender, notifier, poller, w = setup(db)
    s.set("seller_countries", "DE")
    s.set("seller_lookups_per_run", 1)
    s.set("median_min_count", 5)
    pc = ProfileClient(client, {})
    pc.profiles = {i % 7 + 1: {"country_iso_code": "DE"} for i in range(300)}
    client.user = pc.user
    client.pages[1] = [mk(i, price=50.0) for i in range(100, 110)]
    run(poller.run_watch(db.watch(w.id)))
    # 202 — свежее, но обычной цены; 201 — старше, но вдвое дешевле рынка
    client.pages[1] = [mk(202, price=49.0), mk(201, price=20.0)] + client.pages[1]
    res = run(poller.run_watch(db.watch(w.id)))
    assert [m.item.id for m in res.matched] == [201] and pc.asked == [201 % 7 + 1]
    assert db.pending_items(w.id).keys() == {202}


def test_city_on_card_without_country_filter(db):
    s, client, sender, notifier, poller, w = setup(db)
    pc = ProfileClient(client, {})
    client.user = pc.user
    client.pages[1] = [mk(100)]
    run(poller.run_watch(db.watch(w.id)))
    client.pages[1] = [mk(101), mk(100)]
    res = run(poller.run_watch(db.watch(w.id)))
    it = res.matched[0].item
    assert it.extra["seller_city"] == "Velletri" and len(pc.asked) == 1
    text = item_caption(it, home="DE")
    assert "📍 Velletri 🇮🇹" in text and "из-за границы (Италия)" in text
    s.set("seller_info_on_cards", False)
    client.pages[1] = [mk(104)] + client.pages[1]
    run(poller.run_watch(db.watch(w.id)))
    assert len(pc.asked) == 1


def test_caption_and_place():
    assert home_country("vinted.de") == "DE" and home_country("vinted.co.uk") == "GB"
    place, note = seller_place({"seller_country": "DE", "seller_city": "Köln"}, "DE")
    assert place == "📍 Köln 🇩🇪" and note == ""
    it = mk(100)
    it.extra.update(seller_country="FR", seller_last_login=now() - 5 * 86400, seller_holiday=True)
    text = item_caption(it)
    assert "🇫🇷" in text and "Франция" in text and "заходил 5 д назад" in text and "отпуска" in text
