"""Удобство веб-форм: варианты кликом, категории по названию, цвета и материалы Vinted."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from vinted_radar.vinted import catalogs  # noqa: E402
from vinted_radar.vinted.client import parse_facets  # noqa: E402
from vinted_radar.web import choices  # noqa: E402

from .test_poller import mk  # noqa: E402


# ------------------------------------------------------------------ категории
def test_catalog_tree_loaded_and_labels():
    assert len(catalogs.tree()) > 1000
    assert catalogs.path(2052)[0] == "Herren"
    assert catalogs.label(2052).startswith("Herren › ")
    assert catalogs.label(999999999) == "999999999"
    assert catalogs.label("x") == "x"


@pytest.mark.parametrize("q, root, word", [
    ("мужские куртки", "Herren", "Jacken"),
    ("herren jacke", "Herren", "Jacken"),
    ("damen jeans", "Damen", "Jeans"),
    ("кроссовки", None, "Sneaker"),
])
def test_catalog_search_understands_russian_and_german(q, root, word):
    res = catalogs.search(q)
    assert res, q
    top = res[0]
    assert word.lower() in top["path"].lower()
    if root:
        assert top["path"].startswith(root)
    assert {"id", "title", "path", "label", "leaf"} <= set(top)


def test_catalog_search_by_id_and_empty():
    assert catalogs.search("2052")[0]["id"] == 2052
    assert catalogs.search("") == []
    assert catalogs.search("zzzzqqq") == []


def test_api_catalogs(web):
    r = web.get("/api/catalogs", params={"q": "мужские куртки"}).json()
    assert r and r[0]["path"].startswith("Herren")
    labels = web.get("/api/catalogs", params={"ids": "2052, abc,5"}).json()
    assert [x["id"] for x in labels] == [2052, 5]
    assert labels[1]["label"] == "Herren"


# ------------------------------------------------------------------ цвета / материалы
def test_parse_facets_finds_options_anywhere():
    assert parse_facets({"options": [{"id": 1, "title": "Schwarz", "hex": "000000"}]}) == [
        {"id": 1, "title": "Schwarz", "hex": "#000000"}]
    nested = {"facets": [{"code": "color", "options": [{"id": 3, "name": "Grau", "hex": "bad"},
                                                        {"id": 12, "title": "Weiß"}]}]}
    assert parse_facets(nested) == [{"id": 3, "title": "Grau"}, {"id": 12, "title": "Weiß"}]
    assert parse_facets({"nothing": True}) == []


def test_api_facets_cached(ctx, web):
    calls = []

    async def facets(code):
        calls.append(code)
        return [{"id": 1, "title": "Schwarz"}]
    ctx.client.facets = facets
    assert web.get("/api/facets/color").json() == [{"id": 1, "title": "Schwarz"}]
    assert web.get("/api/facets/color").json()[0]["title"] == "Schwarz"
    assert calls == ["color"]                         # второй раз — из кэша
    assert ctx.db.get_setting("cache_facets_color")[1][0]["id"] == 1
    assert web.get("/api/facets/size").status_code == 404


def test_api_facets_error_and_stale_fallback(ctx, web):
    async def broken(code):
        raise RuntimeError("HTTP 403")
    ctx.client.facets = broken
    r = web.get("/api/facets/material")
    assert r.status_code == 502 and "403" in r.json()["error"]
    ctx.db.set_setting("cache_facets_material", [1.0, [{"id": 7, "title": "Wolle"}]])  # старый кэш
    r = web.get("/api/facets/material")
    assert r.status_code == 200 and r.json()[0]["title"] == "Wolle"


# ------------------------------------------------------------------ формы
def test_watch_form_has_pick_lists(ctx, web):
    for i in range(3):
        ctx.db.upsert_item(mk(2000 + i, brand="Stüssy"))
    from vinted_radar.engine.watch import Watch
    w = ctx.db.save_watch(Watch(name="x", query="jacke", catalog_ids=[2052], size_labels=["L"]))
    html = web.get(f"/watches/{w.id}/edit").text
    assert 'data-for="size_labels"' in html and 'data-v="XL"' in html and 'data-v="W32"' in html
    assert 'data-for="seller_countries"' in html and 'data-v="AT"' in html
    assert 'data-for="exclude"' in html and "kinder|kids|junior" in html
    assert 'data-v="Carhartt"' in html                # популярный бренд из пресетов
    assert 'data-v="Stüssy"' in html                  # бренд, который уже встречался в базе
    assert "Herren › Jacken" in html                  # подпись выбранной категории
    assert 'data-facet="color"' in html
    assert "/static/app.js" in web.get("/watches/new").text


def test_form_still_accepts_typed_values(ctx, web):
    r = web.post("/watches/save", data={"name": "t", "query": "jacke", "size_labels": "L, 42.5",
                                        "seller_countries": "de, *", "catalog_ids": "2052",
                                        "interval_min": "10", "deliver": "instant", "active": "on"},
                 follow_redirects=False)
    assert r.status_code == 303
    w = ctx.db.watches()[-1]
    assert w.size_labels == ["L", "42.5"]
    assert w.seller_countries == ["DE", "*"]
    assert w.catalog_ids == [2052]


def test_settings_selects_and_chips(ctx, web):
    html = web.get("/settings").text
    assert '<select name="source">' in html
    assert '<select name="quiet_mode">' in html and '<select name="timezone">' in html
    assert '<option value="6" selected>воскресенье</option>' in html
    assert 'data-for="quiet_hours" data-single' in html
    assert 'data-for="seller_countries"' in html
    r = web.post("/settings/save", data={"source": "html", "weekly_report_day": "-1",
                                         "timezone": "Europe/Stockholm"}, follow_redirects=False)
    assert r.status_code == 303
    assert ctx.settings["source"] == "html"
    assert ctx.settings["weekly_report_day"] == -1
    assert ctx.settings["timezone"] == "Europe/Stockholm"
    assert '<option value="Europe/Stockholm" selected>' in web.get("/settings").text


def test_choice_options_keep_unknown_value():
    opts = choices.choice_options("timezone", "Asia/Tokyo")
    assert opts[0] == ("Asia/Tokyo", "Asia/Tokyo (текущее)")
    assert ("Europe/Berlin", "Europe/Berlin") in opts
    assert choices.choice_options("deal_pct", 20) == []
    assert "Carhartt" in choices.popular_brands()


def test_deals_form_brand_suggestions(web):
    html = web.get("/deals").text
    assert '<datalist id="brand-list">' in html and 'list="brand-list"' in html
