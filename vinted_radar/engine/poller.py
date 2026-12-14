"""Цикл опроса: расписание наблюдений, обработка новых объявлений."""
from __future__ import annotations

import asyncio
import json
import logging
import random
from dataclasses import dataclass, field

from ..util import now
from ..vinted.errors import ApiChanged, Blocked, NetworkError, RateLimited, VintedError
from ..vinted.models import Item
from .filters import evaluate
from .idclock import IdClock
from .scoring import Score, Scorer, likes_per_hour
from .watch import Watch

log = logging.getLogger("poller")


@dataclass
class Match:
    watch: Watch
    item: Item
    score: Score
    flags: list[str] = field(default_factory=list)
    age_s: float | None = None


@dataclass
class RunResult:
    watch_id: int
    fetched: int = 0
    new: int = 0
    matched: list[Match] = field(default_factory=list)
    rejected: list[tuple[Item, str]] = field(default_factory=list)
    seeded: bool = False
    error: str | None = None
    source: str | None = None


class Poller:
    def __init__(self, db, client, settings, notifier=None):
        self.db = db
        self.client = client
        self.s = settings
        self.notifier = notifier
        self.scorer = Scorer(db, settings)
        self.clock = IdClock.load(db.get_setting("idclock"))
        self.running = False
        self.wake = asyncio.Event()
        self.last_cycle_at: float | None = None
        self.last_probe_at = 0.0

    # ------------------------------------------------------------ расписание
    def _next_run(self, w: Watch) -> float:
        jitter = float(self.s["jitter"])
        return now() + w.interval_min * 60 * random.uniform(1 - jitter, 1 + jitter)

    def schedule_all_soon(self) -> None:
        """Разнести первые запуски, чтобы не стрелять пачкой."""
        gap = max(10.0, float(self.s["min_gap_s"]) * 3)
        for i, w in enumerate(self.db.watches(active_only=True)):
            self.db.x("UPDATE watches SET next_run_at=? WHERE id=?",
                      (now() + 5 + i * gap * random.uniform(1, 1.5), w.id))

    def due_watches(self) -> list[Watch]:
        rows = self.db.q("SELECT id FROM watches WHERE active=1 AND next_run_at<=? "
                         "ORDER BY next_run_at", (now(),))
        return [w for w in (self.db.watch(r[0]) for r in rows) if w]

    async def run_forever(self) -> None:
        self.running = True
        self.schedule_all_soon()
        while self.running:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 — цикл не должен падать
                log.exception("ошибка цикла опроса")
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()

    def stop(self) -> None:
        self.running = False
        self.wake.set()

    async def tick(self) -> None:
        if self.s["paused"] or now() < self.client.blocked_until:
            return
        due = self.due_watches()
        if not due:
            await self.maybe_probe_clock()
            return
        for w in due[:3]:
            if now() < self.client.blocked_until:
                break
            await self.run_watch(w)
        self.last_cycle_at = now()

    async def maybe_probe_clock(self) -> None:
        """Раз в 30 мин узнаём самый свежий id на Vinted (для оценки возраста)."""
        if now() - self.last_probe_at < 1800 or not self.db.watches(active_only=True):
            return
        self.last_probe_at = now()
        try:
            items = await self.client.search_html(Watch(query=""), 1)
        except VintedError as e:
            log.debug("проба часов не удалась: %s", e)
            return
        if items:
            self._observe_ids([i.id for i in items])

    def _observe_ids(self, ids: list[int]) -> None:
        if ids:
            self.clock.observe(max(ids))
            self.db.set_setting("idclock", self.clock.dump())

    # ------------------------------------------------------------ один поиск
    async def run_watch(self, w: Watch, dry_run: bool = False, force_seed: bool | None = None
                        ) -> RunResult:
        res = RunResult(watch_id=w.id)
        row = self.db.watch_row(w.id) if w.id else None
        seeded = bool(row["seeded"]) if row else False
        if force_seed is not None:
            seeded = not force_seed
        self.scorer.reset_cache()
        try:
            items = await self.client.search(w, 1)
            res.source = self.client.last_source
            pages = 1
            max_pages = int(self.s["max_pages"])
            while seeded and items and pages < max_pages:
                known = self.db.known_item_ids(w.id, [i.id for i in items])
                if known:
                    break
                pages += 1
                more = await self.client.search(w, pages)
                if not more:
                    break
                items += more
        except (Blocked, RateLimited) as e:
            res.error = f"защита Vinted: {e}"
            self._done(w, res, ok=False)
            if self.notifier:
                await self.notifier.system_alert(
                    f"⛔ Vinted ограничил запросы ({e}). Делаю паузу до "
                    f"{_hm(self.client.blocked_until)}.", key="blocked")
            return res
        except ApiChanged as e:
            res.error = f"Vinted изменил сайт/API: {e}"
            self._done(w, res, ok=False)
            if self.notifier:
                await self.notifier.system_alert(
                    f"⚠️ {res.error}. Запустите `vinted-radar capture` и пришлите отчёт.",
                    key="apichanged")
            return res
        except (NetworkError, VintedError) as e:
            res.error = f"сеть: {e}"
            self._done(w, res, ok=False)
            return res

        res.fetched = len(items)
        self._observe_ids([i.id for i in items])
        uniq: dict[int, Item] = {}
        for it in items:
            uniq.setdefault(it.id, it)
        items = list(uniq.values())
        known = self.db.known_item_ids(w.id, list(uniq))
        new_items = [it for it in items if it.id not in known]
        res.new = len(new_items)

        # уже известные: обновляем цену/лайки, проверяем «горячесть» и снижение цены
        if not dry_run:
            for it in items:
                if it.id in known:
                    self.db.upsert_item(it)
            await self._hot_and_tracked(w, [it for it in items if it.id in known])

        if not seeded:
            res.seeded = True
            if not dry_run:
                with self.db.tx():
                    for it in new_items:
                        self.db.upsert_item(it, self.clock.age_seconds(it.id))
                        self.db.add_watch_item(w.id, it.id, "seeded")
            if self.s["first_run"] == "newest" and new_items:
                new_items = new_items[:1]
            else:
                if dry_run:
                    new_items = new_items  # в dry-run показываем, что прошло бы фильтры
                else:
                    self._done(w, res, ok=True)
                    return res

        block = self.db.blocklist()
        hidden = self.db.hidden_ids()
        lookups = int(self.s["seller_lookups_per_run"])
        for it in sorted(new_items, key=lambda x: -x.id):
            age = self.clock.age_seconds(it.id)
            if not dry_run:
                self.db.upsert_item(it, age)
            self._apply_known_seller(it)
            verdict = evaluate(it, w, block, age, hidden)
            if verdict.ok and verdict.needs_seller and it.seller_id and lookups > 0:
                lookups -= 1
                if await self._lookup_seller(it):
                    verdict = evaluate(it, w, block, age, hidden)
            if verdict.ok and verdict.needs_seller:
                verdict.flags.append("seller?")
            sc = self.scorer.score(it, w)
            if verdict.ok and w.only_deals and not sc.tier:
                verdict.reject("не выгодно" + (f" ({sc.deal_pct:+.0f}%)" if sc.deal_pct is not None
                                               else " (мало данных для медианы)"))
            if verdict.ok and w.min_deal_pct is not None and (sc.deal_pct is None
                                                               or sc.deal_pct < w.min_deal_pct):
                verdict.reject(f"скидка к рынку {sc.deal_pct or 0:.0f}% < {w.min_deal_pct:g}%")
            if verdict.ok:
                m = Match(w, it, sc, verdict.flags, age)
                res.matched.append(m)
                if not dry_run:
                    self.db.add_watch_item(w.id, it.id, "matched", None, verdict.flags,
                                           sc.deal_pct, sc.tier, sc.median)
            else:
                reason = "; ".join(verdict.reasons)
                res.rejected.append((it, reason))
                if not dry_run:
                    self.db.add_watch_item(w.id, it.id, "rejected", reason, verdict.flags,
                                           sc.deal_pct, sc.tier, sc.median)
        if not dry_run:
            self._done(w, res, ok=True)
            if self.notifier and w.deliver != "off":
                for m in reversed(res.matched):  # старые сначала, свежие последними
                    await self.notifier.enqueue_match(m)
        return res

    def _done(self, w: Watch, res: RunResult, ok: bool) -> None:
        if not w.id:
            return
        nxt = self._next_run(w)
        if not ok and now() < self.client.blocked_until:
            nxt = max(nxt, self.client.blocked_until + random.uniform(5, 60))
        self.db.watch_run_done(w.id, ok, res.error, nxt, len(res.matched),
                               seeded=res.seeded or None)

    # ------------------------------------------------------------ продавцы
    def _apply_known_seller(self, it: Item) -> None:
        if not it.seller_id:
            return
        s = self.db.seller(it.seller_id)
        if s and s["checked_at"] and now() - s["checked_at"] < 7 * 86400:
            from ..db import apply_seller
            apply_seller(it, s)

    async def _lookup_seller(self, it: Item) -> bool:
        try:
            data = await self.client.user(it.seller_id)
        except VintedError as e:
            log.info("не удалось получить продавца %s: %s", it.seller_id, e)
            return False
        self.db.save_seller(data)
        self._apply_known_seller(it)
        return True

    # ------------------------------------------------------------ горячие/следим
    async def _hot_and_tracked(self, w: Watch, known_items: list[Item]) -> None:
        if not known_items or not self.notifier:
            return
        ids = [i.id for i in known_items]
        marks = ",".join("?" * len(ids))
        matched = {r[0]: r for r in self.db.q(
            f"SELECT item_id, flags FROM watch_items WHERE watch_id=? AND state='matched'"
            f" AND item_id IN ({marks})", [w.id, *ids])}
        tracked = {r[0]: r for r in self.db.q(
            f"SELECT * FROM tracked WHERE item_id IN ({marks})", ids)}
        min_lph = float(self.s["hot_likes_per_hour"])
        min_likes = int(self.s["hot_min_likes"])
        for it in known_items:
            if w.track_hot and it.id in matched and it.favourites is not None:
                flags = json.loads(matched[it.id]["flags"] or "[]")
                if "hot" not in flags and it.favourites >= min_likes:
                    pts = [(r[0], r[1]) for r in self.db.q(
                        "SELECT ts, favourites FROM like_points WHERE item_id=? ORDER BY ts",
                        (it.id,))]
                    lph = likes_per_hour(pts)
                    if lph is not None and lph >= min_lph:
                        flags.append("hot")
                        self.db.x("UPDATE watch_items SET flags=? WHERE watch_id=? AND item_id=?",
                                  (json.dumps(flags), w.id, it.id))
                        await self.notifier.enqueue_event(
                            "hot", it.id, w.id,
                            f"🔥 Набирает лайки: +{lph:.1f}/ч (сейчас ♥ {it.favourites})")
            t = tracked.get(it.id)
            if t and it.price is not None and t["last_price"] is not None \
                    and it.price < t["last_price"] - 0.001:
                await self.notifier.enqueue_event(
                    "price_drop", it.id, w.id,
                    f"📉 Цена снижена: {t['last_price']:g} → {it.price:g} €", unique=False)
            if t and it.price is not None:
                self.db.x("UPDATE tracked SET last_price=?, last_check=? WHERE item_id=?",
                          (it.price, now(), it.id))


def _hm(ts: float) -> str:
    import time
    return time.strftime("%H:%M", time.localtime(ts))
