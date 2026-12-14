from vinted_radar.util import parse_money, norm_text
from vinted_radar.vinted.catalog_api import parse_api_response
from vinted_radar.vinted.catalog_html import decode_flight, parse_catalog_html, parse_label
from vinted_radar.vinted.models import condition_id
from vinted_radar.vinted.item_page import parse_item_page

BASE = "https://www.vinted.de"


def test_parse_money():
    assert parse_money("7.00 €") == 7.0
    assert parse_money("12,50 €") == 12.5
    assert parse_money("1.234,56 €") == 1234.56
    assert parse_money("1,234.56") == 1234.56
    assert parse_money({"amount": "3.5"}) == 3.5
    assert parse_money("€ 99") == 99.0
    assert parse_money(None) is None
    assert parse_money("abc") is None


def test_norm_text():
    assert norm_text("Gürtel, Straße!") == "gurtel strasse"
    assert norm_text("Abîmé 1:1") == "abime 1 1"


def test_condition_ids():
    assert condition_id("New with tags") == 6
    assert condition_id("Neu ohne Etikett") == 1
    assert condition_id("Very good") == 2
    assert condition_id("Sehr gut") == 2
    assert condition_id("Good") == 3
    assert condition_id("Gut") == 3
    assert condition_id("Zufriedenstellend") == 4
    assert condition_id("???") is None


def test_label():
    f = parse_label("Gürtel, schwarz, brand: Boss, condition: New with tags, 12,50 €, 14,00 €")
    assert f["title"] == "Gürtel, schwarz" and f["brand"] == "Boss" and f["size"] is None
    assert (f["price"], f["total"], f["currency"]) == (12.5, 14.0, "EUR")


def test_catalog_html(catalog_html):
    items = parse_catalog_html(catalog_html, BASE)
    assert [i.id for i in items] == [11215408202, 11215409366, 11215405962, 11215401111]
    a = items[0]
    assert a.title == "Nike Shirt" and a.brand == "Nike" and a.size == "M"
    assert a.condition_id == 2 and a.price == 10.0 and a.total_price == 11.2
    assert a.favourites == 0
    assert a.url == BASE + "/items/11215408202-nike-shirt"
    assert a.photo.startswith("https://images1.vinted.net/")
    assert items[2].favourites == 5
    assert items[3].brand == "Hugo Boss" and items[3].price == 12.5


def test_flight_decode(catalog_html):
    assert '"productItem"' in decode_flight(catalog_html)


def test_api_parser(api_json):
    items = parse_api_response(api_json, BASE)
    assert len(items) == 2
    a, b = items
    assert a.price == 45.0 and a.total_price == 48.95 and a.brand == "Carhartt"
    assert a.condition_id == 2 and a.views == 41 and a.seller_rating == 4.9
    assert a.seller_reviews == 128 and a.extra["photo_ts"] == 1765700000
    assert b.url == BASE + "/items/7002-carhartt-wip-hoodie"
    assert b.total_price == 26.95 and b.brand == "Carhartt WIP"
    assert b.size == "M" and b.condition_id == 3


def test_item_page():
    page = ('<html><a href="/member/555-anna">anna</a><script>self.__next_f.push([1,'
            '"{\\"item\\":{\\"favourite_count\\":12,\\"view_count\\":300,\\"is_closed\\":true,'
            '\\"is_reserved\\":false,\\"price\\":{\\"amount\\":\\"40.0\\"}}}"])</script></html>')
    info = parse_item_page(page)
    assert info["favourites"] == 12 and info["views"] == 300
    assert info["status"] == "sold" and info["price"] == 40.0 and info["seller_id"] == 555
