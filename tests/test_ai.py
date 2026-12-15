"""AI-оценка: запрос к Claude (поддельный клиент, без сети), лимит, кеш, ошибки, вывод."""
import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from vinted_radar.ai import SCHEMA, AiAdvisor, AiError, cost_usd, review_html
from vinted_radar.engine.scoring import Scorer

from .test_poller import mk, run, setup

VERDICT = {
    "verdict": "buy", "confidence": "medium", "summary": "Похоже на оригинал, цена хорошая.",
    "authenticity_risk": "low", "authenticity_notes": ["бирка и шрифт как у оригинала"],
    "condition_notes": ["небольшая потёртость на манжете"], "red_flags": [],
    "fair_price_eur": 70, "resale_price_eur": 85, "photos_to_request": ["внутренняя бирка"],
    "message_to_seller_de": "Hallo! Könnten Sie bitte ein Foto vom Innenetikett schicken? <3",
}


class FakeMessages:
    def __init__(self, owner, beta):
        self.owner, self.beta = owner, beta

    async def create(self, **kw):
        self.owner.calls.append({"beta": self.beta, **kw})
        if self.owner.errors:
            raise self.owner.errors.pop(0)
        return self.owner.response


class FakeAnthropic:
    def __init__(self, response=None):
        self.calls = []
        self.errors = []
        self.response = response or reply(VERDICT)
        self.messages = FakeMessages(self, False)
        self.beta = NS(messages=FakeMessages(self, True))


def reply(verdict, stop="end_turn", model="claude-opus-5-5", tin=10_000, tout=2_000):
    return NS(model=model, stop_reason=stop, stop_details=None,
              usage=NS(input_tokens=tin, output_tokens=tout, cache_creation_input_tokens=0,
                       cache_read_input_tokens=0),
              content=[NS(type="thinking", thinking=""), NS(type="text", text=json.dumps(verdict))])


def make(db, fake=None, **settings):
    s, client, sender, notifier, poller, w = setup(db)
    s.set("ai_provider", "claude")
    for k, v in settings.items():
        s.set(k, v)
    fake = fake or FakeAnthropic()
    ai = AiAdvisor(db, s, vinted=client, scorer=Scorer(db, s), client_factory=lambda: fake)
    return ai, fake, s, client, notifier, poller, w


def add_item(db, iid=500, photos=True, description="Original, kaum getragen. Nur Versand."):
    db.upsert_item(mk(iid, price=40))
    info = {"description": description, "favourites": 7}
    if photos:
        info["photos"] = [f"https://images1.vinted.net/t/{iid}/f800/{n}.jpg" for n in range(6)]
    db.save_item_page(iid, info, ["продавец просит WhatsApp"])
    for n in range(20):          # рынок для медианы
        db.upsert_item(mk(9000 + n, title="Carhartt Detroit", price=70 + n))


def test_review_request_and_saved(db):
    ai, fake, *_ = make(db)
    add_item(db)
    res = run(ai.review(500))
    assert res["verdict"]["verdict"] == "buy" and not res["cached"]
    assert res["cost"] == pytest.approx(10_000 * 4 / 1e6 + 2_000 * 20 / 1e6)
    call = fake.calls[0]
    assert call["beta"] and call["model"] == "claude-opus-5-5"
    assert call["fallbacks"] == "default" and call["betas"] == ["server-side-fallback-2026-07-01"]
    assert call["thinking"] == {"type": "adaptive"}
    assert call["output_config"]["effort"] == "medium"
    assert call["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}
    content = call["messages"][0]["content"]
    images = [c for c in content if c["type"] == "image"]
    assert len(images) == 4 and images[0]["source"]["type"] == "url"
    text = content[-1]["text"]
    assert "Original, kaum getragen" in text and "WhatsApp" in text
    assert "Медиана рынка" in text and "Carhartt Detroit" in text
    row = db.q1("SELECT * FROM ai_reviews WHERE item_id=500")
    assert json.loads(row["verdict"])["fair_price_eur"] == 70 and row["cost_usd"] > 0
    assert ai.spent_today() == pytest.approx(res["cost"])


def test_cached_review_and_force(db):
    ai, fake, *_ = make(db)
    add_item(db)
    run(ai.review(500))
    again = run(ai.review(500))
    assert again["cached"] and len(fake.calls) == 1
    run(ai.review(500, force=True))
    assert len(fake.calls) == 2


def test_daily_budget(db):
    ai, fake, s, *_ = make(db, ai_daily_budget_usd=0.05)
    add_item(db)
    add_item(db, 501)
    run(ai.review(500))                      # 0.08 $ — лимит превышен
    with pytest.raises(AiError, match="лимит"):
        run(ai.review(501))
    assert len(fake.calls) == 1


def test_haiku_without_server_fallback(db):
    fake = FakeAnthropic(reply(VERDICT, model="claude-haiku-5-5"))
    ai, fake, *_ = make(db, fake, ai_model="claude-haiku-5-5", ai_effort="low")
    add_item(db)
    res = run(ai.review(500))
    call = fake.calls[0]
    assert not call["beta"] and "fallbacks" not in call
    assert call["output_config"]["effort"] == "low"
    assert res["cost"] == pytest.approx(cost_usd("claude-haiku-5-5", reply(VERDICT).usage))
    assert res["cost"] == pytest.approx(10_000 * 0.1 / 1e6 + 2_000 * 0.5 / 1e6)


def test_refusal_and_truncation(db):
    fake = FakeAnthropic(reply(VERDICT, stop="refusal"))
    ai, *_ = make(db, fake)
    add_item(db)
    with pytest.raises(AiError, match="отказалась"):
        run(ai.review(500))
    fake.response = reply(VERDICT, stop="max_tokens")
    with pytest.raises(AiError, match="не поместился"):
        run(ai.review(500))
    assert db.q1("SELECT COUNT(*) FROM ai_reviews WHERE error IS NOT NULL")[0] == 2


def test_bad_photo_retries_without_images(db):
    anthropic = pytest.importorskip("anthropic")
    import httpx2
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    err = anthropic.BadRequestError("Could not fetch image", response=httpx2.Response(400, request=req),
                                    body={"error": {"message": "Could not fetch image"}})
    ai, fake, *_ = make(db)
    fake.errors = [err]
    add_item(db)
    res = run(ai.review(500))
    assert res["verdict"]["verdict"] == "buy"
    assert len(fake.calls) == 2
    assert not [c for c in fake.calls[1]["messages"][0]["content"] if c["type"] == "image"]


def test_api_errors_are_explained(db):
    anthropic = pytest.importorskip("anthropic")
    import httpx2
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    ai, fake, *_ = make(db)
    add_item(db, photos=False)
    fake.errors = [anthropic.AuthenticationError("bad key", response=httpx2.Response(401, request=req),
                                                 body=None)]
    with pytest.raises(AiError, match="ANTHROPIC_API_KEY"):
        run(ai.review(500))
    fake.errors = [anthropic.APIConnectionError(request=req)]
    with pytest.raises(AiError, match="нет связи"):
        run(ai.review(500))


def test_not_configured(db, monkeypatch):
    s, client, *_ = setup(db)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    ai = AiAdvisor(db, s)
    assert ai.provider == "off"                  # по умолчанию модель выключена
    assert "локальную" in ai.setup_problem() and not ai.available
    s.set("ai_provider", "claude")               # облако без ключа — тоже не настроено
    assert ai.setup_problem() and not ai.available
    add_item(db)
    with pytest.raises(AiError, match="не настроен"):
        run(ai.review(500))


def test_fetches_item_page_when_description_missing(db):
    ai, fake, s, client, *_ = make(db)
    db.upsert_item(mk(600))
    client.page_info = {"description": "Bitte nur PayPal Freunde", "favourites": 3,
                        "photos": ["https://images1.vinted.net/t/1/f800/a.jpg"]}
    run(ai.review(600))
    assert client.item_pages == ["https://www.vinted.de/items/600"]
    text = fake.calls[0]["messages"][0]["content"][-1]["text"]
    assert "PayPal Freunde" in text
    assert db.item(600)["risk"]                 # признаки риска сохранены


def test_review_html():
    html = review_html({"verdict": VERDICT, "model": "claude-opus-5-5", "cost": 0.08})
    assert "✅ брать" in html and "<code>Hallo!" in html and "&lt;3" in html
    assert "честная цена ≈ 70,00 €" in html
    long = dict(VERDICT, authenticity_notes=["x" * 500] * 5, condition_notes=["y" * 500] * 5,
                red_flags=["z" * 500] * 5, message_to_seller_de="m" * 3000, summary="s" * 3000)
    out = review_html({"verdict": long, "model": "m", "cost": 0})
    assert len(out) <= 4000 and out.count("<code>") == out.count("</code>")


def test_auto_review_for_steals(db):
    ai, fake, s, client, notifier, poller, w = make(db, ai_auto="steal", deep_check="off",
                                                    median_min_count=5)
    poller.ai = ai
    for n in range(12):
        db.upsert_item(mk(9000 + n, price=100))
    client.pages[1] = [mk(100, price=90)]

    async def go():
        await poller.run_watch(db.watch(w.id))               # тихий первый проход
        client.pages[1] = [mk(200, price=30), mk(201, price=95), mk(100, price=90)]
        res = await poller.run_watch(db.watch(w.id))
        await asyncio.gather(*list(ai._tasks))
        return res

    res = run(go())
    tiers = {m.item.id: m.score.tier for m in res.matched}
    assert tiers[200] == "steal"
    assert len(fake.calls) == 1                              # только steal
    texts = db.q("SELECT payload FROM outbox WHERE kind='text'")
    assert texts and "AI-оценка" in json.loads(texts[-1]["payload"])["text"]
    s.set("ai_auto", "off")
    assert not ai.wants_auto(res.matched[0])
