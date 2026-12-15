// Мелочи интерфейса: разбор ссылки Vinted, подсказки брендов, кнопки-варианты для полей.
(function () {
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));

  // ------------------------------------------------------------------ кнопки-варианты
  // <div class="chips" data-for="size_labels"><button data-v="M">M</button>…</div>
  // клик добавляет/убирает значение в поле со списком через запятую; поле можно править руками.
  // data-single — поле с одним значением; data-only="*" — значение, исключающее остальные.
  const LABELS = {};                    // имя поля → {значение: подпись}
  const listOf = el => el.value.split(',').map(s => s.trim()).filter(Boolean);
  const same = (a, b) => String(a).trim().toLowerCase() === String(b).trim().toLowerCase();
  const field = (box) => {
    const form = box.closest('form') || document;
    return form.querySelector(`[name="${box.dataset.for}"]`);
  };

  function sync(input) {
    const cur = listOf(input);
    $$(`.chips[data-for="${input.name}"]`).forEach(box => {
      if (box.classList.contains('picked')) return renderPicked(box, input);
      const single = box.hasAttribute('data-single');
      $$('[data-v]', box).forEach(b => b.classList.toggle('on', single
        ? same(input.value, b.dataset.v) : cur.some(v => same(v, b.dataset.v))));
    });
  }

  function renderPicked(box, input) {
    box.innerHTML = '';
    const names = LABELS[input.name] || {};
    listOf(input).forEach(v => {
      const b = document.createElement('button');
      b.type = 'button'; b.className = 'chip on'; b.dataset.v = v; b.title = 'убрать';
      b.textContent = (names[v] || v) + ' ✕';
      box.appendChild(b);
    });
  }

  function toggle(input, v, box) {
    if (box.hasAttribute('data-single')) {
      input.value = v;
    } else {
      let cur = listOf(input);
      const only = box.dataset.only;
      const i = cur.findIndex(x => same(x, v));
      if (i >= 0) cur.splice(i, 1);
      else if (only && same(v, only)) cur = [v];
      else { cur = cur.filter(x => !(only && same(x, only))); cur.push(v); }
      input.value = cur.join(', ');
    }
    sync(input);
    return listOf(input).some(x => same(x, v)) || same(input.value, v);
  }

  document.addEventListener('click', e => {
    const b = e.target.closest('.chips [data-v]');
    if (!b) return;
    const fill = b.closest('.chips[data-fill]');
    if (fill) {                                   // кнопка просто вписывает значение в поле
      const inp = document.getElementById(fill.dataset.fill);
      if (inp) { inp.value = b.dataset.v; inp.focus(); }
      return;
    }
    const box = b.closest('.chips');
    const input = field(box);
    if (!input) return;
    e.preventDefault();
    if (b.dataset.label) (LABELS[input.name] = LABELS[input.name] || {})[b.dataset.v] = b.dataset.label;
    const added = toggle(input, b.dataset.v, box);
    if (box.hasAttribute('data-brand')) brandPicked(b.dataset.v, added);
  });

  // 📊 Кривая продаж: вертикальная линия по дню и значения всех линий (текст — только textContent).
  function kmChart(fig) {
    let data;
    try { data = JSON.parse($('script[type="application/json"]', fig).textContent); } catch (_) { return; }
    const area = $('.km-area', fig), cross = $('.cross', fig), tip = $('.viz-tip', fig);
    const days = +fig.dataset.days;
    const at = (s, d) => { let v = 0; for (const [t, y] of s.pts) { if (t <= d) v = y; else break; } return v; };
    function hide() { tip.hidden = true; cross.setAttribute('visibility', 'hidden'); }
    function show(day) {
      const x = day / days * 1000;
      cross.setAttribute('x1', x); cross.setAttribute('x2', x); cross.setAttribute('visibility', 'visible');
      tip.replaceChildren();
      const head = document.createElement('div'); head.className = 't';
      head.textContent = `Через ${day} дн. продано`; tip.appendChild(head);
      data.forEach(s => {
        const r = document.createElement('div'); r.className = 'r';
        const k = document.createElement('i'); k.style.background = s.color;
        const v = document.createElement('b');
        v.textContent = day > s.until ? '—' : Math.round(at(s, day) * 100) + ' %';
        const n = document.createElement('span'); n.textContent = s.name;
        r.append(k, v, n); tip.appendChild(r);
      });
      tip.hidden = false;
      const w = area.clientWidth, left = area.offsetLeft + day / days * w;
      tip.style.top = '6px';
      tip.style.left = (day > days / 2 ? left - tip.offsetWidth - 12 : left + 12) + 'px';
    }
    let kd = 7;
    area.addEventListener('pointermove', e => {
      const box = area.getBoundingClientRect();
      show(Math.max(0, Math.min(days, Math.round((e.clientX - box.left) / box.width * days))));
    });
    area.addEventListener('pointerleave', hide);
    area.addEventListener('focus', () => show(kd));
    area.addEventListener('blur', hide);
    area.addEventListener('keydown', e => {
      if (e.key === 'ArrowRight') kd = Math.min(days, kd + 1);
      else if (e.key === 'ArrowLeft') kd = Math.max(0, kd - 1);
      else return;
      e.preventDefault(); show(kd);
    });
  }

  // Подсказки [data-tip]: при наведении и при фокусе с клавиатуры.
  function tips() {
    let el = null;
    const box = () => {
      if (!el) { el = document.createElement('div'); el.className = 'tip-float'; el.hidden = true; document.body.appendChild(el); }
      return el;
    };
    const open = (t, x, y) => {
      const b = box(); b.textContent = t.dataset.tip; b.hidden = false;
      b.style.left = Math.max(8, Math.min(x + 12, innerWidth - b.offsetWidth - 8)) + 'px';
      b.style.top = (y + 14) + 'px';
    };
    document.querySelectorAll('[data-tip]').forEach(t => {
      t.addEventListener('pointermove', e => open(t, e.clientX, e.clientY));
      t.addEventListener('pointerleave', () => { box().hidden = true; });
      t.addEventListener('focus', () => { const r = t.getBoundingClientRect(); open(t, r.left + r.width / 2, r.bottom - 10); });
      t.addEventListener('blur', () => { box().hidden = true; });
    });
  }

  // Бренд из кнопок: заодно найти его id на Vinted (1 запрос, кэш на сутки).
  async function brandPicked(name, added) {
    const ids = $('[name="brand_ids"]');
    if (!ids) return;
    let id = (LABELS.brand_ids || {})[name];
    if (!id && added) {
      try {
        const r = await fetch('/api/brands?q=' + encodeURIComponent(name));
        const list = await r.json();
        const hit = Array.isArray(list) && list.find(b => same(b.title, name));
        if (hit) { id = String(hit.id); (LABELS.brand_ids = LABELS.brand_ids || {})[name] = id; }
      } catch (_) { /* Vinted недоступен — останется фильтр по названию */ }
    }
    if (id) {
      const cur = listOf(ids).filter(x => x !== id);
      if (added) cur.push(id);
      ids.value = cur.join(', ');
    }
    const q = $('[name="query"]');
    if (added && !id && q && !q.value.trim() && !listOf(ids).length) q.value = name.toLowerCase();
  }

  // ------------------------------------------------------------------ категории
  let catTimer;
  function searchCatalogs() {
    const q = $('#catalog-search').value.trim();
    const box = $('#catalog-results');
    clearTimeout(catTimer);
    if (q.length < 2) { box.innerHTML = ''; return; }
    catTimer = setTimeout(async () => {
      const r = await fetch('/api/catalogs?q=' + encodeURIComponent(q));
      const list = await r.json();
      box.innerHTML = '';
      if (!Array.isArray(list) || !list.length) { box.innerHTML = '<span class="hint">не нашёл — попробуйте по-немецки: jacke, hose, schuhe</span>'; return; }
      list.forEach(c => {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'chip'; b.dataset.v = String(c.id); b.dataset.label = c.label;
        b.textContent = c.label; b.title = c.path + ' · id ' + c.id + (c.leaf ? '' : ' — вместе с подкатегориями');
        box.appendChild(b);
      });
      sync($('[name="catalog_ids"]'));
    }, 250);
  }

  // ------------------------------------------------------------------ цвета и материалы
  async function loadFacet(det) {
    if (det.dataset.loaded) return;
    det.dataset.loaded = '1';
    const box = $('.chips', det), msg = $('.facet-msg', det), input = field(det);
    msg.textContent = 'загружаю с Vinted…';
    try {
      const r = await fetch('/api/facets/' + det.dataset.facet);
      const list = await r.json();
      if (!r.ok || !Array.isArray(list)) throw new Error(list.error || 'ошибка');
      const names = LABELS[input.name] = LABELS[input.name] || {};
      list.forEach(o => {
        names[String(o.id)] = o.title;
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'chip'; b.dataset.v = String(o.id);
        if (o.hex) { const sw = document.createElement('i'); sw.className = 'swatch'; sw.style.background = o.hex; b.appendChild(sw); }
        b.appendChild(document.createTextNode(o.title));
        box.appendChild(b);
      });
      msg.textContent = list.length ? '' : 'Vinted не прислал список — впишите id вручную или перенесите из ссылки';
    } catch (err) {
      msg.textContent = '⚠ ' + err.message + ' — можно перенести из ссылки Vinted';
      det.dataset.loaded = '';
    }
    sync(input);
  }

  // ------------------------------------------------------------------ ссылка Vinted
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
    const set = (name, v) => { const el = document.querySelector(`[name="${name}"]`); if (el && v !== undefined && v !== null) { el.value = Array.isArray(v) ? v.join(', ') : v; sync(el); } };
    ['query', 'price_from', 'price_to'].forEach(k => set(k, w[k]));
    ['brand_ids', 'catalog_ids', 'size_ids', 'color_ids', 'material_ids', 'brand_names'].forEach(k => set(k, w[k]));
    set('source_url', url);
    document.querySelectorAll('[name="status_ids"]').forEach(cb => { cb.checked = (w.status_ids || []).includes(+cb.value); });
    if (!$('[name="name"]').value) set('name', w.name);
    labelCatalogs();
    out.textContent = '✅ Фильтры перенесены из ссылки (' + data.domain + ')';
  }

  async function labelCatalogs() {
    const input = $('[name="catalog_ids"]');
    if (!input || !listOf(input).length) return;
    const names = LABELS.catalog_ids = LABELS.catalog_ids || {};
    const missing = listOf(input).filter(v => !names[v]);
    if (!missing.length) return;
    const r = await fetch('/api/catalogs?ids=' + encodeURIComponent(missing.join(',')));
    (await r.json()).forEach(c => { names[String(c.id)] = c.label; });
    sync(input);
  }

  // ------------------------------------------------------------------ бренды: поиск на Vinted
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
          const add = (name, v) => { const el = document.querySelector(`[name="${name}"]`); const cur = listOf(el); if (!cur.includes(String(v))) cur.push(v); el.value = cur.join(', '); sync(el); };
          add('brand_ids', b.id); add('brand_names', b.title);
          (LABELS.brand_ids = LABELS.brand_ids || {})[b.title] = String(b.id);
        };
        box.appendChild(btn);
      });
    }, 400);
  }

  document.addEventListener('DOMContentLoaded', () => {
    const p = $('#paste-btn'); if (p) p.addEventListener('click', parseUrl);
    const b = $('#brand-search'); if (b) b.addEventListener('input', suggestBrands);
    const c = $('#catalog-search'); if (c) {
      c.addEventListener('input', searchCatalogs);
      c.addEventListener('keydown', e => { if (e.key === 'Enter') e.preventDefault(); });
    }
    $$('.chips.picked[data-labels]').forEach(box => {
      try { LABELS[box.dataset.for] = Object.assign(LABELS[box.dataset.for] || {}, JSON.parse(box.dataset.labels)); } catch (_) { /* пусто */ }
    });
    const names = new Set($$('.chips[data-for]').map(box => box.dataset.for));
    names.forEach(n => {
      const input = document.querySelector(`[name="${n}"]`);
      if (!input) return;
      input.addEventListener('input', () => sync(input));
      sync(input);
    });
    $$('details.facet').forEach(det => {
      det.addEventListener('toggle', () => { if (det.open) loadFacet(det); });
      const input = field(det);
      if (input && listOf(input).length) loadFacet(det);      // подписи к уже выбранным id
    });
    document.querySelectorAll('.viz.km').forEach(kmChart);
    tips();
    document.querySelectorAll('[data-confirm]').forEach(f => f.addEventListener('submit', e => {
      if (!confirm(f.dataset.confirm)) e.preventDefault();
    }));
  });
})();
