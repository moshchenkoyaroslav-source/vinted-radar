"""Цикл опроса: расписание наблюдений, обработка новых объявлений."""
from __future__ import annotations

import asyncio
import json
import logging
import random
from dataclasses import dataclass, field

from ..util import norm_text, now
from ..vinted.errors import ApiChanged, Blocked, NetworkError, RateLimited, VintedError
from ..vinted.models import Item
from .dictionaries import DAMAGE_TERMS, FAKE_TERMS
from .filters import Verdict, brand_matches, evaluate, find_terms, parse_countries
from .research import FRESH_H, SEED_FRESH_H, category_of, segment_of
from .idclock import IdClock
from .risk import scam_signals
from .scoring import Score, Scorer, likes_per_hour
from .synonyms import SYNONYMS
from .watch import Watch

log = logging.getLogger("poller")


@dataclass
class Match:
    watch: Watch
    item: Item
    score: Score
    flags: list[str] = field(default_factory=list)
    age_s: float | None = None
    header: str = ""                    # строка над карточкой: «📉 Подешевело…», «♻️ …»
    notes: list[str] = field(default_factory=list)   # доп. строки: признаки риска и т. п.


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
    pending: int = 0               # ждут проверки продавца (кончился лимит запросов)
    enrolled: int = 0              # взято в выборку для анализа рынка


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
        self.deep_times: list[float] = []    # когда читали страницы вещей (лимит в час)
        self.ai = None                         # AiAdvisor — автоматическая AI-оценка лучших находок
        self.research = None                   # Researcher — выборка для анализа рынка
        from .photohash import PhotoChecker
        self.photos = PhotoChecker(db, client, settings)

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
        SYNONYMS.configure(self.s["synonyms"], self.s["use_synonyms"])
        try:
            items = await self._fetch(w, 1)
            res.source = self.client.last_source
            pages = 1
            max_pages = int(self.s["max_pages"])
            while seeded and items and pages < max_pages and not w.research:
                known = self.db.known_item_ids(w.id, [i.id for i in items])
                if known:
                    break
                pages += 1
                more = await self._fetch(w, pages)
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
        pending = self.db.pending_items(w.id) if w.id and seeded and not dry_run else {}
        new_items = [it for it in items if it.id not in known]
        res.new = len(new_items)
        # ждущие проверки продавца: те, что есть в выдаче, и те, что уже ушли из первой страницы
        new_items += [it for it in items if it.id in pending]
        for iid in list(pending)[:30]:
            if iid not in uniq:
                it = self.db.item_obj(iid)
                if it is not None and (self.db.item(iid)["status"] or "active") == "active":
                    new_items.append(it)

        block = self.db.blocklist()
        hidden = self.db.hidden_ids()
        budget = {"lookups": int(self.s["seller_lookups_per_run"])}

        # уже известные: обновляем цену/лайки, проверяем «горячесть» и снижение цены
        if not dry_run:
            olds = {}
            for it in items:
                if it.id in known:
                    olds[it.id] = self.db.upsert_item(it)
            known_items = [it for it in items if it.id in known]
            if not w.research:
                await self._hot_and_tracked(w, known_items)
                if seeded:
                    await self._price_drops(w, known_items, olds, block, hidden, budget, res)

        if w.research:
            # 📊 сбор данных: всё сохраняем, ничего не фильтруем и не присылаем
            if not dry_run:
                if w.brand_names:      # поиск по слову находит и чужие бренды («как Carhartt»)
                    new_items = [it for it in new_items if brand_matches(it.brand, w.brand_names)]
                ages = {it.id: self.clock.age_seconds(it.id) for it in new_items}
                # «поднятые» старые объявления стоят в выдаче среди новых — их не считаем;
                # в первый проход берём только последний час, иначе темп в первые дни завышен
                fresh_s = (FRESH_H if seeded else SEED_FRESH_H) * 3600
                fresh = [it for it in new_items if ages[it.id] is None or ages[it.id] <= fresh_s]
                last_run = row["last_run_at"] if row else None
                keep = (self.research.pick_stored(w, fresh, last_run)
                        if self.research is not None and seeded else fresh)
                keep_ids = {it.id for it in keep}
                with self.db.tx():
                    for it in new_items:
                        if it.id in keep_ids:
                            self.db.upsert_item(it, ages[it.id])
                            self.db.set_seg(it.id, segment_of(it.brand, it.title),
                                            category_of(it.brand, it.title))
                            self.db.add_watch_item(w.id, it.id, "seen")
                        else:          # видел, но не храню: чтобы в следующий раз не считать новым
                            self.db.add_watch_item(w.id, it.id, "skip")
                if self.research is not None:
                    res.enrolled = self.research.enroll_new(w, keep, ages)
                    if seeded:
                        rate = getattr(self.clock, "recent_rate", None)
                        self.research.after_poll(w, fresh, overflow=bool(items) and not known,
                                                 last_run_at=last_run,
                                                 id_rate=rate() if rate else None, stored=len(keep))
                res.seeded = not seeded
                self._done(w, res, ok=True)
            return res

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

        relists = bool(self.s["relist_detect"])
        wait = float(self.s["seller_wait_min"] or 0) * 60
        for it in self._lookup_order(w, new_items, budget):
            age = self.clock.age_seconds(it.id)
            if not dry_run and it.id not in pending:
                self.db.upsert_item(it, age)
            verdict, sc = await self._judge(w, it, block, hidden, age, budget)
            if verdict.ok and verdict.needs_seller and w.id and not dry_run:
                since = pending.get(it.id) or now()
                if now() - since < wait:
                    # лимит запросов к профилям кончился — не шлём, пока не узнаем продавца
                    self.db.add_watch_item(w.id, it.id, "pending", "ждёт проверки продавца",
                                           verdict.flags, sc.deal_pct, sc.tier, sc.median,
                                           created_at=since)
                    res.pending += 1
                    continue
                if "country" in verdict.missing:
                    verdict.reject("страну продавца не успел проверить")
            header = ""
            if relists:
                prev, same_seller = self.find_relist(it)
                if prev is not None:
                    verdict.flags.append("relist")
                    was = prev["price"]
                    header = "♻️ Перевыложено" + (f": раньше {was:g} €" if was and it.price
                                                 and abs(was - it.price) > 0.009 else "")
                    if same_seller and self.s["skip_relists"] and self._was_matched(w, prev["id"]):
                        verdict.reject(f"перевыложено — уже присылал (#{prev['id']})")
            if verdict.ok:
                m = Match(w, it, sc, verdict.flags, age, header)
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
        res.matched.sort(key=lambda m: -m.item.id)          # свежие первыми, как в выдаче
        if not dry_run:
            for m in res.matched:
                await self._deep_check(m)
                await self._photo_check(m)
            if self.research is not None and res.matched:
                res.enrolled = self.research.enroll_matched(
                    w, [m.item for m in res.matched], {m.item.id: m.age_s for m in res.matched})
            self._done(w, res, ok=True)
            if self.notifier and w.deliver != "off":
                for m in reversed(res.matched):  # старые сначала, свежие последними
                    await self.notifier.enqueue_match(m)
                    if self.ai is not None and self.ai.wants_auto(m):
                        self.ai.schedule_auto(m, self.notifier)
        return res

    async def _fetch(self, w: Watch, page: int) -> list[Item]:
        if w.seller_id:
            return await self.client.seller_items(w.seller_id, w.seller_login, page)
        return await self.client.search(w, page)

    # ------------------------------------------------------------ решение по объявлению
    def _lookup_order(self, w: Watch, items: list[Item], budget: dict) -> list[Item]:
        """Порядок разбора новых вещей. Если запросов к профилям продавцов меньше, чем вещей,
        тратим их на самые выгодные: сначала большая скидка к рынку, потом свежие."""
        order = sorted(items, key=lambda x: -x.id)
        if len(order) < 2 or budget["lookups"] <= 0:
            return order
        prio = {}
        for it in order:
            d = self.scorer.score(it, w).deal_pct
            prio[it.id] = d if d is not None else -1e9
        return sorted(order, key=lambda x: (-prio[x.id], -x.id))

    def _seller_opts(self) -> dict:
        return {"countries": parse_countries(self.s["seller_countries"]),
                "skip_holiday": bool(self.s["skip_seller_holiday"]),
                "max_offline_days": float(self.s["seller_max_offline_days"] or 0)}

    async def _judge(self, w: Watch, it: Item, block, hidden, age, budget) -> tuple[Verdict, Score]:
        self._apply_known_seller(it)
        opts = self._seller_opts()
        verdict = evaluate(it, w, block, age, hidden, **opts)
        if verdict.ok and verdict.needs_seller and it.seller_id and budget["lookups"] > 0:
            budget["lookups"] -= 1
            if await self._lookup_seller(it):
                verdict = evaluate(it, w, block, age, hidden, **opts)
        if verdict.ok and verdict.needs_seller:
            verdict.flags.append("seller?")
        sc = self.scorer.score(it, w)
        lot_deal = sc.lot_pct is not None and sc.lot_pct >= float(self.s["deal_pct"])
        if lot_deal:
            verdict.flags.append("lot")
        if verdict.ok and w.only_deals and not sc.tier and not lot_deal:
            verdict.reject("не выгодно" + (f" ({sc.deal_pct:+.0f}%)" if sc.deal_pct is not None
                                           else " (мало данных для медианы)"))
        best = sc.best_pct
        if verdict.ok and w.min_deal_pct is not None and (best is None or best < w.min_deal_pct):
            verdict.reject(f"скидка к рынку {best or 0:.0f}% < {w.min_deal_pct:g}%")
        # находка уйдёт в Telegram: узнаём, откуда продавец (если запросы ещё остались)
        if (verdict.ok and self.s["seller_info_on_cards"] and it.seller_id and not w.seller_id
                and not it.extra.get("seller_known") and budget["lookups"] > 0):
            budget["lookups"] -= 1
            if await self._lookup_seller(it):
                again = evaluate(it, w, block, age, hidden, **opts)
                if not again.ok:                 # например, продавец в отпуске
                    verdict = again
        return verdict, sc

    # ------------------------------------------------------------ подешевевшие
    async def _price_drops(self, w: Watch, known_items: list[Item], olds: dict, block, hidden,
                           budget, res: RunResult) -> None:
        """Цена упала: отсеянное раньше может подойти, присланное — стать ещё выгоднее."""
        if not self.s["notify_price_drops"] or not w.id or not known_items:
            return
        ids = [i.id for i in known_items]
        marks = ",".join("?" * len(ids))
        states = {r["item_id"]: r["state"] for r in self.db.q(
            f"SELECT item_id, state FROM watch_items WHERE watch_id=? AND item_id IN ({marks})",
            [w.id, *ids])}
        tracked = {r[0] for r in self.db.q(f"SELECT item_id FROM tracked WHERE item_id IN ({marks})",
                                           ids)}
        min_drop = float(self.s["rematch_drop_pct"])
        for it in known_items:
            old = olds.get(it.id)
            o = old["price"] if old is not None else None
            n = it.price
            if o is None or n is None or n >= o - 0.009 or o <= 0:
                continue
            drop = (1 - n / o) * 100
            state = states.get(it.id)
            if state in ("rejected", "seeded"):
                # возраст не проверяем: смысл как раз в том, что старое подешевело
                verdict, sc = await self._judge(w, it, block, hidden, None, budget)
                if verdict.ok:
                    flags = verdict.flags + ["cheaper"]
                    m = Match(w, it, sc, flags, self.clock.age_seconds(it.id),
                              f"📉 Подешевело: {o:g} → {n:g} € (−{drop:.0f}%) и теперь подходит")
                    res.matched.append(m)
                    self.db.add_watch_item(w.id, it.id, "matched", None, flags,
                                           sc.deal_pct, sc.tier, sc.median)
            elif state == "matched" and it.id not in tracked and drop >= min_drop \
                    and self.notifier and w.deliver != "off":
                await self.notifier.enqueue_event(
                    "price_drop", it.id, w.id, f"📉 Ещё дешевле: {o:g} → {n:g} € (−{drop:.0f}%)",
                    unique=False)

    # ------------------------------------------------------------ перевыложенные
    def find_relist(self, it: Item):
        """Похожее объявление того же продавца (или неотличимое) за 30 дней.
        Возвращает (строка items | None, тот_же_продавец)."""
        tn = norm_text(it.title)
        if len(tn) < 8:
            return None, False
        rows = self.db.q("""SELECT id, price, seller_id, seller_login, brand, size, condition_id
                            FROM items WHERE title_norm=? AND id<? AND first_seen>=?
                            ORDER BY id DESC LIMIT 10""", (tn, it.id, now() - 30 * 86400))
        for r in rows:
            if it.seller_id and r["seller_id"]:
                if r["seller_id"] == it.seller_id:
                    return r, True
                continue
            if it.seller_login and r["seller_login"]:
                if r["seller_login"].lower() == it.seller_login.lower():
                    return r, True
                continue
            # продавец неизвестен (HTML-выдача): требуем длинное название и полное совпадение
            if len(tn) < 15:
                continue
            if norm_text(r["brand"]) != norm_text(it.brand) or norm_text(r["size"]) != norm_text(it.size):
                continue
            if r["condition_id"] and it.condition_id and r["condition_id"] != it.condition_id:
                continue
            if r["price"] and it.price and abs(it.price - r["price"]) / r["price"] > 0.25:
                continue
            return r, False
        return None, False

    def _was_matched(self, w: Watch, item_id: int) -> bool:
        return bool(self.db.q1("SELECT 1 FROM watch_items WHERE watch_id=? AND item_id=? "
                               "AND state='matched'", (w.id, item_id)))

    # ------------------------------------------------------------ глубокая проверка
    def _wants_deep(self, m: Match) -> bool:
        mode = self.s["deep_check"]
        if mode == "all":
            return True
        if mode == "deals":
            return bool(m.score.tier)
        if mode == "steal":
            return m.score.tier == "steal"
        return False

    async def _deep_check(self, m: Match) -> None:
        """Лучшие находки: читаем страницу вещи (описание, фото, просмотры, статус)."""
        if not self._wants_deep(m) or not m.item.url:
            return
        t = now()
        self.deep_times = [x for x in self.deep_times if t - x < 3600]
        if len(self.deep_times) >= int(self.s["deep_checks_per_hour"]):
            return
        if now() < self.client.blocked_until:
            return
        self.deep_times.append(t)
        try:
            info = await self.client.item_page(m.item.url)
        except Exception as e:  # noqa: BLE001 — необязательная проверка не должна мешать
            log.info("глубокая проверка %s: %s", m.item.id, e)
            return
        it = m.item
        if info.get("favourites") is not None:
            it.favourites = info["favourites"]
        if info.get("views") is not None:
            it.views = info["views"]
        if info.get("seller_id") and not it.seller_id:
            it.seller_id = info["seller_id"]
        desc = info.get("description") or ""
        status = info.get("status")
        if status in ("sold", "reserved"):
            m.flags.append(status)
        text = norm_text(desc)
        if find_terms(FAKE_TERMS, text, synonyms=False) and "fake?" not in m.flags:
            m.flags.append("fake?")
        if find_terms(DAMAGE_TERMS, text, synonyms=False) and "damaged" not in m.flags:
            m.flags.append("damaged")
        risks = scam_signals(desc, seller_reviews=it.seller_reviews, deal_pct=m.score.deal_pct)
        if risks:
            m.flags.append("risk")
            m.notes.append("⚠️ Осторожно: " + "; ".join(risks))
        self.db.save_item_page(it.id, info, risks)
        if m.watch.id:
            self.db.x("UPDATE watch_items SET flags=? WHERE watch_id=? AND item_id=?",
                      (json.dumps(m.flags), m.watch.id, it.id))

    async def _photo_check(self, m: Match) -> None:
        """То же фото у другого продавца → предупреждение; у того же → перевыложено."""
        before = list(m.flags)
        try:
            await self.photos.check(m, self.client)
        except Exception:  # noqa: BLE001 — необязательная проверка не должна мешать
            log.exception("сравнение фото %s", m.item.id)
            return
        if m.flags != before and m.watch.id:
            self.db.x("UPDATE watch_items SET flags=? WHERE watch_id=? AND item_id=?",
                      (json.dumps(m.flags), m.watch.id, m.item.id))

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
