#!/usr/bin/env python3
"""Минимальная проверка: пускает ли Vinted наши запросы и что отдаёт.

Берёт обычную страницу поиска /catalog (внутреннего API на vinted.de нет)
и разбирает карточки объявлений из HTML.

    python check_access.py                      # поиск "nike", vinted.de
    python check_access.py "carhartt jacket" --max-price 60
"""
import argparse
import html
import re
import sys

from curl_cffi import requests

CARD_RE = re.compile(r'data-testid="product-item-id-(\d+)"')
PRICE_TAIL_RE = re.compile(r", ([\d.,]+)\s*(\S+), ([\d.,]+)\s*\S+$")


def parse_label(label):
    """'Title, brand: Nike, condition: Good, size: M, 7.00 €, 8.05 €' -> dict"""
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
    """Список объявлений из HTML страницы каталога."""
    marks = list(CARD_RE.finditer(page))
    items = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(page)
        card = page[m.start():end]
        link = re.search(r'href="(/items/\d+-[^"?]+)', card)
        label = re.search(r'title="([^"]+)"', card) or re.search(r'alt="([^"]+)"', card)
        img = re.search(r'<img[^>]+src="(https://[^"]+)"', card)
        if not (link and label):
            continue
        item = parse_label(html.unescape(label.group(1)))
        item.update(id=m.group(1), url="https://www.vinted.de" + link.group(1),
                    photo=img.group(1) if img else None)
        items.append(item)
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("query", nargs="?", default="nike")
    ap.add_argument("--domain", default="vinted.de")
    ap.add_argument("--max-price", type=float)
    ap.add_argument("--limit", type=int, default=10)
    args = ap.parse_args()

    base = f"https://www.{args.domain}"
    s = requests.Session(impersonate="chrome")

    print(f"1) Открываю {base} (получаю куки)...")
    r = s.get(base, timeout=30)
    print(f"   статус: {r.status_code}")
    if r.status_code != 200:
        print("   !! Главная не открылась - вероятно, блок по IP/защита.")
        sys.exit(1)

    params = {"search_text": args.query, "order": "newest_first"}
    if args.max_price:
        params["price_to"] = args.max_price
    print(f"2) Страница поиска: {params}")
    r = s.get(f"{base}/catalog", params=params, timeout=30)
    print(f"   статус: {r.status_code}, размер: {len(r.text)}")
    if r.status_code != 200:
        print("   !! " + r.text[:300].replace("\n", " "))
        sys.exit(1)

    items = parse_cards(r.text)
    print(f"   объявлений разобрано: {len(items)}\n")
    for it in items[: args.limit]:
        print(f"- {it['title']}")
        print(f"  бренд: {it['brand']} | размер: {it['size']} | состояние: "
              f"{it['condition']} | цена: {it['price']} {it['currency']} "
              f"(с защитой: {it['total']})")
        print(f"  {it['url']}")
    print("\nOK: доступ и разбор работают." if items else
          "\nНичего не разобрано - пришлите мне вывод.")


if __name__ == "__main__":
    main()
