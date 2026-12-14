from vinted_radar.engine.filters import Blocklist, evaluate, term_matches
from vinted_radar.engine.idclock import IdClock
from vinted_radar.engine.watch import Watch
from vinted_radar.util import norm_text
from vinted_radar.vinted.models import Item
from vinted_radar.vinted.url_parser import UrlError, parse_vinted_url


def item(**kw):
    base = dict(id=1, title="Carhartt Detroit Jacket", brand="Carhartt", size="L",
                condition="Very good", price=45.0, total_price=48.95)
    base.update(kw)
    return Item(**base).finalize()


def test_url_parser():
    w, dom = parse_vinted_url("https://www.vinted.de/catalog?search_text=carhartt%20jacket"
                              "&brand_ids[]=362&brand_ids[]=872289&size_ids[]=208&status_ids[]=2"
                              "&price_to=60&catalog[]=1206&order=newest_first")
    assert dom == "vinted.de"
    assert w.query == "carhartt jacket" and w.brand_ids == [362, 872289]
    assert w.size_ids == [208] and w.status_ids == [2] and w.catalog_ids == [1206]
    assert w.price_to == 60.0


def test_url_parser_new_style_and_paths():
    w, _ = parse_vinted_url("https://www.vinted.de/brand/53-nike?attribute_ids[size]=208,209")
    assert w.brand_ids == [53] and w.size_ids == [208, 209] and w.brand_names == ["Nike"]
    w, _ = parse_vinted_url("look: https://www.vinted.fr/catalog/1206-jackets?price_to=50")
    assert w.catalog_ids == [1206]
    try:
        parse_vinted_url("https://example.com/catalog?search_text=x")
        assert False
    except UrlError:
        pass


def test_watch_params():
    w = Watch(query="nike", brand_ids=[53, 14], price_to=30, size_ids=[208]).normalize()
    html = w.html_params(2)
    assert ("brand_ids[]", "14") in html and ("brand_ids[]", "53") in html
    assert ("page", "2") in html and ("price_to", "30") in html
    api = dict(w.api_params())
    assert api["attribute_ids[brand]"] == "14,53" and api["price_to"] == "30.00"
    assert api["per_page"] == "96"


def test_terms():
    t = norm_text("Nike Air Force 1 '07 low weiß")
    assert term_matches("air force 1", t)
    assert term_matches("af1|air force", t)
    assert term_matches("wei*", t)
    assert not term_matches("air max", t)
    assert not term_matches("for", t)


def test_brand_filter():
    w = Watch(brand_names=["Carhartt"]).normalize()
    assert evaluate(item(brand="Carhartt WIP"), w).ok
    v = evaluate(item(brand="Dickies"), w)
    assert not v.ok and "другой бренд" in v.reasons[0]


def test_price_size_condition():
    w = Watch(price_to=40, size_labels=["M", "L"], status_ids=[6, 1]).normalize()
    v = evaluate(item(), w)
    assert not v.ok and len(v.reasons) == 2  # цена и состояние; размер L подходит
    assert evaluate(item(price=30, condition="New with tags"), w).ok
    assert not evaluate(item(price=30, size="XL", condition="New with tags"), w).ok


def test_words_fakes_damage():
    w = Watch(include=["jacket|jacke"], exclude=["kids"]).normalize()
    assert evaluate(item(), w).ok
    assert not evaluate(item(title="Carhartt Kids Jacket"), w).ok
    assert not evaluate(item(title="Carhartt Hoodie"), w).ok
    v = evaluate(item(title="Carhartt jacket replica 1:1"), w)
    assert not v.ok and "фейк" in v.reasons[0]
    v = evaluate(item(title="Carhartt jacket kleines Loch"), w)
    assert v.ok and "damaged" in v.flags
    w.skip_damaged = True
    assert not evaluate(item(title="Carhartt jacket kleines Loch"), w).ok


def test_blocklist_and_hidden():
    b = Blocklist(sellers={"bad_guy"}, words=["bundle"])
    w = Watch().normalize()
    assert not evaluate(item(seller_login="Bad_Guy"), w, b).ok
    assert not evaluate(item(title="Carhartt bundle 3 jackets"), w, b).ok
    assert not evaluate(item(), w, b, hidden={1}).ok


def test_age_filter_and_clock():
    c = IdClock()
    c.observe(1_000_000, ts=1000)
    c.observe(1_000_000 + 170 * 3600, ts=1000 + 3600)
    assert abs(c.rate - 170) < 1
    age = c.age_seconds(1_000_000, ts=1000 + 3600)
    assert 3500 < age < 3700
    w = Watch(max_age_hours=0.5).normalize()
    assert not evaluate(item(), w, age_s=age).ok
    assert evaluate(item(), w, age_s=60).ok


def test_seller_rules_need_lookup():
    w = Watch(seller_min_rating=4.5).normalize()
    v = evaluate(item(), w)
    assert v.ok and v.needs_seller
    assert not evaluate(item(seller_rating=3.9, seller_reviews=10), w).ok
