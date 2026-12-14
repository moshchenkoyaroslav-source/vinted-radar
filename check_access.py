#!/usr/bin/env python3
"""Минимальная проверка: пускает ли Vinted наши запросы и что отдаёт.

Использование:
    python check_access.py                      # поиск "nike", vinted.de
    python check_access.py "carhartt jacket"    # свой запрос
    python check_access.py "stone island" --domain vinted.de --max-price 80
"""
import argparse
import sys

from curl_cffi import requests


def price_of(item):
    p = item.get("price")
    if isinstance(p, dict):  # новый формат: {"amount": "12.0", "currency_code": "EUR"}
        return f"{p.get('amount')} {p.get('currency_code', '')}".strip()
    return f"{p} {item.get('currency', '')}".strip()  # старый формат: строка


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("query", nargs="?", default="nike")
    ap.add_argument("--domain", default="vinted.de")
    ap.add_argument("--max-price", type=float)
    ap.add_argument("--limit", type=int, default=10)
    args = ap.parse_args()

    base = f"https://www.{args.domain}"
    # impersonate="chrome" — TLS-отпечаток настоящего Chrome, иначе защита режет сразу
    s = requests.Session(impersonate="chrome")

    print(f"1) Открываю {base} (получаю куки)...")
    r = s.get(base, timeout=30)
    print(f"   статус: {r.status_code}, куки: {list(s.cookies.keys())}")
    if r.status_code != 200:
        print("   !! Главная страница не открылась — вероятно, блок по IP/защита.")
        sys.exit(1)

    params = {
        "search_text": args.query,
        "order": "newest_first",
        "per_page": 20,
    }
    if args.max_price:
        params["price_to"] = args.max_price

    print(f"2) Запрашиваю каталог: {params}")
    r = s.get(f"{base}/api/v2/catalog/items", params=params, timeout=30,
              headers={"Accept": "application/json, text/plain, */*"})
    print(f"   статус: {r.status_code}")
    if r.status_code != 200:
        print("   !! Каталог не отдался. Начало ответа:")
        print("   " + r.text[:300].replace("\n", " "))
        sys.exit(1)

    try:
        items = r.json().get("items", [])
    except Exception:
        print("   !! Ответ не JSON (скорее всего страница-капча). Начало:")
        print("   " + r.text[:300].replace("\n", " "))
        sys.exit(1)

    print(f"   объявлений получено: {len(items)}\n")
    for it in items[: args.limit]:
        print(f"- {it.get('title')}")
        print(f"  бренд: {it.get('brand_title')} | размер: {it.get('size_title')} "
              f"| состояние: {it.get('status')} | цена: {price_of(it)} "
              f"| ♥ {it.get('favourite_count')}")
        print(f"  {it.get('url')}")
    print("\nOK: доступ работает." if items else "\nОтвет пустой — пришлите мне вывод.")


if __name__ == "__main__":
    main()
