/* Общие функции: разбор цен и подписей карточек Vinted (порт vinted_radar/vinted/catalog_html.py). */
"use strict";

var VR = globalThis.VR || {};
globalThis.VR = VR;

VR.DEFAULTS = { botUrl: "", token: "", annotate: true, itemPanel: true, addButton: true, badge: true };

VR.parseMoney = function (s) {
  if (s === null || s === undefined || s === "") return null;
  if (typeof s === "number") return s;
  if (typeof s === "object") return VR.parseMoney(s.amount);
  let t = String(s).replace(/[^\d.,]/g, "");
  if (!/\d/.test(t)) return null;
  const lc = t.lastIndexOf(","), ld = t.lastIndexOf(".");
  if (lc > -1 && ld > -1) {
    t = lc > ld ? t.replace(/\./g, "").replace(",", ".") : t.replace(/,/g, "");
  } else if (lc > -1) {
    // «1,234» и «1,234,567» — тысячи; «12,5» и «12,50» — десятичные
    const tail = t.length - lc - 1;
    const commas = t.split(",").length - 1;
    t = tail === 3 || commas > 1 ? t.replace(/,/g, "") : t.replace(",", ".");
  } else if (ld > -1) {
    const parts = t.split(".");
    if (parts.length > 2 || (parts.length === 2 && parts[1].length === 3 && parts[0] !== "0")) {
      t = t.replace(/\./g, "");
    }
  }
  const v = parseFloat(t);
  return Number.isFinite(v) ? v : null;
};

VR.fmtMoney = function (v) {
  if (v === null || v === undefined) return "—";
  return Number(v).toFixed(2).replace(".", ",") + " €";
};

const MONEY = "[^\\d\\s,]{0,4}\\s*[\\d.,\\u00a0\\u202f]*\\d\\s*[^\\d\\s,]{0,4}";
const PRICE_TAIL = new RegExp(",\\s*(" + MONEY + ")\\s*,\\s*(" + MONEY + ")\\s*$");
const KEY_SETS = [
  [["size", ", size: "], ["condition", ", condition: "], ["brand", ", brand: "]],
  [["size", ", größe: "], ["condition", ", zustand: "], ["brand", ", marke: "]],
  [["size", ", taille: "], ["condition", ", état: "], ["brand", ", marque: "]],
];

/** 'Nike Jacket, brand: Nike, condition: Good, size: M, 7.00 €, 8.05 €' → поля */
VR.parseLabel = function (label) {
  const out = { title: label || "", brand: null, condition: null, size: null, price: null, total: null };
  if (!label) return out;
  let rest = label.trim();
  const m = rest.match(PRICE_TAIL);
  if (m && VR.parseMoney(m[1]) !== null && VR.parseMoney(m[2]) !== null) {
    out.price = VR.parseMoney(m[1]);
    out.total = VR.parseMoney(m[2]);
    rest = rest.slice(0, m.index);
  }
  const low = rest.toLowerCase();
  const keys = KEY_SETS.find((ks) => ks.some(([, mk]) => low.includes(mk))) || KEY_SETS[0];
  for (const [key, marker] of keys) {
    const idx = rest.toLowerCase().lastIndexOf(marker);
    if (idx >= 0) {
      out[key] = rest.slice(idx + marker.length).trim() || null;
      rest = rest.slice(0, idx);
    }
  }
  out.title = rest.trim();
  return out;
};

/** Примерная цена с защитой покупателя, если Vinted её не показал: 0,70 € + 5 %. */
VR.estimateTotal = function (price) {
  return price === null || price === undefined ? null : Math.round((price * 1.05 + 0.7) * 100) / 100;
};

VR.ago = function (ts) {
  if (!ts) return "";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 90) return Math.round(s) + " с";
  if (s < 5400) return Math.round(s / 60) + " мин";
  if (s < 172800) return Math.round(s / 3600) + " ч";
  return Math.round(s / 86400) + " дн";
};

if (typeof module !== "undefined") module.exports = VR;
