"""Командная строка: python -m vinted_radar <команда>  (или vinted-radar <команда>)."""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time


def _app(no_telegram: bool = False):
    from .app import App
    from .config import load_env
    env = load_env()
    if no_telegram:
        env.telegram_token = ""
    return App(env)


def cmd_run(a) -> None:
    from .app import setup_logging
    from .config import load_env
    setup_logging(load_env().log_level)
    app = _app()
    asyncio.run(app.run(web=not a.no_web))
    if app.restart_requested:
        from .ops import restart_process
        restart_process()


def cmd_once(a) -> None:
    from .app import setup_logging
    from .notify.formatter import item_caption
    setup_logging("WARNING")
    app = _app(no_telegram=a.dry_run)

    async def go():
        watches = [app.db.watch(a.watch)] if a.watch else app.db.watches(active_only=True)
        watches = [w for w in watches if w]
        if not watches:
            print("Нет активных наблюдений. Добавьте: python -m vinted_radar watch add \"ссылка или текст\"")
            return
        for w in watches:
            print(f"\n=== #{w.id} {w.name} ===")
            res = await app.poller.run_watch(w, dry_run=a.dry_run, force_seed=False if a.dry_run else None)
            if res.error:
                print("ОШИБКА:", res.error)
                continue
            print(f"получено {res.fetched} (источник {res.source}), новых {res.new}, "
                  f"подошло {len(res.matched)}, отсеяно {len(res.rejected)}"
                  + (" — первый «тихий» проход, запомнил текущие" if res.seeded and not a.dry_run else ""))
            for m in res.matched[: a.limit]:
                import re
                text = re.sub(r"<[^>]+>", "", item_caption(m.item, score=m.score.__dict__,
                                                           flags=m.flags, age_s=m.age_s))
                print("  ✅ " + text.replace("\n", "\n     "))
                print("     " + m.item.url)
            if a.verbose:
                for it, reason in res.rejected[: a.limit]:
                    print(f"  ✖ {it.title[:50]} — {reason}")
        if not a.dry_run:
            await app.notifier.flush()
        await app.client.close()
    asyncio.run(go())


def cmd_diagnose(a) -> None:
    from .engine.watch import Watch
    from .vinted.errors import VintedError
    app = _app(no_telegram=True)

    async def go():
        c = app.client
        print(f"Домен: {c.domain}, режим источника: {c.source}")
        w = Watch(query=a.query)
        for name, fn in (("HTML /catalog", c.search_html), ("JSON svc-catalogue", c.search_api)):
            t = time.time()
            try:
                items = await fn(w)
                full = sum(1 for i in items if i.brand and i.price is not None)
                likes = sum(1 for i in items if i.favourites is not None)
                print(f"✅ {name}: {len(items)} объявлений за {time.time() - t:.1f} с; "
                      f"с брендом и ценой {full}, с лайками {likes}")
                for i in items[:3]:
                    print(f"   • {i.title[:50]} | {i.brand} | {i.size} | {i.condition} | "
                          f"{i.price} → {i.total_price} | ♥ {i.favourites}")
            except VintedError as e:
                print(f"❌ {name}: {type(e).__name__}: {e}")
        try:
            b = await c.brands(a.query.split()[0])
            print(f"✅ бренды: {[(x['id'], x['title']) for x in b[:5]]}")
        except Exception as e:  # noqa: BLE001
            print(f"❌ бренды: {e}")
        print(f"Запросов: {c.requests_made}. Если всё ✅ — можно запускать: python -m vinted_radar run")
        await c.close()
    asyncio.run(go())


def cmd_doctor(a) -> None:
    from .app import App
    from .config import load_env
    from .doctor import report, run_checks
    env = load_env()
    token, env.telegram_token = env.telegram_token, ""   # бота не запускаем, токен только проверим
    app = App(env)
    app.env.telegram_token = token
    text, code = report(asyncio.run(run_checks(app, vinted=not a.no_vinted)))
    print(text)
    sys.exit(code)


def cmd_capture(a) -> None:
    from .capture import main
    main()


def cmd_watch(a) -> None:
    from .engine.watch import Watch
    from .notify.telegram import watch_summary
    from .vinted.url_parser import is_vinted_url, parse_vinted_url
    app = _app(no_telegram=True)
    db = app.db
    if a.action == "list":
        rows = db.watch_rows()
        if not rows:
            print("Наблюдений нет.")
        for r in rows:
            w = Watch.from_json(r["data"], r["id"])
            print(f"#{r['id']} {'▶' if r['active'] else '⏸'} {w.name} — найдено {r['found']},"
                  f" отправлено {r['sent']}" + (f" ⚠ {r['last_error']}" if r["last_error"] else ""))
    elif a.action == "add":
        text = " ".join(a.args)
        if is_vinted_url(text):
            w, _ = parse_vinted_url(text)
        else:
            w = Watch(query=text)
        if a.brand:
            w.brand_names = [b.strip() for b in a.brand.split(",")]
        if a.max is not None:
            w.price_to = a.max
        if a.size:
            w.size_labels = [s.strip() for s in a.size.split(",")]
        if a.name:
            w.name = a.name
        w.interval_min = a.interval or float(app.settings["default_interval_min"])
        w = db.save_watch(w)
        import re
        print(f"Создано #{w.id}:\n" + re.sub(r"<[^>]+>", "", watch_summary(w)))
    elif a.action in ("rm", "pause", "resume"):
        for wid in a.args:
            if a.action == "rm":
                db.delete_watch(int(wid))
            else:
                db.set_watch_active(int(wid), a.action == "resume")
        print("Готово.")


def cmd_export(a) -> None:
    import yaml
    app = _app(no_telegram=True)
    import json
    data = {"watches": [json.loads(w.to_json()) | {"active": w.active} for w in app.db.watches()],
            "blocklist": [dict(kind=r["kind"], value=r["value"]) for r in
                          app.db.q("SELECT kind, value FROM blocklist")],
            "settings": app.settings.all()}
    with open(a.file, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
    print(f"Сохранено в {a.file}")


def cmd_import(a) -> None:
    import yaml

    from .engine.watch import Watch
    app = _app(no_telegram=True)
    with open(a.file, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    n = 0
    for d in data.get("watches", []):
        app.db.save_watch(Watch.from_dict(d))
        n += 1
    for b in data.get("blocklist", []):
        app.db.block(b["kind"], b["value"])
    if a.settings:
        for k, v in (data.get("settings") or {}).items():
            app.settings.set(k, v)
    print(f"Импортировано наблюдений: {n}")


def cmd_export_data(a) -> None:
    from .dataset import export_zip
    app = _app(no_telegram=True)
    with open(a.file, "wb") as f:
        f.write(export_zip(app.db, a.days))
    print(f"Данные для анализа: {a.file} (CSV + DATA.md с описанием столбцов)")


def cmd_analytics(a) -> None:
    import re
    from .engine.analytics import summary_text
    app = _app(no_telegram=True)
    segs, summary, _ = app.analytics(a.days)
    print(re.sub(r"</?b>", "", summary_text(summary, segs, limit=12)))


def cmd_research(a) -> None:
    from .engine.research import (
        add_all,
        add_many,
        parse_brands,
        snapshot_brand,
        starter_brands,
        stop_research,
    )
    app = _app(no_telegram=True)
    db = app.db
    if a.action == "snapshot":
        brand = " ".join(a.brands) or "Carhartt"

        async def go_snap():
            try:
                return await snapshot_brand(db, app.settings, app.client, brand, 20,
                                            progress=lambda p, n: print(f"  страница {p}: сохранено {n}"))
            finally:
                await app.client.close()
        r = asyncio.run(go_snap())
        print(f"{brand}: просмотрено {r['seen']}, сохранено {r['stored']}.")
        return
    if a.action == "all":
        async def go_all():
            try:
                return await add_all(db, app.settings, app.client)
            finally:
                await app.client.close()
        res = asyncio.run(go_all())
        print(f"Бренды в сборе: добавлено {sum(1 for _, c in res if c)}, уже были {sum(1 for _, c in res if not c)}.")
        print("Работающий бот подхватит их в ближайшие минуты.")
        return
    if a.action in ("start", "add"):
        brands = parse_brands(" ".join(a.brands)) or (starter_brands(app.settings)
                                                     if a.action == "start" else [])
        if not brands:
            print("Какой бренд? Например: vinted-radar research add \"Carhartt, Levi's\"")
            return

        async def go():
            try:
                return await add_many(db, app.settings, app.client, brands)
            finally:
                await app.client.close()
        for w, created in asyncio.run(go()):
            how = "по id бренда" if w.brand_ids else "по названию"
            print(f"{'＋' if created else '='} {w.name}: " +
                  (f"поиск {how}, раз в {w.interval_min:g} мин" if created else "уже собираю"))
        print("Работающий бот подхватит их в ближайшие минуты.")
    elif a.action == "stop":
        stopped = stop_research(db, " ".join(a.brands) or None)
        print("Остановил: " + (", ".join(w.name for w in stopped) or "ничего"))
    else:
        st = app.research.status()
        for w in st["watches"]:
            cov = st["coverage"].get(w.id)
            print(f"{w.name}: раз в {w.interval_min:g} мин"
                  + (f", в базе ≈ {100 * cov:.0f} % новых" if cov is not None and cov < 0.9 else ""))
        if not st["watches"]:
            print("Сбор не включён. vinted-radar research start — набор: "
                  + ", ".join(starter_brands(app.settings)))
        print(f"Выборка: {st['total']} вещей, продано {st['by'].get('sold', 0)}, за {st['days']:.0f} дн.")


def cmd_backup(a) -> None:
    app = _app(no_telegram=True)
    path = app.db.backup(os.path.join(app.env.data_dir, "backups"), keep=a.keep)
    print(f"Копия: {path}")


def cmd_password(a) -> None:
    import getpass

    from .web.auth import hash_password
    app = _app(no_telegram=True)
    pw = a.password or getpass.getpass("Новый пароль веб-интерфейса: ")
    app.db.set_setting("web_password_hash", hash_password(pw) if pw else "")
    print("Пароль сохранён." if pw else "Пароль снят (вход без пароля).")


def cmd_info(a) -> None:
    app = _app(no_telegram=True)
    print("Код привязки Telegram: /start " + app.db.secret("pairing_code", 4))
    print("Токен API (для расширения Chrome): " + app.db.secret("api_token", 24))
    print("База данных: " + app.env.db_path)


def cmd_settings(a) -> None:
    app = _app(no_telegram=True)
    if a.key and a.value is not None:
        app.settings.set(a.key, a.value)
    for k, v in app.settings.all().items():
        if not a.key or a.key == k:
            print(f"{k} = {v}")


def main(argv=None) -> None:
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except AttributeError:
            pass
    p = argparse.ArgumentParser(prog="vinted-radar", description="Личный бот для Vinted")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("run", help="запустить бота (опрос + Telegram + веб)")
    s.add_argument("--no-web", action="store_true")
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("once", help="один проход по наблюдениям")
    s.add_argument("--dry-run", action="store_true", help="ничего не сохранять и не отправлять")
    s.add_argument("--watch", type=int)
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("-v", "--verbose", action="store_true", help="показать отсеянные")
    s.set_defaults(fn=cmd_once)

    s = sub.add_parser("diagnose", help="проверить доступ к Vinted")
    s.add_argument("query", nargs="?", default="carhartt")
    s.set_defaults(fn=cmd_diagnose)

    s = sub.add_parser("doctor", help="самопроверка установки: Telegram, Vinted, модель, диск, обновления")
    s.add_argument("--no-vinted", action="store_true", help="не делать запрос к Vinted")
    s.set_defaults(fn=cmd_doctor)

    s = sub.add_parser("capture", help="сохранить образцы ответов Vinted (fixtures.zip)")
    s.set_defaults(fn=cmd_capture)

    s = sub.add_parser("watch", help="наблюдения: list | add | rm | pause | resume")
    s.add_argument("action", choices=["list", "add", "rm", "pause", "resume"])
    s.add_argument("args", nargs="*")
    s.add_argument("--brand")
    s.add_argument("--max", type=float)
    s.add_argument("--size")
    s.add_argument("--name")
    s.add_argument("--interval", type=float)
    s.set_defaults(fn=cmd_watch)

    s = sub.add_parser("export", help="выгрузить настройки в YAML")
    s.add_argument("file", nargs="?", default="radar-config.yaml")
    s.set_defaults(fn=cmd_export)
    s = sub.add_parser("import", help="загрузить наблюдения из YAML")
    s.add_argument("file")
    s.add_argument("--settings", action="store_true", help="загрузить и настройки")
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("export-data", help="собранные данные для анализа: zip с CSV")
    s.add_argument("file", nargs="?", default="vinted-radar-data.zip")
    s.add_argument("--days", type=int, default=365)
    s.set_defaults(fn=cmd_export_data)
    s = sub.add_parser("research", help="📊 сбор данных: start (набор) | add Бренд, … | stop [Бренд] | list")
    s.add_argument("action", choices=["start", "add", "all", "snapshot", "stop", "list"])
    s.add_argument("brands", nargs="*")
    s.set_defaults(fn=cmd_research)
    s = sub.add_parser("analytics", help="📊 вывод: стоит ли перепродавать")
    s.add_argument("--days", type=int, default=90)
    s.set_defaults(fn=cmd_analytics)

    s = sub.add_parser("backup", help="резервная копия базы")
    s.add_argument("--keep", type=int, default=14)
    s.set_defaults(fn=cmd_backup)

    s = sub.add_parser("password", help="пароль веб-интерфейса")
    s.add_argument("password", nargs="?")
    s.set_defaults(fn=cmd_password)

    s = sub.add_parser("info", help="код привязки Telegram и токен API")
    s.set_defaults(fn=cmd_info)

    s = sub.add_parser("settings", help="показать/изменить настройку")
    s.add_argument("key", nargs="?")
    s.add_argument("value", nargs="?")
    s.set_defaults(fn=cmd_settings)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
