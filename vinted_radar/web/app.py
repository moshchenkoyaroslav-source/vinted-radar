"""Веб-интерфейс (FastAPI + Jinja2 + htmx) и REST API для расширения Chrome."""
from __future__ import annotations

import asyncio
import io
import json
import os
import time
from datetime import datetime
from html import escape

from fastapi import FastAPI, File, Form, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (HTMLResponse, JSONResponse, PlainTextResponse,
                               RedirectResponse, Response)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from ..ai import CONFIDENCE, LEVELS, VERDICTS, AiError
from ..config import DEFAULTS
from ..engine.market import WEEKDAYS, brands_overview, cheapest_now, market_stats
from ..engine.offer import offer_for
from ..engine.trends import hot_keywords
from ..engine.tuning import apply as tune_apply
from ..engine.tuning import watch_report
from ..engine.risk import scam_signals
from ..engine.watch import DELIVER_MODES, Watch
from ..health import problems
from ..notify.formatter import country_flag
from ..util import fmt_money, human_age, median, now
from ..vinted.errors import VintedError
from ..vinted.models import CONDITIONS
from ..vinted import catalogs
from ..vinted.url_parser import UrlError, parse_vinted_url
from . import choices
from .auth import hash_password, verify_password
from .charts import bars, step_line

HERE = os.path.dirname(os.path.abspath(__file__))
OPEN_PATHS = ("/static", "/login", "/api/health", "/favicon.ico")

SETTING_LABELS = {
    "domain": ("Домен Vinted", "vinted.de; после смены перезапустите бота"),
    "source": ("Источник данных", "auto — JSON API, при сбое HTML; api; html"),
    "paused": ("Опрос на паузе", ""),
    "default_interval_min": ("Интервал по умолчанию, мин", "для новых наблюдений, ≥ 2"),
    "jitter": ("Разброс интервала", "0.3 = ±30 %"),
    "min_gap_s": ("Пауза между запросами, с", "общий лимит к Vinted"),
    "max_pages": ("Страниц при догрузке", "если пропущено много новых"),
    "session_rotate_min": ("Новая сессия каждые, мин", ""),
    "first_run": ("Первый проход", "silent — тихо; newest — прислать 1 самое новое"),
    "seller_lookups_per_run": ("Проверок продавцов за опрос", "профиль продавца: страна, город, рейтинг"),
    "seller_countries": ("Страны продавца (для всех)", "DE — только Германия; «DE, AT»; пусто — любые"),
    "skip_seller_holiday": ("Пропускать продавцов в отпуске", "всё равно не отправят скоро"),
    "seller_max_offline_days": ("Продавец не заходил дольше, дн.", "не присылать; 0 — не важно"),
    "seller_info_on_cards": ("Город продавца в карточках", "+1 запрос на находку, если лимит позволяет"),
    "seller_wait_min": ("Ждать проверки продавца, мин", "если лимит запросов кончился; потом — без проверки"),
    "quiet_hours": ("Тихие часы", "например 23:00-07:00, пусто — выкл."),
    "quiet_mode": ("Режим тихих часов", "hold — придут утром; silent — без звука; drop — не слать"),
    "digest_every_h": ("Дайджест каждые, ч", "для наблюдений в режиме «дайджест»"),
    "deal_pct": ("Порог 💰 deal, %", "на сколько ниже медианы"),
    "steal_pct": ("Порог 🔥 steal, %", ""),
    "median_days": ("Окно медианы, дней", ""),
    "median_min_count": ("Мин. объявлений для медианы", ""),
    "default_shipping": ("Доставка по умолчанию, €", "для расчёта маржи"),
    "hot_likes_per_hour": ("«Горячее»: лайков в час", ""),
    "hot_min_likes": ("«Горячее»: минимум лайков", ""),
    "daily_summary_hour": ("Час ежедневной сводки", "0–23"),
    "stall_alert_hours": ("Тревога, если нет ответа Vinted, ч", ""),
    "track_check_hours": ("Проверять отслеживаемые раз в, ч", ""),
    "keep_days": ("Хранить историю, дней", ""),
    "timezone": ("Часовой пояс", "Europe/Berlin"),
    "show_photo": ("Фото в Telegram", ""),
    "use_synonyms": ("Синонимы в фильтрах", "af1 = air force 1, jacke = jacket и т. п."),
    "synonyms": ("Свои синонимы", "через ; — например: bape = a bathing ape; sb = skateboarding"),
    "notify_price_drops": ("Сообщать о подешевевших", "отсеянное по цене стало подходить / присланное ещё дешевле"),
    "rematch_drop_pct": ("«Ещё дешевле» от, %", "для уже присланных вещей"),
    "relist_detect": ("Узнавать перевыложенные", "тот же продавец или полностью совпадающая вещь"),
    "skip_relists": ("Не присылать перевыложенное повторно", "если уже присылал и продавец тот же"),
    "deep_check": ("Глубокая проверка", "off · steal · deals · all — читать страницу вещи: описание, фото, признаки мошенничества"),
    "deep_checks_per_hour": ("Глубоких проверок в час", "каждая — 1 запрос к Vinted"),
    "ai_provider": ("Модель (необязательно)", "off — без модели; local — локальная через Ollama (бесплатно, без облака, см. README); claude — облачный Claude API"),
    "ai_local_url": ("Адрес Ollama", "http://127.0.0.1:11434 — если Ollama на этом же Pi"),
    "ai_local_model": ("Локальная модель", "понимающая фото: qwen3-vl:2b (легче и быстрее), gemma3:4b (точнее)"),
    "ai_local_fast": ("Быстрый режим (для Pi)", "1 фото, короткий ответ; объявления — по шаблону"),
    "ai_local_keep_alive": ("Держать модель в памяти", "30m — следующее фото без загрузки; 0 — сразу выгружать"),
    "ai_auto": ("AI-оценка автоматически", "off · steal · deals · all — на Pi с локальной моделью лучше off"),
    "ai_model": ("Модель Claude", "только для ai_provider = claude"),
    "ai_effort": ("Глубина Claude", "только для claude: low · medium · high"),
    "ai_daily_budget_usd": ("Лимит Claude в день, $", "только для claude"),
    "weekly_report_day": ("Недельный отчёт: день", "0 — пн … 6 — вс, -1 — выключить"),
    "weekly_report_hour": ("Недельный отчёт: час", ""),
    "backup_to_telegram": ("Копия базы в Telegram раз в неделю", "на случай поломки карты памяти Pi"),
    "health_alerts": ("Тревоги о здоровье Pi", "перегрев, мало места на карте"),
    "seller_watch_interval_min": ("Опрос любимых продавцов, мин", ""),
    "price_checks_per_hour": ("Проверок цены в час", "/price и фото вещи: каждая — 1 запрос к Vinted"),
    "flip_markup_pct": ("Наценка при перепродаже, %", "для подсказки «выгодно брать до»"),
    "photo_check": ("Сравнение фото", "off · deals · matched — те же фото у другого продавца = риск мошенничества"),
    "photo_checks_per_hour": ("Сравнений фото в час", "каждое — загрузка одной картинки с CDN Vinted"),
    "listing_check_hours": ("Свои объявления: проверять раз в N ч",
                            "лайки, цена, продано ли; 1 запрос на объявление; 0 — не следить"),
    "stock_stale_days": ("Склад: напоминать через N дней", "о вещах, которые не продаются; 0 — выкл."),
    "requests_per_hour_warn": ("Предупреждать, если запросов в час больше",
                               "оценка по интервалам наблюдений; меньше — безопаснее"),
    "auto_update": ("Обновления с GitHub", "раз в день проверять новую версию; «самому» — "
                    "обновится и перезапустится, при сбое вернёт прежнюю"),
    "auto_update_hour": ("Проверять обновления в", "для «обновляться самому» лучше ночью, например 04:00"),
    "research_sample_per_day": ("📊 Вещей в выборку в день", "всего на все 📊-наблюдения; каждую "
                                "перепроверю до 7 раз за 30 дней"),
    "research_checks_per_hour": ("📊 Перепроверок в час", "1 запрос к Vinted на проверку; "
                                 "нужно ≈ выборка в день × 7 / 24"),
    "research_track_finds": ("📊 Следить и за находками", "продаются ли 💰/🔥 находки на самом деле — "
                             "до 40 в день"),
    "research_interval_min": ("📊 Опрашивать бренд раз в, мин",
                              "для новых 📊-наблюдений; чаще не нужно: сколько выложили сверх "
                              "страницы выдачи, считаю по номерам объявлений"),
    "research_max_per_hour": ("📊 Хранить объявлений бренда в час, не больше",
                              "остальные только считаю: для цен хватает, а база не раздувается"),
    "research_starter": ("📊 Набор брендов", "через запятую; включается кнопкой на «Аналитике» "
                         "или /research start"),
    "research_keep_days": ("📊 Хранить данные, дней", "выборка не удаляется никогда; это про "
                           "списки объявлений для цен"),
    "flip_minutes": ("Минут на одну перепродажу", "поиск, переписка, забрать/отправить, фото, "
                     "объявление, упаковка"),
    "hourly_target": ("Цель, € в час", "меньше — «не стоит вашего времени»"),
    "hours_per_week": ("Часов в неделю на перепродажу", "для расчёта «сколько в неделю»"),
    "haggle_pct": ("Торг при продаже, %", "насколько ниже последней цены отдаёте"),
    "packaging_cost": ("Упаковка, € на вещь", ""),
}
ANALYTICS_SETTINGS = ["hourly_target", "flip_minutes", "hours_per_week", "haggle_pct", "deal_pct",
                      "default_shipping", "packaging_cost"]


# скорость сбора: название → (вещей в выборку в день, перепроверок в час, интервал бренда, мин)
SPEED_PRESETS = {
    "calm": ("Спокойно", 100, 25, 60),
    "fast": ("Быстрее", 200, 50, 45),
    "max": ("Максимум", 300, 70, 30),
}
SPEED_LIMITS = {                      # границы полей: (мин, макс)
    "research_sample_per_day": (10, 600),
    "research_checks_per_hour": (5, 120),
    "research_interval_min": (15, 240),
    "research_max_per_hour": (5, 200),
}
CHECKS_PER_ITEM = 4.5                 # сколько проверок в среднем получает вещь (продают и раньше)


def speed_info(settings, n_brands: int) -> dict:
    """Что даёт текущая скорость: запросов в час, хватает ли проверок, сколько вещей за 2 недели."""
    sample = float(settings["research_sample_per_day"] or 0)
    checks = float(settings["research_checks_per_hour"] or 0)
    interval = max(15.0, float(settings["research_interval_min"] or 60))
    need = sample * CHECKS_PER_ITEM / 24
    searches = n_brands * 60 / interval
    return {"need": need, "checks": checks, "searches": searches, "total": searches + checks,
            "ok": checks >= need, "warn": float(settings["requests_per_hour_warn"] or 0),
            "items_2w": int(min(sample, checks * 24 / CHECKS_PER_ITEM) * 14)}


def price_rows(db, st: dict, brand: str = "", kind: str = "", cat: str = "") -> list:
    """Таблица цен объявлений для страницы «Аналитика»: фильтр по бренду, виду строк и категории.

    kind: brand — бренд целиком · models — модели · categories — бренд × категория.
    cat: одна категория («шапки и кепки») — цены по ней у всех брендов рядом."""
    from ..engine.analytics import price_table
    from ..engine.research import brand_key
    rows = price_table(db, [w.id for w in st["watches"]], 30, 5 if (brand or cat) else 10)
    if brand:
        rows = [r for r in rows if brand_key(r.brand) == brand_key(brand)]
    if cat:
        rows = [r for r in rows if r.cat == cat]
        rows.sort(key=lambda r: r.p50)                    # от дешёвых брендов к дорогим
    elif kind == "brand":
        rows = [r for r in rows if r.seg is None and r.cat is None]
    elif kind == "models":
        rows = [r for r in rows if r.seg and not r.seg.startswith("·")]
    elif kind == "categories":
        rows = [r for r in rows if r.cat]
    else:                                                 # по умолчанию без строк «бренд × категория»
        rows = [r for r in rows if not r.cat]
    return rows[:300]


def starter_left(st: dict) -> list[str]:
    """Бренды из набора, которые ещё не собираются."""
    from ..engine.research import brand_key
    on = {brand_key(b) for w in st["watches"] for b in w.brand_names}
    return [b for b in st.get("starter", []) if brand_key(b) not in on]


def create_app(ctx) -> FastAPI:  # noqa: C901 — один модуль маршрутов
    db = ctx.db
    settings = ctx.settings
    app = FastAPI(title="vinted-radar", docs_url="/api/docs", redoc_url=None)
    templates = Jinja2Templates(directory=os.path.join(HERE, "templates"))
    env = templates.env
    env.filters["money"] = lambda v: fmt_money(v)
    env.filters["ago"] = lambda ts: human_age(now() - ts) if ts else "—"
    env.filters["until"] = lambda ts: human_age(ts - now()) if ts else "—"
    env.filters["dt"] = lambda ts: datetime.fromtimestamp(ts).strftime("%d.%m %H:%M") if ts else "—"
    env.filters["flag"] = country_flag
    env.filters["num"] = lambda v: "" if v is None else (f"{v:g}" if isinstance(v, float) else v)
    env.filters["date"] = lambda ts: datetime.fromtimestamp(ts).strftime("%d.%m.%Y") if ts else ""
    env.filters["isodate"] = lambda ts: datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts else ""
    env.filters["med"] = lambda vals: median(vals) if vals else None
    env.filters["cond"] = lambda cid, txt=None: CONDITIONS.get(cid) or txt or ""
    env.filters["jsonload"] = lambda s: json.loads(s) if s else []
    env.globals["CONDITIONS"] = CONDITIONS
    env.globals.update(VERDICTS=VERDICTS, LEVELS=LEVELS, CONFIDENCE=CONFIDENCE, WEEKDAYS=WEEKDAYS)
    env.filters["hours"] = lambda h: (f"{h:.0f} ч" if h < 48 else f"{h / 24:.1f} дн.") if h is not None else "—"
    env.globals["DELIVER_MODES"] = DELIVER_MODES
    env.globals["MODE_LABEL"] = {"instant": "🔔 сразу", "silent": "🔕 без звука",
                                 "digest": "🗞 дайджест", "off": "⛔ не слать"}
    env.globals["C"] = choices
    env.globals["catalog_label"] = catalogs.label
    env.filters["catalog_labels"] = lambda ids: {str(i): catalogs.label(i) for i in ids or []}
    env.filters["tojson_attr"] = lambda v: json.dumps(v, ensure_ascii=False)
    app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
    brand_cache: dict[str, tuple[float, list]] = {}
    facet_cache: dict[str, tuple[float, list]] = {}
    FACETS = {"color": "цвета", "material": "материалы"}

    def form_hints() -> dict:
        """Подсказки для формы из уже виденных объявлений — без запросов к Vinted."""
        since = now() - 30 * 86400
        brands = choices.popular_brands()
        seen = {b.lower() for b in brands}
        for r in db.q("SELECT MIN(brand) b, COUNT(*) n FROM items WHERE brand IS NOT NULL "
                      "AND brand != '' AND first_seen > ? GROUP BY norm(brand) "
                      "ORDER BY n DESC LIMIT 12", (since,)):
            if r["b"].lower() not in seen:
                brands.append(r["b"])
                seen.add(r["b"].lower())
        std = {v for _, vals in choices.SIZE_GROUPS for v in vals}
        sizes = [r["s"] for r in db.q(
            "SELECT size s, COUNT(*) n FROM items WHERE size IS NOT NULL AND size != '' "
            "AND first_seen > ? GROUP BY size HAVING n >= 3 ORDER BY n DESC LIMIT 12", (since,))
            if r["s"] not in std]
        return {"brands": brands, "sizes": sizes}

    # ================================================================ доступ
    @app.middleware("http")
    async def auth(request: Request, call_next):
        path = request.url.path
        if path.startswith(OPEN_PATHS):
            return await call_next(request)
        pw = db.get_setting("web_password_hash")
        token = request.headers.get("X-Radar-Token") or request.query_params.get("token")
        if path.startswith("/api/"):
            if token and token == db.secret("api_token", 24):
                return await call_next(request)
            if not pw or request.session.get("auth"):
                return await call_next(request)
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if pw and not request.session.get("auth"):
            return RedirectResponse("/login?next=" + path, status_code=303)
        return await call_next(request)

    app.add_middleware(SessionMiddleware, secret_key=db.secret("session_secret", 32),
                       max_age=30 * 86400, same_site="lax")
    app.add_middleware(CORSMiddleware, allow_origin_regex=r"chrome-extension://.*",
                       allow_methods=["*"], allow_headers=["*"])

    def page(request: Request, name: str, **kw):
        kw.setdefault("nav", name.split(".")[0])
        kw["request"] = request
        kw["paused"] = settings["paused"]
        kw["blocked"] = ctx.client.blocked_until > now()
        kw["has_password"] = bool(db.get_setting("web_password_hash"))
        return templates.TemplateResponse(request, name, kw)

    @app.get("/login", response_class=HTMLResponse)
    async def login_form(request: Request, next: str = "/"):
        return templates.TemplateResponse(request, "login.html", {"next": next, "error": None})

    @app.post("/login")
    async def login(request: Request, password: str = Form(""), next: str = Form("/")):
        if verify_password(password, db.get_setting("web_password_hash")):
            request.session["auth"] = True
            safe = next if next.startswith("/") and not next.startswith("//") else "/"
            return RedirectResponse(safe, status_code=303)
        await asyncio.sleep(1)
        return templates.TemplateResponse(request, "login.html", {"next": next, "error": "Неверный пароль"},
                                          status_code=401)

    @app.get("/logout")
    async def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    # ================================================================ данные
    def feed_rows(state="matched", watch=None, tier=None, q=None, limit=48, offset=0, since=None):
        sql = ["""SELECT wi.watch_id, wi.state, wi.reason, wi.flags, wi.deal_pct, wi.tier, wi.median,
                  wi.created_at AS found_at, i.*, s.rating AS s_rating, s.reviews AS s_reviews,
                  s.country AS s_country, s.city AS s_city, w.data AS wdata
                  FROM watch_items wi JOIN items i ON i.id = wi.item_id
                  LEFT JOIN sellers s ON s.id = i.seller_id
                  LEFT JOIN watches w ON w.id = wi.watch_id WHERE 1=1"""]
        args: list = []
        if state in ("matched", "rejected", "seeded"):
            sql.append("AND wi.state=?")
            args.append(state)
        else:
            sql.append("AND wi.state!='seeded'")
        if watch:
            sql.append("AND wi.watch_id=?")
            args.append(int(watch))
        if tier == "deals":
            sql.append("AND wi.tier IS NOT NULL")
        elif tier == "hot":
            sql.append("AND wi.flags LIKE '%hot%'")
        if q:
            sql.append("AND (i.title LIKE ? OR i.brand LIKE ?)")
            args += [f"%{q}%", f"%{q}%"]
        if since:
            sql.append("AND wi.created_at>=?")
            args.append(since)
        sql.append("AND i.id NOT IN (SELECT item_id FROM hidden)")
        sql.append("ORDER BY wi.created_at DESC, i.id DESC LIMIT ? OFFSET ?")
        args += [limit, offset]
        rows = []
        for r in db.q(" ".join(sql), args):
            d = dict(r)
            d["watch_name"] = Watch.from_json(d.pop("wdata")).name if r["wdata"] else ""
            d["flags"] = json.loads(d["flags"] or "[]")
            rows.append(d)
        return rows

    def watch_names():
        return {w.id: w.name for w in db.watches()}

    def counts(since):
        r = db.q1("""SELECT SUM(state='matched') m, SUM(state='rejected') r, COUNT(*) n
                     FROM watch_items WHERE created_at>=? AND state!='seeded'""", (since,))
        sent = db.q1("SELECT COUNT(*) FROM outbox WHERE status='sent' AND sent_at>=? AND kind='item'",
                     (since,))[0]
        return {"matched": r["m"] or 0, "rejected": r["r"] or 0, "seen": r["n"] or 0, "sent": sent}

    # ================================================================ страницы
    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request):
        t = now()
        start = t - 48 * 3600
        hourly = {int(r[0]): r[1] for r in db.q(
            "SELECT CAST((created_at - ?) / 3600 AS INT) b, COUNT(*) FROM watch_items "
            "WHERE created_at>=? AND state='matched' GROUP BY b", (start, start))}
        values = [hourly.get(i, 0) for i in range(48)]
        labels = [datetime.fromtimestamp(start + i * 3600).strftime("%H") for i in range(48)]
        events = db.q("SELECT * FROM events ORDER BY id DESC LIMIT 8")
        return page(request, "dashboard.html",
                    today=counts(t - 86400), week=counts(t - 7 * 86400),
                    recent=feed_rows(limit=12), chart=bars(values, labels),
                    watches=db.watch_rows(), names=watch_names(), events=events,
                    client=ctx.client, started=ctx.started_at, settings=settings,
                    chats=db.q("SELECT * FROM chats"), telegram=bool(ctx.telegram),
                    pairing=db.secret("pairing_code", 4), health=ctx.health(),
                    health_problems=[t for _, t in problems(ctx.health())],
                    ai_spent=ctx.ai.spent_today(), ai_ready=ctx.ai.available)

    @app.get("/feed", response_class=HTMLResponse)
    async def feed(request: Request, state: str = "matched", watch: str = "", tier: str = "",
                   q: str = "", page_no: int = 1):
        limit = 48
        rows = feed_rows(state, watch or None, tier or None, q or None, limit, (page_no - 1) * limit)
        ctxd = dict(rows=rows, state=state, watch=watch, tier=tier, q=q, page_no=page_no,
                    names=watch_names(), more=len(rows) == limit)
        if request.headers.get("HX-Request") and request.headers.get("HX-Target") == "feed-grid":
            return templates.TemplateResponse(request, "_feed_grid.html", ctxd)
        return page(request, "feed.html", **ctxd)

    @app.get("/items/{iid}", response_class=HTMLResponse)
    async def item_page(request: Request, iid: int):
        it = db.item(iid)
        if not it:
            return page(request, "message.html", title="Не найдено", text="Объявления нет в базе.")
        prices = [(r["ts"], r["price"]) for r in
                  db.q("SELECT ts, price FROM price_points WHERE item_id=? ORDER BY ts", (iid,))]
        likes = [(r["ts"], r["favourites"]) for r in
                 db.q("SELECT ts, favourites FROM like_points WHERE item_id=? ORDER BY ts", (iid,))]
        hits = db.q("""SELECT wi.*, w.data FROM watch_items wi LEFT JOIN watches w ON w.id=wi.watch_id
                       WHERE wi.item_id=? ORDER BY wi.created_at""", (iid,))
        seller = db.seller(it["seller_id"]) if it["seller_id"] else None
        tracked = db.q1("SELECT * FROM tracked WHERE item_id=?", (iid,))
        similar = db.q("""SELECT * FROM items WHERE brand=? COLLATE NOCASE AND id!=? AND
                          (size=? OR ? IS NULL) ORDER BY first_seen DESC LIMIT 8""",
                       (it["brand"], iid, it["size"], it["size"]))
        offer, _ = offer_for(db, ctx.poller.scorer, iid)
        return page(request, "item.html", it=it, seller=seller, tracked=tracked, similar=similar,
                    offer=offer, listing=ctx.ai.last_result("listing", iid),
                    **ai_ctx(iid),
                    hits=[(h, Watch.from_json(h["data"]).name if h["data"] else "") for h in hits],
                    price_chart=step_line(prices, unit=" €") if prices else "",
                    likes_chart=step_line(likes) if len(likes) > 1 else "", nav="feed")

    def ai_ctx(iid: int, review=None, error=None) -> dict:
        ai = ctx.ai
        return {"iid": iid, "review": review or ai.last_review(iid), "error": error,
                "ai_on": ai.provider != "off",
                "problem": ai.setup_problem(), "spent": ai.spent_today(),
                "budget": f"{float(settings['ai_daily_budget_usd']):g}"}

    @app.post("/items/{iid}/ai", response_class=HTMLResponse)
    async def item_ai(request: Request, iid: int, force: int = 0):
        try:
            res = await ctx.ai.review(iid, force=bool(force))
            return templates.TemplateResponse(request, "_ai.html", ai_ctx(iid, review=res))
        except AiError as e:
            return templates.TemplateResponse(request, "_ai.html", ai_ctx(iid, error=str(e)))

    @app.post("/items/{iid}/listing", response_class=HTMLResponse)
    async def item_listing(request: Request, iid: int, force: int = 0):
        kw = {"iid": iid, "problem": ctx.ai.setup_problem()}
        try:
            kw["listing"] = await ctx.ai.listing(iid, force=bool(force))
        except AiError as e:
            kw["error"] = str(e)
        return templates.TemplateResponse(request, "_listing.html", kw)

    @app.post("/items/{iid}/refresh", response_class=HTMLResponse)
    async def item_refresh(request: Request, iid: int):
        it = db.item(iid)
        if not it or not it["url"]:
            return HTMLResponse('<span class="err">Нет ссылки на объявление</span>')
        try:
            info = await ctx.client.item_page(it["url"])
        except VintedError as e:
            return HTMLResponse(f'<span class="err">Ошибка: {escape(str(e))}</span>')
        seller = db.seller(it["seller_id"]) if it["seller_id"] else None
        deal = db.q1("SELECT MAX(deal_pct) FROM watch_items WHERE item_id=?", (iid,))[0]
        risks = scam_signals(info.get("description"), deal_pct=deal,
                             seller_reviews=seller["reviews"] if seller else None)
        db.save_item_page(iid, info, risks)
        return HTMLResponse("", headers={"HX-Refresh": "true"})

    def seller_watch(sid: int, login: str) -> Watch:
        """Наблюдение за продавцом: существующее или новое."""
        for w in db.watches():
            if w.seller_id == sid:
                return w
        w = db.save_watch(Watch.for_seller(sid, login, float(settings["seller_watch_interval_min"])))
        ctx.poller.wake.set()
        return w

    # ---------------------------------------------------------------- действия с вещью
    @app.post("/items/{iid}/{action}", response_class=HTMLResponse)
    async def item_action(iid: int, action: str):
        it = db.item(iid)
        if action == "hide":
            db.hide(iid)
            return HTMLResponse('<div class="card muted">Скрыто</div>')
        if action == "track":
            db.x("INSERT OR IGNORE INTO tracked(item_id, created_at, last_price, last_check)"
                 " VALUES(?,?,?,?)", (iid, now(), it["price"] if it else None, now()))
            return HTMLResponse('<span class="ok">⭐ Слежу</span>')
        if action == "untrack":
            db.x("DELETE FROM tracked WHERE item_id=?", (iid,))
            return HTMLResponse('<span class="ok">Больше не слежу</span>')
        if action == "block-seller" and it:
            key = it["seller_login"] or (str(it["seller_id"]) if it["seller_id"] else None)
            if key:
                db.block("seller", key)
                return HTMLResponse(f'<span class="ok">🚫 {key} в блок-листе</span>')
        if action == "watch-seller" and it:
            if not it["seller_id"]:
                return HTMLResponse('<span class="err">Id продавца неизвестен — нажмите «🔄 Обновить с Vinted»</span>')
            w = seller_watch(it["seller_id"], it["seller_login"] or "")
            return HTMLResponse(f'<span class="ok">👤 Слежу за продавцом: '
                                f'<a href="/watches/{w.id}/edit">наблюдение #{w.id}</a></span>')
        if action == "bought" and it:
            old = db.q1("SELECT id FROM deals WHERE item_id=?", (iid,))
            if old:
                return HTMLResponse(f'<span class="ok">Уже на складе: <a href="/deals">#{old[0]}</a></span>')
            did = db.add_deal(it["title"] or "?", it["total_price"] or it["price"], it["brand"], item_id=iid)
            return HTMLResponse(f'<span class="ok">🛍 На складе: <a href="/deals">#{did}</a></span>')
        return HTMLResponse('<span class="err">?</span>')

    # ---------------------------------------------------------------- наблюдения
    @app.get("/watches", response_class=HTMLResponse)
    async def watches(request: Request):
        rows = []
        tips = {}
        for r in db.watch_rows():
            w = Watch.from_json(r["data"], r["id"])
            med, n = ctx.poller.scorer.watch_median(r["id"])
            rows.append((r, w, med, n))
            rep = watch_report(db, settings, r["id"], 7)
            if rep and rep.suggestions:
                tips[r["id"]] = rep
        ctx.poller.scorer.reset_cache()
        from ..engine.budget import plan
        from ..engine.presets import PRESETS, existing_preset_watch
        presets = [(p, existing_preset_watch(db, p)) for p in PRESETS]
        return page(request, "watches.html", rows=rows, tips=tips, budget=plan(db, settings),
                    budget_warn=float(settings["requests_per_hour_warn"] or 0),
                    last_hour=ctx.client.requests_last_hour()
                    if hasattr(ctx.client, "requests_last_hour") else None, presets=presets)

    @app.post("/watches/preset/{key}")
    async def watch_preset(key: str):
        from ..engine.presets import BY_KEY, existing_preset_watch
        p = BY_KEY.get(key)
        if p is None:
            return RedirectResponse("/watches", status_code=303)
        w = existing_preset_watch(db, p) or db.save_watch(p.watch())
        ctx.poller.wake.set()
        return RedirectResponse(f"/watches/{w.id}/edit", status_code=303)

    @app.get("/watches/new", response_class=HTMLResponse)
    async def watch_new(request: Request, url: str = "", q: str = ""):
        w = Watch(interval_min=float(settings["default_interval_min"]), query=q)
        note = None
        if url:
            try:
                w, _ = parse_vinted_url(url)
                w.interval_min = float(settings["default_interval_min"])
            except UrlError as e:
                note = str(e)
        return page(request, "watch_form.html", w=w, note=note, nav="watches", hints=form_hints())

    @app.get("/watches/{wid}/edit", response_class=HTMLResponse)
    async def watch_edit(request: Request, wid: int):
        w = db.watch(wid)
        return page(request, "watch_form.html", w=w, note=None, nav="watches", hints=form_hints())

    async def _form_watch(request: Request) -> Watch:
        f = await request.form()

        def lst(k):
            return [x.strip() for x in str(f.get(k, "")).replace(";", ",").split(",") if x.strip()]

        d = {k: f.get(k) for k in ("name", "query", "price_from", "price_to", "max_total",
                                   "interval_min", "deliver", "min_deal_pct", "max_age_hours",
                                   "seller_min_rating", "seller_min_reviews", "resale_price",
                                   "shipping_cost", "note", "source_url", "seller_id",
                                   "seller_login")}
        for k in ("brand_names", "brand_ids", "catalog_ids", "size_labels", "size_ids", "color_ids",
                  "material_ids", "include", "exclude", "seller_countries"):
            d[k] = lst(k)
        d["status_ids"] = [int(x) for x in f.getlist("status_ids")]
        for k in ("only_deals", "skip_business", "skip_fakes", "skip_damaged", "track_hot", "active"):
            d[k] = f.get(k) == "on"
        wid = f.get("id")
        return Watch.from_dict(d, int(wid) if wid else None)

    @app.post("/watches/save")
    async def watch_save(request: Request):
        w = await _form_watch(request)
        if not w.is_searchable():
            return page(request, "watch_form.html", w=w, note="Укажите текст поиска, бренд (id) или "
                        "категорию — иначе искать нечего.", nav="watches", hints=form_hints())
        db.save_watch(w)
        ctx.poller.wake.set()
        return RedirectResponse("/watches", status_code=303)

    @app.post("/watches/preview", response_class=HTMLResponse)
    async def watch_preview(request: Request):
        w = await _form_watch(request)
        w.id = None
        if not w.is_searchable():
            return HTMLResponse('<p class="err">Нужен текст поиска, бренд (id) или категория.</p>')
        res = await ctx.poller.run_watch(w, dry_run=True, force_seed=False)
        return templates.TemplateResponse(request, "_preview.html", {"res": res})

    @app.post("/watches/{wid}/{action}")
    async def watch_action(request: Request, wid: int, action: str):
        w = db.watch(wid)
        if not w:
            return RedirectResponse("/watches", status_code=303)
        if action == "toggle":
            db.set_watch_active(wid, not w.active)
        elif action == "delete":
            db.delete_watch(wid)
        elif action == "mode":
            f = await request.form()
            if f.get("deliver") in DELIVER_MODES:
                w.deliver = f.get("deliver")
                db.save_watch(w)
        elif action == "run":
            db.x("UPDATE watches SET next_run_at=0 WHERE id=?", (wid,))
            ctx.poller.wake.set()
        elif action == "reseed":
            db.x("DELETE FROM watch_items WHERE watch_id=?", (wid,))
            db.x("UPDATE watches SET seeded=0, next_run_at=0, found=0 WHERE id=?", (wid,))
        elif action == "tune":
            f = await request.form()
            try:
                tune_apply(w, str(f.get("code", "")))
                db.save_watch(w)
            except ValueError:
                pass
        elif action == "duplicate":
            w.id = None
            w.name = w.name + " (копия)"
            w.active = False
            db.save_watch(w)
        if request.headers.get("HX-Request"):
            return Response(headers={"HX-Redirect": "/watches"})
        return RedirectResponse("/watches", status_code=303)

    # ---------------------------------------------------------------- прочее
    @app.get("/tracked", response_class=HTMLResponse)
    async def tracked(request: Request):
        rows = db.q("""SELECT t.*, i.title, i.url, i.photo, i.price, i.total_price, i.status,
                       i.favourites, i.brand, i.size FROM tracked t LEFT JOIN items i ON i.id=t.item_id
                       ORDER BY t.created_at DESC""")
        return page(request, "tracked.html", rows=rows)

    @app.get("/blocklist", response_class=HTMLResponse)
    async def blocklist(request: Request):
        return page(request, "blocklist.html", rows=db.q("SELECT * FROM blocklist ORDER BY kind, value"))

    @app.post("/blocklist/add")
    async def block_add(kind: str = Form(...), value: str = Form(...), note: str = Form("")):
        if kind in ("seller", "word", "brand") and value.strip():
            for v in value.split(","):
                if v.strip():
                    db.block(kind, v.strip(), note)
        return RedirectResponse("/blocklist", status_code=303)

    @app.post("/blocklist/{bid}/delete")
    async def block_del(bid: int):
        db.unblock(bid)
        return RedirectResponse("/blocklist", status_code=303)

    @app.get("/deals", response_class=HTMLResponse)
    async def deals(request: Request, show: str = "all"):
        from ..engine.inventory import STATE_LABEL, days_held, state, summarize
        rows = db.deals()
        stale_days = float(settings["stock_stale_days"] or 14)
        summ = summarize(rows, stale_days)
        by_brand: dict = {}
        for r in rows:
            if r["sold_price"] is not None:
                b = by_brand.setdefault(r["brand"] or "—", [0, 0.0, []])
                b[0] += 1
                b[1] += r["sold_price"] - (r["bought_price"] or 0) - (r["costs"] or 0)
                b[2].append(r["sold_price"])
        view = [{"r": r, "state": state(r), "days": days_held(r)} for r in rows]
        if show in STATE_LABEL:
            view = [v for v in view if v["state"] == show]
        elif show == "stock":
            view = [v for v in view if v["state"] != "sold"]
        return page(request, "deals.html", rows=view, s=summ, show=show, labels=STATE_LABEL,
                    stale_days=stale_days, total=len(rows), brand_hints=form_hints()["brands"],
                    by_brand=sorted(by_brand.items(), key=lambda x: -x[1][1]))

    @app.post("/deals/save")
    async def deal_save(request: Request):
        from ..engine.inventory import listing_id
        f = await request.form()

        def num(k):
            v = str(f.get(k) or "").replace(",", ".").replace("€", "").strip()
            try:
                return float(v) if v else None
            except ValueError:
                return None

        def date(k):
            v = str(f.get(k) or "").strip()
            return datetime.strptime(v, "%Y-%m-%d").timestamp() if v else None

        url = str(f.get("listing_url") or "").strip().split("?")[0] or None
        listed_at = date("listed_at")
        if listed_at is None and (url or num("listed_price") is not None):
            old = db.deal(int(f.get("id"))) if f.get("id") else None
            listed_at = (old["listed_at"] if old and old["listed_at"] else None) or now()
        vals = (f.get("title"), f.get("brand"), num("bought_price"), date("bought_at") or now(),
                num("sold_price"), date("sold_at"), num("costs"), f.get("note"),
                num("listed_price"), listed_at, url, listing_id(url))
        if vals[4] is not None and vals[5] is None:
            vals = vals[:5] + (now(),) + vals[6:]
        if f.get("id"):
            db.x("""UPDATE deals SET title=?, brand=?, bought_price=?, bought_at=?, sold_price=?,
                    sold_at=?, costs=?, note=?, listed_price=?, listed_at=?, listing_url=?,
                    listing_id=? WHERE id=?""", (*vals, int(f.get("id"))))
        else:
            db.x("""INSERT INTO deals(title, brand, bought_price, bought_at, sold_price, sold_at,
                    costs, note, listed_price, listed_at, listing_url, listing_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", vals)
        return RedirectResponse("/deals", status_code=303)

    @app.post("/deals/{did}/delete")
    async def deal_del(did: int):
        db.x("DELETE FROM deals WHERE id=?", (did,))
        return RedirectResponse("/deals", status_code=303)

    @app.get("/stats", response_class=HTMLResponse)
    async def stats(request: Request, days: int = 7):
        since = now() - days * 86400
        brands = db.q("""SELECT i.brand, COUNT(*) n, AVG(i.total_price) avg,
                         SUM(wi.state='matched') m FROM watch_items wi JOIN items i ON i.id=wi.item_id
                         WHERE wi.created_at>=? AND i.brand IS NOT NULL AND wi.state!='seeded'
                         GROUP BY i.brand ORDER BY n DESC LIMIT 20""", (since,))
        hours = {int(r[0]): r[1] for r in db.q(
            """SELECT CAST(strftime('%H', created_at, 'unixepoch', 'localtime') AS INT), COUNT(*)
               FROM watch_items WHERE created_at>=? AND state!='seeded' GROUP BY 1""", (since,))}
        reasons = db.q("""SELECT reason, COUNT(*) n FROM watch_items WHERE state='rejected'
                          AND created_at>=? GROUP BY reason ORDER BY n DESC LIMIT 12""", (since,))
        per_watch = []
        for r in db.watch_rows():
            w = Watch.from_json(r["data"], r["id"])
            c = db.q1("""SELECT SUM(state='matched') m, SUM(state='rejected') rj, COUNT(*) n
                         FROM watch_items WHERE watch_id=? AND created_at>=? AND state!='seeded'""",
                      (r["id"], since))
            med, n = ctx.poller.scorer.watch_median(r["id"])
            per_watch.append((w, c, med, n))
        ctx.poller.scorer.reset_cache()
        return page(request, "stats.html", days=days, brands=brands, per_watch=per_watch,
                    reasons=reasons,
                    hours_chart=bars([hours.get(h, 0) for h in range(24)], [f"{h}" for h in range(24)]))

    # ---------------------------------------------------------------- рынок
    @app.get("/market", response_class=HTMLResponse)
    async def market(request: Request, brand: str = "", size: str = "", days: int = 30):
        days = max(1, min(days, 365))
        brand, size = brand.strip(), size.strip()
        overview = brands_overview(db, 7, 40)
        hot, hot_base = hot_keywords(db, 14, brand=brand or None, limit=12)
        kw: dict = dict(brand=brand, size=size, days=days, overview=overview, st=None, hot=hot,
                        hot_base=hot_base)
        if brand:
            st = market_stats(db, settings, brand, size or None, days)
            kw["st"] = st
            if st.n:
                kw["weekly_chart"] = step_line([(w[0], w[1]) for w in st.weekly], unit=" €") \
                    if len(st.weekly) > 1 else '<p class="muted">Нужно хотя бы две недели данных.</p>'
                kw["hist_chart"] = bars([c for _, c in st.hist], [lbl for lbl, _ in st.hist])
                kw["heat_max"] = max((c for row in st.heat for c in row), default=0)
                kw["cheap"] = [dict(r, flags=[], found_at=r["first_seen"])
                               for r in cheapest_now(db, brand, size or None, st.q1)]
        return page(request, "market.html", **kw)

    @app.get("/api/market")
    async def api_market(brand: str = "", size: str = "", days: int = 30):
        if not brand.strip():
            return {"brands": brands_overview(db, 7, 40)}
        return market_stats(db, settings, brand.strip(), size.strip() or None,
                            max(1, min(days, 365))).to_dict()

    # ---------------------------------------------------------------- 📊 аналитика
    @app.get("/analytics", response_class=HTMLResponse)
    async def analytics_page(request: Request, days: int = 90, seg: str = "", saved: int = 0,
                             started: str = "", brand_filter: str = Query("", alias="brand"),
                             kind_filter: str = Query("", alias="kind"),
                             cat_filter: str = Query("", alias="cat"),
                             bulk: str = "", snap: str = ""):
        from ..engine.analytics import MIN_SAMPLE, MIN_SOLD, VERDICT_LABEL
        from ..engine.research import category_names
        from ..engine.budget import plan
        from .charts import share_bars, sold_curve
        days = days if days in (30, 90, 180, 365) else 90
        segs, summary, finds = ctx.analytics(days)
        sel = next((g for g in segs if g.key == seg), None)
        shown = [sel] if sel else [g for g in segs if g.n >= 10][:3]
        if finds and finds.n >= 10 and len(shown) < 3:
            shown = shown + [finds]
        curve = sold_curve([{"name": g.title, "curve": g.sold_curve(), "until": g.follow}
                            for g in shown], 30)
        buckets = ""
        if sel and sel.buckets:
            buckets = share_bars([(lbl, p7, f"{lbl}: {n} вещей · за 7 дней продано {p7 * 100:.0f} % · "
                                   f"за 30 дней {p30 * 100:.0f} %") for lbl, n, p7, p30 in sel.buckets])
        st = ctx.research.status()
        need_h = st["enrolled_24h"] * 4.5 / 24
        b = plan(db, settings)
        return page(request, "analytics.html", days=days, segs=segs, summary=summary, finds=finds,
                    sel=sel, seg=seg, shown=shown, curve=curve, buckets=buckets, st=st,
                    need_h=need_h, budget=b, V=VERDICT_LABEL, MIN_SOLD=MIN_SOLD,
                    MIN_SAMPLE=MIN_SAMPLE, saved=saved, started=started,
                    keys=ANALYTICS_SETTINGS, labels=SETTING_LABELS, values=settings.all(),
                    brands=choices.popular_brands(), starter=starter_left(st),
                    prices=price_rows(db, st, brand_filter, kind_filter, cat_filter),
                    price_brand=brand_filter, price_kind=kind_filter, price_cat=cat_filter, bulk=bool(bulk), snap=snap,
                    categories=category_names(),
                    price_brands=sorted({w.brand_names[0] for w in st["watches"] if w.brand_names}),
                    speed=speed_info(settings, len(st["watches"])), presets=SPEED_PRESETS,
                    limits=SPEED_LIMITS, speed_saved=request.query_params.get("speed"))

    @app.post("/analytics/settings")
    async def analytics_settings(request: Request):
        f = await request.form()
        for k in ANALYTICS_SETTINGS:
            if k in f:
                try:
                    settings.set(k, f.get(k))
                except ValueError:
                    pass
        return RedirectResponse("/analytics?saved=1#yours", status_code=303)

    @app.post("/analytics/speed")
    async def analytics_speed(request: Request):
        """Скорость сбора: готовый вариант или свои числа. Интервал применяется ко всем 📊-брендам."""
        f = await request.form()
        vals = {}
        p = SPEED_PRESETS.get(str(f.get("preset") or ""))
        if p:
            vals = {"research_sample_per_day": p[1], "research_checks_per_hour": p[2],
                    "research_interval_min": p[3]}
        else:
            for k in SPEED_LIMITS:
                if k in f:
                    try:
                        vals[k] = float(str(f.get(k)).replace(",", "."))
                    except ValueError:
                        pass
        for k, v in vals.items():
            lo, hi = SPEED_LIMITS[k]
            settings.set(k, int(max(lo, min(hi, v))))
        if "research_interval_min" in vals:
            every = float(settings["research_interval_min"])
            for w in db.watches():
                if w.research and w.interval_min != every:
                    w.interval_min = every
                    db.save_watch(w)
            ctx.poller.wake.set()
        return RedirectResponse("/analytics?speed=1#speed", status_code=303)

    @app.post("/analytics/research")
    async def analytics_research(brand: str = Form("")):
        from ..engine.research import add_many, parse_brands
        brands = parse_brands(brand)
        if not brands:
            return RedirectResponse("/analytics#collect", status_code=303)
        res = await add_many(db, settings, ctx.client, brands)
        ctx.poller.wake.set()
        return RedirectResponse(f"/analytics?started={res[0][0].id}#collect", status_code=303)

    @app.post("/analytics/research/starter")
    async def analytics_research_starter():
        from ..engine.research import add_many, starter_brands
        res = await add_many(db, settings, ctx.client, starter_brands(settings))
        if res:
            ctx.poller.wake.set()
        return RedirectResponse("/analytics#collect", status_code=303)

    @app.post("/analytics/research/all")
    async def analytics_research_all():
        """Все популярные бренды + найденные в живой выдаче; идёт в фоне (пара минут на id брендов)."""
        from ..engine.research import add_all
        if not getattr(ctx, "bulk_task", None) or ctx.bulk_task.done():
            async def go():
                await add_all(db, settings, ctx.client)
                ctx.poller.wake.set()
            ctx.bulk_task = asyncio.create_task(go(), name="research-all")
        return RedirectResponse("/analytics?bulk=1#collect", status_code=303)

    @app.post("/analytics/research/snapshot")
    async def analytics_research_snapshot(brand: str = Form(...), pages: int = Form(20)):
        """Разовый большой снимок одного бренда (в фоне). Для просмотра, как работает таблица цен."""
        from ..engine.research import snapshot_brand
        brand = " ".join(brand.split())[:60]
        pages = max(1, min(pages, 40))
        if brand and (not getattr(ctx, "snap_task", None) or ctx.snap_task.done()):
            async def go():
                await snapshot_brand(db, settings, ctx.client, brand, pages)
                ctx.poller.wake.set()
            ctx.snap_task = asyncio.create_task(go(), name="research-snapshot")
        return RedirectResponse(f"/analytics?snap={brand}#collect", status_code=303)

    @app.post("/analytics/research/{wid}/stop")
    async def analytics_research_stop(wid: int):
        w = db.watch(wid)
        if w and w.research:
            db.set_watch_active(wid, False)
        return RedirectResponse("/analytics#collect", status_code=303)

    @app.get("/api/prices")
    async def api_prices(brand: str = "", kind: str = "", cat: str = ""):
        st = ctx.research.status()
        return [{"brand": r.brand, "segment": r.seg, "category": r.cat, "n": r.n, "p25": r.p25,
                 "median": r.p50, "p75": r.p75, "median_7d": r.last_week}
                for r in price_rows(db, st, brand, kind, cat)]

    @app.get("/api/analytics")
    async def api_analytics(days: int = 90):
        from dataclasses import asdict
        segs, summary, finds = ctx.analytics(max(7, min(days, 365)))

        def seg_dict(g):
            d = asdict(g)
            d.pop("curve", None)
            d["title"], d["sold_curve"] = g.title, g.sold_curve()
            return d
        return {"summary": {"verdict": summary.verdict, "headline": summary.headline,
                            "lines": summary.lines, "weekly_profit": summary.weekly_profit,
                            "hourly": summary.hourly, "capital": summary.capital,
                            "days_collected": summary.days_collected, "sold": summary.sold_total,
                            "sample": summary.sample_total, "own": summary.own},
                "segments": [seg_dict(g) for g in segs],
                "finds": seg_dict(finds) if finds else None,
                "collection": {k: v for k, v in ctx.research.status().items() if k != "watches"}}

    @app.get("/export/dataset.zip")
    async def export_dataset(days: int = 365):
        from ..dataset import export_zip
        data = export_zip(db, max(1, min(days, 3650)))
        name = f"vinted-radar-data-{datetime.now():%Y%m%d}.zip"
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    # ---------------------------------------------------------------- проверка цены
    @app.get("/price", response_class=HTMLResponse)
    async def price_page(request: Request, q: str = ""):
        kw: dict = {"q": q, "pc": None, "error": None, "ident": None,
                    "ai_problem": ctx.ai.setup_problem(), "left": ctx.prices.limit_left()}
        if q.strip():
            try:
                kw["pc"] = await ctx.prices.check(q)
            except (ValueError, VintedError) as e:
                kw["error"] = str(e)
        return page(request, "price.html", **kw)

    @app.post("/price/photo", response_class=HTMLResponse)
    async def price_photo(request: Request, photo: UploadFile = File(...), hint: str = Form("")):
        from ..engine.pricecheck import SIZE_RE
        kw: dict = {"q": "", "pc": None, "error": None, "ident": None,
                    "ai_problem": ctx.ai.setup_problem(), "left": ctx.prices.limit_left()}
        data = await photo.read()
        if not data or len(data) > 15 * 2**20:
            kw["error"] = "Нужна фотография до 15 МБ"
            return page(request, "price.html", **kw)
        data = _shrink(data)
        try:
            ident = await ctx.ai.identify([data], hint)
            kw["ident"] = ident
            v = ident["verdict"]
            if v.get("is_item"):
                size = v.get("size_on_label")
                size = size if size and SIZE_RE.match(size.strip()) else None
                kw["q"] = v["search_query"]
                pc = await ctx.prices.check(v["search_query"], size=size)
                if pc.n < 5 and v.get("broad_query"):
                    pc2 = await ctx.prices.check(v["broad_query"], size=size)
                    pc = pc2 if pc2.n > pc.n else pc
                kw["pc"] = pc
        except AiError as e:
            kw["error"] = "AI: " + str(e)
        except (ValueError, VintedError) as e:
            kw["error"] = str(e)
        return page(request, "price.html", **kw)

    @app.post("/price/watch")
    async def price_watch(q: str = Form(...), max_buy: float = Form(...), size: str = Form("")):
        w = Watch(query=q, price_to=max_buy, size_labels=[size] if size else [],
                  interval_min=float(settings["default_interval_min"])).normalize()
        w = db.save_watch(w)
        ctx.poller.wake.set()
        return RedirectResponse(f"/watches/{w.id}/edit", status_code=303)

    @app.get("/api/price")
    async def api_price(q: str):
        try:
            return (await ctx.prices.check(q)).to_dict()
        except (ValueError, VintedError) as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    @app.get("/api/hot")
    async def api_hot(brand: str = "", days: int = 14):
        items, base = hot_keywords(db, max(1, min(days, 60)), brand=brand.strip() or None)
        return {"base_likes_day": base, "items": [h.to_dict() for h in items]}

    # ---------------------------------------------------------------- выгрузка CSV (Excel)
    def csv_response(name: str, header: list[str], rows) -> Response:
        import csv

        def cell(v):
            if isinstance(v, float):
                return f"{v:.2f}".replace(".", ",")     # Excel с немецкими/русскими настройками
            return "" if v is None else v
        buf = io.StringIO()
        wr = csv.writer(buf, delimiter=";", lineterminator="\r\n")
        wr.writerow(header)
        for r in rows:
            wr.writerow([cell(v) for v in r])
        return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    def ts_str(ts):
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""

    @app.get("/export/finds.csv")
    async def export_finds(days: int = 30):
        rows = db.q("""SELECT wi.created_at, w.data, i.*, wi.deal_pct, wi.tier, wi.median, wi.flags
                       FROM watch_items wi JOIN items i ON i.id=wi.item_id
                       LEFT JOIN watches w ON w.id=wi.watch_id
                       WHERE wi.state='matched' AND wi.created_at>=? ORDER BY wi.created_at DESC""",
                    (now() - days * 86400,))
        return csv_response(
            "vinted-finds.csv",
            ["Найдено", "Наблюдение", "Название", "Бренд", "Размер", "Состояние", "Цена",
             "С защитой", "Медиана рынка", "Дешевле рынка, %", "Уровень", "Лайки", "Продавец",
             "Статус", "Метки", "Ссылка"],
            ([ts_str(r["created_at"]), Watch.from_json(r["data"]).name if r["data"] else "",
              r["title"], r["brand"], r["size"], CONDITIONS.get(r["condition_id"]) or r["condition"],
              r["price"], r["total_price"], r["median"], r["deal_pct"], r["tier"], r["favourites"],
              r["seller_login"], r["status"], ", ".join(json.loads(r["flags"] or "[]")), r["url"]]
             for r in rows))

    @app.get("/export/deals.csv")
    async def export_deals():
        from ..engine.inventory import STATE_LABEL, days_held, profit, state
        rows = db.q("SELECT * FROM deals ORDER BY COALESCE(bought_at, 0) DESC")
        return csv_response(
            "vinted-deals.csv",
            ["№", "Вещь", "Бренд", "Статус", "Куплено", "Цена покупки", "Расходы", "Выставлено за",
             "Объявление", "Лайков", "Продано", "Цена продажи", "Прибыль", "Дней", "Заметка"],
            ([r["id"], r["title"], r["brand"], STATE_LABEL[state(r)][2:], ts_str(r["bought_at"])[:10],
              r["bought_price"], r["costs"], r["listed_price"], r["listing_url"], r["likes"],
              ts_str(r["sold_at"])[:10], r["sold_price"], profit(r),
              round(days_held(r) or 0), r["note"]] for r in rows))

    @app.get("/export/items.csv")
    async def export_items(brand: str = "", size: str = "", days: int = 30):
        sql = "SELECT * FROM items WHERE first_seen>=?"
        args: list = [now() - days * 86400]
        if brand.strip():
            sql += " AND brand=? COLLATE NOCASE"
            args.append(brand.strip())
        if size.strip():
            sql += " AND size=? COLLATE NOCASE"
            args.append(size.strip())
        rows = db.q(sql + " ORDER BY first_seen DESC LIMIT 50000", args)
        return csv_response(
            "vinted-items.csv",
            ["Впервые замечено", "Название", "Бренд", "Размер", "Состояние", "Цена", "С защитой",
             "Лайки", "Просмотры", "Продавец", "Статус", "Ссылка"],
            ([ts_str(r["first_seen"]), r["title"], r["brand"], r["size"],
              CONDITIONS.get(r["condition_id"]) or r["condition"], r["price"], r["total_price"],
              r["favourites"], r["views"], r["seller_login"], r["status"], r["url"]] for r in rows))

    @app.get("/logs", response_class=HTMLResponse)
    async def logs(request: Request):
        events = db.q("SELECT * FROM events ORDER BY id DESC LIMIT 200")
        failed = db.q("SELECT * FROM outbox WHERE status='failed' ORDER BY id DESC LIMIT 30")
        from ..ops import LOGS
        return page(request, "logs.html", events=events, failed=failed,
                    lines=list(reversed(LOGS.tail(150))))

    # ---------------------------------------------------------------- настройки
    @app.get("/settings", response_class=HTMLResponse)
    async def settings_page(request: Request, saved: int = 0):
        from ..ops import git_version
        return page(request, "settings.html", values=settings.all(), labels=SETTING_LABELS,
                    defaults=DEFAULTS, saved=saved, pairing=db.secret("pairing_code", 4),
                    api_token=db.secret("api_token", 24), chats=db.q("SELECT * FROM chats"),
                    telegram=bool(ctx.telegram), version=git_version())

    @app.post("/settings/update/check", response_class=HTMLResponse)
    async def update_check(request: Request):
        from ..ops import check_updates
        info = await check_updates()
        if not info["ok"]:
            return templates.TemplateResponse(request, "_update.html", {"error": info["error"]})
        return templates.TemplateResponse(request, "_update.html", {"info": info})

    @app.post("/settings/update/apply", response_class=HTMLResponse)
    async def update_apply(request: Request):
        from ..ops import apply_update
        res = await apply_update(data_dir=ctx.env.data_dir)
        if not res["ok"]:
            return templates.TemplateResponse(request, "_update.html",
                                              {"error": res["error"], "log": res.get("log")})
        db.log_event("info", "update", f"обновлено из веб-интерфейса до {res['version']}")
        ctx.request_restart(3.0)
        return templates.TemplateResponse(request, "_update.html",
                                          {"done": res["version"], "log": res.get("log")})

    @app.post("/settings/save")
    async def settings_save(request: Request):
        f = await request.form()
        for k, default in DEFAULTS.items():
            if isinstance(default, bool):
                settings.set(k, f.get(k) == "on")
            elif k in f:
                try:
                    settings.set(k, f.get(k))
                except ValueError:
                    pass
        ctx.client.min_gap = float(settings["min_gap_s"])
        ctx.client.source = settings["source"]
        ctx.poller.wake.set()
        return RedirectResponse("/settings?saved=1", status_code=303)

    @app.post("/settings/password")
    async def settings_password(request: Request, password: str = Form("")):
        db.set_setting("web_password_hash", hash_password(password) if password else "")
        request.session["auth"] = True
        return RedirectResponse("/settings?saved=1", status_code=303)

    @app.post("/settings/token")
    async def settings_token():
        db.set_setting("api_token", "")
        db.secret("api_token", 24)
        return RedirectResponse("/settings?saved=1", status_code=303)

    @app.post("/settings/chat/{chat_id}/delete")
    async def chat_delete(chat_id: int):
        db.x("DELETE FROM chats WHERE chat_id=?", (chat_id,))
        return RedirectResponse("/settings", status_code=303)

    @app.post("/settings/pause")
    async def toggle_pause():
        settings.set("paused", not settings["paused"])
        ctx.poller.wake.set()
        return RedirectResponse("/", status_code=303)

    @app.post("/settings/test-telegram")
    async def test_telegram():
        await ctx.notifier.text("🧪 Тестовое сообщение из веб-интерфейса vinted-radar.")
        return RedirectResponse("/settings?saved=1", status_code=303)

    @app.get("/settings/export")
    async def export_yaml():
        import yaml
        data = {"watches": [json.loads(w.to_json()) | {"active": w.active} for w in db.watches()],
                "blocklist": [dict(kind=r["kind"], value=r["value"]) for r in
                              db.q("SELECT kind, value FROM blocklist")],
                "settings": settings.all()}
        body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        return Response(body, media_type="application/x-yaml", headers={
            "Content-Disposition": f'attachment; filename="radar-{time.strftime("%Y%m%d")}.yaml"'})

    @app.post("/settings/import")
    async def import_yaml(file: UploadFile = File(...), with_settings: str = Form("")):
        import yaml
        data = yaml.safe_load(io.BytesIO(await file.read())) or {}
        for d in data.get("watches", []):
            db.save_watch(Watch.from_dict(d))
        for b in data.get("blocklist", []):
            db.block(b["kind"], b["value"])
        if with_settings == "on":
            for k, v in (data.get("settings") or {}).items():
                if k in DEFAULTS:
                    settings.set(k, v)
        return RedirectResponse("/watches", status_code=303)

    @app.get("/settings/backup")
    async def backup_download():
        path = db.backup(os.path.join(ctx.env.data_dir, "backups"))
        with open(path, "rb") as fh:
            data = fh.read()
        return Response(data, media_type="application/octet-stream", headers={
            "Content-Disposition": f'attachment; filename="{os.path.basename(path)}"'})

    @app.get("/extension.zip")
    async def extension_zip(request: Request):
        """Расширение Chrome, уже настроенное на этот радар (адрес + токен)."""
        import zipfile
        src = os.path.join(os.path.dirname(os.path.dirname(HERE)), "extension")
        if not os.path.isdir(src):
            return PlainTextResponse("Папка extension/ не найдена рядом с программой", status_code=404)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for root, _dirs, files in os.walk(src):
                for name in files:
                    if name.endswith(".zip") or name == "defaults.json":
                        continue
                    full = os.path.join(root, name)
                    z.write(full, os.path.join("vinted-radar-extension", os.path.relpath(full, src)))
            z.writestr("vinted-radar-extension/defaults.json", json.dumps({
                "botUrl": str(request.base_url).rstrip("/"), "token": db.secret("api_token", 24)}))
        return Response(buf.getvalue(), media_type="application/zip", headers={
            "Content-Disposition": 'attachment; filename="vinted-radar-extension.zip"'})

    # ================================================================ REST API
    @app.get("/api/health")
    async def api_health():
        return {"ok": True, "version": _version(), "paused": settings["paused"],
                "blocked": ctx.client.blocked_until > now(),
                "last_ok_at": ctx.client.last_ok_at, "watches": len(db.watches(active_only=True)),
                "ai": ctx.ai.available, "system": ctx.health()}

    @app.get("/api/status")
    async def api_status():
        t = now()
        return {"today": counts(t - 86400), "requests": ctx.client.requests_made,
                "source": ctx.client.last_source, "last_error": ctx.client.last_error,
                "blocked_until": ctx.client.blocked_until, "paused": settings["paused"]}

    @app.get("/api/watches")
    async def api_watches():
        out = []
        for r in db.watch_rows():
            d = json.loads(r["data"])
            d.update(id=r["id"], active=bool(r["active"]), found=r["found"], sent=r["sent"],
                     last_error=r["last_error"], last_run_at=r["last_run_at"])
            out.append(d)
        return out

    @app.post("/api/watches")
    async def api_watch_create(request: Request):
        body = await request.json()
        try:
            if body.get("url"):
                w, _ = parse_vinted_url(body["url"])
                for k, v in body.items():
                    if k not in ("url", "id") and v not in (None, "", []):
                        setattr(w, k, v)
            else:
                w = Watch.from_dict(body)
        except UrlError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        if w.seller_id:
            if not body.get("url") and "interval_min" not in body:
                w.interval_min = float(settings["seller_watch_interval_min"])
            existing = next((x for x in db.watches() if x.seller_id == w.seller_id), None)
            if existing:
                return {"ok": True, "id": existing.id, "name": existing.name, "existing": True}
        if not w.interval_min:
            w.interval_min = float(settings["default_interval_min"])
        w.id = None
        w = db.save_watch(w)
        ctx.poller.wake.set()
        return {"ok": True, "id": w.id, "name": w.name}

    @app.patch("/api/watches/{wid}")
    async def api_watch_patch(wid: int, request: Request):
        w = db.watch(wid)
        if not w:
            return JSONResponse({"error": "not found"}, status_code=404)
        body = await request.json()
        d = json.loads(w.to_json()) | {k: v for k, v in body.items() if k != "id"}
        w2 = Watch.from_dict(d, wid)
        db.save_watch(w2)
        if "active" in body:
            db.set_watch_active(wid, bool(body["active"]))
        return {"ok": True}

    @app.delete("/api/watches/{wid}")
    async def api_watch_delete(wid: int):
        db.delete_watch(wid)
        return {"ok": True}

    @app.post("/api/parse-url")
    async def api_parse_url(request: Request):
        body = await request.json()
        try:
            w, domain = parse_vinted_url(body.get("url", ""))
        except UrlError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return {"domain": domain, "watch": json.loads(w.to_json())}

    @app.get("/api/brands")
    async def api_brands(q: str = ""):
        q = q.strip().lower()
        if len(q) < 2:
            return []
        hit = brand_cache.get(q)
        if hit and now() - hit[0] < 86400:
            return hit[1]
        try:
            res = await ctx.client.brands(q)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"error": str(e)}, status_code=502)
        brand_cache[q] = (now(), res)
        return res

    @app.get("/api/catalogs")
    async def api_catalogs(q: str = "", ids: str = ""):
        """Категории по названию (по-немецки или по-русски) или подписи для списка id."""
        if ids:
            return [{"id": int(i), "label": catalogs.label(i)}
                    for i in ids.replace(";", ",").split(",") if i.strip().isdigit()]
        return catalogs.search(q, 12)

    @app.get("/api/facets/{code}")
    async def api_facets(code: str):
        """Цвета и материалы Vinted для выбора кликом. Кэш 7 дней — 1 запрос в неделю."""
        if code not in FACETS:
            return JSONResponse({"error": "неизвестный фильтр"}, status_code=404)
        hit = facet_cache.get(code) or tuple(db.get_setting(f"cache_facets_{code}") or ())
        if hit and now() - hit[0] < 7 * 86400 and hit[1]:
            facet_cache[code] = (hit[0], hit[1])
            return hit[1]
        try:
            res = await ctx.client.facets(code)
        except Exception as e:  # noqa: BLE001
            if hit and hit[1]:
                return hit[1]                   # старый список лучше, чем ничего
            return JSONResponse({"error": f"Vinted не отдал {FACETS[code]}: {e}"}, status_code=502)
        if res:
            facet_cache[code] = (now(), res)
            db.set_setting(f"cache_facets_{code}", [now(), res])
        return res

    @app.post("/api/score")
    async def api_score(request: Request):
        """Оценка вещей для расширения: [{id, brand?, size?, price?}] → статус и выгодность."""
        ai_on = ctx.ai.available
        body = await request.json()
        items = body.get("items", [])[:120]
        hidden = db.hidden_ids()
        block = db.blocklist()
        tracked = {r[0] for r in db.q("SELECT item_id FROM tracked")}
        scorer = ctx.poller.scorer
        scorer.reset_cache()
        min_n = int(settings["median_min_count"])
        out = {}
        for x in items:
            try:
                iid = int(x.get("id"))
            except (TypeError, ValueError):
                continue
            row = db.item(iid)
            brand = x.get("brand") or (row["brand"] if row else None)
            size = x.get("size") or (row["size"] if row else None)
            price = x.get("price") if x.get("price") is not None else (
                row["total_price"] if row else None)
            med, n = scorer.group_median(brand, size)
            if (med is None or n < min_n) and brand:
                med, n = scorer.group_median(brand, None)
            deal = round((1 - float(price) / med) * 100, 1) if med and price and n >= min_n else None
            seller = (row["seller_login"] or "").lower() if row else (x.get("seller") or "").lower()
            out[str(iid)] = {
                "known": row is not None,
                "first_seen": row["first_seen"] if row else None,
                "hidden": iid in hidden, "tracked": iid in tracked,
                "seller_blocked": bool(seller and seller in block.sellers),
                "median": round(med, 2) if med and n >= min_n else None, "n": n,
                "deal_pct": deal,
                "tier": ("steal" if deal is not None and deal >= float(settings["steal_pct"]) else
                         "deal" if deal is not None and deal >= float(settings["deal_pct"]) else None),
                "ai": ai_on,
            }
        return out

    @app.post("/api/track")
    async def api_track(request: Request):
        b = await request.json()
        iid = ensure_item(b)
        db.x("INSERT OR IGNORE INTO tracked(item_id, created_at, last_price, last_check) VALUES(?,?,?,?)",
             (iid, now(), b.get("price"), now()))
        return {"ok": True}

    def ensure_item(b: dict) -> int:
        """Вещь со страницы Vinted (из расширения), которой ещё нет в базе — добавить."""
        iid = int(b["id"])
        if not db.item(iid):
            db.x("""INSERT OR IGNORE INTO items(id, title, url, brand, size, price, total_price, photo,
                    seller_login, source, first_seen, last_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (iid, b.get("title"), b.get("url"), b.get("brand"), b.get("size"), b.get("price"),
                  b.get("total_price") or b.get("price"), b.get("photo"), b.get("seller"),
                  "extension", now(), now()))
        return iid

    @app.post("/api/ai")
    async def api_ai(request: Request):
        """AI-оценка вещи (кнопка в расширении). Может занять до минуты."""
        b = await request.json()
        try:
            iid = ensure_item(b)
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "нужен id вещи"}, status_code=400)
        try:
            res = await ctx.ai.review(iid, force=bool(b.get("force")))
        except AiError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return {"ok": True, **res, "spent_today": round(ctx.ai.spent_today(), 4),
                "budget": float(settings["ai_daily_budget_usd"])}

    @app.post("/api/block")
    async def api_block(request: Request):
        b = await request.json()
        kind = b.get("kind", "seller")
        if kind not in ("seller", "word", "brand") or not b.get("value"):
            return JSONResponse({"error": "bad request"}, status_code=400)
        db.block(kind, str(b["value"]))
        return {"ok": True}

    @app.post("/api/hide")
    async def api_hide(request: Request):
        b = await request.json()
        db.hide(int(b["id"]))
        return {"ok": True}

    @app.post("/api/pause")
    async def api_pause(request: Request):
        try:
            b = await request.json()
        except ValueError:
            b = {}
        val = b.get("paused") if isinstance(b, dict) else None
        settings.set("paused", (not settings["paused"]) if val is None else bool(val))
        ctx.poller.wake.set()
        return {"ok": True, "paused": settings["paused"]}

    @app.get("/api/feed")
    async def api_feed(limit: int = 20, tier: str = ""):
        rows = feed_rows(limit=min(limit, 100), tier=tier or None)
        keys = ("id", "title", "url", "photo", "brand", "size", "price", "total_price", "favourites",
                "deal_pct", "tier", "median", "found_at", "watch_name", "flags")
        return [{k: r.get(k) for k in keys} for r in rows]

    return app


def _version() -> str:
    from .. import __version__
    return __version__


def _shrink(data: bytes, max_side: int = 1600) -> bytes:
    """Фото с телефона бывают по 5–10 МБ: уменьшаем, чтобы не платить за лишние токены."""
    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(data)) as im:
            if max(im.size) <= max_side and len(data) < 3 * 2**20:
                return data
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((max_side, max_side))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=85)
            return out.getvalue()
    except Exception:  # noqa: BLE001 — без Pillow или не картинка: отдаём как есть
        return data
