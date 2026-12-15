"""Сбор данных о рынке: что продаётся, за сколько и как быстро.

Выборка — часть новых объявлений из исследовательских наблюдений (📊: бренд без фильтра
цены, уведомлений нет) и находки обычных наблюдений. Каждую вещь перепроверяем по её
публичной странице (как обычный покупатель, без входа): через 6 ч, 1, 2, 4, 7, 14 и 30 дней
после выкладки — пока её не продадут или не удалят. Проверено на vinted.de (12.2026):
у проданной вещи страница остаётся, видны цена, «is_closed», категория и бренд; время
продажи не показывается — оно оценивается между двумя проверками, поэтому первые
проверки частые (из 25 утренних Carhartt за 15 часов продались 10).
"""
from __future__ import annotations

import logging
import math
import random

from ..util import norm_text, now
from ..vinted.errors import Blocked, NetworkError, RateLimited, VintedError
from .watch import Watch

log = logging.getLogger("research")

CHECK_AFTER_H = [6, 24, 48, 96, 168, 336, 720]      # часы после выкладки
MATCHED_PER_DAY = 40                                 # находки обычных наблюдений в выборку

# Модели по брендам: (название, варианты в заголовке). Варианты — слова после norm_text.
MODELS: dict[str, list[tuple[str, list[str]]]] = {
    "carhartt": [
        ("Detroit", ["detroit"]), ("Active Jacket", ["active jacket", "active jacke", "og active"]),
        ("Michigan", ["michigan"]), ("Chore Coat", ["chore"]), ("Santa Fe", ["santa fe"]),
        ("Double Knee", ["double knee"]), ("Carpenter", ["carpenter"]), ("Nimbus", ["nimbus"]),
        ("Arctic / Sherpa", ["arctic", "sherpa"]), ("Vest / Weste", ["vest", "weste"]),
        ("Hoodie", ["hoodie", "hooded", "kapuzen"]), ("Sweatshirt", ["sweatshirt", "sweater", "crewneck"]),
        ("Beanie", ["beanie", "mutze"]), ("Pants", ["pants", "hose", "jeans"]),
        ("T-Shirt", ["t shirt", "tshirt", "tee"]),
    ],
    "the north face": [
        ("Nuptse", ["nuptse", "1996"]), ("Himalayan", ["himalayan"]), ("McMurdo", ["mcmurdo"]),
        ("Denali", ["denali"]), ("Mountain Jacket", ["mountain jacket", "mountain light"]),
        ("Thermoball", ["thermoball"]), ("Fleece", ["fleece"]), ("Puffer", ["puffer", "daunen", "down"]),
    ],
    "levi s": [
        ("501", ["501"]), ("505", ["505"]), ("511", ["511"]), ("550", ["550"]), ("560", ["560"]),
        ("Trucker", ["trucker", "jeansjacke", "denim jacket"]),
    ],
    "ralph lauren": [
        ("Cable Knit", ["cable", "zopf"]), ("Harrington", ["harrington"]),
        ("Quarter Zip", ["quarter zip", "half zip", "1 4 zip"]), ("Oxford", ["oxford"]),
        ("Polo Shirt", ["polo shirt", "poloshirt", "polohemd"]), ("Bear", ["bear", "teddy"]),
    ],
    "stone island": [
        ("Ghost", ["ghost"]), ("Soft Shell", ["soft shell", "softshell"]),
        ("Nylon Metal", ["nylon metal"]), ("Crinkle Reps", ["crinkle"]),
        ("Overshirt", ["overshirt"]), ("Sweatshirt", ["sweatshirt", "crewneck", "pullover"]),
        ("Hoodie", ["hoodie"]),
    ],
    "arc teryx": [
        ("Beta", ["beta"]), ("Alpha", ["alpha"]), ("Atom", ["atom"]), ("Gamma", ["gamma"]),
        ("Zeta", ["zeta"]), ("Cerium", ["cerium"]), ("Squamish", ["squamish"]), ("Leaf", ["leaf"]),
    ],
    "patagonia": [
        ("Retro-X", ["retro x", "retro pile"]), ("Synchilla / Snap-T", ["synchilla", "snap t"]),
        ("Better Sweater", ["better sweater"]), ("Torrentshell", ["torrentshell"]),
        ("Nano Puff", ["nano puff"]), ("Down Sweater", ["down sweater"]), ("R1", ["r1"]),
        ("Baggies", ["baggies"]),
    ],
    "new balance": [
        ("990", ["990", "990v"]), ("991", ["991"]), ("992", ["992"]), ("993", ["993"]),
        ("2002R", ["2002r", "2002"]), ("1906R", ["1906r", "1906"]), ("9060", ["9060"]),
        ("550", ["550"]), ("530", ["530"]), ("574", ["574"]), ("327", ["327"]),
    ],
    "dr martens": [
        ("1460", ["1460"]), ("1461", ["1461"]), ("2976 Chelsea", ["2976", "chelsea"]),
        ("Jadon", ["jadon"]), ("Adrian", ["adrian"]), ("8053", ["8053"]),
    ],
    "barbour": [
        ("Bedale", ["bedale"]), ("Beaufort", ["beaufort"]), ("Ashby", ["ashby"]),
        ("International", ["international"]), ("Transport", ["transport"]),
        ("Liddesdale", ["liddesdale"]), ("Spey", ["spey"]),
    ],
    "nike": [
        ("Air Force 1", ["air force 1", "af1", "air force one"]), ("Dunk", ["dunk"]),
        ("Air Max 90", ["air max 90"]), ("Air Max 95", ["air max 95"]), ("Air Max 1", ["air max 1"]),
        ("Tech Fleece", ["tech fleece"]), ("ACG", ["acg"]), ("Windrunner", ["windrunner"]),
    ],
    "adidas": [
        ("Samba", ["samba"]), ("Gazelle", ["gazelle"]), ("Spezial", ["spezial"]),
        ("Campus", ["campus"]), ("Superstar", ["superstar"]),
        ("Track Jacket", ["track top", "track jacket", "trainingsjacke", "firebird"]),
    ],
}
# «Carhartt WIP», «Polo Ralph Lauren», «Levi's» → ключ словаря.
BRAND_ALIASES = {"carhartt wip": "carhartt", "polo ralph lauren": "ralph lauren", "levis": "levi s",
                 "arcteryx": "arc teryx", "dr. martens": "dr martens", "tnf": "the north face"}


def brand_key(brand: str | None) -> str:
    b = norm_text(brand)
    return BRAND_ALIASES.get(b, b)


def model_of(brand: str | None, title: str | None) -> str | None:
    """Модель по заголовку: «Carhartt Detroit Jacket L» → «Detroit». None — не узнали."""
    models = MODELS.get(brand_key(brand))
    if not models or not title:
        return None
    t = f" {norm_text(title)} "
    for name, variants in models:
        for v in variants:
            if f" {v} " in t:
                return name
    return None


# id брендов, проверенные на vinted.de. Чужие id не угадываем: без id ищем по названию.
KNOWN_BRAND_IDS = {"carhartt": [362, 872289]}


def research_watch(brand: str, interval_min: float = 20, brand_id: int | None = None) -> Watch:
    """Исследовательское наблюдение: все новые вещи бренда, без фильтров и уведомлений."""
    ids = [brand_id] if brand_id else list(KNOWN_BRAND_IDS.get(brand_key(brand), []))
    return Watch(name=f"📊 {brand}", query=brand.lower(), brand_names=[brand],
                 brand_ids=ids, interval_min=interval_min,
                 deliver="off", research=True, max_age_hours=None, skip_fakes=False,
                 track_hot=False, exclude=[], note="сбор данных о рынке").normalize()


def find_research(db, brand: str) -> Watch | None:
    k = brand_key(brand)
    for w in db.watches():
        if w.research and any(brand_key(b) == k for b in w.brand_names):
            return w
    return None


def start_research(db, settings, brand: str) -> tuple[Watch, bool]:
    """Включить сбор данных по бренду. (наблюдение, создано ли новое)."""
    brand = " ".join(brand.split())[:60]
    w = find_research(db, brand)
    if w:
        if not w.active:
            db.set_watch_active(w.id, True)
            w.active = True
        return w, False
    w = research_watch(brand, float(settings["research_interval_min"] or 20))
    return db.save_watch(w), True


async def add_research(db, settings, client, brand: str) -> tuple[Watch, bool]:
    """start_research + id бренда на Vinted (1 запрос): поиск по id полнее, чем по слову."""
    w, created = start_research(db, settings, brand)
    if created and not w.brand_ids and client is not None and hasattr(client, "brands"):
        try:
            found = await client.brands(brand)
        except Exception as e:  # noqa: BLE001 — без id тоже работает, по названию
            log.info("id бренда %s не нашёл: %s", brand, e)
            found = []
        ids = [b["id"] for b in found if brand_key(b.get("title")) == brand_key(brand)][:4]
        if ids:
            w.brand_ids = ids
            w = db.save_watch(w)
    return w, created


def stop_research(db, brand: str | None = None) -> list[Watch]:
    """Остановить сбор (по бренду или весь). Собранное остаётся, перепроверки идут дальше."""
    out = []
    for w in db.watches(active_only=True):
        if w.research and (brand is None or
                           any(brand_key(b) == brand_key(brand) for b in w.brand_names)):
            db.set_watch_active(w.id, False)
            out.append(w)
    return out


def next_check(base: float, checks_done: int, t: float | None = None) -> float | None:
    """Когда проверять в следующий раз. base — время выкладки; None — хватит."""
    t = t or now()
    for h in CHECK_AFTER_H[checks_done:]:
        at = base + h * 3600
        if at > t:
            return at
    return None


class Researcher:
    def __init__(self, db, client, settings, clock=None):
        self.db = db
        self.client = client
        self.s = settings
        self.clock = clock
        self.rng = random.Random()

    # ------------------------------------------------------------ выборка
    def research_watches(self) -> list[Watch]:
        return [w for w in self.db.watches(active_only=True) if getattr(w, "research", False)]

    def daily_cap(self) -> int:
        return max(0, int(self.s["research_sample_per_day"] or 0))

    def run_quota(self, w: Watch) -> int:
        """Сколько вещей взять за этот опрос: дневная норма наблюдения, ровно по дню."""
        n = max(1, len(self.research_watches()))
        per_watch = self.daily_cap() / n
        if per_watch <= 0:
            return 0
        left = per_watch - self.db.enrolled_since(now() - 86400, w.id)
        per_run = math.ceil(per_watch * max(w.interval_min, 1) / 1440 * 1.5)
        return int(max(0, min(left, per_run)))

    def enroll_new(self, w: Watch, items, ages: dict | None = None) -> int:
        """Новые вещи исследовательского наблюдения: случайная часть — в выборку."""
        quota = self.run_quota(w)
        if quota <= 0 or not items:
            return 0
        pick = items if len(items) <= quota else self.rng.sample(list(items), quota)
        return sum(self._enroll(it, "research", w.id, (ages or {}).get(it.id)) for it in pick)

    def enroll_matched(self, w: Watch, items, ages: dict | None = None) -> int:
        """Находки обычных наблюдений: продаются ли «выгодные» на самом деле."""
        if not self.s["research_track_finds"] or self.daily_cap() <= 0:
            return 0
        left = MATCHED_PER_DAY - self.db.q1("SELECT COUNT(*) FROM sample WHERE source='matched' "
                                            "AND enrolled_at >= ?", (now() - 86400,))[0]
        out = 0
        for it in list(items)[:max(0, left)]:
            out += self._enroll(it, "matched", w.id, (ages or {}).get(it.id))
        return out

    def _enroll(self, it, source: str, wid: int | None, age_s: float | None) -> bool:
        t = now()
        listed = t - age_s if age_s is not None and age_s < 30 * 86400 else t
        nxt = next_check(listed, 0, t) or t + 6 * 3600
        return self.db.enroll(it.id, source, wid, nxt, listed_at=listed, price=it.price)

    # ------------------------------------------------------------ перепроверки
    async def run_checks(self, limit: int) -> dict:
        """До limit перепроверок, у которых подошёл срок. Каждая — 1 запрос к Vinted."""
        stats = {"checked": 0, "sold": 0, "deleted": 0, "errors": 0}
        if limit <= 0 or self.s["paused"]:
            return stats
        for r in self.db.due_samples(limit):
            if now() < self.client.blocked_until:
                break
            try:
                info = await self.client.item_page(r["url"])
            except (Blocked, RateLimited):
                break
            except (NetworkError, VintedError) as e:
                stats["errors"] += 1
                self.db.x("UPDATE sample SET next_check=? WHERE item_id=?", (now() + 3600, r["item_id"]))
                log.debug("перепроверка %s: %s", r["item_id"], e)
                continue
            status = info.get("status")
            if status is None:
                stats["errors"] += 1                 # страница не разобралась — позже
                self.db.x("UPDATE sample SET next_check=? WHERE item_id=?",
                          (now() + 3 * 3600, r["item_id"]))
                continue
            if status == "hidden":
                status = "deleted"
            self._save_item(r["item_id"], info, status)
            base = r["listed_at"] or r["enrolled_at"]
            nxt = next_check(base, r["checks"] + 1) if status in ("active", "reserved") else None
            self.db.record_check(r["item_id"], status, info.get("price"), info.get("favourites"), nxt)
            stats["checked"] += 1
            if status in ("sold", "deleted"):
                stats[status] += 1
        return stats

    def _save_item(self, iid: int, info: dict, status: str) -> None:
        db = self.db
        row = db.q1("SELECT price, status FROM items WHERE id=?", (iid,))
        price = info.get("price")
        if row and price is not None and row["price"] is not None and abs(price - row["price"]) > 0.001:
            db.x("UPDATE items SET price=? WHERE id=?", (price, iid))
            db.x("INSERT INTO price_points(item_id, ts, price, total_price) VALUES(?,?,?,NULL)",
                 (iid, now(), price))
        db.x("UPDATE items SET catalog_id=COALESCE(?, catalog_id), brand_id=COALESCE(?, brand_id), "
             "last_seen=CASE WHEN ? THEN ? ELSE last_seen END WHERE id=?",
             (info.get("catalog_id"), info.get("brand_id"), int(status == "active"), now(), iid))
        if info.get("favourites") is not None:
            db.x("UPDATE items SET favourites=? WHERE id=?", (info["favourites"], iid))
            db.x("INSERT INTO like_points(item_id, ts, favourites, views) VALUES(?,?,?,NULL)",
                 (iid, now(), info["favourites"]))
        if row and row["status"] != status:
            db.set_item_status(iid, status)

    # ------------------------------------------------------------ состояние
    def status(self) -> dict:
        db = self.db
        by = {r["outcome"]: r["n"] for r in db.q("SELECT outcome, COUNT(*) n FROM sample GROUP BY outcome")}
        first = db.q1("SELECT MIN(enrolled_at) FROM sample")[0]
        checks_h = db.q1("SELECT COUNT(*) FROM sample_checks WHERE ts >= ?", (now() - 3600,))[0]
        due = db.q1("SELECT COUNT(*) FROM sample WHERE outcome IN ('active','reserved') "
                    "AND next_check <= ?", (now(),))[0]
        return {"total": sum(by.values()), "by": by, "days": (now() - first) / 86400 if first else 0,
                "checks_last_hour": checks_h, "due": due,
                "enrolled_24h": db.enrolled_since(now() - 86400),
                "watches": self.research_watches()}
