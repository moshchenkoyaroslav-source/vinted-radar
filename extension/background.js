/* Service worker: единственное место, где хранится токен и идут запросы к боту.
 * Контент-скрипт на vinted.de (https) не может сам обращаться к http://<pi>:8000
 * (смешанный контент), поэтому он шлёт сообщения сюда. */
"use strict";
importScripts("shared.js");

// Какие запросы к боту разрешены из контент-скрипта и попапа
const ALLOWED = [
  ["GET", /^\/api\/(health|status|watches|feed)(\?.*)?$/],
  ["GET", /^\/api\/brands\?q=/],
  ["POST", /^\/api\/(score|track|block|hide|watches|parse-url|pause|ai)$/],
];

async function getConfig() {
  const st = await chrome.storage.local.get(null);
  if (!st.botUrl && !st.defaultsLoaded) {
    // архив из веб-интерфейса радара содержит defaults.json с адресом и токеном
    try {
      const r = await fetch(chrome.runtime.getURL("defaults.json"));
      if (r.ok) {
        const d = await r.json();
        Object.assign(st, d);
        await chrome.storage.local.set({ ...d, defaultsLoaded: true });
      }
    } catch (e) { /* файла нет — настраивается вручную */ }
  }
  return { ...VR.DEFAULTS, ...st };
}

async function api(method, path, body) {
  const cfg = await getConfig();
  if (!cfg.botUrl) throw new Error("Не задан адрес радара — откройте настройки расширения");
  const url = cfg.botUrl.replace(/\/+$/, "") + path;
  const ctrl = new AbortController();
  const slow = path.startsWith("/api/ai");          // AI-оценка: локальная модель на Pi — минуты
  const limit = slow ? 120000 : 20000;
  const timer = setTimeout(() => ctrl.abort(), limit);
  // пока ждём долгий ответ, не даём Chrome усыпить service worker
  const keepAlive = slow ? setInterval(() => chrome.runtime.getPlatformInfo(() => {}), 20000) : null;
  try {
    const r = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json", "X-Radar-Token": cfg.token || "" },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: ctrl.signal,
      credentials: "omit",
    });
    const data = await r.json().catch(() => ({}));
    if (r.status === 401) throw new Error("Неверный токен API — скопируйте его в настройках радара");
    if (!r.ok) throw new Error(data.error || "HTTP " + r.status);
    return data;
  } catch (e) {
    if (e.name === "AbortError") throw new Error(`Радар не ответил за ${limit / 1000} с`);
    if (e instanceof TypeError) throw new Error("Радар недоступен (" + cfg.botUrl + "). Он включён и вы в домашней сети?");
    throw e;
  } finally {
    clearTimeout(timer);
    if (keepAlive) clearInterval(keepAlive);
  }
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (!msg || sender.id !== chrome.runtime.id) return false;
  if (msg.type === "api") {
    const method = (msg.method || "GET").toUpperCase();
    if (!ALLOWED.some(([m, re]) => m === method && re.test(msg.path || ""))) {
      reply({ ok: false, error: "запрос не разрешён: " + method + " " + msg.path });
      return false;
    }
    api(method, msg.path, msg.body).then(
      (data) => { reply({ ok: true, data }); if (method === "POST") updateBadge(); },
      (e) => reply({ ok: false, error: String(e.message || e) }),
    );
    return true;
  }
  if (msg.type === "config") {
    getConfig().then((c) => reply({ botUrl: c.botUrl, annotate: c.annotate, itemPanel: c.itemPanel,
                                    addButton: c.addButton, configured: !!c.botUrl }));
    return true;
  }
  if (msg.type === "openOptions") {
    chrome.runtime.openOptionsPage();
    return false;
  }
  if (msg.type === "seen") {
    chrome.storage.local.set({ lastSeenAt: Date.now() / 1000 }).then(updateBadge);
    return false;
  }
  return false;
});

// Значок на иконке: сколько новых находок с момента последнего открытия попапа
async function updateBadge() {
  try {
    const cfg = await getConfig();
    if (!cfg.botUrl || !cfg.badge) { await chrome.action.setBadgeText({ text: "" }); return; }
    const [feed, health] = await Promise.all([api("GET", "/api/feed?limit=60"), api("GET", "/api/health")]);
    const seen = cfg.lastSeenAt || 0;
    const n = feed.filter((x) => (x.found_at || 0) > seen).length;
    let text = n ? (n > 99 ? "99+" : String(n)) : "";
    let color = "#16a085";
    if (health.blocked) { text = "⛔"; color = "#c0392b"; }
    else if (health.paused) { text = text || "II"; color = "#7f8c8d"; }
    await chrome.action.setBadgeBackgroundColor({ color });
    await chrome.action.setBadgeText({ text });
    await chrome.action.setTitle({ title: "Vinted Radar" + (n ? ` — новых находок: ${n}` : "") });
  } catch (e) {
    await chrome.action.setBadgeBackgroundColor({ color: "#c0392b" });
    await chrome.action.setBadgeText({ text: "!" });
    await chrome.action.setTitle({ title: "Vinted Radar: " + (e.message || e) });
  }
}

chrome.alarms.create("radar-poll", { periodInMinutes: 5 });
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "radar-poll") updateBadge(); });
chrome.runtime.onStartup.addListener(updateBadge);
chrome.runtime.onInstalled.addListener(async (info) => {
  const cfg = await getConfig();
  if (info.reason === "install" && !cfg.botUrl) chrome.runtime.openOptionsPage();
  updateBadge();
});
chrome.storage.onChanged.addListener((ch) => { if (ch.botUrl || ch.token || ch.badge) updateBadge(); });
