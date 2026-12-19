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

import functools
import logging
import math
import random

from ..util import norm_text, now
from ..vinted.errors import Blocked, NetworkError, RateLimited, VintedError
from .watch import Watch

log = logging.getLogger("research")

CHECK_AFTER_H = [6, 24, 48, 96, 168, 336, 720]      # часы после выкладки
MATCHED_PER_DAY = 40                                 # находки обычных наблюдений в выборку
FRESH_H = 48            # старше — «поднятое» старое объявление: в выдаче «новые» оно есть, в выборку нет
SEED_FRESH_H = 1        # первый проход: в базу только выложенные за последний час (не искажать темп)
MAX_BRANDS = 300       # потолок числа брендов в сборе
SEG_VERSION = 2         # +1, когда меняются словари моделей/типов: items.seg пересчитается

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


@functools.lru_cache(maxsize=4096)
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


# Тип вещи по заголовку — на разных языках: каталог vinted.de показывает и вещи из Франции,
# Италии, Нидерландов (живой срез 16.12.2026: «veste», «doudoune», «giacca», «stivaletto»).
# (подпись, слова целиком, окончания немецких составных слов, фразы). Порядок важен:
# «пуховик» раньше «куртки», «футболка» раньше «рубашки», «худи» раньше «свитера».
KINDS: list[tuple[str, set[str], tuple[str, ...], list[str]]] = [
    ("пуховики", {"doudoune", "piumino", "piumini", "puffer", "daunen", "steppjacke", "matelassee",
                  "nuptse", "donsjas"}, ("daunenjacke", "steppjacke", "daunenmantel"),
     ["down jacket", "puffer jacket"]),
    ("флис", {"fleece", "polaire", "pile", "synchilla", "teddyfleece"}, ("fleecejacke",), []),
    ("жилеты", {"vest", "weste", "gilet", "smanicato", "bodywarmer"}, ("weste",), []),
    ("худи и свитшоты", {"hoodie", "hoody", "hooded", "capuche", "felpa", "sweat", "sweatshirt",
                         "crewneck", "kapuzenpullover", "sweatjacke"}, ("hoodie", "sweatshirt"),
     ["zip hoodie"]),
    ("свитеры", {"pullover", "pull", "maglione", "maglioncino", "jumper", "cardigan", "knit",
                 "maille", "torsade", "strick", "trui", "strickjacke"}, ("pullover", "strickjacke"),
     ["cable knit", "quarter zip", "half zip"]),
    ("куртки и пальто", {"jacke", "jacket", "veste", "giacca", "giubbotto", "giubbino", "parka",
                         "manteau", "mantel", "coat", "blouson", "anorak", "windbreaker", "softshell",
                         "hardshell", "jas", "cappotto", "chaqueta", "bomber", "overshirt",
                         "trucker", "harrington"}, ("jacke", "mantel", "parka"), []),
    ("футболки", {"tshirt", "tee", "maglietta", "tshirts"}, ("tshirt",), ["t shirt"]),
    ("рубашки и поло", {"polo", "hemd", "chemise", "camicia", "shirt", "oxford", "overhemd"},
     ("hemd", "poloshirt"), []),
    ("джинсы", {"jeans", "jean", "denim", "501", "505", "511", "550", "560"}, ("jeans",), []),
    ("брюки", {"hose", "pants", "pant", "pantalon", "pantaloni", "trousers", "cargo", "chino",
               "chinos", "jogging", "jogger", "joggers", "sweatpants", "broek"}, ("hose",), []),
    ("шорты", {"shorts", "short", "bermuda"}, ("shorts",), []),
    ("ботинки", {"boots", "boot", "stiefel", "stiefeletten", "stivaletto", "stivaletti", "stivali",
                 "chelsea", "bottes", "bottines", "laarzen", "1460", "2976"}, ("stiefel", "boots"),
     []),
    ("обувь", {"sneaker", "sneakers", "baskets", "basket", "scarpe", "schuhe", "chaussures",
               "loafer", "loafers", "sandalen", "sandales", "derby", "schoenen", "trainers"},
     ("schuhe", "sneaker"), []),
    ("шапки и кепки", {"beanie", "mutze", "bonnet", "cappello", "toque", "cap", "casquette", "hat",
                       "berretto", "muts"}, ("mutze",), []),
    ("сумки", {"bag", "tasche", "sac", "banane", "borsa", "rucksack", "backpack", "tas"},
     ("tasche", "rucksack"), []),
    ("шарфы", {"schal", "echarpe", "sciarpa", "scarf", "sjaal"}, ("schal",), []),
]


def kind_of(title: str | None) -> str | None:
    """Тип вещи по заголовку: «Doudoune TNF 700» → «пуховики». None — не узнали."""
    t = norm_text(title)
    if not t:
        return None
    words = t.split()
    joined = f" {t} "
    for label, exact, suffixes, phrases in KINDS:
        if any(f" {p} " in joined for p in phrases):
            return label
        for w in words:
            if w in exact or (len(w) > 5 and w.endswith(suffixes)):
                return label
    return None


def category_of(brand: str | None, title: str | None) -> str | None:
    """Категория вещи по заголовку («шапки и кепки», «куртки и пальто»…) — у любой вещи,
    в том числе с узнанной моделью. Название бренда («Polo» в Polo Ralph Lauren) не мешает."""
    t = f" {norm_text(title)} "
    for phrase in ("polo ralph lauren", "polo by ralph lauren", norm_text(brand), brand_key(brand)):
        if phrase:
            t = t.replace(f" {phrase} ", " ")
    return kind_of(t)


def segment_of(brand: str | None, title: str | None) -> str | None:
    """Модель, а если она не узнана — тип вещи: «Detroit» или «· куртки и пальто»."""
    m = model_of(brand, title)
    if m:
        return m
    k = category_of(brand, title)
    return f"· {k}" if k else None


def category_names() -> list[str]:
    return [k[0] for k in KINDS]


def parse_brands(text: str) -> list[str]:
    """«Stone Island, Dr. Martens; Levi's» → список без повторов (Carhartt и Carhartt WIP — один)."""
    out, seen = [], set()
    for part in (text or "").replace(";", ",").replace("\n", ",").split(","):
        b = " ".join(part.split())
        if b and brand_key(b) not in seen:
            seen.add(brand_key(b))
            out.append(b)
    return out


# id брендов, проверенные на vinted.de. Чужие id не угадываем: без id ищем по названию.
KNOWN_BRAND_IDS = {"carhartt": [362, 872289]}


def research_watch(brand: str, interval_min: float = 60, brand_id: int | None = None) -> Watch:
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
    w = research_watch(brand, float(settings["research_interval_min"] or 60))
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


async def add_many(db, settings, client, brands: list[str]) -> list[tuple[Watch, bool]]:
    """Несколько брендов сразу (например, набор из настройки research_starter)."""
    return [await add_research(db, settings, client, b) for b in brands]


def starter_brands(settings) -> list[str]:
    return parse_brands(settings["research_starter"] or "")


# Популярные на vinted.de бренды одежды и обуви. Идентификаторы не зашиты: их находит поиск по названию.
POPULAR_BRANDS = """Nike, Adidas, Zara, H&M, Levi's, Tommy Hilfiger, Ralph Lauren, Lacoste, Puma, Reebok,
The North Face, Patagonia, Columbia, Jack Wolfskin, Arc'teryx, Salomon, Mammut, Fjällräven, Helly Hansen,
Stone Island, C.P. Company, Carhartt, Carhartt WIP, Dickies, Dr. Martens, Timberland, Barbour, Burberry,
Gucci, Prada, Versace, Armani, Emporio Armani, Armani Exchange, Calvin Klein, Hugo Boss, Boss, Diesel,
Replay, G-Star, Pepe Jeans, Wrangler, Lee, Mustang, Superdry, Fred Perry, Ben Sherman, Gant, Napapijri,
Champion, Fila, Kappa, Umbro, Under Armour, New Balance, Asics, Converse, Vans, Jordan, Skechers,
Birkenstock, Ugg, Crocs, Clarks, Geox, Ecco, Sketchers, Hollister, Abercrombie & Fitch, American Eagle,
Only, Vero Moda, Jack & Jones, Selected, Pull&Bear, Bershka, Stradivarius, Mango, Massimo Dutti, Reserved,
C&A, Tchibo, Primark, Uniqlo, Esprit, S.Oliver, Tom Tailor, Marc O'Polo, Montego, Cecil, Street One,
Bogner, Moncler, Canada Goose, Woolrich, Colmar, Peuterey, Fjallraven, Black Diamond, Marmot, Mountain Equipment,
Berghaus, Craghoppers, Regatta, Haglöfs, Norrøna, Schöffel, Maier Sports, Vaude, Deuter, Odlo, Icebreaker,
Supreme, Stüssy, Off-White, Palace, Kith, A Bathing Ape, Gymshark, Alpha Industries, Ellesse, Sergio Tacchini,
Lonsdale, Hummel, Jako, Erima, Nike ACG, Adidas Originals, Polo Ralph Lauren, Tommy Jeans, Levis Vintage,
Pelle Pelle, Nautica, Quiksilver, Billabong, Volcom, O'Neill, Rip Curl, Roxy, Hurley, Element, DC Shoes,
Mavi, LTB, Cross Jeans, Blend, Hilfiger Denim, Marc Jacobs, Michael Kors, Guess, Liu Jo, Desigual, Tommy Bahama,
Armedangels, Wolford, Falke, Camel Active, Strellson, Joop, Windsor, Olymp, Eterna, Seidensticker, Brax""".replace("\n", " ")


def popular_brands() -> list[str]:
    return parse_brands(POPULAR_BRANDS)


async def discover_brands(client, pages: int = 20, min_count: int = 3) -> list[str]:
    """Бренды, которые встретились минимум min_count раз в свежих объявлениях всей площадки
    (pages запросов, обычная выдача «сначала новые», без обхода защиты)."""
    from collections import Counter
    from ..db import Watch
    w = Watch(name="discover", query="", order="newest_first").normalize()
    cnt: Counter = Counter()
    seen = set()
    for p in range(1, pages + 1):
        try:
            items = await client.search(w, p)
        except Exception as e:  # noqa: BLE001 — что нашли, то и берём
            log.info("список брендов: страница %s не открылась: %s", p, e)
            break
        if not items:
            break
        for it in items:
            if it.id not in seen and it.brand:
                seen.add(it.id)
                cnt[" ".join(it.brand.split())] += 1
    return [b for b, n in cnt.most_common() if n >= min_count]


async def add_all(db, settings, client, discover_pages: int = 20) -> list[tuple[Watch, bool]]:
    """Все популярные бренды плюс те, что нашлись в живой выдаче. Один запрос на новый бренд (id)."""
    found = []
    if client is not None and discover_pages:
        found = await discover_brands(client, discover_pages)
    brands = parse_brands(", ".join(popular_brands() + found + starter_brands(settings)))
    return await add_many(db, settings, client, brands[:MAX_BRANDS])


async def snapshot_brand(db, settings, client, brand: str, pages: int = 20, progress=None) -> dict:
    """Разовый снимок: листает выдачу бренда «сначала новые» на pages страниц (≈ 96 вещей каждая)
    и сохраняет всё для таблицы цен. В выборку для перепроверок не попадает; объявления старше
    FRESH_H помечены в items.first_seen как обычно, поэтому цены «хвоста» чуть выше свежих."""
    from .filters import brand_matches
    w, _ = await add_research(db, settings, client, brand)
    stored = seen_total = 0
    for p in range(1, pages + 1):
        try:
            items = await client.search(w, p)
        except Exception as e:  # noqa: BLE001 — что успели, то сохранено
            log.info("снимок %s: страница %s не открылась: %s", brand, p, e)
            break
        if not items:
            break
        seen_total += len(items)
        with db.tx():
            for it in items:
                if not brand_matches(it.brand, w.brand_names):
                    continue
                if db.q1("SELECT 1 FROM watch_items WHERE watch_id=? AND item_id=?", (w.id, it.id)):
                    continue
                db.upsert_item(it)
                db.set_seg(it.id, segment_of(it.brand, it.title), category_of(it.brand, it.title))
                db.add_watch_item(w.id, it.id, "seen")
                stored += 1
        if progress:
            progress(p, stored)
    return {"brand": brand, "pages": p if seen_total else 0, "seen": seen_total, "stored": stored}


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
        if age_s is not None and age_s > FRESH_H * 3600:
            return False          # старое объявление, поднятое наверх: время до продажи исказит
        t = now()
        listed = t - age_s if age_s is not None else t
        nxt = next_check(listed, 0, t) or t + 6 * 3600
        return self.db.enroll(it.id, source, wid, nxt, listed_at=listed, price=it.price)

    # ------------------------------------------------------------ что хранить и охват
    def pick_stored(self, w: Watch, fresh: list, last_run_at: float | None) -> list:
        """Массовый бренд выкладывает сотни вещей в час. Для цен и долей хватает случайной
        части: в базу — не больше research_max_per_hour в час, остальные только считаем."""
        cap = float(self.s["research_max_per_hour"] or 0)
        if cap <= 0 or not fresh:
            return list(fresh)
        since = (now() - last_run_at) / 3600 if last_run_at else 1.0
        hours = min(max(since, w.interval_min / 60), 3.0)    # внеочередной опрос — норма как обычно
        allow = max(1, round(cap * hours))
        if len(fresh) <= allow:
            return list(fresh)
        keep = set(self.rng.sample(range(len(fresh)), allow))
        return [it for k, it in enumerate(fresh) if k in keep]

    def after_poll(self, w: Watch, fresh: list, overflow: bool, last_run_at: float | None,
                   id_rate: float | None, stored: int | None = None) -> None:
        """Сколько новых объявлений бренда было на самом деле (research_polls).

        overflow — на странице ни одной знакомой вещи: часть новых не увидели. Тогда сколько
        их было, оцениваем по разбросу id (id на Vinted растут ровно, ≈ 80–170 в секунду).
        stored — сколько из увиденных положили в базу (pick_stored)."""
        t = now()
        if not last_run_at or not w.id:
            return
        elapsed = min(max(t - last_run_at, 60.0), 3 * 3600.0)
        seen = len(fresh) if stored is None else stored
        est = len(fresh)
        if overflow and len(fresh) >= 5 and id_rate:
            # по 3/4 самых новых id: поднятые старые вещи в хвосте выдачи не растягивают разброс
            ids = sorted((it.id for it in fresh), reverse=True)
            k = max(1, int(len(ids) * 0.75))
            span = (ids[0] - ids[k]) / id_rate
            if span > 0:
                est = max(len(fresh), round(k / span * elapsed))
        self.db.x("INSERT INTO research_polls(watch_id, ts, seen, est) VALUES(?,?,?,?)",
                  (w.id, t, seen, est))

    def coverage(self, days: int = 30) -> dict[int, float]:
        """Доля новых объявлений, которые 📊-наблюдение увидело (по watch_id)."""
        rows = self.db.q("SELECT watch_id, SUM(seen), SUM(est) FROM research_polls WHERE ts >= ? "
                         "GROUP BY watch_id", (now() - days * 86400,))
        return {r[0]: (r[1] / r[2] if r[2] else 1.0) for r in rows}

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
        cov = self.coverage(7)
        return {"total": sum(by.values()), "by": by, "days": (now() - first) / 86400 if first else 0,
                "checks_last_hour": checks_h, "due": due,
                "enrolled_24h": db.enrolled_since(now() - 86400),
                "watches": self.research_watches(), "coverage": cov,
                "starter": starter_brands(self.s)}
