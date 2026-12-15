"""AI-оценка объявления через Claude API: оригинальность, состояние по фото, честная цена,
риски и черновик сообщения продавцу на немецком.

Ключ — ANTHROPIC_API_KEY в .env. Расходы ограничены настройкой ai_daily_budget_usd.
Пакет anthropic необязателен: без него остальное работает, а кнопка AI объясняет, что сделать.
"""
from __future__ import annotations

import asyncio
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
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------ доступность
    def setup_problem(self) -> str | None:
        """None, если всё готово; иначе — что нужно сделать."""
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
        row = self.db.q1("""SELECT * FROM ai_reviews WHERE item_id=? AND verdict IS NOT NULL
                            ORDER BY created_at DESC LIMIT 1""", (iid,))
        if not row or (max_age_days is not None and now() - row["created_at"] > max_age_days * 86400):
            return None
        return {"verdict": json.loads(row["verdict"]), "model": row["model"],
                "cost": row["cost_usd"] or 0.0, "created_at": row["created_at"], "cached": True}

    def _save(self, iid: int, model: str, verdict: dict | None, cost: float, error: str | None):
        self.db.x("INSERT INTO ai_reviews(item_id, created_at, model, verdict, cost_usd, error)"
                  " VALUES(?,?,?,?,?,?)",
                  (iid, now(), model, json.dumps(verdict, ensure_ascii=False) if verdict else None,
                   cost, error))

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
            budget = float(self.s["ai_daily_budget_usd"])
            if self.spent_today() >= budget:
                raise AiError(f"дневной лимит AI ${budget:g} исчерпан — завтра снова можно "
                              "(или увеличьте ai_daily_budget_usd)")
            text, photos = await self._context(iid)
            model = str(self.s["ai_model"]).strip() or "claude-opus-5-5"
            try:
                verdict, cost, used_model = await self._ask(model, text, photos)
            except AiError as e:
                self._save(iid, model, None, 0.0, str(e))
                raise
            self._save(iid, used_model, verdict, cost, None)
            return {"verdict": verdict, "model": used_model, "cost": cost,
                    "created_at": now(), "cached": False}

    async def _ask(self, model: str, text: str, photos: list[str]) -> tuple[dict, float, str]:
        import anthropic
        try:
            try:
                resp = await self._call(model, text, photos)
            except anthropic.BadRequestError:
                if not photos:
                    raise
                # чаще всего — Anthropic не смог скачать фото; пробуем без них
                log.info("AI: запрос с фото отклонён, повторяю без фото")
                resp = await self._call(model, text + "\n\n(Фото загрузить не удалось.)", [])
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

    async def _call(self, model: str, text: str, photos: list[str]):
        content: list[dict] = [{"type": "image", "source": {"type": "url", "url": u}}
                               for u in photos[:MAX_PHOTOS]]
        content.append({"type": "text", "text": text})
        known = model in MODELS
        output_config: dict = {"format": {"type": "json_schema", "schema": SCHEMA}}
        kwargs: dict = {"model": model, "max_tokens": MAX_TOKENS, "system": SYSTEM,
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
    tail = f"{res.get('model', '')} · ${res.get('cost', 0):.3f}"
    if res.get("cached"):
        tail += " · сохранённая оценка"
    out.append(f"<i>{escape(tail)}</i>")
    text = "\n".join(out)
    if len(text) > 4000:   # лимит Telegram; режем по строкам, чтобы не сломать HTML-теги
        while out and len("\n".join(out)) > 3990:
            out.pop(-2 if len(out) > 1 else -1)
        text = "\n".join(out)
    return text
