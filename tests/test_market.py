"""Аналитика рынка, недельный отчёт, выгрузка CSV."""
import csv
import io
import json

from vinted_radar.engine.market import (brands_overview, cheapest_now, market_stats, market_text,
                                        overview_text, quantile, split_brand_size,
                                        weekly_report_text)
from vinted_radar.util import now

from .test_poller import mk, run, setup


def fill(db, brand="Carhartt", n=30, base=50.0, days_ago=0.0, size="L", start_id=1000):
    for i in range(n):
        it = mk(start_id + i, title=f"{brand} Jacke {i}", brand=brand, price=base + i)
        it.size = size
        db.upsert_item(it)
        db.x("UPDATE items SET first_seen=? WHERE id=?", (now() - days_ago * 86400 - i * 60, it.id))


def test_split_and_quantile():
    assert split_brand_size("Stone Island L") == ("Stone Island", "L")
    assert split_brand_size("Nike 42,5") == ("Nike", "42.5")
    assert split_brand_size("Stone Island") == ("Stone Island", None)
    assert split_brand_size("Levi's W32/L34") == ("Levi's", "W32/L34")
    assert quantile([1, 2, 3, 4, 5], 0.25) == 2 and quantile([], 0.5) is None


def test_market_stats(db):
    s, client, sender, notifier, poller, w = setup(db)
    fill(db, n=30, base=50, days_ago=1)                  # эта неделя: 50…79
    fill(db, n=10, base=40, days_ago=9, start_id=2000)   # прошлая неделя: 40…49
    fill(db, n=5, base=100, size="M", start_id=3000)
    db.x("UPDATE items SET status='sold', status_at=first_seen+7200 WHERE id BETWEEN 1000 AND 1004")
    st = market_stats(db, s, "carhartt", None, 30)
    assert st.n == 45 and st.lo == 42 and st.hi == 106
    assert st.q1 < st.median < st.q3
    assert st.trend_pct is not None and st.trend_pct > 0          # подорожало
    assert sum(c for _, c in st.hist) == 45
    assert st.sold_n == 5 and st.sold_hours == 2.0
    assert {sz for sz, _, _ in st.sizes} == {"L", "M"}
    only_l = market_stats(db, s, "Carhartt", "l", 30)
    assert only_l.n == 40 and not only_l.sizes
    text = market_text(st)
    assert "Медиана" in text and "↗️" in text and "Уходит" in text
    empty = market_stats(db, s, "Gucci", None, 30)
    assert empty.n == 0 and "не видел" in market_text(empty)
    cheap = cheapest_now(db, "Carhartt", "L", st.q1)
    assert cheap and all((r["total_price"] or 0) <= st.q1 for r in cheap)


def test_heatmap_from_found_items(db):
    s, client, sender, notifier, poller, w = setup(db, price_to=500)
    client.pages[1] = [mk(100)]
    run(poller.run_watch(db.watch(w.id)))                         # тихий проход — не считается
    client.pages[1] = [mk(101), mk(102), mk(100)]
    run(poller.run_watch(db.watch(w.id)))
    st = market_stats(db, s, "Carhartt", None, 7)
    assert sum(sum(r) for r in st.heat) == 2 and st.best_hours


def test_brands_overview_and_weekly_report(db):
    s, client, sender, notifier, poller, w = setup(db)
    fill(db, n=12, base=60, days_ago=1)
    fill(db, n=8, base=40, days_ago=8, start_id=2000)
    fill(db, "Nike", n=3, base=20, start_id=3000)
    ov = brands_overview(db, 7)
    assert ov[0]["brand"] == "Carhartt" and ov[0]["n"] == 12 and ov[0]["trend_pct"] > 0
    assert ov[1]["trend_pct"] is None                              # мало данных
    assert "Carhartt" in overview_text(ov)
    db.add_watch_item(w.id, 1005, "matched", deal_pct=45, tier="steal", median=100)
    db.x("INSERT INTO deals(item_id, title, bought_price, bought_at, sold_price, sold_at, costs)"
         " VALUES(1, 'x', 20, ?, 50, ?, 5)", (now() - 86400, now()))
    db.x("INSERT INTO ai_reviews(item_id, created_at, model, verdict, cost_usd) VALUES(1, ?, 'm', '{}', 0.12)",
         (now(),))
    from vinted_radar.engine.market import ai_spent_since
    text = weekly_report_text(db, s, ai_spent_since(db, now() - 7 * 86400))
    assert "Лучшие находки" in text and "−45%" in text
    assert "прибыль 25,00 €" in text and "$0.12" in text


def test_weekly_job_schedule(db):
    s, client, sender, notifier, poller, w = setup(db)
    from datetime import datetime
    from vinted_radar.notify.schedule import tz
    local = datetime.now(tz(s["timezone"]))
    hooks = []

    async def hook():
        hooks.append(1)
    notifier.weekly_hooks.append(hook)
    s.set("weekly_report_day", (local.weekday() + 1) % 7)
    assert run(notifier.weekly_job()) is False
    s.set("weekly_report_day", local.weekday())
    s.set("weekly_report_hour", local.hour)
    assert run(notifier.weekly_job()) is True
    assert run(notifier.weekly_job()) is False                     # раз в неделю
    assert hooks == [1]
    texts = [json.loads(r["payload"])["text"] for r in db.q("SELECT payload FROM outbox WHERE kind='text'")]
    assert any("Неделя" in t for t in texts)
    s.set("weekly_report_day", -1)
    assert run(notifier.weekly_job()) is False
    assert run(notifier.weekly_job(force=True)) is True


def test_market_page_api_and_csv(db, tmp_path):
    from fastapi.testclient import TestClient

    from vinted_radar.app import App
    from vinted_radar.config import Env
    from vinted_radar.web.app import create_app
    env = Env(telegram_token="", telegram_chat_id="", web_host="127.0.0.1", web_port=0,
              data_dir=str(tmp_path), log_level="INFO", proxy=None)
    app = App(env, db)
    fill(db, n=25, base=50, days_ago=1)
    w = app.db.save_watch(__import__("vinted_radar.engine.watch", fromlist=["Watch"]).Watch(
        name="Carhartt", query="carhartt"))
    db.add_watch_item(w.id, 1001, "matched", deal_pct=30.5, tier="deal", median=70)
    db.x("INSERT INTO deals(title, brand, bought_price, bought_at, sold_price, sold_at)"
         " VALUES('Jacke', 'Carhartt', 20.5, ?, 45, ?)", (now(), now()))
    web = TestClient(create_app(app))
    r = web.get("/market")
    assert r.status_code == 200 and "Carhartt" in r.text
    r = web.get("/market?brand=carhartt&days=30")
    assert r.status_code == 200 and "Медиана" in r.text and "Когда появляются" in r.text
    assert "Сейчас дешевле обычного" in r.text
    assert "не видел" in web.get("/market?brand=Gucci").text
    d = web.get("/api/market?brand=Carhartt&size=L").json()
    assert d["n"] == 25 and d["median"]
    assert web.get("/api/market").json()["brands"][0]["brand"] == "Carhartt"
    r = web.get("/export/finds.csv")
    assert r.status_code == 200 and r.text.startswith("﻿")
    rows = list(csv.reader(io.StringIO(r.text.lstrip("﻿")), delimiter=";"))
    assert rows[0][0] == "Найдено" and rows[1][9] == "30,50" and rows[1][1] == "Carhartt"
    items = list(csv.reader(io.StringIO(web.get("/export/items.csv?brand=Carhartt").text.lstrip("﻿")),
                            delimiter=";"))
    assert len(items) == 26
    deals = web.get("/export/deals.csv").text
    assert "24,50" in deals                                     # прибыль 45 − 20,5
