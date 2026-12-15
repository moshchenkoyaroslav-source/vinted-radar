import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vinted_radar.config import Settings  # noqa: E402
from vinted_radar.db import Database  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def card_html(iid, title, brand, cond, size, price, total, photo=True):
    label = ", ".join(x for x in [title, f"brand: {brand}" if brand else None,
                                  f"condition: {cond}" if cond else None,
                                  f"size: {size}" if size else None,
                                  f"{price} €", f"{total} €"] if x)
    img = (f'<img src="https://images1.vinted.net/t/{iid}/310x430/a.webp?s=1" alt="{label}" '
           f'class="web_ui__Image__content" data-testid="product-item-id-{iid}--image--img"/>'
           if photo else "")
    slug = title.lower().replace(" ", "-")
    return (f'<div data-testid="grid-item" class="HmDNda_feed-grid__item">'
            f'<div class="NoC3Da_new-item-box__container" data-testid="product-item-id-{iid}">'
            f'<div data-testid="product-item-id-{iid}--image">{img}</div>'
            f'<a href="/items/{iid}-{slug}?referrer=catalog" '
            f'data-testid="product-item-id-{iid}--overlay-link"><span hidden="">{label}</span>'
            f'<div class="u-flexbox" title="{label}" aria-hidden="true"></div></a>'
            f'<button aria-label="Add to favourites" data-testid="product-item-id-{iid}--favourite">'
            f'</button></div></div>')


def make_catalog_html(rows):
    """rows: (id, title, brand, cond, size, price, total, likes)."""
    cards = "".join(card_html(*r[:7]) for r in rows)
    items = [{"id": r[0], "productItem": {
        "id": r[0], "title": r[1], "url": f"/items/{r[0]}-x", "favouriteCount": r[7],
        "price": {"amount": f"{float(r[5].replace(',', '.')):.2f}", "currencyCode": "EUR"},
        "serviceFee": {"amount": "1.20", "currencyCode": "EUR"}, "thumbnail": "$undefined"},
        "searchSignals": "$undefined"} for r in rows]
    payload = '1:["$","div",null,{"items":{"items":' + json.dumps(items) + '}}]\n'
    script = "<script>self.__next_f.push([1," + json.dumps(payload) + "])</script>"
    return ("<!DOCTYPE html><html><head><title>Vinted</title></head><body>"
            f'<div class="HmDNda_feed-grid">{cards}</div>{script}</body></html>')


SAMPLE_ROWS = [
    (11215408202, "Nike Shirt", "Nike", "Very good", "M", "10.00", "11.20", 0),
    (11215409366, "Sweat Nike homme rose saumon – Taille S", "Nike", "Very good", "S",
     "13.00", "14.35", 2),
    (11215405962, "Nike Jacke XL", "Nike", "Good", "XL", "45.00", "48.95", 5),
    (11215401111, "Gürtel, schwarz", "Hugo Boss", "New with tags", None, "12,50", "14,00", 1),
]


@pytest.fixture
def catalog_html():
    return make_catalog_html(SAMPLE_ROWS)


@pytest.fixture
def api_json():
    with open(os.path.join(FIX, "svc_catalogue_sample.json"), encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture
def db():
    d = Database(":memory:")
    yield d
    d.close()


@pytest.fixture
def settings(db):
    return Settings(db)


@pytest.fixture
def tg(tmp_path):
    """Приложение + Telegram-бот на поддельной сессии aiogram (без сети)."""
    pytest.importorskip("aiogram")
    from .test_telegram import make_tg
    yield from make_tg(tmp_path)


@pytest.fixture
def ctx(tmp_path):
    """Приложение для веб-тестов: поддельный клиент Vinted, без Telegram."""
    pytest.importorskip("fastapi")
    from .test_web import make_ctx
    yield from make_ctx(tmp_path)


@pytest.fixture
def web(ctx):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from vinted_radar.web.app import create_app
    return TestClient(create_app(ctx))
