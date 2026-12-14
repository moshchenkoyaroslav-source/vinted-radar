// Мелочи интерфейса: разбор ссылки Vinted, подсказки брендов.
(function () {
  const $ = (s, el = document) => el.querySelector(s);

  async function parseUrl() {
    const url = $('#paste-url').value.trim();
    const out = $('#paste-result');
    if (!url) return;
    out.textContent = 'Разбираю…';
    const r = await fetch('/api/parse-url', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({url})});
    const data = await r.json();
    if (!r.ok) { out.textContent = '⚠ ' + (data.error || 'ошибка'); return; }
    const w = data.watch;
    const set = (name, v) => { const el = document.querySelector(`[name="${name}"]`); if (el && v !== undefined && v !== null) el.value = Array.isArray(v) ? v.join(', ') : v; };
    ['query', 'price_from', 'price_to'].forEach(k => set(k, w[k]));
    ['brand_ids', 'catalog_ids', 'size_ids', 'color_ids', 'material_ids', 'brand_names'].forEach(k => set(k, w[k]));
    set('source_url', url);
    document.querySelectorAll('[name="status_ids"]').forEach(cb => { cb.checked = (w.status_ids || []).includes(+cb.value); });
    if (!$('[name="name"]').value) set('name', w.name);
    out.textContent = '✅ Фильтры перенесены из ссылки (' + data.domain + ')';
  }

  let timer;
  async function suggestBrands() {
    const q = $('#brand-search').value.trim();
    const box = $('#brand-suggest');
    clearTimeout(timer);
    if (q.length < 2) { box.innerHTML = ''; return; }
    timer = setTimeout(async () => {
      box.textContent = 'ищу…';
      const r = await fetch('/api/brands?q=' + encodeURIComponent(q));
      const list = await r.json();
      box.innerHTML = '';
      if (!Array.isArray(list) || !list.length) { box.textContent = 'не найдено (Vinted недоступен?)'; return; }
      list.slice(0, 8).forEach(b => {
        const btn = document.createElement('button');
        btn.type = 'button'; btn.className = 'sm';
        btn.textContent = b.title + (b.count ? ` (${b.count})` : '');
        btn.onclick = () => {
          const add = (name, v) => { const el = document.querySelector(`[name="${name}"]`); const cur = el.value.split(',').map(s => s.trim()).filter(Boolean); if (!cur.includes(String(v))) cur.push(v); el.value = cur.join(', '); };
          add('brand_ids', b.id); add('brand_names', b.title);
        };
        box.appendChild(btn);
      });
    }, 400);
  }

  document.addEventListener('DOMContentLoaded', () => {
    const p = $('#paste-btn'); if (p) p.addEventListener('click', parseUrl);
    const b = $('#brand-search'); if (b) b.addEventListener('input', suggestBrands);
    document.querySelectorAll('[data-confirm]').forEach(f => f.addEventListener('submit', e => {
      if (!confirm(f.dataset.confirm)) e.preventDefault();
    }));
  });
})();
