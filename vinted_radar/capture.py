#!/usr/bin/env python3
"""Проверка нового JSON API Vinted и запись образцов ответов (fixtures).

    python -m vinted_radar capture      (или python capture.py)

Делает ~12 запросов с паузами 2-4 c. Результат:
  - вывод в консоль и capture_report.txt
  - папка fixtures/ и архив fixtures.zip (образцы ответов для разработки)
Куки и токены в файлы НЕ сохраняются.
"""
import json
import os
import random
import re
import sys
import time
import zipfile

from curl_cffi import requests

TLD = "de"
WWW = f"https://www.vinted.{TLD}"
API = f"https://api.vinted.{TLD}"
OUTDIR = "fixtures"
OUT = []
S = {}


def log(*a):
    s = " ".join(str(x) for x in a)
    print(s)
    OUT.append(s)


def pause():
    time.sleep(random.uniform(2, 4))


def save(name, text):
    os.makedirs(OUTDIR, exist_ok=True)
    with open(os.path.join(OUTDIR, name), "w", encoding="utf-8") as f:
        f.write(text)


def step(name, fn):
    log(f"\n===== {name} =====")
    try:
        fn()
    except Exception as e:
        log(f"!! ОШИБКА: {type(e).__name__}: {str(e)[:200]}")


def api_headers():
    c = S["s"].cookies
    h = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
        "Origin": WWW,
        "Referer": WWW + "/",
        "Locale": c.get("anonymous-iso-locale") or "de-DE",
        "Platform": "web",
        "X-Next-App": "marketplace-web",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-site",
    }
    if c.get("anon_id"):
        h["X-Anon-Id"] = c.get("anon_id")
    return h


def cookie_header():
    return "; ".join(f"{k}={v}" for k, v in S["s"].cookies.items())


def get_api(url, params=None):
    """Запрос к api.vinted.de: куки передаём явно (они могут быть на домене www)."""
    h = api_headers()
    h["Cookie"] = cookie_header()
    return requests.get(url, params=params, headers=h, impersonate="chrome", timeout=30)


def describe_json(r, fname):
    log("HTTP", r.status_code, "| размер", len(r.text))
    save(fname, r.text)
    try:
        data = r.json()
    except Exception:
        log("не JSON, начало:", r.text[:200].replace("\n", " "))
        return None
    if isinstance(data, dict):
        log("ключи верхнего уровня:", list(data.keys())[:15])
    return data


# ------------------------------------------------------------------ шаги
def s1_home():
    S["s"] = requests.Session(impersonate="chrome")
    r = S["s"].get(WWW, timeout=30)
    log("главная: HTTP", r.status_code)
    log("куки:", list(S["s"].cookies.keys()))
    log("locale-кука:", S["s"].cookies.get("anonymous-iso-locale"),
        "| anon_id есть:", bool(S["s"].cookies.get("anon_id")))


def s2_svc_search():
    pause()
    r = get_api(f"{API}/svc-catalogue/items",
                {"search_text": "nike", "order": "newest_first", "per_page": "96"})
    data = describe_json(r, "svc_catalogue_nike.json")
    items = (data or {}).get("items") or []
    log("объявлений:", len(items))
    if not items:
        return
    S["svc_items"] = items
    it = items[0]
    log("поля первого объявления:", sorted(it.keys()))
    for k in ("id", "title", "brand_title", "size_title", "status", "favourite_count",
              "view_count", "promoted", "is_promoted", "url"):
        log(f"  {k}:", json.dumps(it.get(k), ensure_ascii=False)[:120])
    log("  price:", json.dumps(it.get("price"), ensure_ascii=False))
    log("  total_item_price:", json.dumps(it.get("total_item_price"), ensure_ascii=False))
    user = it.get("user") or {}
    log("  user:", json.dumps({k: user.get(k) for k in
                               ("id", "login", "feedback_reputation", "feedback_count",
                                "business")}, ensure_ascii=False))
    photo = it.get("photo") or {}
    log("  photo.url:", (photo.get("full_size_url") or photo.get("url") or "")[:100])
    log("  photo.high_resolution:", json.dumps(photo.get("high_resolution"))[:150])
    ids = [i.get("id") for i in items if isinstance(i.get("id"), int)]
    desc = sum(1 for a, b in zip(ids, ids[1:]) if a >= b)
    log(f"  порядок: {desc}/{max(len(ids) - 1, 0)} пар по убыванию id")
    fav = [i.get("favourite_count") for i in items]
    log("  лайки (первые 20):", fav[:20])
    log("  promoted:", sum(1 for i in items if i.get("promoted") or i.get("is_promoted")))


def s3_svc_brand():
    pause()
    r = get_api(f"{API}/svc-catalogue/items",
                {"attribute_ids[brand]": "53", "order": "newest_first", "per_page": "96",
                 "price_to": "30"})
    data = describe_json(r, "svc_catalogue_brand53_price30.json")
    items = (data or {}).get("items") or []
    brands = {}
    for i in items:
        brands[i.get("brand_title")] = brands.get(i.get("brand_title"), 0) + 1
    log("объявлений:", len(items), "| бренды:", dict(sorted(brands.items(), key=lambda x: -x[1])[:5]))
    prices = []
    for i in items:
        p = i.get("price")
        p = p.get("amount") if isinstance(p, dict) else p
        try:
            prices.append(float(str(p).replace(",", ".")))
        except Exception:
            pass
    log("макс. цена:", max(prices) if prices else None, "(ожидаем ≤ 30)")


def s4_html_catalog():
    pause()
    r = S["s"].get(f"{WWW}/catalog", params={"search_text": "carhartt", "order": "newest_first"},
                   timeout=30)
    log("HTML каталог carhartt: HTTP", r.status_code, "| размер", len(r.text))
    save("html_catalog_carhartt.html", r.text)
    t = r.text.replace('\\"', '"')
    log("карточек:", len(set(re.findall(r'data-testid="product-item-id-(\d+)"', r.text))))
    log("catalogTree в HTML:", "catalogTree" in t, "| csrf в HTML:", "csrf" in t.lower())
    m = re.search(r'"productItem":\{', t)
    if m:
        log("пример productItem:", t[m.start(): m.start() + 900].replace("\n", " "))


def s5_item_page():
    pause()
    items = S.get("svc_items") or []
    url = None
    if items:
        u = items[0].get("url") or items[0].get("path") or ""
        url = u if u.startswith("http") else WWW + u
    if not url:
        return log("нет ссылки на вещь")
    r = S["s"].get(url, timeout=30)
    log("страница вещи: HTTP", r.status_code, "| размер", len(r.text))
    save("html_item.html", r.text)
    t = r.text.replace('\\"', '"')
    for pat in (r'"favourite_count":\d+', r'"view_count":\d+', r'"is_closed":\w+',
                r'"is_reserved":\w+', r'"(?:created_at_ts|created_at|updated_at_ts)":"?[^,}]{0,30}',
                r'/member/(\d+)', r'"description":"[^"]{0,80}'):
        m = re.search(pat, t)
        log("  ", pat[:30], "->", m.group(0)[:120] if m else "нет")
    m = re.search(r"/member/(\d+)", t)
    if m:
        S["user_id"] = m.group(1)


def s6_brands():
    pause()
    h = api_headers()
    h.pop("X-Anon-Id", None)
    h.pop("Locale", None)
    r = S["s"].get(f"{WWW}/api/v2/brands", params={"keyword": "carhartt"}, headers=h, timeout=30)
    data = describe_json(r, "api_brands_carhartt.json")
    brands = (data or {}).get("brands") or []
    log("бренды:", [(b.get("id"), b.get("title"), b.get("item_count")) for b in brands[:8]])


def s7_facets():
    pause()
    r = get_api(f"{API}/svc-filters/filters/facets", {"filter_code": "status"})
    data = describe_json(r, "svc_filters_status.json")
    opts = (data or {}).get("options") or []
    log("состояния:", [(o.get("id"), o.get("title")) for o in opts[:10]])


def s8_user():
    pause()
    uid = S.get("user_id")
    items = S.get("svc_items") or []
    if not uid and items:
        uid = (items[0].get("user") or {}).get("id")
    if not uid:
        return log("нет id продавца")
    h = api_headers()
    r = S["s"].get(f"{WWW}/api/v2/users/{uid}", params={"localize": "false"}, headers=h, timeout=30)
    data = describe_json(r, "api_user.json")
    u = (data or {}).get("user") or {}
    log("продавец:", {k: u.get(k) for k in ("id", "login", "country_iso_code",
                                            "feedback_reputation", "feedback_count", "business",
                                            "item_count")})
    pause()
    r = S["s"].get(f"{WWW}/api/v2/wardrobe/{uid}/items",
                   params={"page": 1, "per_page": 20, "order": "newest_first"},
                   headers=h, timeout=30)
    data = describe_json(r, "api_wardrobe.json")
    log("вещей в гардеробе (стр.1):", len((data or {}).get("items") or []))


def s9_html_brand_filter():
    pause()
    r = S["s"].get(f"{WWW}/catalog", params={"brand_ids[]": "53", "size_ids[]": "208",
                                             "status_ids[]": "2", "order": "newest_first"},
                   timeout=30)
    log("HTML brand=53,size=208,status=2: HTTP", r.status_code)
    labels = re.findall(r'title="([^"]*, brand: [^"]*)"', r.text)
    log("карточек:", len(labels))
    for l in labels[:4]:
        log("  ", l[:140])


def main() -> None:
    for name, fn in (("1. Главная и куки", s1_home),
                     ("2. svc-catalogue: поиск nike", s2_svc_search),
                     ("3. svc-catalogue: бренд 53, цена ≤ 30", s3_svc_brand),
                     ("4. HTML каталог (образец)", s4_html_catalog),
                     ("5. Страница вещи", s5_item_page),
                     ("6. Поиск брендов /api/v2/brands", s6_brands),
                     ("7. svc-filters: состояния", s7_facets),
                     ("8. Продавец и гардероб", s8_user),
                     ("9. HTML фильтры размер/состояние", s9_html_brand_filter)):
        step(name, fn)

    with open("capture_report.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(OUT))
    if os.path.isdir(OUTDIR):
        with zipfile.ZipFile("fixtures.zip", "w", zipfile.ZIP_DEFLATED) as z:
            for fn in sorted(os.listdir(OUTDIR)):
                z.write(os.path.join(OUTDIR, fn), arcname=f"fixtures/{fn}")
            z.write("capture_report.txt", arcname="fixtures/capture_report.txt")
        log(f"\nАрхив fixtures.zip: {os.path.getsize('fixtures.zip') // 1024} КБ")
    log("Готово. Пришлите вывод, а fixtures.zip загрузите в репозиторий (см. инструкцию).")


if __name__ == "__main__":
    main()
