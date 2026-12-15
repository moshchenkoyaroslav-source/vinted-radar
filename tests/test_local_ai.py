"""Без модели и с локальной моделью (Ollama): объявление по шаблону, запрос к /api/chat, ошибки."""
import base64
import io
import json

import pytest
from aiohttp import web as aweb

from vinted_radar.ai import (IDENTIFY_SCHEMA, LISTING_SCHEMA, AiAdvisor, AiError, _fill_defaults,
                             listing_html)
from vinted_radar.engine.listing import hashtags, make_listing, nice_price, seller_price
from vinted_radar.engine.pricecheck import build
from vinted_radar.engine.scoring import Scorer
from vinted_radar.util import now

from .test_ai import add_item
from .test_extras3 import IDENT, LISTING, items_for_price
from .test_poller import run, setup


# ================================================================ шаблон без модели
def test_make_listing_template():
    v = make_listing("Detroit Jacket braun", "Carhartt", "L", 2, median=80.0, q1=60.0, n=14,
                     bought=30.0, basis="Carhartt L")
    assert v["title_de"] == "Carhartt Detroit Jacket braun Gr. L"
    assert "Größe: L" in v["description_de"] and "kaum getragen" in v["description_de"]
    assert v["condition_de"] == "Sehr gut"
    assert v["price_eur"] == 70 and v["min_price_eur"] == nice_price(70 * 0.85)
    assert "медиана 80,00 €" in v["price_reasoning_ru"] and "наценка" in v["price_reasoning_ru"]
    assert set(v) == set(LISTING_SCHEMA["properties"])       # тот же вид, что у модели
    assert v["hashtags"][:3] == ["carhartt", "detroit", "jacket"]
    # без цен рынка — подсказка /price, без выдуманной цены
    v = make_listing("Levi's 501 W32", None, None, None)
    assert v["price_eur"] is None and "/price" in v["price_reasoning_ru"]
    assert "состояние" in v["measurements_to_add_ru"][0]
    assert seller_price(43.0) == pytest.approx(40.286, abs=0.01)
    assert nice_price(7.3) == 7.5 and nice_price(123) == 125
    assert "schwarz" not in hashtags("Nike Air Max schwarz 42", "Nike")


def test_listing_without_model_uses_template(db):
    s, client, *_ = setup(db)
    ai = AiAdvisor(db, s, vinted=client, scorer=Scorer(db, s))
    assert ai.provider == "off" and not ai.available
    add_item(db)
    db.x("INSERT INTO deals(item_id, title, bought_price, bought_at) VALUES(500, 't', 35, ?)", (now(),))
    res = run(ai.listing(500))
    v = res["verdict"]
    assert res["model"] == "шаблон" and res["cost"] == 0
    assert v["title_de"].startswith("Carhartt") and "Gr. L" in v["title_de"]
    assert v["price_eur"] and 50 <= v["price_eur"] <= 90           # рынок 70–89 € (с защитой)
    assert "куплено за 35,00 €" in v["price_reasoning_ru"]
    html = listing_html(res, db.item(500))
    assert "по шаблону, без модели" in html and v["title_de"] in html
    with pytest.raises(AiError, match="нет в базе"):
        run(ai.listing(123456))
    # объявление по фото без модели — из распознанного вручную и цен рынка
    pc = build("carhartt detroit jacket", items_for_price(), None, 50)
    res = ai.template_from_photo({"verdict": IDENT}, pc)
    assert res["verdict"]["title_de"] == "Carhartt Detroit Jacket Gr. L"
    assert res["verdict"]["price_eur"] and "«carhartt detroit jacket»" in res["verdict"]["price_reasoning_ru"]


def test_fill_defaults_for_small_models():
    v = _fill_defaults({"is_item": True, "brand": "Nike"}, IDENTIFY_SCHEMA)
    assert v["details"] == [] and v["summary"] == "" and v["confidence"] in ("low", "medium", "high")
    assert v["brand"] == "Nike" and v["estimated_resale_eur"] is None


# ================================================================ локальная модель (Ollama)
def jpeg(color=(200, 80, 40), side=1200):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (side, side // 2), color).save(out, "JPEG")
    return out.getvalue()


class FakeOllama:
    """Мини-сервер с тем же /api/chat, что у Ollama."""

    def __init__(self):
        self.requests = []
        self.reply = IDENT
        self.status = 200
        self.raw = None

    async def chat(self, request):
        body = await request.json()
        self.requests.append(body)
        if self.status != 200:
            return aweb.json_response({"error": f"model '{body['model']}' not found"},
                                      status=self.status)
        content = self.raw if self.raw is not None else json.dumps(self.reply)
        return aweb.json_response({"model": body["model"], "done": True,
                                   "message": {"role": "assistant", "content": content}})

    async def start(self):
        app = aweb.Application()
        app.router.add_post("/api/chat", self.chat)
        self.runner = aweb.AppRunner(app)
        await self.runner.setup()
        site = aweb.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"


def local_ai(db, url, fast=False):
    s, client, *_ = setup(db)
    s.set("ai_provider", "local")
    s.set("ai_local_url", url)
    s.set("ai_local_model", "gemma3:4b")
    s.set("ai_daily_budget_usd", 0)               # бюджет облака к локальной модели не относится
    s.set("ai_local_fast", fast)
    return AiAdvisor(db, s, vinted=client, scorer=Scorer(db, s)), s, client


def test_local_identify_request_and_errors(db):
    async def go():
        srv = FakeOllama()
        url = await srv.start()
        try:
            ai, s, client = local_ai(db, url)
            assert ai.available and ai.is_local
            res = await ai.identify([jpeg(), jpeg((10, 10, 10)), jpeg()], "размер L")
            assert res["verdict"]["search_query"] == "carhartt detroit jacket"
            assert res["cost"] == 0 and res["model"] == "gemma3:4b"
            body = srv.requests[0]
            assert body["model"] == "gemma3:4b" and body["stream"] is False
            assert body["format"] == IDENTIFY_SCHEMA
            sys_msg, user = body["messages"]
            assert sys_msg["role"] == "system" and "размер L" in user["content"]
            assert len(user["images"]) == 2                          # не больше двух фото
            from PIL import Image
            im = Image.open(io.BytesIO(base64.b64decode(user["images"][0])))
            assert im.format == "JPEG" and max(im.size) <= 768       # уменьшено для Pi
            assert db.q1("SELECT kind, cost_usd FROM ai_reviews")["kind"] == "identify"

            # объявление для вещи из базы: фото по ссылке скачиваются через клиент Vinted
            add_item(db)
            srv.reply = dict(LISTING)
            fetched = []

            async def fetch_image(u):
                fetched.append(u)
                return jpeg()
            client.fetch_image = fetch_image
            res = await ai.listing(500)
            assert res["model"] == "gemma3:4b" and res["verdict"]["price_eur"] == 85
            assert len(fetched) == 2 and srv.requests[-1]["format"] == LISTING_SCHEMA
            assert "локально" in listing_html(res, db.item(500))

            # неполный ответ маленькой модели дополняется
            srv.reply = {"is_item": True, "search_query": "nike air max"}
            res = await ai.identify([jpeg()])
            assert res["verdict"]["details"] == [] and res["verdict"]["broad_query"] == ""

            srv.raw = "не json"
            with pytest.raises(AiError, match="не JSON"):
                await ai.identify([jpeg()])
            srv.raw = None

            srv.status = 404
            with pytest.raises(AiError, match="ollama pull gemma3:4b"):
                await ai.identify([jpeg()])
            # модель не ответила — объявление всё равно будет, по шаблону
            res = await ai.listing(500, force=True)
            assert res["model"] == "шаблон" and "не скачана" in res["note"]
        finally:
            await srv.runner.cleanup()
        s.set("ai_local_url", url)                                  # сервер уже остановлен
        with pytest.raises(AiError, match="нет связи с Ollama"):
            await ai.identify([jpeg()])
    run(go())


def test_local_needs_model_name(db):
    ai, s, _ = local_ai(db, "http://127.0.0.1:9")
    s.set("ai_local_model", " ")
    assert "ai_local_model" in ai.setup_problem()
    s.set("ai_provider", "gpt")
    assert "неизвестный" in ai.setup_problem()


def test_local_fast_mode(db):
    """Быстрый режим для Pi: одно фото 512 px, короткая схема, маленький контекст,
    модель остаётся в памяти; объявление — по шаблону, без долгого текста от модели."""
    from vinted_radar.ai import IDENTIFY_SCHEMA_LITE

    async def go():
        srv = FakeOllama()
        url = await srv.start()
        try:
            ai, s, client = local_ai(db, url, fast=True)
            assert ai.fast
            srv.reply = {k: IDENT[k] for k in IDENTIFY_SCHEMA_LITE["properties"]}
            res = await ai.identify([jpeg(), jpeg((0, 0, 0))])
            body = srv.requests[0]
            assert body["format"] == IDENTIFY_SCHEMA_LITE and len(body["messages"][0]["content"]) < 600
            assert len(body["messages"][1]["images"]) == 1
            from PIL import Image
            im = Image.open(io.BytesIO(base64.b64decode(body["messages"][1]["images"][0])))
            assert max(im.size) <= 512
            assert body["options"]["num_ctx"] == 3072 and body["options"]["num_predict"] == 400
            assert body["keep_alive"] == "30m"
            v = res["verdict"]
            assert v["search_query"] == "carhartt detroit jacket" and v["details"] == []
            add_item(db)
            res = await ai.listing(500)
            assert res["model"] == "шаблон" and len(srv.requests) == 1     # без запроса к модели
            res = await ai.listing_from_photo([jpeg()], {"verdict": IDENT})
            assert res["model"] == "шаблон" and len(srv.requests) == 1
        finally:
            await srv.runner.cleanup()
    run(go())
