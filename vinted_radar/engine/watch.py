"""Наблюдение (сохранённый поиск) и сборка параметров запроса к Vinted."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields

DELIVER_MODES = ("instant", "silent", "digest", "off")
ORDERS = ("newest_first", "relevance", "price_low_to_high", "price_high_to_low")


@dataclass
class Watch:
    id: int | None = None
    name: str = ""
    query: str = ""                       # search_text
    brand_ids: list[int] = field(default_factory=list)
    brand_names: list[str] = field(default_factory=list)   # точный фильтр по полю бренда
    catalog_ids: list[int] = field(default_factory=list)
    size_ids: list[int] = field(default_factory=list)
    size_labels: list[str] = field(default_factory=list)   # «M», «L», «42»
    status_ids: list[int] = field(default_factory=list)
    color_ids: list[int] = field(default_factory=list)
    material_ids: list[int] = field(default_factory=list)
    price_from: float | None = None
    price_to: float | None = None
    max_total: float | None = None        # предел цены с защитой покупателя
    include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    interval_min: float = 5.0
    active: bool = True
    deliver: str = "instant"
    only_deals: bool = False
    min_deal_pct: float | None = None
    max_age_hours: float | None = 24.0
    seller_min_rating: float | None = None
    seller_min_reviews: int | None = None
    skip_business: bool = False
    seller_countries: list[str] = field(default_factory=list)
    skip_fakes: bool = True
    skip_damaged: bool = False
    resale_price: float | None = None
    shipping_cost: float | None = None
    track_hot: bool = True
    source_url: str = ""
    note: str = ""
    seller_id: int | None = None          # наблюдение за всеми новыми вещами продавца
    seller_login: str = ""
    order: str = "newest_first"           # relevance — для разовой проверки цены
    research: bool = False                # 📊 сбор данных: всё сохранять, не фильтровать, не слать

    # ---------------------------------------------------------------- JSON
    def to_json(self) -> str:
        d = asdict(self)
        d.pop("id", None)
        return json.dumps(d, ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: dict, wid: int | None = None) -> "Watch":
        known = {f.name for f in fields(cls)}
        w = cls(**{k: v for k, v in d.items() if k in known and k != "id"})
        w.id = wid if wid is not None else d.get("id")
        w.normalize()
        return w

    @classmethod
    def from_json(cls, s: str, wid: int | None = None) -> "Watch":
        return cls.from_dict(json.loads(s or "{}"), wid)

    def normalize(self) -> "Watch":
        def ints(v):
            out = []
            for x in v or []:
                try:
                    out.append(int(x))
                except (TypeError, ValueError):
                    pass
            return sorted(set(out))

        def strs(v):
            seen, out = set(), []
            for x in v or []:
                x = str(x).strip()
                if x and x.lower() not in seen:
                    seen.add(x.lower())
                    out.append(x)
            return out

        for name in ("brand_ids", "catalog_ids", "size_ids", "status_ids", "color_ids",
                     "material_ids"):
            setattr(self, name, ints(getattr(self, name)))
        for name in ("brand_names", "size_labels", "include", "exclude"):
            setattr(self, name, strs(getattr(self, name)))
        self.seller_countries = [c.upper() for c in strs(self.seller_countries)]
        for name in ("price_from", "price_to", "max_total", "min_deal_pct", "max_age_hours",
                     "seller_min_rating", "resale_price", "shipping_cost"):
            v = getattr(self, name)
            if v in ("", None):
                setattr(self, name, None)
            else:
                try:
                    setattr(self, name, float(str(v).replace(",", ".")))
                except ValueError:
                    setattr(self, name, None)
        try:
            self.seller_id = int(self.seller_id) if self.seller_id not in ("", None) else None
        except (TypeError, ValueError):
            self.seller_id = None
        self.seller_login = str(self.seller_login or "").strip()
        if self.seller_min_reviews in ("", None):
            self.seller_min_reviews = None
        else:
            self.seller_min_reviews = int(self.seller_min_reviews)
        try:
            self.interval_min = max(2.0, float(self.interval_min or 5))
        except (TypeError, ValueError):
            self.interval_min = 5.0
        if self.deliver not in DELIVER_MODES:
            self.deliver = "instant"
        if self.order not in ORDERS:
            self.order = "newest_first"
        self.query = (self.query or "").strip()
        self.name = (self.name or "").strip() or self.default_name()
        return self

    @classmethod
    def for_seller(cls, seller_id: int, login: str = "", interval_min: float = 30) -> "Watch":
        """Все новые вещи конкретного продавца (без фильтра по возрасту и тексту)."""
        return cls(seller_id=seller_id, seller_login=login or "", interval_min=interval_min,
                   max_age_hours=None, skip_fakes=False).normalize()

    def default_name(self) -> str:
        if self.seller_id:
            return f"👤 {self.seller_login or self.seller_id}"
        parts = []
        if self.brand_names:
            parts.append(", ".join(self.brand_names))
        if self.query and (not self.brand_names or self.query.lower() not in
                           " ".join(self.brand_names).lower()):
            parts.append(self.query)
        if self.price_to:
            parts.append(f"до {self.price_to:g} €")
        return " · ".join(parts) or "Поиск"

    def is_searchable(self) -> bool:
        return bool(self.query or self.brand_ids or self.catalog_ids or self.seller_id)

    # ---------------------------------------------------------------- запросы
    def html_params(self, page: int = 1) -> list[tuple[str, str]]:
        p: list[tuple[str, str]] = []
        if self.query:
            p.append(("search_text", self.query))
        for name, ids in (("catalog[]", self.catalog_ids), ("brand_ids[]", self.brand_ids),
                          ("size_ids[]", self.size_ids), ("status_ids[]", self.status_ids),
                          ("color_ids[]", self.color_ids), ("material_ids[]", self.material_ids)):
            p.extend((name, str(i)) for i in ids)
        if self.price_from is not None:
            p.append(("price_from", f"{self.price_from:g}"))
        if self.price_to is not None:
            p.append(("price_to", f"{self.price_to:g}"))
        if self.price_from is not None or self.price_to is not None:
            p.append(("currency", "EUR"))
        p.append(("order", self.order or "newest_first"))
        if page > 1:
            p.append(("page", str(page)))
        return p

    def api_params(self, page: int = 1) -> list[tuple[str, str]]:
        p: list[tuple[str, str]] = []
        if self.query:
            p.append(("search_text", self.query))
        for name, ids in (("catalog", self.catalog_ids), ("brand", self.brand_ids),
                          ("size", self.size_ids), ("status", self.status_ids),
                          ("color", self.color_ids), ("material", self.material_ids)):
            if ids:
                p.append((f"attribute_ids[{name}]", ",".join(str(i) for i in ids)))
        if self.price_from is not None:
            p.append(("price_from", f"{self.price_from:.2f}"))
        if self.price_to is not None:
            p.append(("price_to", f"{self.price_to:.2f}"))
        if self.price_from is not None or self.price_to is not None:
            p.append(("currency", "EUR"))
        p.append(("order", self.order or "newest_first"))
        p.append(("per_page", "96"))
        if page > 1:
            p.append(("page", str(page)))
        return p

    def vinted_url(self, base: str) -> str:
        from urllib.parse import urlencode
        return f"{base}/catalog?{urlencode(self.html_params())}"
