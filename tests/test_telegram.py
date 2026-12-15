"""Telegram: новые команды на поддельной сессии aiogram (без сети): /price, фото, /sell, торг,
/hot, /tune, /logs; чужой чат не получает ответов."""
import asyncio
import io
import logging
from datetime import datetime

import pytest

pytest.importorskip("aiogram")

from aiogram import Bot  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.methods import AnswerCallbackQuery, GetFile  # noqa: E402
from aiogram.types import (CallbackQuery, Chat, File, Message, PhotoSize, Update,  # noqa: E402
                           User)

from vinted_radar.app import App  # noqa: E402
from vinted_radar.config import Env  # noqa: E402
from vinted_radar.db import Database  # noqa: E402
from vinted_radar.notify.telegram import TelegramService  # noqa: E402

from .test_ai import add_item  # noqa: E402
from .test_extras3 import IDENT, items_for_price  # noqa: E402
from .test_poller import FakeClient  # noqa: E402

ME = User(id=1, is_bot=False, first_name="me")


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.n = 100

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, AnswerCallbackQuery):
            return True
        if isinstance(method, GetFile):
            return File(file_id=method.file_id, file_unique_id="u", file_path="photos/a.jpg")
        self.n += 1
        chat = Chat(id=getattr(method, "chat_id", None) or 1, type="private")
        return Message(message_id=self.n, date=datetime.now(), chat=chat,
                       text=getattr(method, "text", None)).as_(bot)

    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536,
                             raise_for_status=True):
        from PIL import Image
        out = io.BytesIO()
        Image.new("RGB", (400, 300), (120, 60, 20)).save(out, "JPEG")
        yield out.getvalue()

    async def close(self):
        pass

    def texts(self):
        return [getattr(c, "text", None) or getattr(c, "caption", None) or "" for c in self.calls]

    def buttons(self):
        out = []
        for c in self.calls:
            kb = getattr(c, "reply_markup", None)
            for row in getattr(kb, "inline_keyboard", None) or []:
                out += [(b.text, b.callback_data) for b in row]
        return out


def make_tg(tmp_path):
    """Приложение с ботом на поддельной сессии (фикстура tg — в conftest.py)."""
    env = Env(telegram_token="", telegram_chat_id="", web_host="127.0.0.1", web_port=0,
              data_dir=str(tmp_path), log_level="INFO", proxy=None)
    app = App(env, Database(":memory:"))
    fake = FakeClient()
    fake.pages = {1: items_for_price()}
    app.client = app.poller.client = app.ai.vinted = app.prices.client = app.research.client = fake
    svc = TelegramService(app, "42:TEST")
    session = FakeSession()
    svc.bot = Bot("42:TEST", session=session)
    app.telegram = svc
    app.db.pair_chat(1, "me")
    yield app, svc, session
    app.db.close()


def feed(svc, text=None, chat=1, photo=None, caption=None, cb=None):
    async def go():
        msg = Message(message_id=1, date=datetime.now(), chat=Chat(id=chat, type="private"),
                      from_user=ME, text=text, photo=photo, caption=caption)
        if cb is not None:
            upd = Update(update_id=2, callback_query=CallbackQuery(
                id="c1", from_user=ME, chat_instance="x", data=cb, message=msg))
        else:
            upd = Update(update_id=1, message=msg)
        await svc.dp.feed_update(svc.bot, upd)
    asyncio.run(go())


def test_price_and_watch_from_button(tg):
    app, svc, s = tg
    feed(svc, "/price")
    assert "/price carhartt detroit jacket L" in s.texts()[-1]
    feed(svc, "/price Carhartt Detroit Jacket")
    text = s.texts()[-1]
    assert "Медиана" in text or "медиана" in text, text
    btn = [b for b in s.buttons() if b[1] and b[1].startswith("pcw:")]
    assert btn and "Следить: до" in btn[-1][0]
    feed(svc, cb=btn[-1][1])
    ws = app.db.watches()
    assert len(ws) == 1 and ws[0].query == "Carhartt Detroit Jacket" and ws[0].price_to
    feed(svc, cb=btn[-1][1])                                   # второй раз — не дублирует
    assert len(app.db.watches()) == 1


def test_photo_without_model_and_with_model(tg, monkeypatch):
    app, svc, s = tg
    photo = [PhotoSize(file_id="small", file_unique_id="a", width=320, height=240),
             PhotoSize(file_id="big", file_unique_id="b", width=1280, height=960),
             PhotoSize(file_id="huge", file_unique_id="c", width=2560, height=1920)]
    feed(svc, photo=photo)
    assert "/price бренд модель размер" in s.texts()[-1]       # модели нет — подсказка
    app.settings.set("ai_provider", "local")
    seen = {}

    async def identify(images, hint=""):
        seen["images"], seen["hint"] = images, hint
        return {"verdict": dict(IDENT), "model": "gemma3:4b", "cost": 0.0, "created_at": 0}
    monkeypatch.setattr(app.ai, "identify", identify)
    feed(svc, photo=photo, caption="на бирке L")
    assert seen["hint"] == "на бирке L" and seen["images"][0][:2] == b"\xff\xd8"
    assert [c.file_id for c in s.calls if isinstance(c, GetFile)] == ["big"]   # не больше 1600 px
    text = s.texts()[-1]
    assert "Carhartt" in text and "На Vinted" in text and "локально" in text
    lst = [b for b in s.buttons() if b[1] and b[1].startswith("pcl:")]
    app.settings.set("ai_provider", "off")                     # объявление — уже по шаблону
    feed(svc, cb=lst[-1][1])
    assert "Carhartt Detroit Jacket Gr. L" in s.texts()[-1]


def test_sell_offer_hot_tune_logs(tg):
    app, svc, s = tg
    add_item(app.db)
    feed(svc, "/sell https://www.vinted.de/items/500-carhartt")
    assert "по шаблону, без модели" in s.texts()[-1] and "Gr. L" in s.texts()[-1]
    assert ("🔄 Написать заново", "lst:500") in s.buttons()
    # вещи нет в базе — читаем её страницу
    app.client.page_info = {"title": "Nike Air Max 90", "brand": "Nike", "size": "42",
                            "description": "kaum getragen"}
    feed(svc, "/sell https://www.vinted.de/items/777-nike")
    assert app.db.item(777)["title"] == "Nike Air Max 90"
    assert "Nike Air Max 90 Gr. 42" in s.texts()[-1]
    feed(svc, "/sell 888")
    assert "нет в базе" in s.texts()[-1]

    feed(svc, cb="of:500")
    assert "Hallo!" in s.texts()[-1]
    feed(svc, "/hot")
    assert s.texts()[-1]
    feed(svc, "/tune")
    assert "Наблюдений нет" in s.texts()[-1]
    logging.getLogger("radar.test").warning("тестовое предупреждение")
    feed(svc, "/logs err")
    assert "тестовое предупреждение" in s.texts()[-1] or "Ошибок нет" in s.texts()[-1]


def test_links_without_command(tg):
    app, svc, s = tg
    feed(svc, "https://www.vinted.de/items/123-carhartt-jacke")
    assert "/sell https://www.vinted.de/items/123-carhartt-jacke" in s.texts()[-1]
    feed(svc, "https://www.vinted.de/catalog?search_text=carhartt&price_to=40")
    assert "Проверьте наблюдение" in s.texts()[-1] and ("✅ Сохранить", "add:save") in s.buttons()


def test_stranger_gets_nothing(tg):
    app, svc, s = tg
    for cmd in ("/price nike", "/sell 500", "/hot", "/tune", "/logs", "/update"):
        feed(svc, cmd, chat=2)
    assert s.calls == []
