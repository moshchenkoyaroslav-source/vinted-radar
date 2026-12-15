/* Контент-скрипт на vinted.*: бейджи выгодности на карточках, кнопка «В радар»
 * на страницах поиска и панель на странице вещи. Весь интерфейс — в Shadow DOM,
 * классы Vinted не используются (только стабильные data-testid и ссылки /items/ID). */
"use strict";
(() => {
  if (window.__vintedRadar) return;
  window.__vintedRadar = true;
  const VR = globalThis.VR;
  let cfg = null;
  const cache = new Map();          // id → ответ /api/score (на время жизни вкладки)
  let lastError = null;

  // ------------------------------------------------------------------ связь
  function send(msg) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage(msg, (r) => {
          if (chrome.runtime.lastError) resolve({ ok: false, error: chrome.runtime.lastError.message });
          else resolve(r || { ok: false, error: "нет ответа от расширения" });
        });
      } catch (e) {
        resolve({ ok: false, error: "расширение перезагружено — обновите страницу" });
      }
    });
  }
  const api = (method, path, body) => send({ type: "api", method, path, body });

  // ------------------------------------------------------------------ DOM-помощники
  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === "class") el.className = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (v !== false && v !== null && v !== undefined) el.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }

  const CSS = `
    :host{all:initial}
    .wrap{font:13px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:#1d2327}
    .fab{background:#16a085;color:#fff;border:0;border-radius:24px;padding:10px 16px;font:600 14px system-ui,sans-serif;
         cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,.25)}
    .fab:hover{background:#13866f}
    .panel{width:310px;background:#fff;border-radius:12px;box-shadow:0 8px 30px rgba(0,0,0,.22);padding:12px 14px;
           border:1px solid #e3e6ea;box-sizing:border-box}
    .hd{display:flex;align-items:center;gap:6px;margin-bottom:8px}
    .hd b{flex:1;font-size:14px}
    .x{background:none;border:0;font-size:16px;cursor:pointer;color:#888;padding:0 4px}
    .row{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
    button.b{border:1px solid #d5d9de;background:#f6f7f9;border-radius:8px;padding:6px 10px;font:13px system-ui,sans-serif;
             cursor:pointer;color:#1d2327}
    button.b:hover{background:#eceff2}
    button.b.p{background:#16a085;border-color:#16a085;color:#fff}
    button.b.d{color:#c0392b}
    button.b[disabled]{opacity:.55;cursor:default}
    label{display:block;font-size:12px;color:#667;margin:6px 0 2px}
    input,select{width:100%;box-sizing:border-box;border:1px solid #d5d9de;border-radius:8px;padding:6px 8px;font:13px system-ui,sans-serif}
    .chk{display:flex;gap:6px;align-items:center;color:#1d2327;font-size:13px}
    .chk input{width:auto}
    .big{font-size:18px;font-weight:700}
    .steal{color:#c0392b}.deal{color:#16a085}.muted{color:#778;font-size:12px}
    .err{color:#c0392b}.ok{color:#16a085}
    a{color:#16a085}
    .min{cursor:pointer;background:#16a085;color:#fff;border-radius:20px;padding:6px 12px;font-weight:600;
         box-shadow:0 4px 14px rgba(0,0,0,.25)}
    .ai{margin-top:10px;padding-top:8px;border-top:1px solid #e3e6ea;max-height:46vh;overflow:auto}
    .ai ul{margin:2px 0 6px;padding-left:18px}.ai p{margin:4px 0}
    .ai textarea{width:100%;box-sizing:border-box;border:1px solid #d5d9de;border-radius:8px;padding:6px;
                 font:12px system-ui,sans-serif;resize:vertical}
    .v-buy{color:#16a085}.v-consider{color:#d68910}.v-skip{color:#c0392b}
  `;
  const BADGE_CSS = `
    :host{all:initial}
    .t{display:inline-block;margin:0 4px 4px 0;padding:2px 7px;border-radius:20px;background:rgba(0,0,0,.66);color:#fff;
       font:700 12px/1.5 system-ui,sans-serif;white-space:nowrap}
    .steal{background:#e74c3c}.deal{background:#16a085}.bad{background:#7f8c8d}
  `;

  let host = null, root = null;
  function ui() {
    if (!host || !host.isConnected) {
      host = h("vinted-radar-ui");
      host.style.cssText = "all:initial;position:fixed;z-index:2147483646;right:16px;bottom:16px;";
      root = host.attachShadow({ mode: "open" });
      root.append(h("style", {}, CSS), h("div", { class: "wrap" }));
      document.documentElement.append(host);
    }
    return root.querySelector(".wrap");
  }
  function clearUi() { if (host) host.remove(); host = null; root = null; }

  // ------------------------------------------------------------------ тип страницы
  function pageType() {
    const p = location.pathname;
    if (/\/items\/\d+/.test(p)) return "item";
    if (/^\/member\/\d+/.test(p)) return "member";
    const q = new URLSearchParams(location.search);
    if (/^\/(catalog|brand\/)/.test(p) || q.has("search_text")) return "catalog";
    return "other";
  }

  // ------------------------------------------------------------------ карточки
  function findCards() {
    const out = [];
    document.querySelectorAll('[data-testid^="product-item-id-"]').forEach((el) => {
      const m = (el.getAttribute("data-testid") || "").match(/^product-item-id-(\d+)$/);
      if (m) out.push([m[1], el]);
    });
    return out;
  }

  function cardData(id, el) {
    const ov = el.querySelector('[data-testid$="--overlay-link"]');
    const label = ov?.querySelector("[title]")?.getAttribute("title")
      || ov?.querySelector("span[hidden]")?.textContent
      || el.querySelector("img[alt]")?.getAttribute("alt") || "";
    const L = VR.parseLabel(label);
    return { id: Number(id), brand: L.brand, size: L.size,
             price: L.total !== null ? L.total : VR.estimateTotal(L.price) };
  }

  function renderBadge(el, id, s) {
    const box = el.querySelector(`[data-testid="product-item-id-${id}--image"]`) || el;
    let b = box.querySelector(":scope > vinted-radar-badge");
    if (!b) {
      b = document.createElement("vinted-radar-badge");
      b.attachShadow({ mode: "open" });
      if (getComputedStyle(box).position === "static") box.style.position = "relative";
      box.append(b);
    }
    b.style.cssText = "all:initial;position:absolute;top:6px;left:6px;z-index:3;pointer-events:none;max-width:90%";
    const sr = b.shadowRoot;
    sr.replaceChildren(h("style", {}, BADGE_CSS));
    const tip = s.median ? `рынок ≈ ${VR.fmtMoney(s.median)} (по ${s.n} объявл.)` : `мало данных (${s.n || 0})`;
    const pct = s.deal_pct;
    if (s.tier === "steal") sr.append(h("span", { class: "t steal", title: tip }, `🔥 −${Math.round(pct)}%`));
    else if (s.tier === "deal") sr.append(h("span", { class: "t deal", title: tip }, `💰 −${Math.round(pct)}%`));
    else if (pct !== null && pct !== undefined && cfg.showAllPct !== false)
      sr.append(h("span", { class: "t", title: tip }, `${pct >= 0 ? "−" : "+"}${Math.abs(Math.round(pct))}%`));
    if (s.tracked) sr.append(h("span", { class: "t" }, "⭐"));
    if (s.known) sr.append(h("span", { class: "t", title: "радар уже видел" }, "📡"));
    if (s.seller_blocked) sr.append(h("span", { class: "t bad" }, "🚫 продавец"));
    el.style.opacity = s.hidden || s.seller_blocked ? "0.35" : "";
  }

  let scanTimer = null, scanning = false;
  function scheduleScan() { clearTimeout(scanTimer); scanTimer = setTimeout(scan, 450); }

  async function scan() {
    if (!cfg || !cfg.configured || !cfg.annotate || scanning) return;
    scanning = true;
    try {
      const todo = [];
      for (const [id, el] of findCards()) {
        const box = el.querySelector(`[data-testid="product-item-id-${id}--image"]`) || el;
        if (box.querySelector(":scope > vinted-radar-badge")) continue;
        if (cache.has(id)) renderBadge(el, id, cache.get(id));
        else todo.push([id, el]);
      }
      for (let i = 0; i < todo.length; i += 100) {
        const chunk = todo.slice(i, i + 100);
        const r = await api("POST", "/api/score", { items: chunk.map(([id, el]) => cardData(id, el)) });
        if (!r.ok) { lastError = r.error; break; }
        lastError = null;
        for (const [id, el] of chunk) {
          const s = r.data[id];
          if (s) { cache.set(id, s); renderBadge(el, id, s); }
        }
      }
    } finally {
      scanning = false;
    }
  }

  // ------------------------------------------------------------------ «В радар» на поиске
  function searchName() {
    const q = new URLSearchParams(location.search);
    const brand = (location.pathname.match(/\/brand\/\d+-([^/?#]+)/) || [])[1];
    const parts = [q.get("search_text"), brand && decodeURIComponent(brand).replace(/-/g, " ")];
    const max = q.get("price_to");
    if (max) parts.push("до " + max + " €");
    return parts.filter(Boolean).join(" ") || "Поиск Vinted";
  }

  function renderCatalog() {
    if (!cfg.addButton) return;
    const w = ui();
    w.replaceChildren(h("button", { class: "fab", title: "Создать наблюдение по этому поиску со всеми фильтрами",
                                    onclick: () => renderAddForm() }, "📡 В радар"));
  }

  function renderAddForm() {
    const w = ui();
    const name = h("input", { value: searchName() });
    const interval = h("select", {}, [3, 5, 10, 15, 30, 60].map((m) =>
      h("option", { value: m, selected: m === 5 }, `каждые ${m} мин`)));
    const deliver = h("select", {},
      h("option", { value: "instant" }, "🔔 сразу"), h("option", { value: "silent" }, "🔕 без звука"),
      h("option", { value: "digest" }, "🗞 дайджест"));
    const deals = h("input", { type: "checkbox" });
    const status = h("div", { class: "muted" });
    const save = h("button", { class: "b p" }, "Сохранить");
    save.addEventListener("click", async () => {
      save.disabled = true;
      status.className = "muted";
      status.textContent = "Сохраняю…";
      const r = await api("POST", "/api/watches", {
        url: location.href, name: name.value.trim(), interval_min: Number(interval.value),
        deliver: deliver.value, only_deals: deals.checked });
      if (r.ok) {
        status.className = "ok";
        status.replaceChildren(`✅ Наблюдение #${r.data.id} добавлено. Первый проход тихий — бот пришлёт только новые. `,
          h("a", { href: `${cfg.botUrl}/watches/${r.data.id}/edit`, target: "_blank" }, "Открыть в радаре"));
      } else {
        save.disabled = false;
        status.className = "err";
        status.textContent = r.error;
      }
    });
    w.replaceChildren(h("div", { class: "panel" },
      h("div", { class: "hd" }, h("b", {}, "📡 Новое наблюдение"), h("button", { class: "x", onclick: renderCatalog }, "×")),
      h("div", { class: "muted" }, "Все фильтры этой страницы (бренд, размер, цена, состояние) перенесутся в радар."),
      h("label", {}, "Название"), name,
      h("label", {}, "Опрос"), interval,
      h("label", {}, "Уведомления"), deliver,
      h("label", { class: "chk" }, deals, "только ниже рынка (💰/🔥)"),
      h("div", { class: "row" }, save), status));
    name.focus();
  }

  // ------------------------------------------------------------------ страница продавца
  function renderMember() {
    if (!cfg.addButton) return;
    const m = location.pathname.match(/^\/member\/(\d+)(?:-([^/?#]+))?/);
    if (!m) return;
    const login = m[2] ? decodeURIComponent(m[2]) : "";
    const w = ui();
    const btn = h("button", { class: "fab", title: "Присылать в Telegram все новые вещи этого продавца" },
                  "📡 Следить за продавцом");
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      const r = await api("POST", "/api/watches", { seller_id: Number(m[1]), seller_login: login });
      btn.textContent = r.ok ? (r.data.existing ? `✅ Уже слежу (#${r.data.id})` : `✅ Наблюдение #${r.data.id}`)
                             : "⚠️ " + r.error;
      if (!r.ok) btn.disabled = false;
    });
    w.replaceChildren(btn);
  }

  // ------------------------------------------------------------------ страница вещи
  function meta(prop) {
    return document.querySelector(`meta[property="${prop}"],meta[name="${prop}"]`)?.getAttribute("content") || null;
  }

  function itemFromPage(id) {
    const it = { id: Number(id), url: location.origin + location.pathname };
    for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
      let d;
      try { d = JSON.parse(s.textContent); } catch (e) { continue; }
      const arr = Array.isArray(d) ? d : d["@graph"] || [d];
      for (const x of arr) {
        if (!x || !/Product/i.test(String(x["@type"]))) continue;
        const offer = Array.isArray(x.offers) ? x.offers[0] : x.offers;
        const ref = String(x.url || offer?.url || x.sku || x.productID || "");
        if (ref && !ref.includes(id)) continue;     // устаревший JSON-LD после SPA-перехода
        it.title = x.name;
        it.brand = typeof x.brand === "object" ? x.brand?.name : x.brand;
        if (offer) it.price = VR.parseMoney(offer.price);
        it.photo = Array.isArray(x.image) ? x.image[0] : (typeof x.image === "object" ? x.image?.url : x.image);
      }
    }
    const ogOk = (meta("og:url") || "").includes(id);
    if (!it.title) it.title = (ogOk && meta("og:title")) || document.querySelector("h1")?.textContent?.trim() || document.title;
    if (!it.photo && ogOk) it.photo = meta("og:image");
    if ((it.price === undefined || it.price === null) && ogOk) it.price = VR.parseMoney(meta("product:price:amount"));
    const seller = [...document.querySelectorAll('a[href*="/member/"]')]
      .map((a) => a.getAttribute("href")).find((x) => /\/member\/\d+-[^/?#]+/.test(x));
    if (seller) {
      const sm = seller.match(/\/member\/(\d+)-([^/?#]+)/);
      it.sellerId = Number(sm[1]);
      it.seller = decodeURIComponent(sm[2]);
    }
    it.total = VR.estimateTotal(it.price);
    return it;
  }

  async function renderItem(id) {
    if (!cfg.itemPanel) return;
    const w = ui();
    const st = await chrome.storage.local.get("panelCollapsed").catch(() => ({}));
    if (st.panelCollapsed) {
      w.replaceChildren(h("div", { class: "min", onclick: async () => {
        await chrome.storage.local.set({ panelCollapsed: false });
        renderItem(id);
      } }, "📡"));
      return;
    }
    const it = itemFromPage(id);
    const body = h("div", {}, h("div", { class: "muted" }, "Оцениваю…"));
    w.replaceChildren(h("div", { class: "panel" },
      h("div", { class: "hd" }, h("b", {}, "📡 Радар"),
        h("button", { class: "x", title: "Свернуть", onclick: async () => {
          await chrome.storage.local.set({ panelCollapsed: true });
          renderItem(id);
        } }, "–")),
      body));
    const r = await api("POST", "/api/score", { items: [{ id: it.id, brand: it.brand, price: it.total, seller: it.seller }] });
    if (!r.ok) {
      body.replaceChildren(h("div", { class: "err" }, r.error),
        h("div", { class: "row" }, h("button", { class: "b", onclick: () => send({ type: "openOptions" }) }, "Настройки")));
      return;
    }
    const s = r.data[String(id)] || {};
    const lines = [];
    if (s.median) {
      const pct = s.deal_pct;
      const cls = s.tier === "steal" ? "big steal" : s.tier === "deal" ? "big deal" : "big";
      const txt = pct === null || pct === undefined ? "" :
        pct >= 0 ? `${s.tier === "steal" ? "🔥" : s.tier === "deal" ? "💰" : ""} на ${Math.round(pct)}% дешевле рынка`
                 : `на ${Math.abs(Math.round(pct))}% дороже рынка`;
      lines.push(h("div", { class: cls }, txt.trim() || "≈ по рынку"));
      lines.push(h("div", { class: "muted" },
        `Медиана ${it.brand || ""} ≈ ${VR.fmtMoney(s.median)} (по ${s.n} объявл.) · эта ≈ ${VR.fmtMoney(it.total)} с защитой`));
    } else {
      lines.push(h("div", {}, `Мало данных для оценки${it.brand ? " по " + it.brand : ""} (${s.n || 0} объявл.).`));
      lines.push(h("div", { class: "muted" }, "Создайте наблюдение по бренду — радар накопит цены."));
    }
    lines.push(h("div", { class: "muted" }, s.known
      ? `Радар видел это объявление ${VR.ago(s.first_seen)} назад.` : "Радар это объявление ещё не видел."));
    if (s.seller_blocked) lines.push(h("div", { class: "err" }, "🚫 Продавец в вашем блок-листе"));

    const msg = h("div", { class: "muted" });
    const act = (label, cls, fn) => {
      const b = h("button", { class: "b " + cls }, label);
      b.addEventListener("click", async () => {
        b.disabled = true;
        const res = await fn();
        msg.className = res.ok ? "ok" : "err";
        msg.textContent = res.ok ? res.text : res.error;
        cache.delete(String(id));
        if (!res.ok) b.disabled = false;
      });
      return b;
    };
    const track = s.tracked ? h("button", { class: "b", disabled: true }, "⭐ Уже слежу")
      : act("⭐ Следить", "p", async () => {
        const res = await api("POST", "/api/track", { id: it.id, title: it.title, url: it.url, brand: it.brand,
          price: it.price, total_price: it.total, photo: it.photo, seller: it.seller });
        return { ...res, text: "Слежу: сообщу о снижении цены и продаже." };
      });
    const hide = act("🙈 Скрыть", "", async () => ({ ...(await api("POST", "/api/hide", { id: it.id })),
                                                    text: "Больше не покажу эту вещь." }));
    const buttons = [track, hide];
    if (it.seller && !s.seller_blocked) {
      buttons.push(act(`🚫 ${it.seller}`, "d", async () => {
        if (!confirm(`Заблокировать продавца ${it.seller} во всех наблюдениях радара?`)) return { ok: false, error: "Отменено" };
        return { ...(await api("POST", "/api/block", { kind: "seller", value: it.seller })), text: "Продавец заблокирован." };
      }));
    }
    const aiBox = h("div", {});
    if (s.ai) {   // AI-оценка — только если в радаре включена модель (локальная или Claude)
      const aiBtn = h("button", { class: "b" }, "🤖 AI-оценка");
      aiBtn.addEventListener("click", async () => {
        aiBtn.disabled = true;
        aiBox.replaceChildren(h("div", { class: "ai muted" }, "Модель смотрит фото и описание… локальная на Pi — до пары минут."));
        const res = await api("POST", "/api/ai", { id: it.id, title: it.title, url: it.url, brand: it.brand,
          price: it.price, total_price: it.total, photo: it.photo, seller: it.seller });
        aiBtn.disabled = false;
        aiBox.replaceChildren(res.ok ? renderAi(res.data) : h("div", { class: "ai err" }, "🤖 " + res.error));
        cache.delete(String(id));
      });
      buttons.push(aiBtn);
    }
    if (it.sellerId) {
      buttons.push(act("👤 Все вещи продавца", "", async () => {
        const res = await api("POST", "/api/watches", { seller_id: it.sellerId, seller_login: it.seller || "" });
        return { ...res, text: res.ok ? (res.data.existing ? `Уже слежу за продавцом (#${res.data.id}).`
          : `Наблюдение #${res.data.id}: пришлю новые вещи ${it.seller || "продавца"}.`) : "" };
      }));
    }
    if (s.known) buttons.push(h("a", { class: "muted", href: `${cfg.botUrl}/items/${id}`, target: "_blank",
                                       style: "align-self:center" }, "в радаре →"));
    body.replaceChildren(...lines, h("div", { class: "row" }, buttons), msg, aiBox);
  }

  const VERDICT = { buy: "✅ Брать", consider: "🤔 Подумать", skip: "⛔ Пропустить" };
  const LEVEL = { low: "низкий", medium: "средний", high: "высокий", unknown: "неясно" };
  function renderAi(d) {
    const v = d.verdict || {};
    const list = (title, arr, cls) => (arr && arr.length)
      ? [h("b", { class: cls || "" }, title), h("ul", {}, arr.map((x) => h("li", {}, x)))] : [];
    const prices = [v.fair_price_eur ? "честная цена ≈ " + VR.fmtMoney(v.fair_price_eur) : null,
                    v.resale_price_eur ? "перепродать ≈ " + VR.fmtMoney(v.resale_price_eur) : null].filter(Boolean);
    const out = [
      h("div", { class: "big v-" + v.verdict }, "🤖 " + (VERDICT[v.verdict] || "?")),
      v.summary ? h("p", {}, v.summary) : null,
      h("p", {}, h("b", {}, "Риск подделки: "), LEVEL[v.authenticity_risk] || "?"),
      ...list("", v.authenticity_notes),
      ...list("Состояние", v.condition_notes),
      ...list("⚠️ Настораживает", v.red_flags, "err"),
      prices.length ? h("p", {}, "💶 " + prices.join(" · ")) : null,
      v.photos_to_request && v.photos_to_request.length ? h("p", {}, "📸 Попросить фото: " + v.photos_to_request.join("; ")) : null,
    ];
    if (v.message_to_seller_de) {
      const ta = h("textarea", { rows: "4", readonly: true });
      ta.value = v.message_to_seller_de;
      const copy = h("button", { class: "b" }, "📋 Копировать");
      copy.addEventListener("click", () => { ta.select(); navigator.clipboard.writeText(ta.value).catch(() => document.execCommand("copy")); copy.textContent = "✓ Скопировано"; });
      out.push(h("b", {}, "✉️ Сообщение продавцу"), ta, copy);
    }
    out.push(h("div", { class: "muted" }, `${d.model || ""} · $${(d.cost || 0).toFixed(3)}${d.cached ? " · сохранённая" : ""}`));
    return h("div", { class: "ai" }, out);
  }

  // ------------------------------------------------------------------ жизненный цикл
  let currentUrl = null;
  async function route() {
    currentUrl = location.href;
    clearUi();
    cfg = await send({ type: "config" });
    if (!cfg || !cfg.configured) return;      // не настроено — молчим, подсказка есть в попапе
    const type = pageType();
    if (type === "catalog") renderCatalog();
    if (type === "member") renderMember();
    if (type === "item") {
      const id = location.pathname.match(/\/items\/(\d+)/)[1];
      setTimeout(() => { if (location.href === currentUrl) renderItem(id); }, 700);
    }
    scheduleScan();
  }

  new MutationObserver(() => {
    if (location.href !== currentUrl) route();
    else scheduleScan();
  }).observe(document.documentElement, { childList: true, subtree: true });
  setInterval(() => { if (location.href !== currentUrl) route(); }, 1000);
  chrome.storage.onChanged.addListener((ch) => {
    if (ch.botUrl || ch.token || ch.annotate || ch.itemPanel || ch.addButton) { cache.clear(); route(); }
  });
  route();
})();
