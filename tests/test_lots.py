"""Лоты: число вещей из заголовка, цена за штуку, «только выгодные» пропускает выгодный лот."""
import json

import pytest

from vinted_radar.engine.lots import lot_count
from vinted_radar.notify.formatter import item_caption

from .test_poller import mk, run, setup


@pytest.mark.parametrize("title,n", [
    ("Carhartt Paket 3 Stück", 3), ("Lot de 4 t-shirts Nike", 4), ("2x Carhartt T-Shirt L", 2),
    ("Nike 3er Set Socken", 3), ("T-shirt Nike x2", 2), ("Bundle of 5 Ralph Lauren polos", 5),
    ("2 Paar Nike Socken", 2), ("Set aus 2 Hoodies", 2), ("lotto 3 maglie", 3),
    ("Tommy Hilfiger 2 x Polo", 2), ("Kleidung 15 Teile Paket", 15),
])
def test_lot_titles(title, n):
    assert lot_count(title) == n


@pytest.mark.parametrize("title", [
    "2x getragen Carhartt Jacke", "The North Face 3 in 1 Jacke", "Anzug 3-teilig Hugo Boss",
    "Nike Air Max 90", "Levi's 501 W32", "Pullover 3XL", "Jacke Gr. 2", "Mantel 1x getragen",
    "Konvolut 30 Teile", "", None,
])
def test_not_lots(title):
    assert lot_count(title) is None


def test_only_deals_accepts_cheap_lot(db):
    s, client, sender, notifier, poller, w = setup(db, only_deals=True)
    s.set("median_min_count", 5)
    client.pages[1] = [mk(i, price=50.0) for i in range(100, 110)]
    run(poller.run_watch(db.watch(w.id)))                  # тихий первый проход: медиана ≈ 52
    lot = mk(300, title="Carhartt T-Shirt Paket 3 Stück", price=60.0)       # 62/3 ≈ 21 за вещь
    single = mk(301, title="Carhartt T-Shirt", price=60.0)                  # дороже рынка
    client.pages[1] = [lot, single] + client.pages[1]
    res = run(poller.run_watch(db.watch(w.id)))
    assert [m.item.id for m in res.matched] == [300]
    sc = res.matched[0].score
    assert sc.lot_n == 3 and sc.lot_unit == pytest.approx(62 / 3, abs=0.01)
    assert sc.lot_pct > 50 and sc.tier is None            # уровень «выгодно» за весь лот не ставим
    assert "lot" in json.loads(db.q1("SELECT flags FROM watch_items WHERE item_id=300")[0])
    cap = item_caption(lot, score={"median": sc.median, "lot_n": 3, "lot_unit": sc.lot_unit,
                                   "lot_pct": sc.lot_pct})
    assert "📦 Лот: 3 шт." in cap and "за вещь" in cap
