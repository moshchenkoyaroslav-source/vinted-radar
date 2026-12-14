#!/usr/bin/env python3
"""Полная диагностика Vinted за один запуск. Итог пишется в report.txt.

    python diagnose.py

Необязательно (проверка отправки в Telegram):
    $env:TELEGRAM_TOKEN="..."; $env:TELEGRAM_CHAT_ID="..."
"""
import html
import os
import platform
import random
import re
import sys
import time
from collections import Counter

import curl_cffi
from curl_cffi import requests

BASE = "https://www.vinted.de"
OUT = []
S = {}

CARD_RE = re.compile(r'data-testid="product-item-id-(\d+)"')
PRICE_TAIL_RE = re.compile(r", ([\d.,]+)\s*(\S+), ([\d.,]+)\s*\S+$")


def log(*a):
    s = " ".join(str(x) for x in a)
    print(s)
    OUT.append(s)


def pause():
    time.sleep(random.uniform(2, 4))


def ctx(text, pos, before=120, after=260):
    return text[max(0, pos - before): pos + after].replace("\n", " ")


def num(x):
    try:
        return float(str(x).replace(",", "."))
    except Exception:
        return None


def parse_label(label):
    out = {"title": label, "brand": None, "condition": None, "size": None,
           "price": None, "total": None, "currency": None}
    m = PRICE_TAIL_RE.search(label)
    if m:
        out["price"], out["currency"], out["total"] = m.group(1), m.group(2), m.group(3)
        label = label[: m.start()]
    for key, marker in (("size", ", size: "), ("condition", ", condition: "),
                        ("brand", ", brand: ")):
        if marker in label:
            label, _, val = label.rpartition(marker)
            out[key] = val
    out["title"] = label
    return out


def parse_cards(page):
    marks = list(CARD_RE.finditer(page))
    items = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(page)
        card = page[m.start():end]
        link = re.search(r'href="(/items/\d+-[^"?]+)', card)
        label = re.search(r'title="([^"]+)"', card) or re.search(r'alt="([^"]+)"', card)
        if not (link and label):
            continue
        item = parse_label(html.unescape(label.group(1)))
        item.update(id=m.group(1), url=BASE + link.group(1))
        items.append(item)
    return items


def step(name, fn):
    log(f"\n===== {name} =====")
    try:
        fn()
    except Exception as e:
        log(f"!! ОШИБКА: {type(e).__name__}: {str(e)[:200]}")


def catalog(params):
    r = S["s"].get(f"{BASE}/catalog", params=params, timeout=30)
    return r, (parse_cards(r.text) if r.status_code == 200 else [])


# ---------------------------------------------------------------- шаги
def s0_env():
    log("python:", sys.version.split()[0], "| curl_cffi:", curl_cffi.__version__,
        "|", platform.platform())


def s1_telegram():
    r = requests.get("https://api.telegram.org", timeout=15)
    log("api.telegram.org доступен, HTTP", r.status_code,
        "(любой код = сеть пропускает)")
    tok, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if tok and chat:
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                          data={"chat_id": chat, "text": "vinted-radar: тест отправки"},
                          timeout=15)
        log("тестовое сообщение:", r.status_code, r.text[:120])
    else:
        log("TELEGRAM_TOKEN/CHAT_ID не заданы - отправку пропускаю")


def s2_home():
    S["s"] = requests.Session(impersonate="chrome")
    r = S["s"].get(BASE, timeout=30)
    log("главная: HTTP", r.status_code, "| куки:", list(S["s"].cookies.keys()))


def s3_catalog():
    r, items = catalog({"search_text": "nike", "order": "newest_first"})
    log("каталог nike: HTTP", r.status_code, "| размер", len(r.text),
        "| карточек разобрано:", len(items))
    S["raw"], S["txt"], S["items"] = r.text, r.text.replace('\\"', '"'), items
    if not items:
        return
    for k in ("brand", "size", "condition", "price"):
        log(f"  поле {k}: заполнено у {sum(1 for i in items if i[k])}/{len(items)}")
    ids = [int(i["id"]) for i in items]
    desc = sum(1 for a, b in zip(ids, ids[1:]) if a >= b)
    log(f"  порядок newest_first: {desc}/{len(ids) - 1} пар по убыванию id")
    for i in items[:3]:
        log("  *", i["title"], "|", i["brand"], "|", i["size"], "|", i["condition"],
            "|", i["price"], i["currency"], "|", i["url"])


def s4_price():
    pause()
    r, items = catalog({"search_text": "nike", "order": "newest_first", "price_to": 10})
    prices = [num(i["price"]) for i in items if num(i["price"]) is not None]
    log("price_to=10: HTTP", r.status_code, "| карточек", len(items),
        "| макс. цена:", max(prices) if prices else None,
        "| фильтр работает:", bool(prices) and max(prices) <= 10)


def s5_page2():
    pause()
    r, items = catalog({"search_text": "nike", "order": "newest_first", "page": 2})
    a = {i["id"] for i in S.get("items", [])}
    b = {i["id"] for i in items}
    log("page=2: HTTP", r.status_code, "| карточек", len(items),
        "| пересечение со стр.1:", len(a & b))


def s6_brand():
    pause()
    r, items = catalog({"brand_ids[]": "53", "order": "newest_first"})
    c = Counter(i["brand"] for i in items)
    log("brand_ids[]=53 (Nike?): HTTP", r.status_code, "| карточек", len(items),
        "| бренды:", dict(c.most_common(5)))
    t = S.get("txt", "")
    found = sorted(set(re.findall(r"brand_ids(?:\[\]|%5B%5D)=(\d+)", t)))
    log("brand_ids, найденные в HTML nike-страницы:", found[:15])
    p = t.find('"brand":')
    if p >= 0:
        log("пример JSON бренда:", ctx(t, p, 40, 300))


def s7_likes():
    t, items = S.get("txt", ""), S.get("items", [])
    log("вхождений favouriteCount в странице:", t.count("favouriteCount"))
    for m in list(re.finditer("favouriteCount", t))[:3]:
        log("  ...", ctx(t, m.start(), 160, 120))
    ok = []
    for it in items:
        for m in re.finditer(r'"id":%s\b' % it["id"], t):
            f = re.search(r'"favouriteCount":(\d+)', t[m.start(): m.start() + 3000])
            if f:
                ok.append((it["id"], int(f.group(1))))
                break
    log(f"лайки сопоставлены с объявлением: {len(ok)}/{len(items)}", ok[:6])
    if items:
        raw = S["raw"]
        p = raw.find(f'data-testid="product-item-id-{items[0]["id"]}"')
        q = raw.find("Add to fav", p)
        log("кнопка лайка в карточке (HTML):", ctx(raw, q, 60, 500) if q >= 0 else "не найдена")


def s8_item():
    pause()
    items = S.get("items", [])
    if not items:
        return log("нет объявлений для проверки")
    r = S["s"].get(items[0]["url"], timeout=30)
    log("страница объявления: HTTP", r.status_code, "| размер", len(r.text))
    t = r.text.replace('\\"', '"')
    keys = sorted(set(re.findall(
        r'"(\w*(?:view|favour|creat|updat|upload|bump|promot)\w*)"\s*:', t, re.I)))
    log("ключи (просмотры/лайки/даты):", keys[:25])
    for pat in (r'"favouriteCount":\d+', r'"(?:viewCount|view_count)":\d+',
                r'"(?:createdAt|created_at|uploadedAt|updated_at)":"?[^,}]{0,40}'):
        m = re.search(pat, t)
        log("  ", pat[:28], "->", m.group(0) if m else "нет")


def s9_stability():
    for q in ("adidas", "carhartt", "stone island"):
        pause()
        t0 = time.time()
        r, items = catalog({"search_text": q, "order": "newest_first"})
        log(f"'{q}': HTTP {r.status_code}, карточек {len(items)}, {time.time() - t0:.1f} c")


for name, fn in (("0. Окружение", s0_env), ("1. Telegram", s1_telegram),
                 ("2. Главная и куки", s2_home), ("3. Поиск и разбор карточек", s3_catalog),
                 ("4. Фильтр по цене", s4_price), ("5. Вторая страница", s5_page2),
                 ("6. Фильтр по бренду", s6_brand), ("7. Лайки", s7_likes),
                 ("8. Страница объявления", s8_item), ("9. Стабильность", s9_stability)):
    step(name, fn)

with open("report.txt", "w", encoding="utf-8") as f:
    f.write("\n".join(OUT))
log("\nГотово. Отчёт сохранён в report.txt - пришлите его содержимое.")
