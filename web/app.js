/* NekoPool UI — vanilla JS, без зависимостей. */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

async function api(path, opts) {
  opts = opts || {};
  const method = (opts.method || 'GET').toUpperCase();
  if (method !== 'GET' && method !== 'HEAD') {
    opts.headers = Object.assign({'X-NekoPool-Client': '1'}, opts.headers || {});
  }
  const res = await fetch(path, opts);
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json();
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
      ? `Чемпион: <b>${esc(champ.name)}</b> · порт ${esc(champ.port)} · EMA <b>${esc(champ.ms)} ms</b>`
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
        <h3>${esc(m.member)} <span class="${m.ok ? 'ok' : 'bad'}">${m.ok ? '✓' : '✗'}</span></h3>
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
      <tbody>${rows.map(([m, o]) => `<tr><td>${esc(m)}</td>${names.map(n => {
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
      <tr><td>${fmtTime(r.ts)}</td><td>${esc(r.kind)}</td><td>${esc(r.member)}</td><td>${esc(r.text)}</td></tr>`).join('')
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
      <tr><td>${esc(r.sub)}</td><td>${esc(r.tag)}</td><td>${esc(r.type)}</td><td>${esc(r.server)}</td><td>${esc(r.server_port)}</td><td>${esc(r.country || '')}</td></tr>`).join('')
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
      <tr><td>${esc(r.name)}</td><td>${esc(r.source_kind || '—')}</td><td>${esc(r.source_path || '—')}</td><td>${esc(r.node_count ?? '—')}</td><td>${r.last_seen ? fmtTime(r.last_seen) : '—'}</td></tr>`).join('')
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
      <tr><td>${esc(r.member)}</td><td>${esc(r.service)}</td><td>${r.total}</td>
      <td class="${r.ok_n ? 'ok' : 'bad'}">${r.ok_n}</td>
      <td>${r.total ? Math.round(100 * r.ok_n / r.total) : 0}%</td>
      <td>${r.avg_ms != null ? Math.round(r.avg_ms) : '—'}</td></tr>`).join('')
      || '<tr><td colspan="6" class="warn">скан ещё не выполнялся</td></tr>';
  } catch (e) { /* тихо */ }
  try {
    const member = $('#me-member').value;
    const rows = await api(`/api/member-errors?hours=24&limit=300&member=${encodeURIComponent(member)}`);
    $('#me-table tbody').innerHTML = rows.map(r => `
      <tr><td>${fmtTime(r.ts)}</td><td>${esc(r.member)}</td><td class="${r.level === 'ERROR' ? 'bad' : 'warn'}">${esc(r.level)}</td>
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
        <h3>${esc(t.name)} <span class="${t.ok ? 'ok' : 'bad'}">${t.ok ? '✓' : '✗'}</span></h3>
        <div class="ms">${t.ms != null ? Math.round(t.ms) + ' ms' : '—'}${t.code ? ' · HTTP ' + t.code : ''} · ${esc(t.kind || '')} · ${fmtTime(t.ts)}</div>
        ${t.error ? `<div class="ms bad" title="${esc(t.error)}">${esc(String(t.error).slice(0, 80))}</div>` : ''}
        <canvas data-spark="${esc(t.name)}"></canvas>
      </div>`).join('') || '<div class="card warn">Проб ещё не было — подождите интервал или нажмите «Пробить сейчас».</div>';
    $$('#llm-cards canvas').forEach(cv => drawSpark(cv, (d.series || {})[cv.dataset.spark]));
    $('#llm-table tbody').innerHTML = targets.map(t => `
      <tr><td>${esc(t.name)}</td><td>${esc(t.kind || '')}</td>
      <td class="${t.ok ? 'ok' : 'bad'}">${t.ok ? 'жив' : '✗ мёртв'}</td>
      <td>${t.ms != null ? Math.round(t.ms) : '—'}</td><td>${t.code ?? '—'}</td>
      <td>${fmtTime(t.ts)}</td><td title="${esc(t.url || '')}">${esc(t.error || t.url || '')}</td></tr>`).join('')
      || '<tr><td colspan="7" class="warn">пусто</td></tr>';
    makeSortable($('#llm-table'));
  } catch (e) { /* тихо */ }
};
$('#llm-run').addEventListener('click', async () => {
  try { await api('/api/probes/run', { method: 'POST' }); } catch (e) { /* тихо */ }
  loaders.llm();
});
setInterval(() => { if (currentTab === 'llm') loaders.llm(); }, 5000);

/* ---------- параметры ---------- */
loaders.params = async () => {
  try {
    const p = await api('/api/params');
    $('#params-pre').textContent = JSON.stringify(p, null, 2);
  } catch (e) { $('#params-pre').textContent = String(e); }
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
