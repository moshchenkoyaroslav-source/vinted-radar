"""Дополнительные функции опросчика: синонимы, подешевевшие, перевыложенные, глубокая проверка."""
import json
import sqlite3

from vinted_radar.db import MIGRATIONS, Database
from vinted_radar.engine.filters import evaluate, term_matches
from vinted_radar.engine.synonyms import SYNONYMS, Synonyms, parse_groups
from vinted_radar.engine.watch import Watch
from vinted_radar.notify.formatter import item_caption
from vinted_radar.util import norm_text

from .test_poller import mk, run, setup


# ------------------------------------------------------------------ синонимы
def test_synonyms_builtin_and_user():
    syn = Synonyms()
    assert "air force 1" in syn.alternatives("af1")
    assert syn.alternatives("jacke*") == ["jacke*"]          # шаблоны не расширяем
    syn.configure("bape = a bathing ape; sb, skateboarding")
    assert "a bathing ape" in syn.alternatives("bape")
    assert "skateboarding" in syn.alternatives("sb")
    assert parse_groups("x = y\nfoo;bar") == [["x", "y"]]
    syn.configure("", enabled=False)
    assert syn.alternatives("af1") == ["af1"]


def test_synonyms_in_filters():
    SYNONYMS.configure("")
    assert term_matches("af1", norm_text("Nike Air Force 1 weiß 43"))
    assert term_matches("jacket", norm_text("Carhartt Jacke Detroit"))
    assert not term_matches("af1", norm_text("Nike Air Max 90"))
    w = Watch(query="nike", include=["af1"], brand_names=["tnf"], exclude=["kinder|kids"])
    it = mk(1, title="TNF Nuptse Jacke", brand="The North Face")
    assert not evaluate(it, w).ok            # нет «af1»
    w.include = ["jacket"]
    assert evaluate(it, w).ok                # «jacke» = «jacket», «tnf» = «The North Face»
    # словари фейков без синонимов: «rep» не превращается во что-то ещё
    assert evaluate(mk(2, title="Carhartt Jacke rep"), Watch(query="x", skip_fakes=True)).ok is False


# ------------------------------------------------------------------ подешевевшие
def test_price_drop_makes_rejected_item_match(db):
    s, client, sender, notifier, poller, w = setup(db, price_to=40)
    client.pages[1] = [mk(100, price=30)]
    run(poller.run_watch(db.watch(w.id)))                      # тихий первый проход
    client.pages[1] = [mk(200, price=55), mk(100, price=30)]
    res = run(poller.run_watch(db.watch(w.id)))
    assert res.rejected and "цена 55" in res.rejected[0][1]
    client.pages[1] = [mk(200, price=39), mk(100, price=30)]
    res = run(poller.run_watch(db.watch(w.id)))
    assert [m.item.id for m in res.matched] == [200]
    m = res.matched[0]
    assert "cheaper" in m.flags and "55 → 39" in m.header
    row = db.q1("SELECT state, flags FROM watch_items WHERE item_id=200")
    assert row["state"] == "matched" and "cheaper" in json.loads(row["flags"])
    payload = json.loads(db.q1("SELECT payload FROM outbox WHERE item_id=200 AND kind='item'")[0])
    assert "Подешевело" in payload["header"]
    # ещё одно снижение уже присланной вещи → событие «ещё дешевле» (≥ 10 %)
    client.pages[1] = [mk(200, price=30), mk(100, price=30)]
    run(poller.run_watch(db.watch(w.id)))
    kinds = [r[0] for r in db.q("SELECT kind FROM outbox WHERE item_id=200")]
    assert any(k.startswith("price_drop") for k in kinds)
    # небольшое снижение (< 10 %) — без сообщения
    n = len(kinds)
    client.pages[1] = [mk(200, price=29), mk(100, price=30)]
    run(poller.run_watch(db.watch(w.id)))
    assert len(db.q("SELECT kind FROM outbox WHERE item_id=200")) == n


def test_seeded_item_that_got_cheaper(db):
    s, client, sender, notifier, poller, w = setup(db, price_to=40)
    client.pages[1] = [mk(100, price=60)]
    run(poller.run_watch(db.watch(w.id)))                      # было при первом проходе
    client.pages[1] = [mk(100, price=35)]
    res = run(poller.run_watch(db.watch(w.id)))
    assert [m.item.id for m in res.matched] == [100]


def test_price_drops_can_be_disabled(db):
    s, client, sender, notifier, poller, w = setup(db, price_to=40)
    s.set("notify_price_drops", False)
    client.pages[1] = [mk(100, price=60)]
    run(poller.run_watch(db.watch(w.id)))
    client.pages[1] = [mk(100, price=35)]
    assert run(poller.run_watch(db.watch(w.id))).matched == []


# ------------------------------------------------------------------ перевыложенные
def test_relist_same_seller_is_skipped_after_match(db):
    s, client, sender, notifier, poller, w = setup(db)
    client.pages[1] = [mk(100, title="Carhartt Detroit Jacket braun L")]
    run(poller.run_watch(db.watch(w.id)))
    client.pages[1] = [mk(200, title="Carhartt Detroit Jacket Vintage", seller="anna"),
                       mk(100, title="Carhartt Detroit Jacket braun L")]
    res = run(poller.run_watch(db.watch(w.id)))
    assert [m.item.id for m in res.matched] == [200]
    # тот же продавец удалил и выложил заново дешевле
    relisted = mk(300, title="Carhartt Detroit Jacket Vintage", seller="anna", price=35)
    relisted.seller_id = db.item(200)["seller_id"]
    client.pages[1] = [relisted]
    res = run(poller.run_watch(db.watch(w.id)))
    assert not res.matched and "перевыложено" in res.rejected[0][1]
    s.set("skip_relists", False)
    relisted2 = mk(400, title="Carhartt Detroit Jacket Vintage", price=30)
    relisted2.seller_id = relisted.seller_id
    client.pages[1] = [relisted2]
    res = run(poller.run_watch(db.watch(w.id)))
    m = res.matched[0]
    assert "relist" in m.flags and "раньше 35" in m.header


def test_relist_without_seller_needs_exact_details(db):
    s, client, sender, notifier, poller, w = setup(db)
    client.pages[1] = [mk(100)]
    run(poller.run_watch(db.watch(w.id)))
    a = mk(200, title="Carhartt Active Jacket Duck Brown")
    a.seller_id = a.seller_login = None
    client.pages[1] = [a]
    run(poller.run_watch(db.watch(w.id)))
    b = mk(300, title="Carhartt Active Jacket Duck Brown", price=41)
    b.seller_id = b.seller_login = None
    prev, same = poller.find_relist(b)
    assert prev["id"] == 200 and same is False
    c = mk(301, title="Carhartt Active Jacket Duck Brown", price=80)     # цена сильно другая
    c.seller_id = c.seller_login = None
    assert poller.find_relist(c)[0] is None
    short = mk(302, title="Nike Shirt")
    assert poller.find_relist(short)[0] is None


# ------------------------------------------------------------------ глубокая проверка
def test_deep_check_flags_scam_and_saves_description(db):
    s, client, sender, notifier, poller, w = setup(db)
    s.set("median_min_count", 5)
    client.pages[1] = [mk(i, price=60) for i in range(100, 110)]
    run(poller.run_watch(db.watch(w.id)))
    cheap = mk(200, price=15)
    cheap.seller_reviews = 0
    client.page_info = {"description": "Neu! Bitte nur per PayPal Freunde, schreib mir per WhatsApp",
                        "views": 31, "favourites": 4, "status": "active",
                        "photos": ["https://images1.vinted.net/t/a/f800/1.jpeg"]}
    client.pages[1] = [cheap] + client.pages[1]
    res = run(poller.run_watch(db.watch(w.id)))
    m = res.matched[0]
    assert m.score.tier == "steal" and client.item_pages == [cheap.url]
    assert "risk" in m.flags and "PayPal" not in m.notes[0] and "paypal freunde" in m.notes[0]
    row = db.item(200)
    assert "WhatsApp" in row["description"] and row["views"] == 31
    assert json.loads(row["photos"]) == ["https://images1.vinted.net/t/a/f800/1.jpeg"]
    payload = json.loads(db.q1("SELECT payload FROM outbox WHERE item_id=200")[0])
    assert payload["notes"] and "Осторожно" in payload["notes"][0]
    assert "Осторожно" in item_caption(cheap, notes=payload["notes"])


def test_deep_check_respects_mode_and_hourly_limit(db):
    s, client, sender, notifier, poller, w = setup(db)
    s.set("median_min_count", 5)
    s.set("deep_checks_per_hour", 2)
    client.pages[1] = [mk(i, price=60) for i in range(100, 110)]
    run(poller.run_watch(db.watch(w.id)))
    client.pages[1] = [mk(200 + i, price=10) for i in range(4)] + client.pages[1]
    run(poller.run_watch(db.watch(w.id)))
    assert len(client.item_pages) == 2
    s.set("deep_check", "off")
    poller.deep_times = []
    client.pages[1] = [mk(300, price=10)] + client.pages[1]
    run(poller.run_watch(db.watch(w.id)))
    assert len(client.item_pages) == 2


# ------------------------------------------------------------------ миграция
def test_migration_from_v1_backfills_title_norm(tmp_path):
    path = str(tmp_path / "old.db")
    con = sqlite3.connect(path)
    con.executescript(MIGRATIONS[0] + "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                      "INSERT INTO meta VALUES('schema', '1');"
                      "INSERT INTO items(id, title) VALUES(5, 'Größe M Jacke – Carhartt');")
    con.commit()
    con.close()
    d = Database(path)
    assert d.item(5)["title_norm"] == "grosse m jacke carhartt"
    assert d.q1("SELECT value FROM meta WHERE key='schema'")[0] == str(len(MIGRATIONS))
    d.close()
