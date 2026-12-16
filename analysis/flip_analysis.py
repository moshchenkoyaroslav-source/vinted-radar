# %% [markdown]
# # Стоит ли перепродавать: анализ данных vinted-radar
#
# Открывается в VS Code или PyCharm как ноутбук (ячейки `# %%`) или просто запускается:
# `python analysis/flip_analysis.py vinted-radar-data.zip`.
# Данные: кнопка «⬇️ Данные (zip)» на странице «Аналитика» или
# `python -m vinted_radar export-data`. Что значат столбцы — в DATA.md внутри архива.

# %%
import sys
import zipfile
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ZIP = Path(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].endswith(".zip") else \
    max(Path(".").glob("vinted-radar-data*.zip"), default=None, key=lambda p: p.stat().st_mtime)
if ZIP is None:
    raise SystemExit("Положите рядом vinted-radar-data*.zip или передайте путь к нему.")

# Ваши цифры — как на странице «Аналитика»
DEAL_PCT = 20          # покупать на столько % ниже медианы объявлений
SHIPPING_IN = 4.5      # доставка к вам, €
PACKAGING = 0.5        # упаковка, €
HAGGLE_PCT = 5         # уступаете при продаже, %
FLIP_MINUTES = 40      # ваше время на одну вещь
COLORS = ["#257de0", "#f47230", "#00b894"]     # не больше трёх линий на графике
pd.set_option("display.width", 160)
pd.set_option("display.max_columns", 20)

with zipfile.ZipFile(ZIP) as z:
    t = {n[:-4]: pd.read_csv(z.open(n)) for n in z.namelist() if n.endswith(".csv")}
items, sample, checks = t["items"], t["sample"], t["sample_checks"]
watches, watch_items = t["watches"], t["watch_items"]
print({k: len(v) for k, v in t.items()})

# %% [markdown]
# ## 1. Выборка: сколько продано, удалено, висит

# %%
DAY = 86400
s = sample.merge(items[["id", "title", "brand", "catalog_id", "size", "condition_id"]],
                 left_on="item_id", right_on="id", how="left")
s["listed_at"] = s["listed_at"].fillna(s["enrolled_at"])
alive_at = s["last_active"].fillna(s["listed_at"])
sold_at = (alive_at + s["ended_at"].fillna(s["last_check"])) / 2
s["event"] = (s["outcome"] == "sold").astype(int)
s["days"] = np.where(s["event"] == 1, sold_at - s["listed_at"],
                     np.where(s["outcome"] == "deleted", alive_at - s["listed_at"],
                              s["last_check"].fillna(alive_at) - s["listed_at"])) / DAY
s["days"] = s["days"].clip(lower=0)
research = s[s["source"] == "research"].copy()
print(pd.crosstab(research["brand"], research["outcome"], margins=True))


# %% [markdown]
# ## 2. Как быстро продаётся (Каплан–Мейер)
#
# Доля проданных к N-му дню. Вещи, которые ещё висят, не выбрасываются: они учитываются как
# «не продано по крайней мере столько-то дней».

# %%
def kaplan_meier(days, event):
    df = pd.DataFrame({"t": days, "e": event}).sort_values("t")
    out, s_, n = [], 1.0, len(df)
    for t_, g in df.groupby("t"):
        d = g["e"].sum()
        if d:
            s_ *= 1 - d / n
            out.append((t_, 1 - s_))
        n -= len(g)
    return pd.DataFrame(out, columns=["day", "sold_share"])


top = research["brand"].value_counts().head(3).index
fig, ax = plt.subplots(figsize=(9, 4.5))
for color, brand in zip(COLORS, top):
    g = research[research["brand"] == brand]
    km = kaplan_meier(g["days"], g["event"])
    xs = np.r_[0, km["day"], min(g["days"].max(), 30)]
    ys = np.r_[0, km["sold_share"], km["sold_share"].iloc[-1] if len(km) else 0] * 100
    ax.step(xs, ys, where="post", lw=2, color=color, label=f"{brand} (n={len(g)})")
ax.set(xlim=(0, 30), ylim=(0, 100), xlabel="дней после выкладки", ylabel="продано, %")
ax.grid(color="#e7e7e7", lw=1)
ax.spines[["top", "right"]].set_visible(False)
ax.legend(frameon=False)
plt.title("Доля проданных к N-му дню")
plt.show()

# %% [markdown]
# ## 3. Цена: за сколько выставляют и за сколько продаётся

# %%
asks = watch_items[watch_items["state"] == "seen"].merge(items, left_on="item_id", right_on="id")
asks = asks[asks["watch_id"].isin(watches.loc[watches["research"] == 1, "id"])]
# у массовых брендов в базе случайная часть новых объявлений (research_max_per_hour), а сколько
# их было на самом деле — в research_polls (est). Одно сохранённое = 1 / охват настоящих.
polls = t.get("research_polls")
cov = pd.Series(dtype=float)
if polls is not None and len(polls):
    p = polls.groupby("watch_id")[["seen", "est"]].sum()
    cov = (p["seen"] / p["est"]).clip(0.05, 1)
asks["weight"] = 1 / asks["watch_id"].map(cov).fillna(1.0)
# сбор мог идти меньше 30 дней: делим на реальный срок
span = asks.groupby("brand")["first_seen"].agg(lambda x: min(30, max(1, (x.max() - x.min()) / DAY)))
ask_by = asks.groupby("brand")["price"].agg(ask_median="median", ask_p25=lambda x: x.quantile(.25))
ask_by["listings_week"] = asks.groupby("brand")["weight"].sum() / span * 7
sold = research[research["event"] == 1]
sold_by = sold.groupby("brand").agg(sold_median=("last_price", "median"), sold_n=("item_id", "size"),
                                    days_median=("days", "median"))
sold_by["cut_before_sale_%"] = (sold.assign(c=(sold["first_price"] - sold["last_price"])
                                            / sold["first_price"] * 100).groupby("brand")["c"].median())
prices = ask_by.join(sold_by, how="outer")
print(prices.round(1))

# %% [markdown]
# ### 3б. Внутри бренда: модель или тип вещи
#
# `seg` — модель («Detroit», «501»), а если её нет в словаре — тип вещи («· куртки и пальто»).
# Прибыль обычно не у бренда целиком, а у отдельных моделей и типов.

# %%
s_seg = research.merge(items[["id", "seg"]], left_on="item_id", right_on="id", how="left")
seg_by = (s_seg[s_seg["seg"].notna()]
          .groupby(["brand", "seg"])
          .agg(n=("item_id", "size"), sold=("event", "sum"), sold_median=("last_price", "median"),
               ask=("first_price", "median")))
print(seg_by[seg_by["n"] >= 10].sort_values("sold", ascending=False).head(30).round(1))

# %% [markdown]
# ## 4. Цена решает: дешевле — быстрее?
#
# Цена выкладки относительно медианы объявлений бренда → доля проданных за 7 дней.
# Учтите: у бренда с дорогими и дешёвыми моделями «дорогие» — это часто просто другая
# модель. Для честного сравнения смотрите внутри одной модели (страница «Аналитика» так
# и делает).

# %%
research = research.join(ask_by["ask_median"], on="brand")
research["rel"] = research["first_price"] / research["ask_median"]
research["bucket"] = pd.cut(research["rel"], [0, .8, .95, 1.1, 99],
                            labels=["−20 % и дешевле", "чуть дешевле", "по рынку", "+10 % и дороже"])
seen7 = research[(research["days"] >= 7) | (research["event"] == 1)]      # видели 7 дней или продано
seen7 = seen7.assign(sold7=(seen7["event"] == 1) & (seen7["days"] <= 7))
print(seen7.groupby(["brand", "bucket"], observed=True)["sold7"].agg(["mean", "size"]).round(2))

# %% [markdown]
# ## 5. Ранний сигнал: лайки за первые сутки
#
# Если вещь за сутки собрала много лайков, продастся ли она? Это помогает решать быстро.

# %%
day1 = checks.merge(s[["item_id", "listed_at", "event", "brand"]], on="item_id")
day1 = day1[(day1["ts"] - day1["listed_at"]).between(0, 1.5 * DAY)]
likes24 = day1.sort_values("ts").groupby("item_id").last()[["favourites", "event", "brand"]]
likes24["likes_bin"] = pd.cut(likes24["favourites"], [-1, 0, 2, 5, 10, 1e9],
                              labels=["0", "1–2", "3–5", "6–10", "10+"])
print(likes24.groupby("likes_bin", observed=True)["event"].agg(sold_share="mean", n="size").round(2))

# %% [markdown]
# ## 6. Экономика одной перепродажи

# %%
e = prices.dropna(subset=["ask_median", "sold_median"]).copy()
e["buy"] = e["ask_median"] * (1 - DEAL_PCT / 100)
e["buy_total"] = e["buy"] + 0.70 + 0.05 * e["buy"] + SHIPPING_IN + PACKAGING
e["sell"] = e["sold_median"] * (1 - HAGGLE_PCT / 100)
e["profit"] = e["sell"] - e["buy_total"]
e["eur_per_hour"] = e["profit"] / (FLIP_MINUTES / 60)
deals = asks.join(e["buy"], on="brand")
e["deals_per_week"] = deals[deals["price"] <= deals["buy"]].groupby("brand")["weight"].sum() / span * 7
print(e[["buy", "buy_total", "sell", "profit", "eur_per_hour", "deals_per_week", "sold_n"]]
      .sort_values("eur_per_hour", ascending=False).round(1))

# %% [markdown]
# ## 7. Находки радара против рынка и ваши реальные сделки

# %%
finds = s[s["source"] == "matched"]
if len(finds):
    km_f, km_r = kaplan_meier(finds["days"], finds["event"]), kaplan_meier(research["days"], research["event"])
    at = lambda km, d: km.loc[km["day"] <= d, "sold_share"].max() if len(km) else 0  # noqa: E731
    print(f"Продано за 7 дней: находки {at(km_f, 7):.0%}, рынок {at(km_r, 7):.0%} (n={len(finds)})")
own = t["deals"].dropna(subset=["sold_price"])
if len(own):
    own = own.assign(profit=own["sold_price"] - own["bought_price"] - own["costs"].fillna(0),
                     days=(own["sold_at"] - own["bought_at"]) / DAY)
    print(own[["title", "bought_price", "sold_price", "profit", "days"]].round(1))
    print(f"В среднем {own['profit'].mean():.1f} € с вещи, ≈ {own['profit'].mean() / (FLIP_MINUTES / 60):.0f} €/ч")
