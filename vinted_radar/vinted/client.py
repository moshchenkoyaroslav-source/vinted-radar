"""HTTP-клиент Vinted: сессия, лимит запросов, политика ошибок, два источника."""
from __future__ import annotations

import asyncio
import re
from collections import deque
import logging
import random
import time
from urllib.parse import urlencode

from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException

from ..engine.watch import Watch
from .catalog_api import parse_api_response
from .catalog_html import parse_catalog_html
from .errors import (ApiChanged, AuthExpired, BadRequest, Blocked, NetworkError, RateLimited,
                     VintedError)
from .item_page import parse_item_page
from .models import Item

log = logging.getLogger("vinted")

ACCEPT_LANG = {
    "de": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
    "at": "de-AT,de;q=0.9,en;q=0.8",
    "fr": "fr-FR,fr;q=0.9,en;q=0.8",
    "nl": "nl-NL,nl;q=0.9,en;q=0.8",
    "pl": "pl-PL,pl;q=0.9,en;q=0.8",
    "it": "it-IT,it;q=0.9,en;q=0.8",
    "es": "es-ES,es;q=0.9,en;q=0.8",
}
BLOCK_STEPS = [600, 1800, 7200, 7200]  # 10 мин → 30 мин → 2 ч


class VintedClient:
    def __init__(self, domain: str = "vinted.de", min_gap: float = 3.0,
                 rotate_minutes: float = 60, source: str = "auto",
                 impersonate: str = "chrome", proxy: str | None = None):
        self.domain = domain
        tld = domain.split(".", 1)[1] if "." in domain else "de"
        self.tld = tld
        self.www = f"https://www.{domain}"
        self.api = "https://api.www.vinted.com" if domain == "vinted.com" else f"https://api.{domain}"
        self.lang = ACCEPT_LANG.get(tld.split(".")[-1], "en-US,en;q=0.9")
        self.min_gap = min_gap
        self.rotate_s = rotate_minutes * 60
        self.source = source            # auto | api | html
        self.impersonate = impersonate
        self.proxy = proxy
        self._s: AsyncSession | None = None
        self._s_born = 0.0
        self._lock = asyncio.Lock()
        self._last_req = 0.0
        self.blocked_until = 0.0
        self.block_stage = 0
        self.api_bad_until = 0.0
        self._last_img = 0.0
        self.wardrobe_bad_until = 0.0
        self.last_source = None
        self.requests_made = 0
        self.req_times: deque[float] = deque(maxlen=2000)   # когда были запросы (счёт за час)
        self.last_error: str | None = None
        self.last_ok_at: float | None = None

    # ------------------------------------------------------------- сессия
    async def close(self) -> None:
        if self._s:
            await self._s.close()
            self._s = None

    async def _session(self) -> AsyncSession:
        if self._s and time.time() - self._s_born < self.rotate_s:
            return self._s
        await self.close()
        s = AsyncSession(impersonate=self.impersonate, timeout=30,
                         proxies={"https": self.proxy, "http": self.proxy} if self.proxy else None)
        self._s = s
        self._s_born = time.time()
        r = await self._send("GET", self.www + "/", kind="doc", ensure=False)
        if r.status_code != 200:
            raise Blocked(f"главная страница: HTTP {r.status_code}")
        if not self.cookie("access_token_web"):
            log.warning("нет куки access_token_web — JSON API может не работать")
        log.info("новая сессия Vinted, куки: %s", ",".join(sorted(self._cookie_map())))
        return s

    def _cookie_map(self) -> dict:
        """Куки без конфликтов имён (одна и та же кука может быть на разных доменах)."""
        out: dict = {}
        if self._s is None:
            return out
        try:
            for c in self._s.cookies.jar:
                out.setdefault(c.name, c.value)
        except Exception:  # другая версия curl_cffi
            for k in list(self._s.cookies.keys()):
                try:
                    out.setdefault(k, self._s.cookies.get(k))
                except Exception:
                    pass
        return out

    def cookie(self, name: str) -> str | None:
        return self._cookie_map().get(name)

    async def reset_session(self) -> None:
        await self.close()

    def _headers(self, kind: str) -> dict:
        if kind == "doc":
            return {
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
                          "image/avif,image/webp,*/*;q=0.8",
                "Accept-Language": self.lang,
                "Upgrade-Insecure-Requests": "1",
                "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "same-origin", "Sec-Fetch-User": "?1",
            }
        h = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": self.lang,
            "Origin": self.www, "Referer": self.www + "/",
            "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-site" if kind == "api" else "same-origin",
        }
        if kind == "api" and self._s is not None:
            cookies = self._cookie_map()
            h["Locale"] = cookies.get("anonymous-iso-locale") or self.lang.split(",")[0]
            h["Platform"] = "web"
            h["X-Next-App"] = "marketplace-web"
            if cookies.get("anon_id"):
                h["X-Anon-Id"] = cookies["anon_id"]
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        return h

    # ------------------------------------------------------------- запросы
    async def _throttle(self) -> None:
        async with self._lock:
            gap = self.min_gap * random.uniform(0.8, 1.5)
            wait = self._last_req + gap - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_req = time.time()

    async def _send(self, method: str, url: str, params=None, kind: str = "doc",
                    ensure: bool = True):
        if ensure:
            await self._session()
        if time.time() < self.blocked_until:
            raise Blocked(f"пауза из-за защиты ещё {int(self.blocked_until - time.time())} с")
        await self._throttle()
        if params:
            url = url + ("&" if "?" in url else "?") + urlencode(params)
        try:
            r = await self._s.request(method, url, headers=self._headers(kind),
                                      allow_redirects=True)
        except RequestException as e:
            raise NetworkError(str(e)[:200]) from e
        self.requests_made += 1
        self.req_times.append(time.time())
        return r

    def requests_last_hour(self) -> int:
        cut = time.time() - 3600
        return sum(1 for t in self.req_times if t >= cut)

    def _check(self, r, what: str) -> None:
        code = r.status_code
        if code == 200:
            return
        if code == 401:
            raise AuthExpired(f"{what}: 401")
        if code in (403, 407):
            raise Blocked(f"{what}: HTTP {code}")
        if code == 429:
            ra = r.headers.get("Retry-After")
            try:
                ra = float(ra) if ra else None
            except ValueError:
                ra = None
            raise RateLimited(f"{what}: 429", ra)
        if code == 404:
            raise ApiChanged(f"{what}: 404")
        if code == 400:
            raise BadRequest(f"{what}: 400 {r.text[:150]}")
        raise NetworkError(f"{what}: HTTP {code}")

    async def _get(self, url, params=None, kind="doc", what="запрос", retry_auth=True):
        try:
            r = await self._send("GET", url, params, kind)
            self._check(r, what)
            self._on_success()
            return r
        except AuthExpired:
            if not retry_auth:
                raise
            await self.reset_session()
            return await self._get(url, params, kind, what, retry_auth=False)
        except Blocked as e:
            if "пауза" not in str(e):
                self._on_blocked(str(e))
            raise
        except RateLimited as e:
            self.blocked_until = time.time() + max(e.retry_after or 0, 120)
            self.last_error = str(e)
            raise

    def _on_success(self) -> None:
        self.block_stage = 0
        self.last_ok_at = time.time()

    def _on_blocked(self, msg: str) -> None:
        step = BLOCK_STEPS[min(self.block_stage, len(BLOCK_STEPS) - 1)]
        self.block_stage += 1
        self.blocked_until = time.time() + step * random.uniform(1.0, 1.2)
        self.last_error = msg
        self._s_born = 0  # новая сессия после паузы
        log.warning("Vinted блокирует (%s): пауза %d мин", msg, step // 60)

    # ------------------------------------------------------------- поиск
    async def search_html(self, w: Watch, page: int = 1) -> list[Item]:
        r = await self._get(self.www + "/catalog", w.html_params(page), "doc", "каталог HTML")
        items = parse_catalog_html(r.text, self.www)
        if not items and "product-item-id" not in r.text and "__next_f" not in r.text:
            raise ApiChanged("каталог HTML: не нашёл карточек — вёрстка изменилась?")
        return items

    async def search_api(self, w: Watch, page: int = 1) -> list[Item]:
        r = await self._get(self.api + "/svc-catalogue/items", w.api_params(page), "api",
                            "svc-catalogue")
        try:
            data = r.json()
        except ValueError as e:
            raise ApiChanged("svc-catalogue: ответ не JSON") from e
        if not isinstance(data, dict) or "items" not in data:
            if isinstance(data, dict) and str(data.get("code")) in ("100", "UNAUTHORIZED"):
                raise AuthExpired("svc-catalogue: токен")
            raise ApiChanged(f"svc-catalogue: нет items ({str(data)[:100]})")
        return parse_api_response(data, self.www)

    async def search(self, w: Watch, page: int = 1) -> list[Item]:
        mode = self.source
        use_api = mode == "api" or (mode == "auto" and time.time() >= self.api_bad_until)
        if use_api:
            try:
                items = await self.search_api(w, page)
                self.last_source = "api"
                return items
            except (ApiChanged, BadRequest, Blocked, NetworkError) as e:
                # NetworkError: хост api.* недоступен (рабочая сеть, фильтр) — www обычно открыт
                if mode == "api":
                    raise
                log.info("JSON API не подошёл (%s), переключаюсь на HTML на 6 ч", e)
                self.api_bad_until = time.time() + 6 * 3600
                if isinstance(e, Blocked):
                    # 403 только от API-хоста — пробуем HTML один раз
                    self.blocked_until = 0
                    self.block_stage = max(0, self.block_stage - 1)
        items = await self.search_html(w, page)
        self.last_source = "html"
        return items

    async def seller_items(self, sid: int, login: str = "", page: int = 1) -> list[Item]:
        """Вещи продавца, новые сверху: JSON гардероба, при сбое — HTML страницы продавца.

        Отказ JSON (401/403/404) не считается блокировкой: просто 6 ч читаем HTML."""
        items = None
        if time.time() >= self.wardrobe_bad_until:
            r = await self._send("GET", f"{self.www}/api/v2/wardrobe/{sid}/items",
                                 {"page": page, "per_page": 20, "order": "newest_first"}, "www_api")
            if r.status_code == 429:
                self._check(r, "гардероб")         # RateLimited — общая пауза
            if r.status_code == 200:
                try:
                    data = r.json()
                    if isinstance(data, dict) and isinstance(data.get("items"), list):
                        items = parse_api_response(data, self.www)
                        self._on_success()
                        self.last_source = "wardrobe"
                except ValueError:
                    items = None
            if items is None:
                log.info("гардероб %s через JSON недоступен (HTTP %s) — читаю страницу продавца",
                         sid, r.status_code)
                self.wardrobe_bad_until = time.time() + 6 * 3600
        if items is None:
            path = f"/member/{sid}" + (f"-{login}" if login else "")
            r = await self._get(self.www + path, {"page": page} if page > 1 else None, "doc",
                                "страница продавца")
            items = parse_catalog_html(r.text, self.www)
            self.last_source = "member"
        items = [it for it in items if it.extra.get("status") not in ("sold", "reserved", "hidden")]
        for it in items:
            it.seller_id = it.seller_id or sid
            it.seller_login = it.seller_login or login or None
        items.sort(key=lambda i: -i.id)              # новые объявления — больший id
        return items

    # ------------------------------------------------------------- справочники
    async def brands(self, keyword: str) -> list[dict]:
        r = await self._get(self.www + "/api/v2/brands", {"keyword": keyword}, "www_api",
                            "бренды")
        data = r.json()
        return [{"id": b.get("id"), "title": b.get("title"), "count": b.get("item_count")}
                for b in data.get("brands", []) if b.get("id")]

    async def user(self, uid: int) -> dict:
        r = await self._get(f"{self.www}/api/v2/users/{uid}", {"localize": "false"}, "www_api",
                            "продавец")
        data = r.json()
        if "user" not in data:
            raise ApiChanged("users: нет user")
        return data["user"]

    async def item_page(self, url: str) -> dict:
        try:
            r = await self._get(url, None, "doc", "страница вещи")
        except ApiChanged:
            return {"status": "deleted"}
        info = parse_item_page(r.text)
        return info

    async def fetch_image(self, url: str, max_bytes: int = 4_000_000) -> bytes:
        """Картинка с CDN Vinted (images*.vinted.net) — для сравнения фото.
        Отдельная мягкая пауза: CDN не тот же сайт, общий лимит запросов не тратим."""
        if not url.startswith("https://") or ".vinted." not in url.split("/")[2]:
            raise BadRequest("не картинка Vinted")
        s = await self._session()
        wait = self._last_img + 0.7 - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_img = time.time()
        try:
            r = await s.get(url, headers={"Accept": "image/avif,image/webp,image/*,*/*;q=0.8",
                                          "Referer": self.www + "/",
                                          "Sec-Fetch-Dest": "image", "Sec-Fetch-Mode": "no-cors",
                                          "Sec-Fetch-Site": "cross-site"}, timeout=20)
        except RequestException as e:
            raise NetworkError(str(e)[:200]) from e
        if r.status_code != 200:
            raise NetworkError(f"картинка: HTTP {r.status_code}")
        return r.content[:max_bytes]

    async def facets(self, code: str) -> list[dict]:
        """Варианты фильтра Vinted (color, material, status…): [{id, title, hex?}]."""
        r = await self._get(self.api + "/svc-filters/filters/facets", {"filter_code": code}, "api",
                            "фильтры")
        return parse_facets(r.json())


_HEX = re.compile(r"^#?[0-9a-fA-F]{6}$")


def parse_facets(data) -> list[dict]:
    """Первый найденный список вариантов с id и названием, где бы он ни лежал в ответе."""
    queue, seen = [data], 0
    while queue and seen < 2000:
        cur = queue.pop(0)
        seen += 1
        if isinstance(cur, dict):
            queue.extend(cur.values())
        elif isinstance(cur, list):
            opts = [o for o in cur if isinstance(o, dict) and o.get("id") is not None
                    and (o.get("title") or o.get("name"))]
            if opts and len(opts) >= len(cur) / 2:
                out = []
                for o in opts:
                    row = {"id": o["id"], "title": str(o.get("title") or o.get("name"))}
                    hx = str(o.get("hex") or o.get("color_hex") or o.get("hex_code") or "")
                    if _HEX.match(hx):
                        row["hex"] = "#" + hx.lstrip("#")
                    out.append(row)
                return out
            queue.extend(cur)
    return []


__all__ = ["VintedClient", "VintedError"]
