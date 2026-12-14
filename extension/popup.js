"use strict";
const $ = (id) => document.getElementById(id);
const api = (method, path, body) => new Promise((res) =>
  chrome.runtime.sendMessage({ type: "api", method, path, body }, (r) => res(r || { ok: false, error: "нет ответа" })));

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

async function load() {
  const cfg = await new Promise((res) => chrome.runtime.sendMessage({ type: "config" }, res));
  $("opts").onclick = (e) => { e.preventDefault(); chrome.runtime.openOptionsPage(); };
  if (!cfg || !cfg.configured) {
    $("state").replaceChildren("Радар не настроен. ", Object.assign(el("a", "", "Указать адрес и токен →"), {
      href: "#", onclick: (e) => { e.preventDefault(); chrome.runtime.openOptionsPage(); } }));
    return;
  }
  for (const [id, path] of [["open", "/"], ["watches", "/watches"]]) {
    $(id).href = cfg.botUrl + path;
    $(id).hidden = false;
  }
  const [health, status, feed] = await Promise.all([
    api("GET", "/api/health"), api("GET", "/api/status"), api("GET", "/api/feed?limit=8")]);
  if (!health.ok) {
    $("state").className = "err";
    $("state").textContent = health.error;
    return;
  }
  const h = health.data;
  $("state").className = h.blocked ? "err" : "muted";
  $("state").textContent = h.blocked ? "⛔ Vinted временно ограничил запросы — бот ждёт и продолжит сам."
    : h.paused ? "⏸ Опрос на паузе." : `✅ Работает · наблюдений: ${h.watches} · v${h.version}`;
  const pb = $("pause");
  pb.hidden = false;
  pb.textContent = h.paused ? "▶️ Продолжить" : "⏸ Пауза";
  pb.onclick = async () => { pb.disabled = true; await api("POST", "/api/pause", { paused: !h.paused }); load(); pb.disabled = false; };

  if (status.ok) {
    const t = status.data.today;
    $("stats").hidden = false;
    $("stats").replaceChildren(...[[t.matched, "находок за сутки"], [t.sent, "в Telegram"], [t.seen, "новых проверено"]]
      .map(([v, l]) => { const s = el("div", "stat"); s.append(el("b", "", v), el("span", "muted", l)); return s; }));
  }
  const box = $("feed");
  box.replaceChildren();
  if (feed.ok && feed.data.length) {
    for (const x of feed.data) {
      const a = el("a", "item");
      a.href = x.url || `${cfg.botUrl}/items/${x.id}`;
      a.target = "_blank";
      const ph = el("div", "ph");
      if (x.photo && /^https:\/\//.test(x.photo)) ph.style.backgroundImage = `url("${x.photo.replace(/"/g, "")}")`;
      const info = el("div");
      const title = el("div", "t", x.title || "#" + x.id);
      const line = el("div", "muted");
      if (x.tier) line.append(el("span", "tag " + x.tier, (x.tier === "steal" ? "🔥 −" : "💰 −") + Math.round(x.deal_pct) + "%"), " ");
      line.append(`${VR.fmtMoney(x.total_price || x.price)} · ${[x.brand, x.size].filter(Boolean).join(" · ")} · ${VR.ago(x.found_at)} назад`);
      info.append(title, line, el("div", "muted", "🔎 " + (x.watch_name || "")));
      a.append(ph, info);
      box.append(a);
    }
  } else if (feed.ok) {
    box.append(el("div", "muted", "Пока нет находок. Новые появятся здесь и в Telegram."));
  }
  chrome.runtime.sendMessage({ type: "seen" });
}
load();
