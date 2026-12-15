"""AI по желанию: оценка объявления (оригинальность, состояние по фото, честная цена, риски,
сообщение продавцу), распознавание вещи по фото и текст объявления для перепродажи.

По умолчанию выключено (ai_provider = off) — всё остальное работает без модели, а объявление
для перепродажи собирается по шаблону. Варианты:
- local — локальная модель через Ollama (на Pi или домашнем компьютере), бесплатно и без облака;
- claude — Claude API (нужны пакет anthropic и ANTHROPIC_API_KEY, расход ограничен ai_daily_budget_usd).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from datetime import datetime
from html import escape

from .engine.risk import scam_signals
from .notify.schedule import tz
from .util import fmt_money, now
from .vinted.models import CONDITIONS

log = logging.getLogger("ai")

# Цены за 1 млн токенов (вход, выход) — для учёта дневного лимита.
# fallback — поддерживает ли модель серверный запасной вариант при отказе (у Haiku его нет).
MODELS: dict[str, dict] = {
    "claude-opus-5-5": {"price": (4.0, 20.0), "fallback": True},
    "claude-sonnet-5-5": {"price": (2.0, 10.0), "fallback": True},
    "claude-haiku-5-5": {"price": (0.10, 0.50), "fallback": False},
    "claude-fable-5-2": {"price": (8.0, 40.0), "fallback": True},
}
UNKNOWN_PRICE = (8.0, 40.0)          # для незнакомой модели считаем по верхней границе
PROVIDERS = ("off", "local", "claude")
LOCAL_MAX_PHOTOS = 2                 # локальная модель на Pi медленная: не больше двух фото
LOCAL_IMAGE_SIDE = 768
LOCAL_FAST_SIDE = 512                # быстрый режим: меньше картинка — меньше токенов у Qwen-VL
LOCAL_TIMEOUT = 600
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_PHOTOS = 4
MAX_TOKENS = 8000
CACHE_DAYS = 3                       # повторная кнопка в течение N дней — показать сохранённую

VERDICTS = {"buy": "✅ брать", "consider": "🤔 подумать", "skip": "⛔ пропустить"}
LEVELS = {"low": "низкий", "medium": "средний", "high": "высокий", "unknown": "неясно"}
CONFIDENCE = {"low": "низкая", "medium": "средняя", "high": "высокая"}

_str_list = {"type": "array", "items": {"type": "string"}}
_num_or_null = {"anyOf": [{"type": "number"}, {"type": "null"}]}
SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["buy", "consider", "skip"]},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "summary": {"type": "string", "description": "Главный вывод в 1–2 предложениях"},
        "authenticity_risk": {"type": "string", "enum": ["low", "medium", "high", "unknown"],
                              "description": "Риск подделки"},
        "authenticity_notes": _str_list,
        "condition_notes": _str_list,
        "red_flags": _str_list,
        "fair_price_eur": _num_or_null,
        "resale_price_eur": _num_or_null,
        "photos_to_request": _str_list,
        "message_to_seller_de": {"type": "string"},
    },
    "required": ["verdict", "confidence", "summary", "authenticity_risk", "authenticity_notes",
                 "condition_notes", "red_flags", "fair_price_eur", "resale_price_eur",
                 "photos_to_request", "message_to_seller_de"],
    "additionalProperties": False,
}

SYSTEM = """Ты — опытный эксперт по ресейлу одежды, обуви и аксессуаров на Vinted в Германии. \
Пользователь присылает объявление: данные, описание продавца и фото. Помоги решить, стоит ли \
его покупать — для себя или на перепродажу.

Оцени:
- оригинальность: типичные признаки подделок для этого бренда и модели (бирки, швы, логотипы, \
шрифты, фурнитура, слишком низкая цена для модели). Опирайся только на то, что видно на фото и \
в тексте. Если деталей не видно, так и скажи и перечисли, какие фото запросить;
- состояние по фото и описанию: пятна, потёртости, катышки, дефекты, несоответствие описанию;
- честную цену на вторичном рынке Германии и реалистичную цену перепродажи на Vinted. \
Медиана рынка и похожие объявления из данных — хороший ориентир;
- риски мошенничества: оплата или общение вне Vinted, контакты в описании, \
подозрительно низкая цена у продавца без отзывов.

Пиши по-русски, кратко и конкретно, каждое замечание — короткая фраза. Не выдумывай \
факты, которых нет в данных; при сомнениях снижай уверенность. Пустой список — нормально. \
message_to_seller_de — короткое вежливое сообщение продавцу на немецком с вопросами или \
просьбой о фото, которые снимут главные сомнения; пользователь сам решит, отправлять ли его. \
Цены — числом в евро или null, если оценить нельзя."""


IDENTIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "is_item": {"type": "boolean", "description": "На фото вещь, которую можно продать на Vinted"},
        "summary": {"type": "string", "description": "Что это, 1 предложение по-русски"},
        "brand": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "model": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "category_ru": {"type": "string"},
        "search_query": {"type": "string", "description": "Запрос для поиска на vinted.de, 2–5 слов"},
        "broad_query": {"type": "string", "description": "Запрос шире: бренд + тип вещи"},
        "size_on_label": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "details": _str_list,
        "condition_notes": _str_list,
        "authenticity_checks": _str_list,
        "estimated_resale_eur": _num_or_null,
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
    },
    "required": ["is_item", "summary", "brand", "model", "category_ru", "search_query",
                 "broad_query", "size_on_label", "details", "condition_notes",
                 "authenticity_checks", "estimated_resale_eur", "confidence"],
    "additionalProperties": False,
}

IDENTIFY_SYSTEM = """Ты — эксперт по ресейлу одежды, обуви и аксессуаров в Германии. Пользователь \
стоит на блошином рынке или в секонд-хенде и фотографирует вещь (иногда ещё бирку или ярлык). \
Определи по фото, что это: бренд, модель или линейку, тип вещи, цвет, материал, примерную эпоху, \
размер, если он виден на ярлыке.

search_query — запрос, которым такую вещь ищут на vinted.de: бренд + модель + тип вещи, 2–5 слов, \
как обычно пишут в объявлениях (часто по-английски или по-немецки), например \
«carhartt detroit jacket», «nike air max 90», «levis 501», «ralph lauren strickpullover». \
broad_query — шире: бренд + тип вещи. Без размера и цвета в запросах.
authenticity_checks — что быстро проверить на месте, чтобы не купить подделку (бирки, швы, \
фурнитура, коды). condition_notes — что видно о состоянии. estimated_resale_eur — твоя оценка \
цены перепродажи на Vinted в Германии (ориентир, если поиск ничего не даст).
Пиши по-русски, кратко. Не выдумывай: если бренд не виден и не узнаётся уверенно, brand=null и \
низкая уверенность. Если на фото не вещь для продажи, is_item=false."""

# Быстрый режим для Raspberry Pi: только то, что нужно для поиска цены. Короткий промпт и ответ
# экономят больше всего времени — на Pi модель пишет всего несколько слов в секунду.
_LITE_KEYS = ("is_item", "summary", "brand", "model", "category_ru", "size_on_label",
              "search_query", "broad_query", "confidence")
IDENTIFY_SCHEMA_LITE = {
    "type": "object",
    "properties": {k: IDENTIFY_SCHEMA["properties"][k] for k in _LITE_KEYS},
    "required": list(_LITE_KEYS),
    "additionalProperties": False,
}

IDENTIFY_SYSTEM_LITE = """Определи вещь на фото для поиска на vinted.de. brand — бренд с бирки или \
логотипа, null, если не виден. model — модель или линейка. size_on_label — размер с ярлыка. \
search_query — 2–5 слов: бренд, модель, тип вещи, без размера и цвета (например «carhartt detroit \
jacket», «nike air max 90»). broad_query — бренд и тип вещи. summary — одно короткое предложение \
по-русски. Не выдумывай. Если на фото не вещь, is_item=false."""

LISTING_SCHEMA = {
    "type": "object",
    "properties": {
        "title_de": {"type": "string", "description": "Заголовок до 60 символов"},
        "description_de": {"type": "string"},
        "hashtags": _str_list,
        "condition_de": {"type": "string", "enum": ["Neu mit Etikett", "Neu ohne Etikett",
                                                    "Sehr gut", "Gut", "Zufriedenstellend"]},
        "category_hint_ru": {"type": "string"},
        "price_eur": {"type": "number"},
        "min_price_eur": {"type": "number"},
        "price_reasoning_ru": {"type": "string"},
        "measurements_to_add_ru": _str_list,
        "photo_tips_ru": _str_list,
    },
    "required": ["title_de", "description_de", "hashtags", "condition_de", "category_hint_ru",
                 "price_eur", "min_price_eur", "price_reasoning_ru", "measurements_to_add_ru",
                 "photo_tips_ru"],
    "additionalProperties": False,
}

LISTING_SYSTEM = """Ты помогаешь перепродавать вещи на Vinted в Германии. По данным и фото напиши \
объявление на немецком: честно, конкретно и с ключевыми словами, по которым ищут покупатели.

- title_de: бренд, модель, тип вещи, размер, иногда цвет — до 60 символов, без капса и эмодзи.
- description_de: 3–6 коротких строк: что это, размер и посадка, цвет и материал, состояние \
(дефекты называй прямо, если видны), отправка (быстро, аккуратно упаковано). Без выдумок: \
если чего-то нет в данных и не видно на фото (замеры, материал), не пиши этого — вместо этого \
перечисли в measurements_to_add_ru, что измерить или проверить.
- hashtags: 3–8 слов без «#», как ищут на Vinted (бренд, модель, стиль: vintage, y2k, streetwear…).
- price_eur: цена, по которой вещь реально продастся за 1–2 недели. Ориентир — данные рынка: \
предложения дешевле медианы уходят первыми. min_price_eur — ниже не соглашаться на предложения. \
Продавцы на Vinted в Германии комиссию не платят, доставку оплачивает покупатель.
- category_hint_ru: где на Vinted выбрать категорию. photo_tips_ru: какие фото добавить.
Пояснения — по-русски, объявление — по-немецки."""


class AiError(Exception):
    """Понятная пользователю причина, почему оценка не получилась."""


def _price(model: str) -> tuple[float, float]:
    return MODELS.get(model, {}).get("price", UNKNOWN_PRICE)


def cost_usd(model: str, usage) -> float:
    """Стоимость запроса по usage: обычный вход, запись и чтение кеша, выход."""
    pin, pout = _price(model)
    g = (lambda k: getattr(usage, k, 0) or 0)
    tokens_in = g("input_tokens") + g("cache_creation_input_tokens") * 1.25 \
        + g("cache_read_input_tokens") * 0.1
    return round((tokens_in * pin + g("output_tokens") * pout) / 1_000_000, 5)


class AiAdvisor:
    def __init__(self, db, settings, vinted=None, scorer=None, client_factory=None):
        self.db = db
        self.s = settings
        self.vinted = vinted
        self.scorer = scorer
        self._factory = client_factory     # для тестов: функция, возвращающая клиента
        self._client = None
        self._locks: dict[int, asyncio.Lock] = {}
        self._sem = asyncio.Semaphore(2)
        self._local_sem = asyncio.Semaphore(1)   # одна локальная генерация за раз — Pi не резиновый
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------ доступность
    @property
    def provider(self) -> str:
        return str(self.s["ai_provider"]).strip().lower()

    @property
    def fast(self) -> bool:
        """Быстрый режим локальной модели (для Raspberry Pi)."""
        return self.provider == "local" and bool(self.s["ai_local_fast"])

    @property
    def is_local(self) -> bool:
        return self.provider == "local"

    def setup_problem(self) -> str | None:
        """None, если всё готово; иначе — что нужно сделать."""
        p = self.provider
        if p == "off":
            return ("AI выключен. Можно подключить локальную модель (бесплатно, без облака): "
                    "README → «Локальная модель», затем /settings ai_provider local")
        if p == "local":
            if not str(self.s["ai_local_model"]).strip():
                return "не задана локальная модель: /settings ai_local_model gemma3:4b"
            return None
        if p != "claude":
            return f"неизвестный ai_provider «{p}» — off, local или claude"
        if self._factory:
            return None
        try:
            import anthropic  # noqa: F401
        except ImportError:
            return "не установлен пакет anthropic: pip install anthropic (или bash deploy/update.sh)"
        if not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")):
            return "не задан ANTHROPIC_API_KEY в .env (ключ: console.anthropic.com → API keys)"
        return None

    @property
    def available(self) -> bool:
        return self.setup_problem() is None

    def _get_client(self):
        if self._client is None:
            if self._factory:
                self._client = self._factory()
            else:
                import anthropic
                self._client = anthropic.AsyncAnthropic(timeout=120.0, max_retries=2)
        return self._client

    # ------------------------------------------------------------ лимит и история
    def day_start(self) -> float:
        zone = tz(self.s["timezone"])
        d = datetime.now(zone)
        return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    def spent_today(self) -> float:
        row = self.db.q1("SELECT COALESCE(SUM(cost_usd), 0) FROM ai_reviews WHERE created_at>=?",
                         (self.day_start(),))
        return float(row[0] or 0)

    def budget_left(self) -> float:
        return max(0.0, float(self.s["ai_daily_budget_usd"]) - self.spent_today())

    def last_review(self, iid: int, max_age_days: float | None = None) -> dict | None:
        return self.last_result("review", iid, max_age_days)

    def last_result(self, kind: str, iid: int, max_age_days: float | None = None) -> dict | None:
        row = self.db.q1("""SELECT * FROM ai_reviews WHERE item_id=? AND kind=?
                            AND verdict IS NOT NULL ORDER BY created_at DESC LIMIT 1""", (iid, kind))
        if not row or (max_age_days is not None and now() - row["created_at"] > max_age_days * 86400):
            return None
        return {"verdict": json.loads(row["verdict"]), "model": row["model"],
                "cost": row["cost_usd"] or 0.0, "created_at": row["created_at"], "cached": True}

    def _save(self, iid: int, model: str, verdict: dict | None, cost: float, error: str | None,
              kind: str = "review"):
        self.db.x("INSERT INTO ai_reviews(item_id, created_at, model, verdict, cost_usd, error, kind)"
                  " VALUES(?,?,?,?,?,?,?)",
                  (iid, now(), model, json.dumps(verdict, ensure_ascii=False) if verdict else None,
                   cost, error, kind))

    def _model(self) -> str:
        if self.is_local:
            return str(self.s["ai_local_model"]).strip()
        return str(self.s["ai_model"]).strip() or "claude-opus-5-5"

    def _check_budget(self) -> None:
        if self.is_local:
            return                     # локальная модель бесплатна
        budget = float(self.s["ai_daily_budget_usd"])
        if self.spent_today() >= budget:
            raise AiError(f"дневной лимит AI ${budget:g} исчерпан — завтра снова можно "
                          "(или увеличьте ai_daily_budget_usd)")

    async def _guarded(self, kind: str, iid: int, text: str, images: list, schema: dict,
                       system: str) -> dict:
        """Общий путь для фото и объявлений: настройка, лимит, запрос, учёт расходов."""
        problem = self.setup_problem()
        if problem:
            raise AiError("AI не настроен: " + problem)
        async with self._sem:
            self._check_budget()
            model = self._model()
            try:
                verdict, cost, used = await self._ask(model, text, images, schema, system)
            except AiError as e:
                self._save(iid, model, None, 0.0, str(e), kind)
                raise
            self._save(iid, used, verdict, cost, None, kind)
            return {"verdict": verdict, "model": used, "cost": cost, "created_at": now(),
                    "cached": False}

    # ------------------------------------------------------------ оценка
    async def review(self, iid: int, force: bool = False) -> dict:
        """Оценить вещь. Возвращает {verdict, model, cost, created_at, cached} или бросает AiError."""
        if not force:
            old = self.last_review(iid, CACHE_DAYS)
            if old:
                return old
        problem = self.setup_problem()
        if problem:
            raise AiError("AI не настроен: " + problem)
        lock = self._locks.setdefault(iid, asyncio.Lock())
        async with lock, self._sem:
            if not force:   # пока ждали, оценку мог сделать параллельный запрос
                old = self.last_review(iid, CACHE_DAYS)
                if old:
                    return old
            self._check_budget()
            text, photos = await self._context(iid)
            model = self._model()
            try:
                verdict, cost, used_model = await self._ask(model, text, photos)
            except AiError as e:
                self._save(iid, model, None, 0.0, str(e))
                raise
            self._save(iid, used_model, verdict, cost, None)
            return {"verdict": verdict, "model": used_model, "cost": cost,
                    "created_at": now(), "cached": False}

    async def _ask(self, model: str, text: str, photos: list, schema: dict = SCHEMA,
                   system: str = SYSTEM) -> tuple[dict, float, str]:
        if self.is_local:
            async with self._local_sem:
                return await self._ask_local(model, text, photos, schema, system)
        import anthropic
        try:
            try:
                resp = await self._call(model, text, photos, schema, system)
            except anthropic.BadRequestError:
                if not photos or not all(isinstance(p, str) for p in photos):
                    raise
                # чаще всего — Anthropic не смог скачать фото по ссылке; пробуем без них
                log.info("AI: запрос с фото отклонён, повторяю без фото")
                resp = await self._call(model, text + "\n\n(Фото загрузить не удалось.)", [],
                                        schema, system)
        except anthropic.AuthenticationError as e:
            raise AiError("ключ ANTHROPIC_API_KEY не подходит") from e
        except anthropic.PermissionDeniedError as e:
            raise AiError("нет доступа к модели " + model) from e
        except anthropic.NotFoundError as e:
            raise AiError(f"модель {model} не найдена — проверьте ai_model") from e
        except anthropic.RateLimitError as e:
            raise AiError("слишком много запросов к Anthropic, попробуйте через минуту") from e
        except anthropic.BadRequestError as e:
            raise AiError("запрос отклонён: " + _api_message(e)) from e
        except anthropic.APIStatusError as e:
            raise AiError(f"ошибка Anthropic API {e.status_code}: {_api_message(e)}") from e
        except anthropic.APIConnectionError as e:
            raise AiError("нет связи с api.anthropic.com") from e

        used = getattr(resp, "model", None) or model
        cost = cost_usd(used, resp.usage)
        if resp.stop_reason == "refusal":
            det = getattr(resp, "stop_details", None)
            cat = getattr(det, "category", None) if det else None
            raise AiError("модель отказалась отвечать" + (f" ({cat})" if cat else ""))
        if resp.stop_reason == "max_tokens":
            raise AiError("ответ не поместился — попробуйте ещё раз или ai_effort=low")
        raw = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
        try:
            verdict = json.loads(raw)
        except ValueError as e:
            raise AiError("модель вернула не JSON") from e
        return verdict, cost, used

    async def _ask_local(self, model: str, text: str, photos: list, schema: dict,
                         system: str) -> tuple[dict, float, str]:
        """Ollama /api/chat: фото — base64 JPEG, ответ — по JSON-схеме (structured outputs)."""
        import aiohttp
        short = schema is IDENTIFY_SCHEMA_LITE
        fast = bool(self.s["ai_local_fast"])
        side = LOCAL_FAST_SIDE if fast else LOCAL_IMAGE_SIDE
        images: list[str] = []
        for p in photos[:1 if fast else LOCAL_MAX_PHOTOS]:
            try:
                if isinstance(p, dict):
                    data = base64.b64decode(p["data"])
                elif self.vinted is not None and hasattr(self.vinted, "fetch_image"):
                    data = await self.vinted.fetch_image(p)
                else:
                    continue
            except Exception as e:  # noqa: BLE001 — оценим по тексту
                log.info("AI: фото %s не загрузилось: %s", str(p)[:60], e)
                continue
            images.append(base64.b64encode(_to_jpeg(data, side)).decode())
        if photos and not images:
            text += "\n\n(Фото загрузить не удалось.)"
        user: dict = {"role": "user", "content": text}
        if images:
            user["images"] = images
        options: dict = {"temperature": 0.2, "num_predict": 400 if short else 2000}
        if fast:
            # маленький контекст — меньше памяти и быстрее; для «что на фото» хватает 3 тыс. токенов
            options["num_ctx"] = 3072 if short else 6144
        body = {"model": model, "stream": False, "format": schema, "options": options,
                "keep_alive": str(self.s["ai_local_keep_alive"] or "30m"),
                "messages": [{"role": "system", "content": system}, user]}
        url = str(self.s["ai_local_url"]).rstrip("/") + "/api/chat"
        try:
            timeout = aiohttp.ClientTimeout(total=LOCAL_TIMEOUT)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, json=body) as r:
                    data = await r.json(content_type=None)
                    status = r.status
        except asyncio.TimeoutError as e:
            raise AiError(f"локальная модель не ответила за {LOCAL_TIMEOUT // 60} мин") from e
        except (aiohttp.ClientError, OSError) as e:
            raise AiError(f"нет связи с Ollama ({url}) — запущена ли она? "
                          "Проверка: curl http://127.0.0.1:11434/api/tags") from e
        except ValueError as e:
            raise AiError("Ollama ответила не JSON") from e
        if status != 200:
            err = str(data.get("error", "")) if isinstance(data, dict) else ""
            if status == 404 or "not found" in err:
                raise AiError(f"модель {model} не скачана: ollama pull {model}")
            raise AiError(f"локальная модель: HTTP {status} {err[:200]}")
        raw = ((data or {}).get("message") or {}).get("content") or ""
        try:
            verdict = json.loads(raw)
        except ValueError as e:
            raise AiError("локальная модель вернула не JSON — попробуйте другую модель") from e
        if not isinstance(verdict, dict):
            raise AiError("локальная модель вернула не объект JSON")
        return _fill_defaults(verdict, schema), 0.0, model

    async def _call(self, model: str, text: str, photos: list, schema: dict = SCHEMA,
                    system: str = SYSTEM):
        content: list[dict] = [_image_block(p) for p in photos[:MAX_PHOTOS]]
        content.append({"type": "text", "text": text})
        known = model in MODELS
        output_config: dict = {"format": {"type": "json_schema", "schema": schema}}
        kwargs: dict = {"model": model, "max_tokens": MAX_TOKENS, "system": system,
                        "messages": [{"role": "user", "content": content}]}
        if known:
            kwargs["thinking"] = {"type": "adaptive"}
            effort = str(self.s["ai_effort"])
            if effort in ("low", "medium", "high"):
                output_config["effort"] = effort
        kwargs["output_config"] = output_config
        client = self._get_client()
        if known and MODELS[model]["fallback"]:
            # при отказе модели по соображениям безопасности сервер сам повторит запрос
            # на рекомендованной запасной модели
            return await client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default",
                                                     **kwargs)
        return await client.messages.create(**kwargs)

    # ------------------------------------------------------------ фото вещи → что это
    async def identify(self, images: list[bytes], hint: str = "") -> dict:
        """Что за вещь на фото (с блошиного рынка). images — JPEG/PNG/WebP байты."""
        if not images:
            raise AiError("нет фото")
        blocks = [{"data": base64.b64encode(b).decode(), "media_type": _media_type(b)}
                  for b in images[:MAX_PHOTOS]]
        text = "Что это за вещь? Помоги оценить её для перепродажи на Vinted в Германии."
        if hint.strip():
            text += f"\nПодсказка пользователя: {hint.strip()[:300]}"
        if self.fast:
            res = await self._guarded("identify", 0, text, blocks[:1], IDENTIFY_SCHEMA_LITE,
                                      IDENTIFY_SYSTEM_LITE)
            res["verdict"] = _fill_defaults(res["verdict"], IDENTIFY_SCHEMA)
            return res
        return await self._guarded("identify", 0, text, blocks, IDENTIFY_SCHEMA, IDENTIFY_SYSTEM)

    # ------------------------------------------------------------ объявление для перепродажи
    async def listing(self, iid: int, force: bool = False) -> dict:
        """Текст объявления на немецком для вещи из базы (например, купленной на Vinted).
        Без модели (или если она не ответила) — по шаблону и ценам рынка."""
        if not force:
            old = self.last_result("listing", iid, 30)
            if old:
                return old
        if not self.db.item(iid):
            raise AiError("объявления нет в базе")
        if not self.available or self.fast:      # на Pi длинный немецкий текст — это минуты
            return self.template_listing(iid)
        try:
            text, photos = await self._context(iid)
            row = self.db.item(iid)
            bought = self._bought(iid)
            extra = ["", "Задача: пользователь купил (или собирается купить) эту вещь и хочет "
                     "перепродать её на Vinted. Напиши для него новое объявление."]
            if bought:
                extra.append(f"Куплено за {fmt_money(bought)}.")
            extra.append(self._market_line(row["brand"], row["size"], row["title"]))
            return await self._guarded("listing", iid, text + "\n".join(extra), photos,
                                       LISTING_SCHEMA, LISTING_SYSTEM)
        except AiError as e:
            res = self.template_listing(iid)
            res["note"] = f"AI не ответил ({e}) — текст по шаблону"
            return res

    def _bought(self, iid: int) -> float | None:
        row = self.db.q1("SELECT bought_price FROM deals WHERE item_id=? ORDER BY id DESC LIMIT 1",
                         (iid,))
        return row["bought_price"] if row and row["bought_price"] else None

    def template_listing(self, iid: int) -> dict:
        """Объявление по шаблону: данные вещи + цены рынка из базы (без запросов и модели)."""
        from .engine.listing import make_listing, seller_price
        from .engine.market import market_stats
        row = self.db.item(iid)
        med = q1 = None
        n, basis = 0, ""
        if row["brand"]:
            st = market_stats(self.db, self.s, row["brand"], row["size"], 30)
            if st.n < 5 and row["size"]:
                st = market_stats(self.db, self.s, row["brand"], None, 30)
            if st.n >= 5:
                med, q1, n = seller_price(st.median), seller_price(st.q1), st.n
                basis = row["brand"] + (f" {st.size}" if st.size else "")
        v = make_listing(row["title"] or "", row["brand"], row["size"], row["condition_id"],
                         med, q1, n, self._bought(iid), basis)
        return {"verdict": v, "model": "шаблон", "cost": 0.0, "created_at": now(), "cached": False}

    def template_from_photo(self, ident: dict | None, price=None) -> dict:
        from .engine.listing import make_listing
        v = (ident or {}).get("verdict", ident or {})
        title = " ".join(x for x in (v.get("brand"), v.get("model") or v.get("category_ru")) if x)
        lst = make_listing(title, v.get("brand"), v.get("size_on_label"), None,
                           getattr(price, "median", None), getattr(price, "q1", None),
                           getattr(price, "n", 0), None,
                           f"«{price.query}»" if price is not None and getattr(price, "n", 0) else "")
        return {"verdict": lst, "model": "шаблон", "cost": 0.0, "created_at": now(), "cached": False}

    async def listing_from_photo(self, images: list[bytes], ident: dict | None = None,
                                 price=None, hint: str = "") -> dict:
        """Объявление по фото с блошиного рынка (после identify и проверки цены)."""
        if not self.available or self.fast:
            return self.template_from_photo(ident, price)
        blocks = [{"data": base64.b64encode(b).decode(), "media_type": _media_type(b)}
                  for b in images[:MAX_PHOTOS]]
        lines = ["Пользователь купил эту вещь (фото выше) и хочет перепродать её на Vinted. "
                 "Напиши объявление."]
        if ident:
            v = ident.get("verdict", ident)
            lines.append("Распознано: " + "; ".join(str(x) for x in (
                v.get("summary"), v.get("brand"), v.get("model"), v.get("category_ru"),
                ("размер " + v["size_on_label"]) if v.get("size_on_label") else None) if x))
            if v.get("details"):
                lines.append("Детали: " + "; ".join(v["details"][:8]))
            if v.get("condition_notes"):
                lines.append("Состояние: " + "; ".join(v["condition_notes"][:6]))
        if price is not None and getattr(price, "n", 0):
            lines.append(f"Рынок на Vinted (запрос «{price.query}», {price.n} предложений): "
                         f"медиана {fmt_money(price.median)}, обычно {fmt_money(price.q1)}–"
                         f"{fmt_money(price.q3)}" + (f", продано по данным радара: медиана "
                                                    f"{fmt_money(price.sold_median)}"
                                                    if price.sold_median else ""))
        if hint.strip():
            lines.append("Подсказка пользователя: " + hint.strip()[:300])
        try:
            return await self._guarded("listing", 0, "\n".join(lines), blocks, LISTING_SCHEMA,
                                       LISTING_SYSTEM)
        except AiError as e:
            res = self.template_from_photo(ident, price)
            res["note"] = f"AI не ответил ({e}) — текст по шаблону"
            return res

    def _market_line(self, brand, size, title) -> str:
        if not brand:
            return "Данных рынка по бренду нет."
        from .engine.market import market_stats
        st = market_stats(self.db, self.s, brand, size, 30)
        if st.n < 5 and size:
            st = market_stats(self.db, self.s, brand, None, 30)
        if st.n < 5:
            return f"Данных рынка по бренду {brand} мало."
        line = (f"Рынок {brand}{(' ' + st.size) if st.size else ''} за 30 дней: {st.n} предложений, "
                f"медиана {fmt_money(st.median)} (с защитой покупателя), обычно "
                f"{fmt_money(st.q1)}–{fmt_money(st.q3)}")
        if st.sold_hours:
            line += f"; продаётся примерно за {st.sold_hours:.0f} ч"
        return line + "."

    # ------------------------------------------------------------ данные для модели
    async def _context(self, iid: int) -> tuple[str, list[str]]:
        row = self.db.item(iid)
        if not row:
            raise AiError("объявления нет в базе")
        if not row["checked_at"] and row["url"] and self.vinted is not None \
                and now() >= getattr(self.vinted, "blocked_until", 0):
            await self._fetch_page(row)
            row = self.db.item(iid)
        seller = self.db.seller(row["seller_id"]) if row["seller_id"] else None
        hit = self.db.q1("SELECT MAX(deal_pct) d, MAX(median) m FROM watch_items WHERE item_id=?",
                         (iid,))
        med, n, deal = (hit["m"] if hit else None), 0, (hit["d"] if hit else None)
        if self.scorer and row["brand"]:
            self.scorer.reset_cache()
            m2, n2 = self.scorer.group_median(row["brand"], row["size"])
            if (m2 is None or n2 < 5) and row["size"]:
                m2, n2 = self.scorer.group_median(row["brand"], None)
            if m2 and n2 >= 5:
                med, n = m2, n2
                if row["total_price"]:
                    deal = round((1 - row["total_price"] / med) * 100, 1)

        cond = CONDITIONS.get(row["condition_id"]) if row["condition_id"] else row["condition"]
        lines = [f"Объявление на {self.s['domain']}: {row['url'] or ''}",
                 f"Название: {row['title'] or '—'}",
                 "Бренд: {} · Размер: {} · Состояние: {}".format(
                     row["brand"] or "—", row["size"] or "—", cond or "—"),
                 f"Цена: {fmt_money(row['price'])}"
                 + (f" (с защитой покупателя {fmt_money(row['total_price'])})"
                    if row["total_price"] and row["price"] and row["total_price"] != row["price"]
                    else "")]
        stats = []
        if row["favourites"] is not None:
            stats.append(f"лайков {row['favourites']}")
        if row["views"] is not None:
            stats.append(f"просмотров {row['views']}")
        if row["first_seen"]:
            stats.append(f"замечено {(now() - row['first_seen']) / 3600:.0f} ч назад")
        if stats:
            lines.append("Активность: " + ", ".join(stats))
        if seller:
            lines.append("Продавец: {}{}{}{}".format(
                seller["login"] or row["seller_login"] or "—",
                f", рейтинг {seller['rating']:.1f}/5" if seller["rating"] is not None else "",
                f", отзывов {seller['reviews']}" if seller["reviews"] is not None else "",
                f", страна {seller['country']}" if seller["country"] else ""))
        elif row["seller_login"]:
            lines.append(f"Продавец: {row['seller_login']} (рейтинг неизвестен)")
        if med:
            lines.append(f"Медиана рынка для этого бренда{' и размера' if row['size'] else ''}: "
                         f"{fmt_money(med)}" + (f" по {n} объявлениям" if n else "")
                         + (f"; эта вещь дешевле на {deal:.0f} %" if deal and deal > 0 else ""))
        if row["risk"]:
            lines.append("Автоматически найденные признаки риска: "
                         + "; ".join(json.loads(row["risk"])))
        desc = (row["description"] or "").strip()
        lines.append("Описание продавца:\n" + (f'"""\n{desc[:3000]}\n"""' if desc
                                                 else "(описание не загружено)"))
        comps = self.db.q("""SELECT title, size, condition, total_price, status FROM items
                             WHERE brand=? COLLATE NOCASE AND id!=? AND total_price IS NOT NULL
                             ORDER BY first_seen DESC LIMIT 12""", (row["brand"] or "", iid))
        if comps:
            lines.append("Недавние объявления этого бренда на Vinted:")
            for c in comps:
                lines.append("- {} · {} · {} · {}{}".format(
                    (c["title"] or "")[:70], c["size"] or "—", c["condition"] or "—",
                    fmt_money(c["total_price"]), " (продано)" if c["status"] == "sold" else ""))
        photos = json.loads(row["photos"]) if row["photos"] else []
        if not photos and row["photo"]:
            photos = [row["photo"]]
        photos = [p for p in photos if isinstance(p, str) and p.startswith("https://")][:MAX_PHOTOS]
        lines.append(f"Фото: {len(photos)} шт." if photos else "Фото нет.")
        return "\n".join(lines), photos

    async def _fetch_page(self, row) -> None:
        try:
            info = await self.vinted.item_page(row["url"])
        except Exception as e:  # noqa: BLE001 — оценим по тому, что есть
            log.info("AI: страница вещи %s не загрузилась: %s", row["id"], e)
            return
        seller = self.db.seller(row["seller_id"]) if row["seller_id"] else None
        deal = self.db.q1("SELECT MAX(deal_pct) FROM watch_items WHERE item_id=?", (row["id"],))[0]
        risks = scam_signals(info.get("description"), deal_pct=deal,
                             seller_reviews=seller["reviews"] if seller else None)
        self.db.save_item_page(row["id"], info, risks)

    # ------------------------------------------------------------ автоматический режим
    def wants_auto(self, m) -> bool:
        mode = str(self.s["ai_auto"])
        if mode == "off" or not self.available:
            return False
        if any(f in m.flags for f in ("sold", "reserved")):
            return False
        tiers = {"steal": ("steal",), "deals": ("steal", "deal"), "all": None}.get(mode, ())
        return tiers is None or (m.score.tier in tiers)

    def schedule_auto(self, m, notifier) -> None:
        """Оценить в фоне и прислать результат отдельным сообщением после карточки."""
        async def job():
            try:
                res = await self.review(m.item.id)
            except AiError as e:
                log.info("авто-оценка %s: %s", m.item.id, e)
                return
            except Exception:  # noqa: BLE001
                log.exception("авто-оценка %s", m.item.id)
                return
            row = self.db.item(m.item.id)
            await notifier.text(review_html(res, row))
        t = asyncio.create_task(job(), name=f"ai-{m.item.id}")
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)


def _media_type(b: bytes) -> str:
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return "image/jpeg"


def _to_jpeg(data: bytes, side: int) -> bytes:
    """WebP с Vinted и большие фото → JPEG не больше side px (без Pillow — как есть)."""
    try:
        import io

        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((side, side))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=85)
            return out.getvalue()
    except Exception:  # noqa: BLE001
        return data


def _fill_defaults(v: dict, schema: dict) -> dict:
    """Маленькие локальные модели иногда пропускают поля — дополняем пустыми значениями."""
    for key, prop in schema.get("properties", {}).items():
        if key in v and v[key] is not None or key in v and "anyOf" in prop:
            continue
        if "enum" in prop:
            enum = prop["enum"]
            v[key] = next((x for x in ("unknown", "low", "consider") if x in enum), enum[0])
        elif prop.get("type") == "array":
            v[key] = []
        elif prop.get("type") == "string":
            v[key] = ""
        elif prop.get("type") == "boolean":
            v[key] = False
        else:
            v[key] = None
    return v


def _cost_tail(res: dict) -> str:
    if res.get("model") == "шаблон":
        return "по шаблону, без модели" + (f" · {res['note']}" if res.get("note") else "")
    cost = res.get("cost") or 0
    return f"{res.get('model', '')}" + (f" · ${cost:.3f}" if cost else " · локально")


def _image_block(p) -> dict:
    if isinstance(p, dict):
        return {"type": "image", "source": {"type": "base64", "media_type": p["media_type"],
                                            "data": p["data"]}}
    return {"type": "image", "source": {"type": "url", "url": p}}


def _api_message(e) -> str:
    body = getattr(e, "body", None)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])[:200]
    return str(getattr(e, "message", "") or e)[:200]


# ================================================================ оформление
def _clip(x, n: int = 200) -> str:
    x = str(x)
    return x if len(x) <= n else x[: n - 1] + "…"


def review_html(res: dict, row=None) -> str:
    """Оценка для Telegram (HTML, ≤ 4096 символов)."""
    v = res["verdict"]
    out = []
    if row is not None:
        out.append(f'🤖 <b>AI-оценка:</b> <a href="{escape(row["url"] or "")}">'
                   f'{escape((row["title"] or "")[:60])}</a>')
    else:
        out.append("🤖 <b>AI-оценка</b>")
    out.append(f"<b>{VERDICTS.get(v.get('verdict'), '?')}</b> · уверенность "
               f"{CONFIDENCE.get(v.get('confidence'), '?')}")
    if v.get("summary"):
        out.append(escape(_clip(v["summary"], 600)))
    out.append(f"\n<b>Оригинальность:</b> риск подделки {LEVELS.get(v.get('authenticity_risk'), '?')}")
    out += [f"• {escape(_clip(x))}" for x in (v.get("authenticity_notes") or [])[:5]]
    if v.get("condition_notes"):
        out.append("<b>Состояние:</b>")
        out += [f"• {escape(_clip(x))}" for x in v["condition_notes"][:5]]
    if v.get("red_flags"):
        out.append("<b>⚠️ Настораживает:</b>")
        out += [f"• {escape(_clip(x))}" for x in v["red_flags"][:5]]
    prices = []
    if v.get("fair_price_eur"):
        prices.append(f"честная цена ≈ {fmt_money(v['fair_price_eur'])}")
    if v.get("resale_price_eur"):
        prices.append(f"перепродать ≈ {fmt_money(v['resale_price_eur'])}")
    if prices:
        out.append("💶 " + " · ".join(prices))
    if v.get("photos_to_request"):
        out.append("📸 Попросить фото: " + escape("; ".join(v["photos_to_request"][:5])))
    if v.get("message_to_seller_de"):
        out.append("\n✉️ Сообщение продавцу (нажмите, чтобы скопировать):\n<code>"
                   + escape(v["message_to_seller_de"][:900]) + "</code>")
    tail = _cost_tail(res)
    if res.get("cached"):
        tail += " · сохранённая оценка"
    out.append(f"<i>{escape(tail)}</i>")
    text = "\n".join(out)
    if len(text) > 4000:   # лимит Telegram; режем по строкам, чтобы не сломать HTML-теги
        while out and len("\n".join(out)) > 3990:
            out.pop(-2 if len(out) > 1 else -1)
        text = "\n".join(out)
    return text


def identify_html(res: dict) -> str:
    """Что на фото — для Telegram."""
    v = res["verdict"]
    out = ["📸 <b>" + escape(_clip(v.get("summary") or "Вещь", 300)) + "</b>"]
    meta = [x for x in (v.get("brand"), v.get("model"), v.get("category_ru")) if x]
    if meta:
        out.append(escape(" · ".join(meta)) + f" · уверенность {CONFIDENCE.get(v.get('confidence'), '?')}")
    if v.get("size_on_label"):
        out.append(f"Размер на ярлыке: {escape(v['size_on_label'])}")
    if v.get("details"):
        out.append("Детали: " + escape(_clip("; ".join(v["details"][:6]), 400)))
    if v.get("condition_notes"):
        out.append("Состояние: " + escape(_clip("; ".join(v["condition_notes"][:4]), 300)))
    if v.get("authenticity_checks"):
        out.append("🔍 <b>Проверьте на месте:</b>")
        out += [f"• {escape(_clip(x, 160))}" for x in v["authenticity_checks"][:5]]
    return "\n".join(out)


def listing_html(res: dict, row=None) -> str:
    """Готовое объявление для Vinted (текст в <code> — копируется нажатием)."""
    v = res["verdict"]
    out = ["📝 <b>Объявление для Vinted</b>"
           + (f": {escape((row['title'] or '')[:50])}" if row is not None else "")]
    out.append("\n<b>Заголовок</b>\n<code>" + escape(v.get("title_de", "")[:100]) + "</code>")
    desc = (v.get("description_de") or "").strip()
    tags = " ".join("#" + t.lstrip("#").replace(" ", "") for t in (v.get("hashtags") or [])[:8])
    if tags:
        desc += "\n\n" + tags
    out.append("<b>Описание</b>\n<code>" + escape(desc[:2000]) + "</code>")
    out.append(f"Состояние: <b>{escape(v.get('condition_de', ''))}</b> · категория: "
               f"{escape(_clip(v.get('category_hint_ru', ''), 120))}")
    if v.get("price_eur"):
        out.append(f"💶 Цена: <b>{fmt_money(v['price_eur'])}</b> · предложения не ниже "
                   f"{fmt_money(v.get('min_price_eur'))}")
    if v.get("price_reasoning_ru"):
        out.append("<i>" + escape(_clip(v["price_reasoning_ru"], 300)) + "</i>")
    if v.get("measurements_to_add_ru"):
        out.append("📏 Добавьте: " + escape(_clip("; ".join(v["measurements_to_add_ru"][:6]), 300)))
    if v.get("photo_tips_ru"):
        out.append("📷 Фото: " + escape(_clip("; ".join(v["photo_tips_ru"][:5]), 300)))
    tail = _cost_tail(res)
    if res.get("cached"):
        tail += " · сохранённый текст"
    out.append(f"<i>{escape(tail)}</i>")
    text = "\n".join(out)
    while len(text) > 4000 and len(out) > 3:
        out.pop(-2)
        text = "\n".join(out)
    return text[:4096]
