"""Отпечатки фото (dHash): то же фото в объявлении другого продавца — частый признак
мошенничества (фото украдены), у того же продавца — перевыложенное объявление.

Нужен Pillow; без него проверка просто выключена."""
from __future__ import annotations

import io
import logging
import time

from ..util import now

log = logging.getLogger("photo")
MAX_DISTANCE = 6          # из 64 бит: ≤ 6 — то же фото (пережатое, уменьшенное)


def dhash(data: bytes) -> int | None:
    """64-битный разностный хеш картинки или None, если не картинка / нет Pillow."""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(io.BytesIO(data)) as im:
            im = im.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
            px = list(im.tobytes())
    except Exception:  # noqa: BLE001 — битая или неизвестная картинка
        return None
    h = 0
    for row in range(8):
        for col in range(8):
            h = (h << 1) | (1 if px[row * 9 + col] > px[row * 9 + col + 1] else 0)
    return h


def to_db(h: int) -> int:
    """SQLite хранит знаковые 64-битные числа."""
    return h - (1 << 64) if h >= (1 << 63) else h


def from_db(v: int) -> int:
    return v + (1 << 64) if v < 0 else v


def distance(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def available() -> bool:
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


class PhotoChecker:
    def __init__(self, db, client, settings):
        self.db = db
        self.client = client
        self.s = settings
        self.times: list[float] = []
        self._ok = available()

    def wanted(self, m) -> bool:
        mode = str(self.s["photo_check"])
        if not self._ok or mode == "off" or not m.item.photo:
            return False
        if mode == "deals" and not m.score.tier:
            return False
        t = time.time()
        self.times = [x for x in self.times if t - x < 3600]
        return len(self.times) < int(self.s["photo_checks_per_hour"])

    def find_similar(self, h: int, item_id: int):
        """Ближайшее фото другого объявления: (строка photo_hashes, расстояние) или (None, 99)."""
        best, best_d = None, 99
        for r in self.db.q("SELECT item_id, hash, seller_id, seller_login FROM photo_hashes "
                           "WHERE item_id != ?", (item_id,)):
            d = distance(h, from_db(r["hash"]))
            if d < best_d:
                best, best_d = r, d
                if d == 0:
                    break
        return (best, best_d) if best_d <= MAX_DISTANCE else (None, 99)

    def remember(self, item_id: int, h: int, seller_id, seller_login) -> None:
        self.db.x("INSERT OR REPLACE INTO photo_hashes(item_id, hash, seller_id, seller_login, "
                  "created_at) VALUES(?,?,?,?,?)", (item_id, to_db(h), seller_id, seller_login, now()))

    async def check(self, m, client=None) -> None:
        """Сравнить главное фото находки с уже виденными; дописать флаги и заметки в Match."""
        if not self.wanted(m):
            return
        self.times.append(time.time())
        it = m.item
        try:
            data = await (client or self.client).fetch_image(it.photo)
        except Exception as e:  # noqa: BLE001 — необязательная проверка
            log.info("фото %s не загрузилось: %s", it.id, e)
            return
        h = dhash(data)
        if h is None:
            return
        twin, d = self.find_similar(h, it.id)
        self.remember(it.id, h, it.seller_id, it.seller_login)
        if twin is None:
            return
        same = _same_seller(it, twin)
        if same is False:
            other = self.db.item(twin["item_id"])
            who = twin["seller_login"] or (other["seller_login"] if other else None) or "другой продавец"
            price = f", {other['price']:g} €" if other and other["price"] else ""
            if "photo_dupe" not in m.flags:
                m.flags.append("photo_dupe")
            m.notes.append(f"⚠️ То же фото — в объявлении продавца {who}{price}: возможно, "
                           "фото украдены. Попросите фото с запиской с вашим ником.")
        elif same is True and "relist" not in m.flags:
            m.flags.append("relist")
            if not m.header:
                m.header = f"♻️ Те же фото, что в объявлении #{twin['item_id']}"


def _same_seller(it, twin) -> bool | None:
    if it.seller_id and twin["seller_id"]:
        return int(it.seller_id) == int(twin["seller_id"])
    if it.seller_login and twin["seller_login"]:
        return it.seller_login.lower() == twin["seller_login"].lower()
    return None
