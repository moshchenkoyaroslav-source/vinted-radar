"""Клиент против локального сервера, который притворяется Vinted."""
import asyncio
import time

from aiohttp import web

from tests.conftest import SAMPLE_ROWS, make_catalog_html
from vinted_radar.engine.watch import Watch
from vinted_radar.vinted.client import VintedClient
from vinted_radar.vinted.errors import Blocked


async def start_server(state):
    async def home(request):
        state["home"] += 1
        resp = web.Response(text="<html>home</html>", content_type="text/html")
        resp.set_cookie("access_token_web", "tok")
        resp.set_cookie("anon_id", "anon-1")
        resp.set_cookie("anonymous-iso-locale", "de-DE")
        return resp

    async def catalog(request):
        state["catalog"] += 1
        state["catalog_q"] = dict(request.query)
        if state.get("catalog_status", 200) != 200:
            return web.Response(status=state["catalog_status"], text="no")
        return web.Response(text=make_catalog_html(SAMPLE_ROWS), content_type="text/html")

    async def api(request):
        state["api"] += 1
        state["api_headers"] = dict(request.headers)
        state["api_q"] = list(request.query.items())
        st = state.get("api_status", 200)
        if st != 200:
            return web.Response(status=st, text="{}")
        return web.json_response({"items": [{"id": 9, "title": "X", "price": "5.0",
                                             "brand_title": "Nike"}]})

    app = web.Application()
    app.router.add_get("/", home)
    app.router.add_get("/catalog", catalog)
    app.router.add_get("/svc-catalogue/items", api)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}"


def make_client(base):
    c = VintedClient(min_gap=0.01)
    c.www = base
    c.api = base
    return c


def test_client_end_to_end():
    async def go():
        state = {"home": 0, "catalog": 0, "api": 0}
        runner, base = await start_server(state)
        c = make_client(base)
        try:
            w = Watch(query="nike", brand_ids=[53], price_to=30).normalize()
            items = await c.search(w)
            assert c.last_source == "api" and items[0].id == 9
            h = state["api_headers"]
            assert h["X-Anon-Id"] == "anon-1" and h["Locale"] == "de-DE"
            assert "access_token_web=tok" in h["Cookie"]
            assert ("attribute_ids[brand]", "53") in state["api_q"]
            # API «пропал» → автоматически HTML
            state["api_status"] = 404
            items = await c.search(w)
            assert c.last_source == "html" and len(items) == 4
            assert state["catalog_q"]["brand_ids[]"] == "53"
            # пока API помечен плохим — сразу HTML
            api_calls = state["api"]
            await c.search(w)
            assert state["api"] == api_calls
            # 403 на HTML → Blocked и пауза
            state["catalog_status"] = 403
            try:
                await c.search_html(w)
                assert False
            except Blocked:
                pass
            assert c.blocked_until > time.time() + 500
            try:
                await c.search_html(w)
                assert False
            except Blocked as e:
                assert "пауза" in str(e)
            assert state["home"] == 1
        finally:
            await c.close()
            await runner.cleanup()
    asyncio.new_event_loop().run_until_complete(go())


def test_auto_falls_back_to_html_when_api_host_unreachable():
    async def go():
        state = {"home": 0, "catalog": 0, "api": 0}
        runner, base = await start_server(state)
        c = make_client(base)
        c.api = "http://127.0.0.1:9"          # закрытый порт: как будто api.* заблокирован в сети
        try:
            items = await c.search(Watch(query="nike").normalize())
            assert c.last_source == "html" and len(items) == 4
            assert c.api_bad_until > time.time() + 3600 and c.blocked_until == 0
        finally:
            await c.close()
            await runner.cleanup()
    asyncio.new_event_loop().run_until_complete(go())
