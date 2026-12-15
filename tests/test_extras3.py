"""Проверка цены, фото и объявление через AI, подсказки по наблюдениям, «что в спросе», торг,
отпечатки фото, журнал и обновление из Git."""
import asyncio
import base64
import io
import json
import logging
import os
import shutil
import subprocess

import pytest

from vinted_radar.ai import IDENTIFY_SCHEMA, LISTING_SCHEMA, identify_html, listing_html
from vinted_radar.engine import photohash
from vinted_radar.engine.offer import offer_for, round_offer, suggest_offer
from vinted_radar.engine.poller import Match
from vinted_radar.engine.pricecheck import (PriceChecker, build, price_html, relevant,
                                            split_size)
from vinted_radar.engine.scoring import Score
from vinted_radar.engine.trends import hot_html, hot_keywords
from vinted_radar.engine.tuning import apply, reason_key, report_html, watch_report
from vinted_radar.engine.watch import Watch
from vinted_radar.ops import RingHandler, apply_update, check_updates, mask
from vinted_radar.util import now
from vinted_radar.vinted.errors import Blocked
from vinted_radar.vinted.item_page import parse_item_page
from vinted_radar.vinted.models import Item

from .test_ai import FakeAnthropic, make, reply
from .test_poller import FakeClient, mk, run, setup

IDENT = {"is_item": True, "summary": "Куртка Carhartt Detroit, коричневая", "brand": "Carhartt",
         "model": "Detroit Jacket", "category_ru": "куртка", "search_query": "carhartt detroit jacket",
         "broad_query": "carhartt jacke", "size_on_label": "L", "details": ["канвас", "вельветовый воротник"],
         "condition_notes": ["потёртости на манжетах"], "authenticity_checks": ["бирка с кодом модели"],
         "estimated_resale_eur": 90, "confidence": "high"}
LISTING = {"title_de": "Carhartt Detroit Jacket Braun Gr. L", "description_de": "Carhartt Detroit Jacket.\nGröße L.",
           "hashtags": ["carhartt", "workwear", "detroit jacket"], "condition_de": "Gut",
           "category_hint_ru": "Мужчины → Куртки", "price_eur": 85, "min_price_eur": 75,
           "price_reasoning_ru": "чуть ниже медианы", "measurements_to_add_ru": ["ширина подмышками"],
           "photo_tips_ru": ["бирка крупно"]}


def items_for_price(n=12, title="Carhartt Detroit Jacket", base=50):
    out = [mk(2000 + i, title=title, price=base + i * 5) for i in range(n)]
    out += [mk(2900, title="Nike Socken", brand="Nike", price=3)]     # мусор из нечёткого поиска
    return out


# ================================================================ проверка цены
def test_split_size_and_relevance():
    assert split_size("carhartt detroit jacket L") == ("carhartt detroit jacket", "L")
    assert split_size("nike air max 90") == ("nike air max 90", None)
    assert split_size("new balance 550 42") == ("new balance 550", "42")
    rel = relevant(items_for_price(), "carhartt detroit jacket")
    assert len(rel) == 12 and all("Detroit" in it.title for it in rel)


def test_build_stats_and_max_buy(db):
    pc = build("carhartt detroit jacket", items_for_price(), None, 50, db)
    assert pc.n == 12 and pc.found == 13
    assert pc.median == pytest.approx(77.5) and pc.q1 == pytest.approx(63.75)
    assert pc.realistic == pytest.approx(70.62, abs=0.01)
    assert pc.max_buy == 47                      # 70,62 / 1,5
    assert pc.cheapest[0]["price"] == 50 and len(pc.cheapest) == 5
    html = price_html(pc)
    assert "Медиана" in html and "Выгодно брать до" in html and "47,00 €" in html
    # размер: у всех L — фильтр работает; размера M нет — считаем по всем
    assert not build("carhartt detroit jacket", items_for_price(), "L", 50).size_ignored
    assert build("carhartt detroit jacket", items_for_price(), "M", 50).size_ignored


def test_sold_stats_from_radar(db):
    t = now()
    for i in range(4):
        db.upsert_item(mk(3000 + i, title="Carhartt Detroit Jacket", price=60 + i))
        db.x("UPDATE items SET status='sold', status_at=?, first_seen=? WHERE id=?",
             (t, t - (10 + i) * 3600, 3000 + i))
    pc = build("carhartt detroit jacket", items_for_price(), None, 50, db)
    assert pc.sold_n == 4 and pc.sold_median == pytest.approx(61.5)
    assert pc.sold_hours == pytest.approx(11.5)
    assert "Продано (видел радар): 4" in price_html(pc)


def test_price_checker_cache_limit_blocked(db):
    s = setup(db)[0]
    client = FakeClient()
    client.pages = {1: items_for_price()}
    pc_ = PriceChecker(db, client, s)
    res = run(pc_.check("Carhartt Detroit Jacket L"))
    assert res.size == "L" and res.n == 12 and "search_text=Carhartt" in res.url
    assert "order=relevance" in res.url
    assert db.item(2000) is not None                     # данные рынка пополнились
    run(pc_.check("carhartt detroit jacket l"))           # из памяти
    assert len(client.calls) == 1
    s.set("price_checks_per_hour", 1)
    with pytest.raises(ValueError, match="проверок в час"):
        run(pc_.check("stone island"))
    with pytest.raises(ValueError, match="пустой"):
        run(pc_.check("  und  "))
    client.blocked_until = now() + 60
    with pytest.raises(Blocked):
        run(pc_.check("levis 501"))


# ================================================================ AI: фото и объявление
def test_identify_sends_base64_and_saves_cost(db):
    fake = FakeAnthropic(reply(IDENT, tin=2000, tout=500))
    ai, *_ = make(db, fake)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
    res = run(ai.identify([png, b"\xff\xd8\xff" + b"1" * 10], "размер L"))
    assert res["verdict"]["search_query"] == "carhartt detroit jacket"
    call = fake.calls[0]
    assert call["output_config"]["format"]["schema"] == IDENTIFY_SCHEMA
    imgs = [b for b in call["messages"][0]["content"] if b["type"] == "image"]
    assert imgs[0]["source"] == {"type": "base64", "media_type": "image/png",
                                 "data": base64.b64encode(png).decode()}
    assert imgs[1]["source"]["media_type"] == "image/jpeg"
    assert "размер L" in call["messages"][0]["content"][-1]["text"]
    row = db.q1("SELECT * FROM ai_reviews WHERE kind='identify'")
    assert row["item_id"] == 0 and row["cost_usd"] > 0
    assert ai.spent_today() == pytest.approx(row["cost_usd"])
    html = identify_html(res)
    assert "Carhartt" in html and "Проверьте на месте" in html


def test_listing_for_item_cached_and_from_photo(db):
    from .test_ai import add_item
    fake = FakeAnthropic(reply(LISTING))
    ai, *_ = make(db, fake)
    add_item(db)
    db.x("INSERT INTO deals(item_id, title, bought_price, bought_at) VALUES(500, 't', 35, ?)", (now(),))
    res = run(ai.listing(500))
    call = fake.calls[0]
    assert call["output_config"]["format"]["schema"] == LISTING_SCHEMA
    text = call["messages"][0]["content"][-1]["text"]
    assert "Куплено за 35,00 €" in text and "Рынок Carhartt" in text
    assert any(b["type"] == "image" for b in call["messages"][0]["content"])   # фото по ссылкам
    assert run(ai.listing(500))["cached"] and len(fake.calls) == 1
    assert ai.last_review(500) is None                   # оценка и объявление — разные виды
    html = listing_html(res, db.item(500))
    assert "<code>Carhartt Detroit Jacket Braun Gr. L</code>" in html
    assert "#carhartt" in html and "#detroitjacket" in html and "85,00 €" in html
    pc = build("carhartt detroit jacket", items_for_price(), None, 50)
    run(ai.listing_from_photo([b"\xff\xd8\xff1"], {"verdict": IDENT}, pc, "куплено за 10 €"))
    text = fake.calls[1]["messages"][0]["content"][-1]["text"]
    assert "Detroit Jacket" in text and "медиана 77,50 €" in text and "куплено за 10 €" in text


# ================================================================ подсказки по наблюдениям
def _fill(db, wid, matched=0, rejected=0, reason="цена 80 > 50", days=3, price=40.0, start=0):
    t = now()
    for i in range(matched + rejected):
        iid = start + i
        db.upsert_item(mk(iid, price=price + (i % 20)))
        state = "matched" if i < matched else "rejected"
        db.add_watch_item(wid, iid, state, None if state == "matched" else reason)
        db.x("UPDATE watch_items SET created_at=? WHERE watch_id=? AND item_id=?",
             (t - days * 86400 * (i + 1) / (matched + rejected + 1), wid, iid))


def test_reason_key():
    assert reason_key("цена 80 > 50") == "цена выше предела"
    assert reason_key("с защитой 55 > 50") == "цена выше предела"
    assert reason_key("старое объявление (≈30 ч), поднято в выдаче") == "старое объявление, поднято в выдаче"
    assert reason_key("нет слова «detroit»") == "нет слова «…»"
    assert reason_key("размер XL не из списка") == "размер XL не из списка"


def test_tune_too_many_and_apply(db):
    w = db.save_watch(Watch(query="carhartt", interval_min=5))
    db.x("UPDATE watches SET created_at=? WHERE id=?", (now() - 5 * 86400, w.id))
    _fill(db, w.id, matched=120, rejected=10, start=10_000)
    s = setup(db)[0]
    rep = watch_report(db, s, w.id, 7)
    assert rep.matched == 120 and rep.per_day_matched > 25
    codes = [x.code for x in rep.suggestions]
    assert codes[0].startswith("p") and "od" in codes
    assert rep.suggestions[0].button.startswith("💶 Цена до")
    assert "много уведомлений" in report_html(rep)
    w2 = db.watch(w.id)
    assert apply(w2, codes[0]).startswith("цена до") and w2.price_to == float(codes[0][1:])
    assert apply(w2, "od") and w2.only_deals
    assert apply(w2, "i15") and w2.interval_min == 15
    with pytest.raises(ValueError):
        apply(w2, "zz")


def test_tune_nothing_passes_and_few_items(db):
    w = db.save_watch(Watch(query="stone island", price_to=50, interval_min=5))
    db.x("UPDATE watches SET created_at=? WHERE id=?", (now() - 5 * 86400, w.id))
    _fill(db, w.id, rejected=9, price=80, start=20_000)
    s = setup(db)[0]
    rep = watch_report(db, s, w.id, 7)
    texts = " ".join(x.text for x in rep.suggestions)
    assert "ничего не подошло" in texts and "цена выше предела" in texts
    price_tip = next(x for x in rep.suggestions if x.code.startswith("p"))
    assert float(price_tip.code[1:]) > 50
    assert any(x.code == "i15" for x in rep.suggestions)      # ~3 новых в день при опросе раз в 5 мин


# ================================================================ что в спросе
def test_hot_keywords(db):
    t = now()
    n = 0
    for title, likes, cnt in (("Carhartt Detroit Jacket braun", 30, 8), ("Carhartt Hoodie grau", 2, 10),
                              ("Carhartt Beanie", 1, 6)):
        for i in range(cnt):
            n += 1
            db.upsert_item(mk(40_000 + n, title=title, likes=likes, price=50 + i))
            db.x("UPDATE items SET first_seen=?, last_seen=? WHERE id=?", (t - 2 * 86400, t, 40_000 + n))
    db.x("UPDATE items SET status='sold' WHERE id=40001")
    hot, base = hot_keywords(db, 14, min_count=6)
    assert hot[0].keyword == "detroit jacket" and hot[0].n == 8 and hot[0].sold == 1
    assert hot[0].likes_day == pytest.approx(15.0) and hot[0].ratio > 1
    kws = [h.keyword for h in hot]
    assert "carhartt" not in kws and "detroit" not in kws          # бренд и части фразы убраны
    assert base is not None
    html = hot_html(hot, base)
    assert "detroit jacket" in html and "/price" in html
    assert "мало данных" in hot_html([], None)


# ================================================================ торг
def _row(db, iid, price=50.0, likes=0, age_days=0.0, title="Carhartt Jacke"):
    db.upsert_item(mk(iid, title=title, price=price, likes=likes))
    db.x("UPDATE items SET first_seen=? WHERE id=?", (now() - age_days * 86400, iid))
    return db.item(iid)


def test_offer_rules(db):
    assert round_offer(13.74) == 13.5 and round_offer(47.9) == 47 and round_offer(128) == 125
    fresh = suggest_offer(_row(db, 1, likes=5), median=50)
    assert fresh["discount"] == 10 and fresh["offer"] == 45
    assert "Hallo!" in fresh["message_de"] and "45 €" in fresh["message_de"]
    old = suggest_offer(_row(db, 2, likes=1, age_days=20), median=40)
    assert old["discount"] >= 30 and "висит" in " ".join(old["reasons"])
    steal = suggest_offer(_row(db, 3), tier="steal")
    assert steal["discount"] == 0 and not steal["message_de"] and "купить сразу" in steal["advice"]
    popular = suggest_offer(_row(db, 4, likes=15), median=50)
    assert popular["offer"] == 47 and popular["discount"] == 6      # −5 %, округлено до евро


def test_offer_for_uses_watch_median(db):
    _row(db, 77, price=60)
    w = db.save_watch(Watch(query="x"))
    db.add_watch_item(w.id, 77, "matched", None, [], -10.0, None, 55.0)
    res, row = offer_for(db, None, 77)
    assert row["id"] == 77 and "дороже медианы" in " ".join(res["reasons"])


# ================================================================ отпечатки фото
def _img(seed: int, size=(120, 160), fmt="WEBP") -> bytes:
    """Похоже на фото вещи: фон-градиент и несколько фигур, зависящих от seed."""
    import random

    from PIL import Image, ImageDraw
    rnd = random.Random(seed)
    w, h = 300, 400
    im = Image.linear_gradient("L").resize((w, h)).convert("RGB")
    d = ImageDraw.Draw(im)
    for _ in range(5):
        x, y = rnd.randint(0, w - 80), rnd.randint(0, h - 80)
        d.ellipse([x, y, x + rnd.randint(40, 160), y + rnd.randint(40, 160)],
                  fill=tuple(rnd.randint(0, 255) for _ in range(3)))
    im = im.resize(size)
    out = io.BytesIO()
    im.save(out, fmt, quality=80)
    return out.getvalue()


def test_dhash_same_and_different():
    pytest.importorskip("PIL")
    a, b = _img(3), _img(3, (240, 320), "JPEG")       # то же фото: другой размер и формат
    ha, hb, hc = photohash.dhash(a), photohash.dhash(b), photohash.dhash(_img(11))
    assert photohash.distance(ha, hb) <= photohash.MAX_DISTANCE
    assert photohash.distance(ha, hc) > photohash.MAX_DISTANCE
    assert photohash.from_db(photohash.to_db(2**64 - 1)) == 2**64 - 1
    assert photohash.dhash(b"not an image") is None


class ImgClient(FakeClient):
    def __init__(self, images):
        super().__init__()
        self.images = images

    async def fetch_image(self, url):
        return self.images[url]


def test_photo_check_flags_stolen_photos_and_relists(db):
    pytest.importorskip("PIL")
    s = setup(db)[0]
    img = _img(5)
    client = ImgClient({"https://images1.vinted.net/a.webp": img, "https://images1.vinted.net/b.webp": img,
                        "https://images1.vinted.net/c.webp": img})
    checker = photohash.PhotoChecker(db, client, s)
    w = Watch(id=1, query="x")

    def match(iid, seller_id, url):
        it = Item(id=iid, title="Jacke", price=30, photo=url, seller_id=seller_id,
                  seller_login=f"user{seller_id}")
        db.upsert_item(it)
        return Match(w, it, Score())

    first = match(1, 10, "https://images1.vinted.net/a.webp")
    run(checker.check(first))
    assert first.flags == [] and db.q1("SELECT COUNT(*) FROM photo_hashes")[0] == 1
    thief = match(2, 20, "https://images1.vinted.net/b.webp")
    run(checker.check(thief))
    assert "photo_dupe" in thief.flags and "user10" in thief.notes[0]
    again = match(3, 10, "https://images1.vinted.net/c.webp")
    run(checker.check(again))
    assert "relist" in again.flags and again.header.startswith("♻️ Те же фото")
    s.set("photo_check", "off")
    assert not checker.wanted(match(4, 30, "https://images1.vinted.net/a.webp"))


def test_poller_runs_photo_check(db):
    pytest.importorskip("PIL")
    s, client, sender, notifier, poller, w = setup(db)
    img = _img(7)
    client.fetch_image = lambda url: asyncio.sleep(0, img)
    old = mk(1, seller="other")
    old.seller_id = 99
    db.upsert_item(old)
    poller.photos.remember(1, photohash.dhash(img), 99, "other")
    run(poller.run_watch(w))                                  # тихий проход
    new = mk(5000, price=20)
    new.photo = "https://images1.vinted.net/x.webp"
    client.pages[1].insert(0, new)
    res = run(poller.run_watch(db.watch(w.id)))
    m = res.matched[0]
    assert "photo_dupe" in m.flags
    assert "photo_dupe" in json.loads(db.q1("SELECT flags FROM watch_items WHERE item_id=5000")[0])


# ================================================================ журнал и обновление
def test_mask_and_ring_handler():
    text = ("https://user:ghp_abcdefghijklmnopqrstuvwx1234@github.com/x 123456789:AAAbbbCCCdddEEEfffGGGhhhIIIjjjKKK "
            "sk-ant-api03-SECRETSECRET")
    m = mask(text)
    assert "ghp_" not in m and "AAAbbb" not in m and "SECRETSECRET" not in m
    assert "https://***@github.com" in m
    h = RingHandler(5)
    log = logging.getLogger("test.ring")
    log.addHandler(h)
    log.setLevel(logging.INFO)
    for i in range(7):
        log.info("строка %d", i)
    log.warning("беда")
    log.removeHandler(h)
    assert len(h.tail(10)) == 5 and "беда" in h.tail(10)[-1]
    assert len(h.tail(10, logging.WARNING)) == 1


@pytest.mark.skipif(not shutil.which("git"), reason="нужен git")
def test_check_and_apply_update(tmp_path):
    def git(*a, cwd):
        subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True,
                       env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e",
                                GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e"))
    remote, dev, pi = tmp_path / "remote.git", tmp_path / "dev", tmp_path / "pi"
    git("init", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    git("clone", str(remote), str(dev), cwd=tmp_path)
    (dev / "requirements.txt").write_text("")
    (dev / "a.txt").write_text("1")
    git("add", ".", cwd=dev)
    git("commit", "-m", "first", cwd=dev)
    git("push", "origin", "HEAD:main", cwd=dev)
    git("clone", str(remote), str(pi), cwd=tmp_path)
    info = asyncio.run(check_updates(str(pi)))
    assert info["ok"] and info["commits"] == [] and info["branch"] == "main"
    (dev / "a.txt").write_text("2")
    git("commit", "-am", "Новая функция", cwd=dev)
    git("push", "origin", "HEAD:main", cwd=dev)
    info = asyncio.run(check_updates(str(pi)))
    assert len(info["commits"]) == 1 and "Новая функция" in info["commits"][0] and not info["dirty"]
    res = asyncio.run(apply_update(str(pi)))
    assert res["ok"] and (pi / "a.txt").read_text() == "2" and res["version"] == info["remote"]
    assert not asyncio.run(check_updates(str(tmp_path)))["ok"]          # не Git-копия


# ================================================================ страница вещи
def test_item_page_title_brand_size_photo():
    page = ('<html><head><meta property="og:title" content="Carhartt Detroit Jacket Braun - Größe L | Vinted">'
            '<meta property="og:image" content="https://images1.vinted.net/t/abc/f800/1.webp?s=x">'
            '</head><body><script>{"item":{"brand_dto":{"id":"362","title":"Carhartt"},'
            '"price":{"amount":"64.9"}}}</script></body></html>')
    info = parse_item_page(page)
    assert info["title"] == "Carhartt Detroit Jacket Braun" and info["size"] == "L"
    assert info["brand"] == "Carhartt" and info["price"] == 64.9
    assert info["photo"].startswith("https://images1.vinted.net/")


def test_item_page_summary_size_and_condition():
    """Блок summary (как на vinted.de, 12.2026): размер и состояние, даже если их нет в og:title."""
    summary = ('{"data":{"item_id":"1","lines":[{"elements":[{"style":"title","type":"text",'
               '"value":"Carhartt jas"}],"max_lines":4},{"elements":[{"style":"body","type":"text",'
               '"value":"M"},{"style":"body","type":"text","value":"Sehr gut"},{"code":"summary_brand",'
               '"id":"362","style":"body","type":"navigational","url":"/brand/362-carhartt",'
               '"value":"Carhartt"},{"style":"body","type":"text","value":"Hochgeladen 1 h"}],'
               '"max_lines":4}]},"exposures":[],"name":"summary","section":"sidebar"}')
    page = ('<html><head><meta property="og:title" content="Carhartt jas | Vinted"></head><body>'
            '<script>self.__next_f.push([1,"' + summary.replace('"', '\\"') + '"])</script></body></html>')
    info = parse_item_page(page)
    assert info["title"] == "Carhartt jas" and info["size"] == "M"
    assert info["condition"] == "Sehr gut" and info["condition_id"] == 2
    # без размера (сумка): первым идёт состояние
    page2 = page.replace('{\\"style\\":\\"body\\",\\"type\\":\\"text\\",\\"value\\":\\"M\\"},', '')
    assert page2 != page
    info = parse_item_page(page2)
    assert "size" not in info and info["condition_id"] == 2
