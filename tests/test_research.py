import random

from vinted_radar.config import Settings
from vinted_radar.engine import analytics as A
from vinted_radar.engine.research import (CHECK_AFTER_H, Researcher, model_of, next_check,
                                          research_watch)
from vinted_radar.util import now
from vinted_radar.vinted.errors import Blocked, NetworkError

from .test_poller import mk, run, setup

H = 3600.0
DAY = 86400.0


# ---------------------------------------------------------------- модели и расписание
def test_model_of():
    assert model_of("Carhartt WIP", "Carhartt Detroit Jacket Gr. L") == "Detroit"
    assert model_of("Carhartt", "OG Active Jacket braun") == "Active Jacket"
    assert model_of("Levi's", "Levis 501 W32 L32") == "501"
    assert model_of("Polo Ralph Lauren", "Ralph Lauren Cable Knit Pullover") == "Cable Knit"
    assert model_of("Carhartt", "Jacke schwarz") is None
    assert model_of("Unbekannt", "Detroit") is None


def test_next_check_schedule():
    base = 1_000_000.0
    assert next_check(base, 0, base) == base + 6 * H
    assert next_check(base, 1, base + 7 * H) == base + 24 * H
    # проверку пропустили (Pi был выключен) — следующая из будущих
    assert next_check(base, 1, base + 50 * H) == base + 96 * H
    assert next_check(base, len(CHECK_AFTER_H), base) is None
    assert next_check(base, 0, base + 31 * DAY) is None


def test_research_watch_defaults():
    w = research_watch("Carhartt WIP", brand_id=872289)
    assert w.research and w.deliver == "off" and w.name == "📊 Carhartt WIP"
    assert w.brand_ids == [872289] and not w.price_to and w.max_age_hours is None


# ---------------------------------------------------------------- база
def test_enroll_and_record_check(db):
    db.upsert_item(mk(1))
    t = now()
    assert db.enroll(1, "research", None, t + 6 * H, listed_at=t, price=40.0)
    assert not db.enroll(1, "research", None, t + 6 * H)          # второй раз не берём
    assert db.enrolled_since(t - 10) == 1
    assert db.due_samples(10) == []
    assert len(db.due_samples(10, t + 7 * H)) == 1

    db.record_check(1, "active", 35.0, 7, t + DAY, t + 6 * H)
    r = db.q1("SELECT * FROM sample WHERE item_id=1")
    assert r["outcome"] == "active" and r["checks"] == 1 and r["last_price"] == 35.0
    assert r["last_active"] == t + 6 * H and r["ended_at"] is None

    db.record_check(1, "sold", None, 12, None, t + DAY)
    r = db.q1("SELECT * FROM sample WHERE item_id=1")
    assert r["outcome"] == "sold" and r["last_price"] == 35.0 and r["last_favourites"] == 12
    assert r["last_active"] == t + 6 * H and r["ended_at"] == t + DAY
    assert db.q1("SELECT COUNT(*) FROM sample_checks")[0] == 2
    assert db.due_samples(10, t + 100 * DAY) == []


def test_record_check_expired_and_hidden(db):
    for i in (1, 2):
        db.upsert_item(mk(i))
        db.enroll(i, "research", None, now())
    db.record_check(1, "active", 40.0, 0, None)       # 30 дней прошло, всё ещё висит
    db.record_check(2, "hidden", None, None, None)
    assert db.q1("SELECT outcome FROM sample WHERE item_id=1")[0] == "expired"
    assert db.q1("SELECT outcome FROM sample WHERE item_id=2")[0] == "deleted"


def test_cleanup_keeps_sample(db):
    old = mk(1)
    db.upsert_item(old)
    db.upsert_item(mk(2))
    db.x("UPDATE items SET last_seen=?", (now() - 400 * DAY,))
    db.enroll(1, "research", None, now())
    db.cleanup(60)
    ids = {r[0] for r in db.q("SELECT id FROM items")}
    assert ids == {1}


# ---------------------------------------------------------------- Researcher
class PageClient:
    def __init__(self, pages):
        self.pages = pages          # url → dict | Exception
        self.blocked_until = 0.0
        self.calls = []

    async def item_page(self, url):
        self.calls.append(url)
        v = self.pages.get(url, {"status": "active", "price": 40.0})
        if isinstance(v, Exception):
            raise v
        return dict(v)


def _researcher(db, pages=None):
    s = Settings(db)
    r = Researcher(db, PageClient(pages or {}), s)
    r.rng = random.Random(1)
    return s, r


def test_enroll_new_quota(db):
    s, r = _researcher(db)
    s.set("research_sample_per_day", 48)
    w = db.save_watch(research_watch("Carhartt", interval_min=30))
    items = [mk(i) for i in range(1, 21)]
    for it in items:
        db.upsert_item(it)
    # 48 в день, 48 опросов в день, запас ×1,5 → не больше 2 за опрос
    assert r.run_quota(w) == 2
    assert r.enroll_new(w, items) == 2
    for i in range(45):
        db.enroll(1000 + i, "research", w.id, now())
    assert r.run_quota(w) == 1                     # до дневной нормы осталась одна вещь
    db.enroll(2000, "research", w.id, now())
    assert r.run_quota(w) == 0 and r.enroll_new(w, items) == 0


def test_enroll_uses_age(db):
    s, r = _researcher(db)
    w = db.save_watch(research_watch("Carhartt"))
    it = mk(5)
    db.upsert_item(it)
    r.enroll_new(w, [it], {5: 2 * H})
    row = db.q1("SELECT * FROM sample WHERE item_id=5")
    assert abs(row["listed_at"] - (now() - 2 * H)) < 5
    assert abs(row["next_check"] - (row["listed_at"] + 6 * H)) < 1


def test_enroll_matched_limit(db):
    s, r = _researcher(db)
    w = db.save_watch(research_watch("Carhartt"))
    items = [mk(i) for i in range(1, 60)]
    for it in items:
        db.upsert_item(it)
    assert r.enroll_matched(w, items) == 40
    assert r.enroll_matched(w, items) == 0
    s.set("research_track_finds", False)
    assert r.enroll_matched(w, [mk(99)]) == 0


def test_run_checks_outcomes(db):
    urls = {i: f"https://www.vinted.de/items/{i}" for i in range(1, 6)}
    pages = {urls[1]: {"status": "sold", "price": 35.0, "favourites": 20, "catalog_id": 2535,
                       "brand_id": 362},
             urls[2]: {"status": "active", "price": 30.0, "favourites": 4},
             urls[3]: {"status": "hidden"},
             urls[4]: NetworkError("timeout"),
             urls[5]: {"status": None}}
    s, r = _researcher(db, pages)
    t0 = now() - 7 * H
    for i in urls:
        db.upsert_item(mk(i))
        db.enroll(i, "research", None, now() - 1, listed_at=t0, price=40.0)
    st = run(r.run_checks(10))
    assert st == {"checked": 3, "sold": 1, "deleted": 1, "errors": 2}
    out = {row["item_id"]: row for row in db.q("SELECT * FROM sample")}
    assert out[1]["outcome"] == "sold" and out[3]["outcome"] == "deleted"
    assert out[2]["outcome"] == "active" and abs(out[2]["next_check"] - (t0 + 24 * H)) < 1
    assert out[4]["next_check"] > now() + 0.9 * H and out[5]["next_check"] > now() + 2.9 * H
    item1 = db.q1("SELECT * FROM items WHERE id=1")
    assert item1["catalog_id"] == 2535 and item1["brand_id"] == 362 and item1["status"] == "sold"
    assert item1["price"] == 35.0 and item1["favourites"] == 20
    assert db.q1("SELECT COUNT(*) FROM price_points WHERE item_id=1")[0] >= 1


def test_run_checks_stops_when_blocked(db):
    pages = {"https://www.vinted.de/items/1": Blocked("403")}
    s, r = _researcher(db, pages)
    for i in (1, 2):
        db.upsert_item(mk(i))
        db.enroll(i, "research", None, now() - 10 + i)
    st = run(r.run_checks(10))
    assert st["checked"] == 0 and len(r.client.calls) == 1
    s.set("paused", True)
    assert run(r.run_checks(10))["checked"] == 0


# ---------------------------------------------------------------- опрос 📊-наблюдения
def test_research_poll_stores_without_alerts(db):
    s, client, sender, notifier, poller, _ = setup(db)
    poller.research = Researcher(db, client, s)
    w = db.save_watch(research_watch("Carhartt"))
    client.pages = {1: [mk(i, price=10.0) for i in range(100, 105)]}
    res = run(poller.run_watch(db.watch(w.id)))
    assert res.seeded and res.enrolled > 0
    client.pages = {1: [mk(i, price=5.0) for i in range(100, 110)]}
    res = run(poller.run_watch(db.watch(w.id)))
    assert not res.matched
    run(notifier.flush())
    assert sender.items == []
    states = {r[0] for r in db.q("SELECT state FROM watch_items WHERE watch_id=?", (w.id,))}
    assert states == {"seen"}
    assert db.q1("SELECT COUNT(*) FROM watch_items WHERE watch_id=?", (w.id,))[0] == 10


def test_matched_finds_enrolled(db):
    s, client, sender, notifier, poller, w = setup(db)
    poller.research = Researcher(db, client, s)
    client.pages = {1: [mk(1)]}
    run(poller.run_watch(db.watch(w.id)))
    client.pages = {1: [mk(2), mk(1)]}
    res = run(poller.run_watch(db.watch(w.id)))
    assert res.matched and res.enrolled == 1
    assert db.q1("SELECT source FROM sample WHERE item_id=2")[0] == "matched"


def test_budget_counts_research(db):
    from vinted_radar.engine.budget import budget_line, plan
    s = Settings(db)
    db.save_watch(research_watch("Carhartt"))
    b = plan(db, s)
    assert b.research == 25
    assert "данные 25" in budget_line(b, 300)


# ---------------------------------------------------------------- аналитика
def test_kaplan_meier_known_values():
    # классический пример: 6 вещей, продажи на 1, 3, 3, 5; две «висят» с 2 и 4 дня
    curve = A.kaplan_meier([1, 2, 3, 3, 4, 5], [1, 0, 1, 1, 0, 1])
    s = {t: round(v, 4) for t, v, _ in curve}
    assert s == {1: round(5 / 6, 4), 3: round(5 / 6 * 2 / 4, 4), 5: 0.0}
    assert A.km_median(curve) == 3
    assert A.surv_at(curve, 0.5) == (1.0, 0.0)
    assert abs(A.surv_at(curve, 4)[0] - 5 / 12) < 1e-9


def test_bootstrap_median():
    vals = [10, 12, 14, 15, 16, 18, 20, 22, 25, 30]
    lo, hi = A.bootstrap_median(vals)
    assert lo <= 17 <= hi and lo >= 10 and hi <= 30
    assert A.bootstrap_median([1, 2]) is None


def _fill_market(db, brand="Carhartt", n=40, sold_share=0.6, ask=50.0, sold_price=45.0,
                 title="Carhartt Detroit Jacket", days_to_sell=3.0):
    """n вещей в выборке: часть продана через days_to_sell дней, остальные висят 20 дней."""
    t = now()
    w = db.save_watch(research_watch(brand))
    base = db.q1("SELECT COALESCE(MAX(id), 0) FROM items")[0] + 1
    for k in range(n):
        iid = base + k
        price = ask * (0.6 + 0.8 * k / n)        # цены от 60 % до 140 % медианы
        db.upsert_item(mk(iid, title=title, brand=brand, price=round(price, 2)))
        db.x("UPDATE items SET first_seen=? WHERE id=?", (t - 10 * DAY, iid))
        db.add_watch_item(w.id, iid, "seen")
        listed = t - 25 * DAY
        db.enroll(iid, "research", w.id, listed + 6 * H, listed_at=listed, price=round(price, 2))
        db.x("UPDATE sample SET enrolled_at=? WHERE item_id=?", (listed, iid))
        if k < n * sold_share:
            db.record_check(iid, "active", round(price, 2), 3, listed + days_to_sell * DAY,
                            listed + (days_to_sell - 0.5) * DAY)
            db.record_check(iid, "sold", sold_price, 10, None, listed + (days_to_sell + 0.5) * DAY)
        else:
            db.record_check(iid, "active", round(price, 2), 1, listed + 30 * DAY, listed + 20 * DAY)
    return w


def test_segments_and_economics(db):
    s = Settings(db)
    s.set("default_shipping", 4.5)
    s.set("hourly_target", 15)
    w = _fill_market(db)
    segs = A.segments(db, s, [w.id])
    brand = next(g for g in segs if g.model is None)
    model = next(g for g in segs if g.model == "Detroit")
    assert brand.n == 40 and brand.sold == 24 and model.n == 40
    assert brand.sold_median == 45.0
    assert abs(brand.p30 - 0.6) < 1e-9 and abs(brand.p7 - 0.6) < 1e-9
    assert brand.days_median == 3.0               # 60 % ушло за 3 дня → медиана 3 дня
    e = brand.econ
    # покупка на 20 % ниже медианы спроса; продажа 45 − 5 % торга
    assert abs(e.buy - brand.ask_median * 0.8) < 0.01
    assert abs(e.sell - 42.75) < 0.01
    assert abs(e.buy_total - (e.buy + 0.70 + 0.05 * e.buy + 4.5 + 0.5)) < 0.02
    assert brand.buckets and sum(n for _, n, _, _ in brand.buckets) == 40
    assert brand.verdict in A.VERDICT_LABEL


def test_verdicts(db):
    s = Settings(db)
    seg = A.Segment("X", None, n=5, sold=1)
    assert A.verdict(seg, s)[0] == "data"
    seg = A.Segment("X", None, n=50, sold=20, p30=0.7)
    seg.econ = A.Economics(20, 26, 24, -2, -0.07, -3, -4, 10, 5)
    assert A.verdict(seg, s)[0] == "no"
    seg.econ = A.Economics(20, 26, 30, 4, 0.15, 3, 4.5, 10, 5)
    assert A.verdict(seg, s)[0] == "weak"
    seg.econ = A.Economics(20, 26, 50, 24, 0.9, 22, 33, 10, 5)
    assert A.verdict(seg, s)[0] == "yes"
    seg.p30 = 0.2
    assert A.verdict(seg, s)[0] == "slow"
    seg.p30 = 0.7
    seg.econ.deals_week = 1
    assert A.verdict(seg, s)[0] == "rare"


def test_summary_needs_data(db):
    s = Settings(db)
    summ = A.summarize(db, s, [])
    assert summ.verdict == "data" and "рано" in summ.headline


def test_summary_with_market(db):
    s = Settings(db)
    s.set("default_shipping", 4.5)
    s.set("hourly_target", 5)
    w = _fill_market(db, n=60, sold_share=0.7, ask=60.0, sold_price=70.0)
    segs = A.segments(db, s, [w.id])
    summ = A.summarize(db, s, segs)
    assert summ.sold_total == 42 and summ.sample_total == 60
    assert summ.verdict in ("yes", "weak") and summ.plan
    assert summ.weekly_profit > 0
    text = A.summary_text(summ, segs)
    assert "Carhartt" in text and "<b>" in text


def test_own_results(db):
    s = Settings(db)
    assert A.own_results(db, s) is None
    t = now()
    db.x("INSERT INTO deals(title, bought_price, bought_at, sold_price, sold_at, costs) "
         "VALUES('a', 20, ?, 40, ?, 5)", (t - 10 * DAY, t))
    own = A.own_results(db, s)
    assert own["n"] == 1 and own["avg_profit"] == 15 and abs(own["median_days"] - 10) < 0.01


# ---------------------------------------------------------------- интерфейсы
def test_start_stop_research(db):
    from vinted_radar.engine.research import find_research, start_research, stop_research
    s = Settings(db)
    w, created = start_research(db, s, "Carhartt WIP")
    assert created and w.brand_ids == [362, 872289] and w.interval_min == 60
    w2, created = start_research(db, s, "carhartt")          # тот же бренд — не дублируем
    assert not created and w2.id == w.id
    assert [x.id for x in stop_research(db, "Carhartt")] == [w.id]
    assert not db.watch(w.id).active
    w3, created = start_research(db, s, "Carhartt")          # снова включить
    assert not created and db.watch(w.id).active
    assert find_research(db, "Nike") is None


def test_analytics_page_and_export(web, ctx):
    import io
    import zipfile
    r = web.get("/analytics")
    assert r.status_code == 200 and "Стоит ли перепродавать" in r.text and "Сбор данных" in r.text
    r = web.post("/analytics/research", data={"brand": "Stone Island"}, follow_redirects=False)
    assert r.status_code == 303
    w = [x for x in ctx.db.watches() if x.research][0]
    assert w.name == "📊 Stone Island" and w.deliver == "off"
    w2 = _fill_market(ctx.db, n=40, title="Carhartt Detroit Jacket")
    r = web.get("/analytics?days=90")
    assert "Carhartt" in r.text and "viz km" in r.text and "Таблицей" in r.text
    seg = A.segments(ctx.db, ctx.settings, [w2.id])[0]
    r = web.get("/analytics", params={"seg": seg.key})
    assert r.status_code == 200 and "Если перепродавать" in r.text
    r = web.post("/analytics/settings", data={"hourly_target": "22", "flip_minutes": "30"},
                 follow_redirects=False)
    assert r.status_code == 303 and ctx.settings["hourly_target"] == 22
    assert ctx.settings["research_track_finds"] is True        # чужие флажки не сбросились
    r = web.post(f"/analytics/research/{w.id}/stop", follow_redirects=False)
    assert r.status_code == 303 and not ctx.db.watch(w.id).active
    j = web.get("/api/analytics").json()
    assert j["summary"]["sample"] == 40 and j["segments"]
    r = web.get("/export/dataset.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    assert {"items.csv", "sample.csv", "sample_checks.csv", "DATA.md"} <= names
    sample = z.read("sample.csv").decode().splitlines()
    assert sample[0].startswith("item_id,source") and "enrolled_at_utc" in sample[0]
    assert len(sample) == 41
    assert "seller_login" not in z.read("items.csv").decode().splitlines()[0]


def test_telegram_research(tg):
    from .test_telegram import feed
    app, svc, s = tg
    feed(svc, "/research")
    assert "рано" in s.texts()[-1] and "/research add" in s.texts()[-1]
    feed(svc, "/research add Carhartt")
    assert "Собираю данные" in s.texts()[-1] and "id бренда" in s.texts()[-1]
    feed(svc, "/research status")
    assert "📊 Carhartt" in s.texts()[-1]
    feed(svc, "/research stop")
    assert "Остановил" in s.texts()[-1]
    feed(svc, "/research help")
    assert "/research add" in s.texts()[-1]


def test_price_buckets_within_model(db):
    """Дорогая модель не должна выглядеть как «дороже рынка» на фоне дешёвой (Симпсон)."""
    s = Settings(db)
    w = _fill_market(db, brand="The North Face", n=40, ask=120.0, sold_price=110.0,
                     title="The North Face Nuptse")
    _fill_market(db, brand="The North Face", n=40, ask=30.0, sold_price=25.0,
                 title="The North Face Fleece")
    segs = A.segments(db, s, [x.id for x in db.watches() if x.research])
    brand = next(g for g in segs if g.model is None)
    # внутри каждой модели цены от 60 % до 140 % медианы → все четыре корзины заполнены поровну
    sizes = [n for _, n, _, _ in brand.buckets]
    assert len(sizes) == 4 and min(sizes) >= 10, brand.buckets
    assert w.id


def test_cli_analytics_and_export(tmp_path, capsys, monkeypatch):
    import zipfile

    from vinted_radar.__main__ import main
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    main(["analytics"])
    assert "рано" in capsys.readouterr().out
    out = tmp_path / "d.zip"
    main(["export-data", str(out)])
    assert "sample.csv" in zipfile.ZipFile(out).namelist()


# ---------------------------------------------------------------- типы вещей, охват, набор брендов
def test_kind_and_segment_of():
    from vinted_radar.engine.research import kind_of, parse_brands, segment_of
    assert kind_of("Doudoune The North Face 700") == "пуховики"
    assert kind_of("Strickjacke Barbour") == "свитеры"
    assert kind_of("Carhartt Sweatpants") == "брюки"
    assert kind_of("Arc'teryx Bonnet d'hiver") == "шапки и кепки"
    assert kind_of("Winterjacke schwarz") == "куртки и пальто"       # немецкое сложное слово
    # модель важнее типа; «Polo» в названии бренда — не поло-рубашка
    assert segment_of("Carhartt", "Carhartt Detroit Jacket") == "Detroit"
    assert segment_of("Ralph Lauren", "Polo Ralph Lauren Jacke") == "· куртки и пальто"
    assert segment_of("Ralph Lauren", "Polo Ralph Lauren") is None
    assert parse_brands("Stone Island, Dr. Martens; Levi's\nstone island,, ") == \
        ["Stone Island", "Dr. Martens", "Levi's"]


def test_bumped_old_items_not_enrolled(db):
    from vinted_radar.engine.research import FRESH_H
    s, r = _researcher(db)
    w = db.save_watch(research_watch("Carhartt"))
    items = [mk(1), mk(2)]
    for it in items:
        db.upsert_item(it)
    # «поднятое» объявление недельной давности стоит в выдаче среди новых — в выборку не берём
    assert r.enroll_new(w, items, {1: 2 * H, 2: (FRESH_H + 1) * H}) == 1
    assert [x[0] for x in db.q("SELECT item_id FROM sample")] == [1]


def test_research_poll_no_paging_and_coverage(db):
    s, client, sender, notifier, poller, _ = setup(db)
    poller.research = Researcher(db, client, s)
    s.set("max_pages", 3)
    w = db.save_watch(research_watch("Ralph Lauren", interval_min=30))
    client.pages = {1: [mk(i, brand="Ralph Lauren") for i in range(1000, 1010)]}
    run(poller.run_watch(db.watch(w.id)))                       # первый проход
    db.x("UPDATE watches SET last_run_at=? WHERE id=?", (now() - 30 * 60, w.id))
    # за полчаса выложили больше страницы: знакомых в выдаче нет
    client.pages = {1: [mk(i, brand="Ralph Lauren") for i in range(500_000, 500_000 + 96 * 500, 500)],
                    2: [mk(i, brand="Ralph Lauren") for i in range(2000, 2010)]}
    client.calls.clear()
    run(poller.run_watch(db.watch(w.id)))
    assert client.calls == [1]                                  # 📊 не листает страницы
    seen, est = db.q1("SELECT seen, est FROM research_polls WHERE watch_id=?", (w.id,))
    assert seen == 50 and est > 96                              # 100 в час × полчаса; было больше страницы
    assert db.q1("SELECT COUNT(*) FROM watch_items WHERE watch_id=? AND state='skip'", (w.id,))[0] == 46
    cov = A.coverage_by_brand(db, [w.id])
    assert 0.05 <= cov["ralph lauren"] < 0.6
    assert db.watch(w.id).interval_min == 30                    # интервал сам не меняется


def test_pick_stored_cap(db):
    s, r = _researcher(db)
    w = research_watch("Levi's", interval_min=60)
    items = [mk(i) for i in range(1, 201)]
    t = now()
    assert len(r.pick_stored(w, items, t - 3600)) == 100         # 100 в час по умолчанию
    assert len(r.pick_stored(w, items, t - 2 * 3600)) == 200
    assert len(r.pick_stored(w, items, t - 60)) == 100           # внеочередной опрос — как обычный
    assert len(r.pick_stored(w, items[:10], t - 3600)) == 10
    s.set("research_max_per_hour", 0)                            # 0 — без ограничения
    assert len(r.pick_stored(w, items, t - 3600)) == 200


def test_recent_rate():
    from vinted_radar.engine.idclock import IdClock
    t = 1_000_000.0
    c = IdClock([(t - 40 * H, 0), (t - 3600, 7_020_000), (t, 7_020_000 + 3600 * 200)])
    assert abs(c.recent_rate() - 200) < 1e-9                    # за последний час — 200 id/с
    assert c.rate < 200                                          # средний за двое суток меньше
    assert IdClock([(t, 5)]).recent_rate() == IdClock([(t, 5)]).rate


def test_seg_cached_and_versioned(db, monkeypatch):
    from vinted_radar.engine import research as R
    db.upsert_item(mk(1, title="Carhartt Detroit Jacket"))
    db.upsert_item(mk(2, title="Carhartt Shorts"))
    rows = db.q("SELECT id, brand, title, seg, kind FROM items")
    assert A.fill_segs(db, rows) == {1: "Detroit", 2: "· шорты"}
    assert {r[0]: r[1] for r in db.q("SELECT id, seg FROM items")} == {1: "Detroit", 2: "· шорты"}
    calls = []
    monkeypatch.setattr(A, "segment_of", lambda b, t: calls.append(t) or "x")
    A.fill_segs(db, db.q("SELECT id, brand, title, seg, kind FROM items"))
    assert calls == []                                           # второй раз из базы
    monkeypatch.setattr(A, "SEG_VERSION", R.SEG_VERSION + 1)     # словари поменялись
    assert A.fill_segs(db, db.q("SELECT id, brand, title, seg, kind FROM items")) == {1: "x", 2: "x"}
    assert len(calls) == 2


def test_research_poll_seed_and_skip(db):
    s, client, sender, notifier, poller, _ = setup(db)
    poller.research = Researcher(db, client, s)
    w = db.save_watch(research_watch("Carhartt", interval_min=60))
    # первый проход: в выдаче и вещи двухдневной давности — в базу только последний час
    client.pages = {1: [mk(i) for i in (10_000_000, 9_990_000, 1_000)]}
    run(poller.run_watch(db.watch(w.id)))
    st = dict(db.q("SELECT item_id, state FROM watch_items WHERE watch_id=?", (w.id,)))
    assert st == {10_000_000: "seen", 9_990_000: "seen", 1_000: "skip"}
    assert db.item(1_000) is None                                # не хранится
    assert db.q1("SELECT seg FROM items WHERE id=10000000")[0] == "· куртки и пальто"
    # «поднятая» старая вещь второй раз не считается новой
    client.pages = {1: [mk(10_000_001), mk(1_000)]}
    res = run(poller.run_watch(db.watch(w.id)))
    assert res.new == 1


def test_coverage_and_span_scale_listings(db):
    s = Settings(db)
    w = _fill_market(db)                         # 40 объявлений за 10 дней
    brand = next(g for g in A.segments(db, s, [w.id]) if g.model is None)
    assert abs(brand.listings_week - 40 / 10 * 7) < 0.5
    db.x("INSERT INTO research_polls(watch_id, ts, seen, est) VALUES(?,?,?,?)", (w.id, now(), 50, 100))
    brand2 = next(g for g in A.segments(db, s, [w.id]) if g.model is None)
    assert abs(brand2.listings_week - 2 * brand.listings_week) < 0.5
    if brand.econ and brand2.econ:
        assert abs(brand2.econ.deals_week - 2 * brand.econ.deals_week) < 0.01


def test_starter_set(tg, web, ctx):
    from vinted_radar.engine.research import starter_brands

    from .test_telegram import feed
    assert len(starter_brands(ctx.settings)) == 8
    r = web.get("/analytics")
    assert "Включить набор из 8 брендов" in r.text and "Stone Island" in r.text
    web.post("/analytics/research", data={"brand": "Stone Island, Levi's"}, follow_redirects=False)
    assert "Включить набор: ещё 6" in web.get("/analytics").text
    r = web.post("/analytics/research/starter", follow_redirects=False)
    assert r.status_code == 303
    names = sorted(w.name for w in ctx.db.watches() if w.research)
    assert len(names) == 8 and "📊 Dr. Martens" in names
    assert "Включить набор" not in web.get("/analytics").text

    app, svc, s = tg
    feed(svc, "/research start")
    assert "Stone Island" in s.texts()[-1] and "Dr. Martens" in s.texts()[-1]
    assert len([w for w in app.db.watches() if w.research]) == 8
    feed(svc, "/research add Patagonia, Levi's")
    assert "Patagonia" in s.texts()[-1] and "Уже собираю" in s.texts()[-1]


def test_cli_research(tmp_path, capsys, monkeypatch):
    from vinted_radar.__main__ import main
    from vinted_radar.engine import research as R

    async def offline(db, settings, client, brand):           # без запроса id бренда к Vinted
        return R.start_research(db, settings, brand)
    monkeypatch.setattr(R, "add_research", offline)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    main(["research", "list"])
    assert "research start" in capsys.readouterr().out
    main(["research", "start"])
    out = capsys.readouterr().out
    assert out.count("＋") == 8 and "Barbour" in out
    main(["research", "add", "Barbour,", "Patagonia"])
    out = capsys.readouterr().out
    assert "= 📊 Barbour" in out and "＋ 📊 Patagonia" in out
    main(["research", "stop", "Patagonia"])
    assert "Остановил: 📊 Patagonia" in capsys.readouterr().out


def test_analytics_cached(ctx):
    a = ctx.analytics(90)
    assert ctx.analytics(90) is a                               # те же данные — из кэша
    ctx.settings.set("hourly_target", 30)
    b = ctx.analytics(90)
    assert b is not a                                           # настройки поменялись — пересчёт
    _fill_market(ctx.db, n=10)
    assert ctx.analytics(90) is not b                           # новые данные — пересчёт


def test_app_keeps_running_after_update_check(ctx, monkeypatch):
    """Разовая задача подтверждения обновления завершается через 90 с — бот при этом работает."""
    import asyncio

    from vinted_radar import ops
    monkeypatch.setattr(ops, "HEALTHY_AFTER_S", 0.05)

    async def noop():
        return None
    ctx.client.close = noop                                     # у поддельного клиента нет close

    async def go():
        t = asyncio.create_task(ctx.run(web=False))
        await asyncio.sleep(0.8)
        assert not t.done(), "бот остановился сам"
        ctx._stop.set()
        await asyncio.wait_for(t, 10)
    asyncio.run(go())


def test_speed_panel_and_presets(web, ctx):
    r = web.get("/analytics")
    assert r.status_code == 200 and "Скорость сбора" in r.text and "Спокойно" in r.text
    web.post("/analytics/speed", data={"preset": "fast"}, follow_redirects=False)
    assert ctx.settings["research_sample_per_day"] == 200 and ctx.settings["research_checks_per_hour"] == 50
    # свои числа: границы соблюдаются, интервал применяется ко всем 📊-брендам
    web.post("/analytics/research", data={"brand": "Levi's, Barbour"}, follow_redirects=False)
    web.post("/analytics/speed", data={"research_sample_per_day": "99999", "research_checks_per_hour": "1",
                                       "research_interval_min": "5", "research_max_per_hour": "abc"},
             follow_redirects=False)
    assert ctx.settings["research_sample_per_day"] == 600 and ctx.settings["research_checks_per_hour"] == 5
    assert ctx.settings["research_interval_min"] == 15 and ctx.settings["research_max_per_hour"] == 100
    assert {w.interval_min for w in ctx.db.watches() if w.research} == {15.0}
    assert "очередь будет расти" in web.get("/analytics").text          # 5 проверок/ч на 600 вещей в день
    assert ctx.settings["research_track_finds"] is True                 # чужие настройки на месте


def test_price_table_and_page(web, ctx):
    w = _fill_market(ctx.db, brand="Carhartt", n=40, ask=50.0, title="Carhartt Detroit Jacket")
    w2 = _fill_market(ctx.db, brand="Carhartt", n=20, ask=20.0, title="Carhartt Mütze")
    rows = A.price_table(ctx.db, [w.id, w2.id])
    brand = next(r for r in rows if r.seg is None)
    det = next(r for r in rows if r.seg == "Detroit")
    assert brand.n == 60 and det.n == 40
    assert 45 <= det.p50 <= 55 and det.p25 < det.p50 < det.p75
    assert brand.p50 < det.p50                                   # дешёвые шапки тянут бренд вниз
    r = web.get("/analytics")
    assert "Цены объявлений" in r.text and "Detroit" in r.text and "весь бренд" in r.text
    r = web.get("/analytics", params={"brand": "Carhartt", "kind": "models"})
    assert "Detroit" in r.text.split('id="prices"')[1].split("Сегменты")[0]
    j = web.get("/api/prices", params={"brand": "carhartt", "kind": "brand"}).json()
    assert len(j) == 1 and j[0]["n"] == 60 and j[0]["segment"] is None


def test_category_filter_across_brands(web, ctx):
    from vinted_radar.engine import research as R
    assert R.category_of("Carhartt", "Carhartt Detroit Jacket") == "куртки и пальто"   # у модели тоже есть категория
    assert "шапки и кепки" in R.category_names() and len(R.category_names()) == 16
    w1 = _fill_market(ctx.db, brand="Carhartt", n=20, ask=20.0, title="Carhartt Mütze")
    w2 = _fill_market(ctx.db, brand="Stone Island", n=20, ask=60.0, title="Stone Island Mütze")
    w3 = _fill_market(ctx.db, brand="Carhartt", n=20, ask=90.0, title="Carhartt Detroit Jacket")
    rows = A.price_table(ctx.db, [w1.id, w2.id, w3.id])
    caps = [r for r in rows if r.cat == "шапки и кепки"]
    assert {r.brand for r in caps} == {"Carhartt", "Stone Island"}
    j = web.get("/api/prices", params={"cat": "шапки и кепки"}).json()
    assert [x["brand"] for x in j] == ["Carhartt", "Stone Island"]            # от дешёвых к дорогим
    assert all(x["category"] == "шапки и кепки" for x in j) and j[0]["median"] < j[1]["median"]
    jackets = web.get("/api/prices", params={"brand": "Carhartt", "kind": "categories"}).json()
    assert {x["category"] for x in jackets} == {"шапки и кепки", "куртки и пальто"}
    page = web.get("/analytics", params={"cat": "шапки и кепки"}).text
    assert "категория: <b>шапки и кепки</b>" in page


def test_add_all_brands(db):
    import asyncio

    from vinted_radar.engine import research as R

    class C:
        async def brands(self, q):
            return []

        async def search(self, w, page):
            if page > 2:
                return []
            return [mk(page * 10 + k, brand="Zorro Label" if k < 4 else f"Solo{k}") for k in range(6)]

    s = Settings(db)
    pop = R.popular_brands()
    assert 100 <= len(pop) <= R.MAX_BRANDS and len({R.brand_key(b) for b in pop}) == len(pop)
    assert asyncio.run(R.discover_brands(C(), pages=5, min_count=3)) == ["Zorro Label"]
    res = asyncio.run(R.add_all(db, s, C(), discover_pages=5))
    names = {w.name for w, _ in res}
    assert "📊 Zorro Label" in names and "📊 Nike" in names and "📊 Stone Island" in names
    assert sum(1 for w in db.watches() if w.research) == len(res) >= 100
    again = asyncio.run(R.add_all(db, s, C(), discover_pages=0))
    assert not any(c for _, c in again)                       # повторно ничего не дублируется


def test_all_brands_button(web, ctx):
    r = web.get("/analytics")
    assert "Все бренды сразу" in r.text
    r = web.post("/analytics/research/all", follow_redirects=False)
    assert r.status_code == 303 and "bulk=1" in r.headers["location"]
    assert "в фоне" in web.get("/analytics?bulk=1").text


def test_brand_snapshot(db, web, ctx):
    import asyncio

    from vinted_radar.engine import research as R

    class C:
        async def brands(self, q):
            return []

        async def search(self, w, page):
            if page > 3:
                return []
            return [mk(page * 100 + k, brand="Carhartt" if k < 8 else "Other", price=10 + k, title="Carhartt Mütze")
                    for k in range(10)]

    s = Settings(db)
    r = asyncio.run(R.snapshot_brand(db, s, C(), "Carhartt", pages=10))
    assert r["seen"] == 30 and r["stored"] == 24
    again = asyncio.run(R.snapshot_brand(db, s, C(), "Carhartt", pages=10))
    assert again["stored"] == 0                                  # повтор ничего не дублирует
    rows = A.price_table(db, [w.id for w in db.watches() if w.research])
    assert any(x.brand == "Carhartt" and x.seg is None and x.n == 24 for x in rows)
    assert "Снимок бренда" in web.get("/analytics").text
    assert web.post("/analytics/research/snapshot", data={"brand": "Levi's", "pages": 1},
                    follow_redirects=False).status_code == 303
