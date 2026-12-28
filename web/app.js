/* NekoPool UI — vanilla JS, без зависимостей. */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

async function api(path, opts) {
  opts = opts || {};
  const method = (opts.method || 'GET').toUpperCase();
  const hdr = Object.assign({}, opts.headers || {});
  if (method !== 'GET' && method !== 'HEAD') {
    if (!hdr['X-NekoPool-Client'] && !hdr['x-nekopool-client']) hdr['X-NekoPool-Client'] = '1';
  }
  if (typeof opts.body === 'string' && !hdr['Content-Type'] && !hdr['content-type']) {
    hdr['Content-Type'] = 'application/json';
  }
  if (Object.keys(hdr).length) opts.headers = hdr;
  const res = await fetch(path, opts);
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json();
}

/* ---------- i18n: словарь ru→en в web/i18n.json ---------- */
let LANG = 'ru';
let I18N = {};
const tr = s => (I18N[LANG] && I18N[LANG][s]) || s;
let _PHRASES = [];
let _i18nObs = null;
let _i18nScheduled = false;
const _nodeOrig = new WeakMap();
const _nodeLast = new WeakMap();
const _Cyr = /[А-Яа-яЁё]/;

function _buildPhrases(dict) {
  const seen = new Set();
  const list = [];
  const unitRe = /^[А-ЯЁ]{1,3}(\/[а-яё]+)?$/;
  for (const k of Object.keys(dict)) {
    if (k.length > 300 || !_Cyr.test(k) || /[<>]/.test(k)) continue;
    const key = k.trim();
    const isUnit = unitRe.test(key);
    if (!isUnit && key.length < 4) continue;
    if (seen.has(key)) continue;
    seen.add(key);
    let val = String(dict[k]);
    if (val !== k) val = val.trim();     // у ключей с пробелами по краям — без двойных пробелов
    list.push([key, val]);
  }
  list.sort((a, b) => b[0].length - a[0].length);
  return list;
}

let _reCache = {};
function _phraseRe(key) {
  if (_reCache[key] !== undefined) return _reCache[key];
  const esc = key.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const unit = /^[А-ЯЁ]{1,3}(\/[а-яё]+)?$/.test(key);
  let re = null;
  try {
    re = unit
      ? new RegExp(`(?<![А-Яа-яЁё])${esc}(?![А-Яа-яЁё])`, 'g')
      : new RegExp(`(?<![А-Яа-яЁё0-9])${esc}(?![А-Яа-яЁё0-9])`, 'g');
  } catch (e) { re = null; }
  _reCache[key] = re;
  return re;
}

function _trText(src, dict) {
  if (!src || !_Cyr.test(src)) return src;
  const key = src.trim();
  if (key && dict[key] !== undefined) return src.replace(key, dict[key]);
  let out = src;
  for (const [k, v] of _PHRASES) {
    if (out.indexOf(k) === -1) continue;
    const re = _phraseRe(k);
    out = re ? out.replace(re, v) : out.split(k).join(v);
  }
  return out;
}

function _trNode(n, dict) {
  const cur = n.nodeValue;
  if (!cur || !_Cyr.test(cur) && !_nodeOrig.has(n)) return;
  let orig;
  if (_nodeOrig.has(n) && _nodeLast.get(n) === cur) orig = _nodeOrig.get(n);
  else { orig = cur; _nodeOrig.set(n, orig); }
  const res = _trText(orig, dict);
  _nodeLast.set(n, res);
  if (res !== cur) n.nodeValue = res;
}

function _trAttr(el, name, dict) {
  const cur = el.getAttribute(name);
  if (cur == null || !cur) return;
  if (!el._i18nAttr) el._i18nAttr = {};
  const st = el._i18nAttr[name];
  let orig;
  if (st && st.last === cur) orig = st.orig;
  else { orig = cur; el._i18nAttr[name] = {orig, last: cur}; }
  const res = _trText(orig, dict);
  el._i18nAttr[name].last = res;
  if (res !== cur) el.setAttribute(name, res);
}

function translateTree(root, dict) {
  dict = dict || I18N[LANG] || {};
  if (!root) return;
  if (root.nodeType === 3) { _trNode(root, dict); return; }
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  while (w.nextNode()) _trNode(w.currentNode, dict);
  const els = root.querySelectorAll ? root.querySelectorAll('[title],[placeholder]') : [];
  els.forEach(el => { _trAttr(el, 'title', dict); _trAttr(el, 'placeholder', dict); });
  if (root.getAttribute) { _trAttr(root, 'title', dict); _trAttr(root, 'placeholder', dict); }
}

function applyDomLang(lang) {
  LANG = lang || 'ru';
  const dict = I18N[LANG] || {};
  _PHRASES = _buildPhrases(dict);
  translateTree(document.body, dict);
  document.documentElement.lang = LANG;
  if (!_i18nObs && typeof MutationObserver !== 'undefined' && document.body) {
    _i18nObs = new MutationObserver(muts => {
      if (LANG === 'ru') return;
      const d = I18N[LANG] || {};
      let needTree = false;
      for (const m of muts) {
        if (m.type === 'characterData') _trNode(m.target, d);
        else if (m.type === 'attributes') { _trAttr(m.target, m.attributeName, d); }
        else if (m.type === 'childList') needTree = true;
      }
      if (needTree) {
        if (_i18nScheduled) return;
        _i18nScheduled = true;
        requestAnimationFrame(() => {
          _i18nScheduled = false;
          if (LANG !== 'ru') translateTree(document.body, I18N[LANG] || {});
        });
      }
    });
    _i18nObs.observe(document.body, {
      childList: true, subtree: true, characterData: true,
      attributes: true, attributeFilter: ['title', 'placeholder'],
    });
  }
}

async function initI18n() {
  try { I18N = await (await fetch('i18n.json')).json(); } catch (e) { I18N = {}; }
  let lang = 'ru';
  try { lang = ((await api('/api/control/state')).settings || {}).language || 'ru'; } catch (e) { /* ru */ }
  applyDomLang(lang);
}

const fmtTime = ts => new Date(ts * 1000).toLocaleTimeString();
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));

/* ---------- вкладки ---------- */
const loaders = {};
let currentTab = 'dashboard';
$$('#nav button').forEach(btn => btn.addEventListener('click', () => {
  $$('#nav button').forEach(b => b.classList.toggle('active', b === btn));
  $$('.tab').forEach(t => t.classList.toggle('active', t.id === `tab-${btn.dataset.tab}`));
  currentTab = btn.dataset.tab;
  if (loaders[currentTab]) loaders[currentTab]();
}));

/* ---------- компактные интерактивные таблицы: клик по заголовку = сортировка ---------- */
function makeSortable(table) {
  if (!table || table.__sortable) return;
  table.__sortable = true;
  $$('thead th', table).forEach((th, idx) => {
    th.style.cursor = 'pointer';
    th.addEventListener('click', () => {
      const tbody = $('tbody', table);
      if (!tbody) return;
      const dir = th.dataset.dir === 'asc' ? 'desc' : 'asc';
      $$('thead th', table).forEach(t => delete t.dataset.dir);
      th.dataset.dir = dir;
      const rows = $$('tbody tr', table);
      rows.sort((a, b) => {
        const av = (a.children[idx]?.textContent || '').trim();
        const bv = (b.children[idx]?.textContent || '').trim();
        const an = parseFloat(av.replace(/\s+/g, '').replace(',', '.'));
        const bn = parseFloat(bv.replace(/\s+/g, '').replace(',', '.'));
        let cmp;
        if (av && bv && !isNaN(an) && !isNaN(bn)) cmp = an - bn;
        else cmp = av.localeCompare(bv, 'ru', { numeric: true });
        return dir === 'asc' ? cmp : -cmp;
      });
      rows.forEach(r => tbody.appendChild(r));
    });
  });
}
function filterTableRows(tableSel, q) {
  const t = $(tableSel); if (!t) return;
  q = (q || '').trim().toLowerCase();
  $$('tbody tr', t).forEach(tr => {
    tr.style.display = !q || tr.textContent.toLowerCase().includes(q) ? '' : 'none';
  });
}
$$('table').forEach(makeSortable);

/* ---------- sparkline (canvas) ---------- */
function drawSpark(canvas, points) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 220, h = canvas.clientHeight || 48;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext('2d');
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);
  if (!points || points.length < 2) return;
  const vals = points.map(p => p[2]).filter(v => v != null);
  if (!vals.length) return;
  const max = Math.max(...vals), min = Math.min(...vals);
  const span = (max - min) || 1;
  const t0 = points[0][0], t1 = points[points.length - 1][0] || t0 + 1;
  ctx.beginPath();
  let started = false;
  points.forEach(([ts, ok, ms]) => {
    if (ms == null) { started = false; return; }
    const x = ((ts - t0) / (t1 - t0 || 1)) * w;
    const y = h - 4 - ((ms - min) / span) * (h - 8);
    if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() || '#b48ef7';
  ctx.lineWidth = 1.5;
  ctx.stroke();
  // провалы (✗) — красные точки
  points.forEach(([ts, ok, ms]) => {
    if (!ok) {
      const x = ((ts - t0) / (t1 - t0 || 1)) * w;
      ctx.fillStyle = '#f77';
      ctx.fillRect(x - 1, h - 3, 2, 3);
    }
  });
}

/* ---------- обзор ---------- */
loaders.dashboard = async () => {
  try {
    const st = await api('/api/status');
    const c = st.counts || {};
    const champ = st.champion;
    $('#champ-card').innerHTML = champ
      ? `Чемпион: <b class="nm">${esc(champ.name)}</b> · порт ${esc(champ.port)} · EMA <b>${esc(champ.ms)} ms</b>`
      : 'Чемпион: <span class="warn">нет данных</span>';
    $('#counters').innerHTML = [
      ['Смен чемпиона (24ч)', c.champion_switches_24h],
      ['Rescan (24ч)', c.rescans_24h],
      ['Исчерпано member (24ч)', c.exhausted_24h],
      ['Нод в БД', c.nodes_total],
      ['Подписок', c.subscriptions],
    ].map(([l, n]) => `<div class="ctr"><div class="n">${n ?? '—'}</div><div class="l">${l}</div></div>`).join('');

    const members = st.members || [];
    $('#members').innerHTML = members.map(m => `
      <div class="member-card">
        <h3 class="nm">${esc(m.member)} <span class="${m.ok ? 'ok' : 'bad'}">${m.ok ? '✓' : '✗'}</span></h3>
        <div class="ms">${m.latency_ms != null ? m.latency_ms + ' ms' : '—'} · проверен ${fmtTime(m.ts)}</div>
        <canvas data-member="${esc(m.member)}"></canvas>
      </div>`).join('') || '<div class="card">Пока нет данных — коллектор ещё не собрал историю.</div>';

    $$('#members canvas').forEach(async cv => {
      try {
        const d = await api(`/api/checks?member=${encodeURIComponent(cv.dataset.member)}&hours=24`);
        drawSpark(cv, d.points);
      } catch (e) { /* тихо */ }
    });

    // матрица сервисов
    const svcs = st.services || {};
    const names = [...new Set(Object.values(svcs).flatMap(o => Object.keys(o || {})))].sort();
    const rows = Object.entries(svcs);
    $('#services').innerHTML = rows.length && names.length ? `
      <table class="heat"><thead><tr><th>Member</th>${names.map(n => `<th>${esc(n)}</th>`).join('')}</tr></thead>
      <tbody>${rows.map(([m, o]) => `<tr><td class="nm">${esc(m)}</td>${names.map(n => {
        const v = (o || {})[n];
        return `<td class="cell ${v ? (v.ok ? 'ok' : 'bad') : ''}" title="${esc(m)} → ${esc(n)}: ${v ? (v.ok ? 'жив' : '✗') : 'нет данных'}">${v ? (v.ok ? '✓' : '✗') : '·'}</td>`;
      }).join('')}</tr>`).join('')}</tbody></table>` : '<span class="warn">нет данных</span>';
    makeSortable($('#services table'));
    $('#foot-status').textContent = `обновлено ${new Date().toLocaleTimeString()}`;
  } catch (e) {
    $('#foot-status').innerHTML = `<span class="bad">ошибка: ${esc(e.message)}</span>`;
  }
};
setInterval(() => { if (currentTab === 'dashboard') loaders.dashboard(); }, 3000);
loaders.dashboard();

/* ---------- хроника ---------- */
loaders.timeline = async () => {
  const hours = $('#tl-hours').value || 24;
  const kind = $('#tl-kind').value;
  try {
    const rows = await api(`/api/timeline?hours=${hours}&limit=500&kind=${encodeURIComponent(kind)}`);
    $('#tl-table tbody').innerHTML = rows.map(r => `
      <tr><td>${fmtTime(r.ts)}</td><td>${esc(r.kind)}</td><td class="nm">${esc(r.member)}</td><td>${esc(r.text)}</td></tr>`).join('')
      || '<tr><td colspan="4" class="warn">пусто</td></tr>';
    makeSortable($('#tl-table'));
    filterTableRows('#tl-table', $('#tl-q').value);
  } catch (e) { /* тихо */ }
};
$('#tl-reload').addEventListener('click', loaders.timeline);
$('#tl-hours').addEventListener('change', loaders.timeline);
$('#tl-kind').addEventListener('change', loaders.timeline);
$('#tl-q').addEventListener('input', () => filterTableRows('#tl-table', $('#tl-q').value));

/* ---------- ноды ---------- */
let ndOffset = 0; const ND_LIMIT = 100;
loaders.nodes = async () => {
  try {
    const stats = await api('/api/nodes-stats');
    $('#nd-stats').innerHTML = `
      <div class="card"><b>${stats.by_sub.reduce((a, r) => a + r.n, 0)}</b><div class="l">нод всего</div></div>
      ${stats.by_country.slice(0, 12).map(r => `<div class="card"><b>${r.n}</b><div class="l">${esc(r.country)}</div></div>`).join('')}`;
    const subs = $('#nd-sub').value;
    const q = $('#nd-q').value;
    const country = $('#nd-country').value;
    const d = await api(`/api/nodes?limit=${ND_LIMIT}&offset=${ndOffset}&sub=${encodeURIComponent(subs)}&q=${encodeURIComponent(q)}&country=${encodeURIComponent(country)}`);
    $('#nd-table tbody').innerHTML = d.nodes.map(r => `
      <tr><td class="nm">${esc(r.sub)}</td><td title="${esc(r.tag)}">${esc(r.tag)}</td><td>${esc(r.type)}</td><td>${esc(r.server)}</td><td>${esc(r.server_port)}</td><td>${esc(r.country || '')}</td></tr>`).join('')
      || '<tr><td colspan="6" class="warn">пусто</td></tr>';
    const pages = Math.ceil(d.total / ND_LIMIT) || 1;
    $('#nd-page').textContent = `${pages ? Math.floor(ndOffset / ND_LIMIT) + 1 : 0} / ${pages} (всего ${d.total})`;
    $('#nd-prev').disabled = ndOffset <= 0;
    $('#nd-next').disabled = ndOffset + ND_LIMIT >= d.total;
  } catch (e) { /* тихо */ }
};
$('#nd-reload').addEventListener('click', () => { ndOffset = 0; loaders.nodes(); });
$('#nd-prev').addEventListener('click', () => { ndOffset = Math.max(0, ndOffset - ND_LIMIT); loaders.nodes(); });
$('#nd-next').addEventListener('click', () => { ndOffset += ND_LIMIT; loaders.nodes(); });
['#nd-q', '#nd-country'].forEach(s => $(s).addEventListener('keydown', e => { if (e.key === 'Enter') { ndOffset = 0; loaders.nodes(); } }));
$('#nd-sub').addEventListener('change', () => { ndOffset = 0; loaders.nodes(); });

/* ---------- подписки ---------- */
loaders.subs = async () => {
  try {
    const rows = await api('/api/subscriptions');
    $('#subs-table tbody').innerHTML = rows.map(r => `
      <tr><td class="nm">${esc(r.name)}</td><td>${esc(r.source_kind || '—')}</td><td>${esc(r.source_path || '—')}</td><td>${esc(r.node_count ?? '—')}</td><td>${r.last_seen ? fmtTime(r.last_seen) : '—'}</td></tr>`).join('')
      || '<tr><td colspan="5" class="warn">пусто</td></tr>';
    // наполнить фильтр подписок на вкладке нод
    const sel = $('#nd-sub');
    const cur = sel.value;
    sel.innerHTML = '<option value="">все подписки</option>' + rows.map(r => `<option${r.name === cur ? ' selected' : ''}>${esc(r.name)}</option>`).join('');
  } catch (e) { /* тихо */ }
};

/* ---------- скан нод + ошибки member'ов ---------- */
loaders.scan = async () => {
  try {
    const cov = await api('/api/scan-coverage');
    $('#scan-cov tbody').innerHTML = cov.map(r => `
      <tr><td class="nm">${esc(r.member)}</td><td>${esc(r.service)}</td><td>${r.total}</td>
      <td class="${r.ok_n ? 'ok' : 'bad'}">${r.ok_n}</td>
      <td>${r.total ? Math.round(100 * r.ok_n / r.total) : 0}%</td>
      <td>${r.avg_ms != null ? Math.round(r.avg_ms) : '—'}</td></tr>`).join('')
      || '<tr><td colspan="6" class="warn">скан ещё не выполнялся</td></tr>';
  } catch (e) { /* тихо */ }
  try {
    const member = $('#me-member').value;
    const rows = await api(`/api/member-errors?hours=24&limit=300&member=${encodeURIComponent(member)}`);
    $('#me-table tbody').innerHTML = rows.map(r => `
      <tr><td>${fmtTime(r.ts)}</td><td class="nm">${esc(r.member)}</td><td class="${r.level === 'ERROR' ? 'bad' : 'warn'}">${esc(r.level)}</td>
      <td>${esc(r.tag || '')}</td><td>${esc((r.message || '').slice(0, 120))}</td></tr>`).join('')
      || '<tr><td colspan="5" class="ok">чисто</td></tr>';
    const sel = $('#me-member'); const cur = sel.value;
    const members = [...new Set(rows.map(r => r.member))].sort();
    sel.innerHTML = '<option value="">все</option>' + members.map(m => `<option${m === cur ? ' selected' : ''}>${esc(m)}</option>`).join('');
    makeSortable($('#me-table'));
    filterTableRows('#me-table', $('#me-q').value);
  } catch (e) { /* тихо */ }
};
$('#me-reload').addEventListener('click', loaders.scan);
$('#me-member').addEventListener('change', loaders.scan);
$('#me-q').addEventListener('input', () => filterTableRows('#me-table', $('#me-q').value));

/* ---------- LLM-пробы ---------- */
loaders.llm = async () => {
  try {
    const d = await api('/api/probes?hours=24');
    const targets = d.targets || [];
    $('#llm-cards').innerHTML = targets.map(t => `
      <div class="member-card">
        <h3 class="nm">${esc(t.name)} <span class="${t.ok ? 'ok' : 'bad'}">${t.ok ? '✓' : '✗'}</span></h3>
        <div class="ms">${t.ms != null ? Math.round(t.ms) + ' ms' : '—'}${t.code ? ' · HTTP ' + t.code : ''} · ${esc(t.kind || '')} · ${fmtTime(t.ts)}</div>
        ${t.error ? `<div class="ms bad" title="${esc(t.error)}">${esc(String(t.error).slice(0, 80))}</div>` : ''}
        <canvas data-spark="${esc(t.name)}"></canvas>
      </div>`).join('') || '<div class="card warn">Проб ещё не было — подождите интервал или нажмите «Пробить сейчас».</div>';
    $$('#llm-cards canvas').forEach(cv => drawSpark(cv, (d.series || {})[cv.dataset.spark]));
    $('#llm-table tbody').innerHTML = targets.map(t => `
      <tr><td class="nm">${esc(t.name)}</td><td>${esc(t.kind || '')}</td>
      <td class="${t.ok ? 'ok' : 'bad'}">${t.ok ? 'жив' : '✗ мёртв'}</td>
      <td>${t.ms != null ? Math.round(t.ms) : '—'}</td><td>${t.code ?? '—'}</td>
      <td>${fmtTime(t.ts)}</td><td title="${esc(t.url || '')}">${esc(t.error || t.url || '')}</td></tr>`).join('')
      || '<tr><td colspan="7" class="warn">пусто</td></tr>';
    makeSortable($('#llm-table'));
    const conf = d.configured || [];
    $('#llm-targets tbody').innerHTML = conf.map(t => `<tr>
      <td>${esc(t.name)}</td><td>${esc(t.kind || '')}</td>
      <td title="${esc(t.url || '')}">${esc(t.url || '')}</td>
      <td><button data-ptdel="${esc(t.name)}" title="убрать цель">✕</button></td></tr>`).join('')
      || '<tr><td colspan="4" class="hint">целей нет — добавьте адрес ниже</td></tr>';
    $$('#llm-targets button[data-ptdel]').forEach(b => b.addEventListener('click', async () => {
      try { await api('/api/probes/targets/' + encodeURIComponent(b.dataset.ptdel), {method: 'DELETE'}); loaders.llm(); }
      catch (e) { alert('ошибка: ' + e.message); }
    }));
  } catch (e) { /* тихо */ }
};
$('#llm-run').addEventListener('click', async () => {
  try { await api('/api/probes/run', { method: 'POST' }); } catch (e) { /* тихо */ }
  loaders.llm();
});
$('#llm-t-add').addEventListener('click', async () => {
  const name = $('#llm-t-name').value.trim(), url = $('#llm-t-url').value.trim();
  if (!name || !url) { alert('укажите имя и URL'); return; }
  try {
    await api('/api/probes/targets', {method: 'POST', body: JSON.stringify({name, url})});
    $('#llm-t-name').value = ''; $('#llm-t-url').value = '';
    loaders.llm();
  } catch (e) { alert('ошибка: ' + e.message); }
});
$('#llm-t-url').addEventListener('keydown', e => { if (e.key === 'Enter') $('#llm-t-add').click(); });
$('#llm-t-detect').addEventListener('click', async () => {
  try {
    const r = await api('/api/probes/detect-local?add=true', {method: 'POST'});
    if (!r.found || !r.found.length) alert('локальные LLM-серверы не найдены');
    loaders.llm();
  } catch (e) { alert('ошибка: ' + e.message); }
});
$('#llm-t-defaults').addEventListener('click', async () => {
  if (!confirm('Вернуть стандартный список целей?')) return;
  try { await api('/api/probes/targets/reset', {method: 'POST'}); loaders.llm(); }
  catch (e) { alert('ошибка: ' + e.message); }
});
setInterval(() => { if (currentTab === 'llm') loaders.llm(); }, 5000);

/* ---------- параметры ---------- */
loaders.params = async () => {
  try {
    const p = await api('/api/params');
    $('#params-pre').textContent = JSON.stringify(p, null, 2);
  } catch (e) { $('#params-pre').textContent = String(e); }
};

loaders.help = async () => {
  try {
    const r = await api('/api/help?lang=' + encodeURIComponent(LANG || 'ru'));
    const about = $('#help-about');
    about.innerHTML = `<h2 style="margin-top:0">🐱 NekoPool <small>v${esc(r.version)}</small></h2>
      <p>${esc(tr('NekoPool — пульт управления и наблюдатель за VPN-пулом proxy-pool: живая схема пула, статистика, подписки, умный выбор лучшей ноды, настройки, служба пула или встроенный супервизор, трей, веб-панель и MCP-сервер для агентов.'))}</p>
      <p><a href="${esc(r.repo)}" target="_blank" rel="noopener">${esc(r.repo.replace('https://', ''))}</a></p>`;
    $('#help-text').style.display = 'none';
    $('#help-text').dataset.loaded = '0';
    const show = (key) => () => {
      const txt = r[key] || tr('Файл документации не найден в пакете.');
      const pre = $('#help-text');
      pre.textContent = txt;
      pre.style.display = '';
      pre.scrollIntoView({behavior: 'smooth', block: 'start'});
    };
    $('#help-changelog').onclick = show('changelog');
    $('#help-doc').onclick = show('help');
  } catch (e) { $('#help-about').textContent = String(e); }
};

/* ленивая загрузка при первом открытии вкладки */
const origClick = $$('#nav button').map(b => b.dataset.tab);
$$('#nav button').forEach(btn => {
  const t = btn.dataset.tab;
  if (!loaders.__loaded) loaders.__loaded = {};
  btn.addEventListener('click', () => {
    if (!loaders.__loaded[t] && loaders[t]) { loaders.__loaded[t] = true; loaders[t](); }
  });
});

/* ---------- пульт: управление пулом, подписки, умный выбор, настройки ---------- */
const ctlMsg = t => { const el = $('#ctl-msg'); if (el) el.textContent = t; };
let ctlBusy = false;
/* поля, которые пользователь менял, но ещё не сохранял: авто-refresh их не трогает */
const ctlDirty = new Set();
let smartSitesPeriod = 'all', smartSitesFrom = '', smartSitesTo = '';
let smartBypassList = [];
const splitBypass = s => (s || '').split(/[\s,;]+/).map(x => x.trim().replace(/^https?:\/\//, '').replace(/\/.*$/, '')).filter(Boolean);
const joinBypass = arr => arr.join(', ');
const uniqBypass = arr => [...new Set(arr)];
const saveBypass = list => ctlAct(
  () => api('/api/control/settings', {method: 'PUT', body: JSON.stringify({smart_bypass: joinBypass(uniqBypass(list))})}),
  'исключения сохранены');
document.addEventListener('input', e => {
  if (e.target && e.target.id && e.target.closest && e.target.closest('#tab-control')) ctlDirty.add(e.target.id);
});
document.addEventListener('change', e => {
  if (e.target && e.target.id && e.target.closest && e.target.closest('#tab-control')) ctlDirty.add(e.target.id);
});
const setIfClean = (el, v) => { if (el && !ctlDirty.has(el.id) && document.activeElement !== el) el.value = v; };
const setCheckedIfClean = (el, v) => { if (el && !ctlDirty.has(el.id) && document.activeElement !== el) el.checked = !!v; };
async function ctlAct(fn, okMsg) {
  ctlBusy = true;
  try { await fn(); ctlDirty.clear(); ctlMsg(tr(okMsg)); await loaders.control(); }
  catch (e) { ctlMsg(tr('ошибка') + ': ' + e.message); }
  finally { ctlBusy = false; }
}
const sanitizeName = h => String(h).toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 24) || 'site';

let ctlBound = false;
function ctlBind() {
  $$('#ctl-subs input[data-sub]').forEach(cb => cb.addEventListener('change', () => ctlAct(
    () => api(`/api/control/subscriptions/${encodeURIComponent(cb.dataset.sub)}/enabled`,
              {method: 'POST', body: JSON.stringify({enabled: cb.checked})}),
    `подписка ${cb.dataset.sub}: ${cb.checked ? 'включена' : 'выключена'} (примените изменения)`)));
  $$('#ctl-subs button[data-subdel]').forEach(b => b.addEventListener('click', () => ctlAct(
    () => api(`/api/control/subscriptions/${encodeURIComponent(b.dataset.subdel)}`, {method: 'DELETE'}),
    `подписка ${b.dataset.subdel} удалена (примените изменения)`)));
  $$('#ctl-targets button[data-tpick]').forEach(b => b.addEventListener('click', () => {
    ctlMsg(`подбираю лучшую ноду для ${b.dataset.tpick}…`);
    ctlAct(() => api('/api/smart/pick', {method: 'POST',
             body: JSON.stringify({target: b.dataset.tpick, apply: true})}),
           `цель ${b.dataset.tpick}: подбор выполнен`);
  }));
  $$('#ctl-targets button[data-tclear]').forEach(b => b.addEventListener('click', () => ctlAct(
    () => api('/api/smart/assign/clear', {method: 'POST', body: JSON.stringify({target: b.dataset.tclear})}),
    `цель ${b.dataset.tclear}: назначение сброшено`)));
  $$('#ctl-targets button[data-tdel]').forEach(b => b.addEventListener('click', () => ctlAct(
    () => api(`/api/smart/targets/${encodeURIComponent(b.dataset.tdel)}`, {method: 'DELETE'}),
    `цель ${b.dataset.tdel} удалена`)));
  $$('#ctl-bypass-chips button[data-bypassdel]').forEach(b => b.addEventListener('click', () => {
    const i = parseInt(b.dataset.bypassdel, 10);
    saveBypass(smartBypassList.filter((_, k) => k !== i));
  }));
  $$('#ctl-sites button[data-siteadd]').forEach(b => b.addEventListener('click', () => {
    const host = b.dataset.siteadd;
    ctlAct(() => api('/api/smart/targets', {method: 'POST',
            body: JSON.stringify({name: sanitizeName(host), url: `https://${host}/`, hosts: host})}),
           `сайт ${host} добавлен как цель`);
  }));
}

loaders.control = async () => {
  if (!ctlBound) {
    ctlBound = true;
    const post = (path, body) => () => api(path, {method: 'POST', body: JSON.stringify(body || {})});
    const put = (path, body) => () => api(path, {method: 'PUT', body: JSON.stringify(body || {})});
    $('#ctl-reload').addEventListener('click', () => loaders.control());
    $('#ctl-apply').addEventListener('click', () => ctlAct(post('/api/control/service', {action: 'restart'}), 'proxy-pool перезапущен — изменения применены'));
    $('#ctl-start').addEventListener('click', () => ctlAct(post('/api/control/service', {action: 'start'}), 'proxy-pool запущен'));
    $('#ctl-stop').addEventListener('click', () => ctlAct(post('/api/control/service', {action: 'stop'}), 'proxy-pool остановлен'));
    $('#ctl-active').addEventListener('change', () => ctlAct(
      post('/api/control/active-count', {n: parseInt($('#ctl-active').value || '0', 10)}),
      `активных подписок: ${$('#ctl-active').value}`));
    $('#ctl-sub-add').addEventListener('click', () => ctlAct(async () => {
      const src = $('#ctl-sub-src').value.trim();
      const nm = $('#ctl-sub-name').value.trim();
      const body = /\n/.test(src) ? {sources: src} : (nm ? {name: nm, source: src} : {source: src});
      await api('/api/control/subscriptions', {method: 'POST', body: JSON.stringify(body)});
      $('#ctl-sub-name').value = ''; $('#ctl-sub-src').value = '';
    }, 'подписка(и) добавлена(ы) (примените изменения)'));
    $('#ctl-front-set').addEventListener('click', () => ctlAct(
      post('/api/control/front-port', {port: parseInt($('#ctl-front-port').value, 10)}),
      'порт выхода сохранён (примените изменения)'));
    $('#ctl-smart-en').addEventListener('change', () => ctlAct(
      post('/api/smart/enabled', {enabled: $('#ctl-smart-en').checked}),
      `умный выбор: ${$('#ctl-smart-en').checked ? 'включён' : 'выключен'}`));
    $('#ctl-smart-port').addEventListener('change', () => ctlAct(
      put('/api/control/settings', {smart_port: parseInt($('#ctl-smart-port').value, 10)}),
      'порт smart-фронта сохранён'));
    const histGear = $('#ctl-hist-gear');
    if (histGear) histGear.addEventListener('click', () => {
      const box = $('#ctl-hist-mb');
      if (!box) return;
      box.scrollIntoView({behavior: 'smooth', block: 'center'});
      box.focus({preventScroll: true});
      box.classList.remove('flash');
      void box.offsetWidth;          // перезапуск анимации
      box.classList.add('flash');
      setTimeout(() => box.classList.remove('flash'), 3400);
    });
    $('#ctl-target-add').addEventListener('click', () => ctlAct(async () => {
      await api('/api/smart/targets', {method: 'POST', body: JSON.stringify({
        name: $('#ctl-target-name').value.trim().toLowerCase(), url: $('#ctl-target-url').value.trim()})});
      $('#ctl-target-name').value = ''; $('#ctl-target-url').value = '';
    }, 'цель добавлена'));
    $('#ctl-hiddify-find').addEventListener('click', async () => {
      try { const r = await api('/api/control/hiddify'); $('#ctl-hiddify').value = r.detected || ''; ctlMsg('найден: ' + (r.detected || '—')); }
      catch (e) { ctlMsg('ошибка: ' + e.message); }
    });
    $('#ctl-save').addEventListener('click', () => ctlAct(async () => {
      const newLang = $('#ctl-lang').value || 'ru';
      await api('/api/control/pool-option', {method: 'POST', body: JSON.stringify({key: 'check_interval_sec', value: parseInt($('#ctl-check-int').value, 10)})});
      await api('/api/control/pool-option', {method: 'POST', body: JSON.stringify({key: 'check_timeout_sec', value: parseInt($('#ctl-check-to').value, 10)})});
      await api('/api/control/pool-option', {method: 'POST', body: JSON.stringify({key: 'service_check_interval_sec', value: parseInt($('#ctl-svc-int').value, 10)})});
      if ($('#ctl-check-url').value.trim()) {
        await api('/api/control/pool-option', {method: 'POST', body: JSON.stringify({key: 'check_url', value: $('#ctl-check-url').value.trim()})});
      }
      await api('/api/control/settings', {method: 'PUT', body: JSON.stringify({
        hiddify_bin: $('#ctl-hiddify').value.trim(),
        smart_interval_sec: parseInt($('#ctl-smart-int').value, 10),
        smart_top_k: parseInt($('#ctl-smart-topk').value, 10),
        auto_site_threshold: parseInt($('#ctl-threshold').value, 10),
        language: newLang,
        notifications: $('#ctl-notify').checked,
        supervisor_enabled: $('#ctl-supervisor').checked,
        history_max_mb: parseInt($('#ctl-hist-mb').value || '0', 10) || 0,
        logs_max_mb: parseInt($('#ctl-logs-mb').value || '0', 10) || 0,
        traffic_period_days: Math.max(1, Math.min(365, parseInt($('#ctl-traffic-days').value || '7', 10) || 7)),
      })});
      applyDomLang(newLang);
    }, 'настройки сохранены'));
    const addBypassFromInput = async () => {
      const add = splitBypass($('#ctl-bypass').value);
      if (!add.length) { ctlMsg('введите исключение(я)'); return; }
      $('#ctl-bypass').value = '';
      await saveBypass([...smartBypassList, ...add]);
    };
    const unitAct = action => ctlAct(post('/api/control/pool-unit', {action}),
      ({install: 'служба пула установлена и запущена', remove: 'служба пула удалена',
        enable: 'служба пула включена', disable: 'служба пула выключена'})[action] || 'служба пула: готово');
    $('#ctl-unit-install').addEventListener('click', () => unitAct('install'));
    $('#ctl-unit-remove').addEventListener('click', () => unitAct('remove'));
    $('#ctl-unit-enabled').addEventListener('change', () => unitAct($('#ctl-unit-enabled').checked ? 'enable' : 'disable'));
    $('#ctl-bypass-save').addEventListener('click', addBypassFromInput);
    $('#ctl-bypass').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); addBypassFromInput(); } });
    $('#ctl-bypass-edit').addEventListener('click', () => {
      const panel = $('#ctl-bypass-panel');
      if (panel.style.display === 'none') {
        $('#ctl-bypass-text').value = smartBypassList.join('\n');
        panel.style.display = '';
      } else { panel.style.display = 'none'; }
    });
    $('#ctl-bypass-cancel').addEventListener('click', () => { $('#ctl-bypass-panel').style.display = 'none'; });
    $('#ctl-bypass-apply').addEventListener('click', async () => {
      const list = splitBypass($('#ctl-bypass-text').value);
      $('#ctl-bypass-panel').style.display = 'none';
      await saveBypass(list);
    });
    $('#ctl-sites-period').addEventListener('change', () => {
      smartSitesPeriod = $('#ctl-sites-period').value;
      $('#ctl-sites-range').style.display = smartSitesPeriod === 'custom' ? '' : 'none';
      if (smartSitesPeriod !== 'custom') loaders.control();
    });
    $('#ctl-sites-apply').addEventListener('click', () => {
      smartSitesFrom = $('#ctl-sites-from').value;
      smartSitesTo = $('#ctl-sites-to').value;
      if (!smartSitesFrom && !smartSitesTo) { ctlMsg('укажите начало/конец периода'); return; }
      loaders.control();
    });
  }
  try {
    const sParams = new URLSearchParams({sites_period: smartSitesPeriod});
    if (smartSitesPeriod === 'custom') {
      if (smartSitesFrom) sParams.set('from_ts', Math.floor(new Date(smartSitesFrom).getTime() / 1000));
      if (smartSitesTo) sParams.set('to_ts', Math.floor(new Date(smartSitesTo).getTime() / 1000));
    }
    const [st, sm] = await Promise.all([api('/api/control/state'), api('/api/smart?' + sParams.toString())]);
    const pool = st.pool || {}, settings = st.settings || {}, svc = st.service || {};
    $('#ctl-head').textContent = `сервис: ${svc.state || '?'} · front :${pool.front_port} · подписок: ${(st.subscriptions || []).filter(s => s.enabled).length}/${(st.subscriptions || []).length}` + (st.pool_applied === false ? ' · ⚠ не применено' : '');
    const subs = st.subscriptions || [];
    $('#ctl-subs').innerHTML = subs.map(s => `
      <div style="display:flex;align-items:center;gap:8px;padding:2px 0">
        <input type="checkbox" data-sub="${esc(s.name)}" ${s.enabled ? 'checked' : ''}>
        <b>${esc(s.name)}</b>
        <span class="hint">нод ${s.nodes} · mixed ${s.mixed_port} / clash ${s.clash_port}</span>
        <span class="hint" style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(s.source || '')}</span>
        <button data-subdel="${esc(s.name)}">✕</button>
      </div>`).join('') || '<span class="warn">подписок нет</span>';
    $('#ctl-active').max = Math.max(1, subs.length);
    setIfClean($('#ctl-active'), subs.filter(s => s.enabled).length);
    $('#ctl-active-total').textContent = `из ${subs.length}`;
    setIfClean($('#ctl-front-port'), pool.front_port || '');
    if (!ctlDirty.has('ctl-smart-en') && document.activeElement !== $('#ctl-smart-en')) $('#ctl-smart-en').checked = !!settings.smart_enabled;
    setIfClean($('#ctl-smart-port'), settings.smart_port || 12336);
    const ss = sm.service || {};
    const sst = ss.stats || {};
    const trf = sm.traffic || {};
    const trBytes = Object.values(trf.members || {}).reduce((a, v) => a + (v.bytes || 0), 0);
    $('#ctl-smart-state').textContent = ss.enabled
      ? `фронт ${ss.front_running ? 'работает' : 'не запущен'}${ss.front_bound ? ', порт слушается' : ''}${ss.front_error ? ' — ' + ss.front_error : ''} · соед ${sst.connections || 0} (smart ${sst.smart || 0}, чемпион ${sst.champion || 0}${sst.direct ? ', напрямую ' + sst.direct : ''}) · активно ${trf.active != null ? trf.active : (sst.active || 0)} · ${Math.round(trBytes / 1024)} КБ`
      : 'выключен';
    smartBypassList = splitBypass(sm.bypass);
    $('#ctl-bypass-chips').innerHTML = smartBypassList.map((x, i) =>
      `<span class="chip">${esc(x)} <button data-bypassdel="${i}" title="убрать">✕</button></span>`).join('')
      || '<span class="hint">исключений нет</span>';
    if (document.activeElement !== $('#ctl-sites-period')) $('#ctl-sites-period').value = smartSitesPeriod;
    $('#ctl-sites-range').style.display = smartSitesPeriod === 'custom' ? '' : 'none';
    const health = sm.health || {};
    const mcls = m => (health[m] ? 'ok' : 'bad');
    $('#ctl-targets tbody').innerHTML = (sm.targets || []).map(t => {
      const b = (t.best || [])[0];
      const best = b
        ? `<span class="${mcls(b.member)}">${esc(b.member)}</span>:${esc(b.node)} <span class="ok">${b.ms} ms</span>`
        : '—';
      const asg = t.assign_member
        ? `<span class="${mcls(t.assign_member)}">${esc(t.assign_member)}</span>:${esc(t.assign_node)}${t.assign_ms != null ? ` <span class="ok">${t.assign_ms} ms</span>` : ''}`
        : '—';
      return `<tr>
        <td><b class="nm">${esc(t.name)}</b></td><td>${esc(t.kind || '')}</td>
        <td title="${esc(t.url || '')}">${esc((t.url || '').slice(0, 44))}</td>
        <td>${best}</td>
        <td>${asg}</td>
        <td style="white-space:nowrap">
          <button data-tpick="${esc(t.name)}">Подобрать</button>
          ${t.assign_member ? `<button data-tclear="${esc(t.name)}">Сбросить</button>` : ''}
          <button data-tdel="${esc(t.name)}" title="Удалить цель">✕</button>
        </td></tr>`;
    }).join('') || '<tr><td colspan="6" class="warn">целей нет</td></tr>';
    const sitesInfo = $('#ctl-sites-info');
    if (sitesInfo) {
      const sl = (sm.sites || []).filter(s => s.first_ts);
      if (smartSitesPeriod === 'all') {
        const first = sl.length ? Math.min(...sl.map(s => s.first_ts)) : 0;
        sitesInfo.textContent = first ? `накоплено с ${new Date(first * 1000).toLocaleDateString()}` : '';
      } else {
        sitesInfo.textContent = sl.length ? `всего за период: ${sl.reduce((a, s) => a + (s.hits || 0), 0)} обр.` : '';
      }
    }
    $('#ctl-sites').innerHTML = (sm.sites || []).slice(0, 24).map(s => {
      const aps = (s.apps || []).map(a => a.app).filter(Boolean);
      const appHtml = aps.length
        ? ` <span class="hint" title="${esc((s.apps || []).map(a => `${a.app} (${a.hits})`).join(', '))}">· ${esc(aps.join(', '))}</span>` : '';
      return `<span style="display:inline-block;margin-right:12px">${esc(s.host)} <b>${s.hits}</b>${appHtml} <button data-siteadd="${esc(s.host)}">+ цель</button></span>`;
    }).join('') || '<span class="hint">пусто</span>';
    for (const [id, v] of [['#ctl-hiddify', settings.hiddify_bin], ['#ctl-smart-int', settings.smart_interval_sec],
                           ['#ctl-smart-topk', settings.smart_top_k], ['#ctl-threshold', settings.auto_site_threshold],
                           ['#ctl-check-int', pool.check_interval_sec], ['#ctl-check-to', pool.check_timeout_sec],
                           ['#ctl-check-url', pool.check_url], ['#ctl-svc-int', pool.service_check_interval_sec],
                           ['#ctl-hist-mb', settings.history_max_mb ?? 0], ['#ctl-logs-mb', settings.logs_max_mb ?? 0],
                           ['#ctl-traffic-days', settings.traffic_period_days ?? 7]]) {
      setIfClean($(id), v ?? '');
    }
    setIfClean($('#ctl-lang'), settings.language || 'ru');
    setCheckedIfClean($('#ctl-notify'), settings.notifications);
    setCheckedIfClean($('#ctl-supervisor'), settings.supervisor_enabled);
    {
      const stor = st.storage || {};
      const fmtB = n => n >= 1073741824 ? (n / 1073741824).toFixed(2) + ' ГБ'
        : n >= 1048576 ? Math.round(n / 1048576) + ' МБ'
        : n >= 1024 ? Math.round(n / 1024) + ' КБ' : Math.round(n || 0) + ' Б';
      const sh = parseInt(settings.history_max_mb || 0, 10) || 0;
      const sl = parseInt(settings.logs_max_mb || 0, 10) || 0;
      $('#ctl-storage-info').textContent =
        `история: ${fmtB(stor.db_bytes || 0)}${sh ? ' (лимит ' + sh + ' МБ)' : ' (без лимита)'}` +
        ` · логи: ${fmtB(stor.logs_bytes || 0)}${sl ? ' (лимит ' + sl + ' МБ/файл)' : ' (без лимита)'}`;
    }
    {
      const pu = st.pool_unit || {};
      if ($('#ctl-unit-state')) {
        const inst = !!pu.installed;
        const actTxt = pu.active === 'active' ? 'активна' : (pu.active || '—');
        $('#ctl-unit-state').textContent = 'служба: ' + (inst
          ? `установлена · автозапуск: ${pu.enabled ? 'да' : 'нет'} · ${actTxt} · ${pu.path || ''}`
          : 'не установлена');
        $('#ctl-unit-install').disabled = inst;
        $('#ctl-unit-remove').disabled = !inst;
        $('#ctl-unit-enabled').disabled = !inst;
        if (document.activeElement !== $('#ctl-unit-enabled')) $('#ctl-unit-enabled').checked = !!pu.enabled;
      }
    }
    ctlBind();
  } catch (e) { ctlMsg('ошибка: ' + e.message); }
};
setInterval(() => {
  if (currentTab !== 'control' || ctlBusy) return;
  const ae = document.activeElement;
  if (ae && $('#tab-control').contains(ae) && (ae.tagName === 'INPUT' || ae.tagName === 'SELECT')) return;
  loaders.control();
}, 5000);

initI18n();
