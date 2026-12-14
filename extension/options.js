"use strict";
const $ = (id) => document.getElementById(id);
const FLAGS = ["annotate", "itemPanel", "addButton", "badge"];

async function load() {
  // если расширение скачано из радара, адрес и токен уже лежат в defaults.json
  await new Promise((res) => chrome.runtime.sendMessage({ type: "config" }, res));
  const st = { ...VR.DEFAULTS, ...(await chrome.storage.local.get(null)) };
  $("botUrl").value = st.botUrl || "";
  $("token").value = st.token || "";
  for (const f of FLAGS) {
    $(f).checked = st[f] !== false;
    $(f).addEventListener("change", () => chrome.storage.local.set({ [f]: $(f).checked }));
  }
}

function normUrl(v) {
  v = v.trim().replace(/\/+$/, "");
  if (v && !/^https?:\/\//i.test(v)) v = "http://" + v;
  return v;
}

$("save").addEventListener("click", async () => {
  const msg = $("msg");
  const botUrl = normUrl($("botUrl").value);
  $("botUrl").value = botUrl;
  let origin;
  try { origin = new URL(botUrl).origin; } catch (e) { msg.className = "err"; msg.textContent = "Неверный адрес"; return; }
  // доступ к адресу радара (снимает ограничения смешанного контента и локальной сети)
  const granted = await chrome.permissions.request({ origins: [origin + "/*"] }).catch(() => false);
  await chrome.storage.local.set({ botUrl, token: $("token").value.trim(), defaultsLoaded: true });
  msg.className = "muted";
  msg.textContent = "Проверяю…";
  const r = await new Promise((res) => chrome.runtime.sendMessage({ type: "api", method: "GET", path: "/api/watches" }, res));
  if (r && r.ok) {
    msg.className = "ok";
    msg.textContent = `✅ Подключено: наблюдений ${r.data.length}` + (granted ? "" : " (без разрешения Chrome на адрес — может не работать на vinted.de)");
  } else {
    msg.className = "err";
    msg.textContent = "❌ " + ((r && r.error) || "нет ответа");
  }
});

load();
