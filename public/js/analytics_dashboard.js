/**
 * ConvertOS Protected Operator Analytics Dashboard
 */

const TOKEN_KEY = 'visapassportimage-metrics-token';

const els = {
  themeBtn: document.getElementById('themeToggleBtn'),
  authGate: document.getElementById('authGate'),
  authForm: document.getElementById('authForm'),
  tokenInput: document.getElementById('tokenInput'),
  authErr: document.getElementById('authErr'),
  dashMain: document.getElementById('dashMain'),
  dashMeta: document.getElementById('dashMeta'),
  daysSeg: document.getElementById('daysSeg'),
  refreshBtn: document.getElementById('refreshBtn'),
  exportCsvBtn: document.getElementById('exportCsvBtn'),
  lockBtn: document.getElementById('lockBtn'),
  kpiGrid: document.getElementById('kpiGrid'),
  qualityGrid: document.getElementById('qualityGrid'),
  dailyTrendChart: document.getElementById('dailyTrendChart'),
  funnelBars: document.getElementById('funnelBars'),
  sectionsBars: document.getElementById('sectionsBars'),
  formatsBars: document.getElementById('formatsBars'),
  countriesBars: document.getElementById('countriesBars'),
  opsTableWrap: document.getElementById('opsTableWrap'),
  topOpsTableWrap: document.getElementById('topOpsTableWrap'),
  recentTableWrap: document.getElementById('recentTableWrap'),
};

let activeDays = 30;
let activeToken = sessionStorage.getItem(TOKEN_KEY) || sessionStorage.getItem('convertos-metrics-token') || '';

function initTheme() {
  const saved = localStorage.getItem('visapassportimage-theme') || localStorage.getItem('convertos-theme');
  const preferred =
    saved || (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  document.documentElement.setAttribute('data-theme', preferred);
  els.themeBtn.addEventListener('click', () => {
    const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    localStorage.setItem('visapassportimage-theme', next);
  });
}

function el(tag, className, text) {
  const n = document.createElement(tag);
  if (className) n.className = className;
  if (text !== undefined) n.textContent = String(text);
  return n;
}

async function fetchSummary() {
  if (!activeToken) return;
  els.refreshBtn.disabled = true;
  try {
    const [sumRes, metRes] = await Promise.all([
      fetch(`/api/analytics/summary?days=${activeDays}`, {
        headers: { Authorization: `Bearer ${activeToken}` },
      }),
      fetch('/api/metrics', {
        headers: { Authorization: `Bearer ${activeToken}` },
      }),
    ]);

    if (sumRes.status === 404) {
      throw new Error('METRICS_TOKEN is not configured on this server yet.');
    }
    if (sumRes.status === 401) {
      sessionStorage.removeItem(TOKEN_KEY);
      activeToken = '';
      showAuthError('Invalid METRICS_TOKEN. Please try again.');
      showGate();
      return;
    }
    if (!sumRes.ok) {
      throw new Error(`Failed to load analytics (${sumRes.status}).`);
    }

    const summary = await sumRes.json();
    const metrics = metRes.ok ? await metRes.json() : {};
    sessionStorage.setItem(TOKEN_KEY, activeToken);
    els.authGate.classList.add('hidden');
    els.dashMain.classList.remove('hidden');
    els.authErr.classList.add('hidden');
    renderDashboard(summary, metrics);
  } catch (err) {
    showAuthError(err instanceof Error ? err.message : 'Unable to load analytics.');
  } finally {
    els.refreshBtn.disabled = false;
  }
}

function showAuthError(msg) {
  els.authErr.textContent = msg;
  els.authErr.classList.remove('hidden');
}

function showGate() {
  els.dashMain.classList.add('hidden');
  els.authGate.classList.remove('hidden');
}

function renderDashboard(s, m) {
  const u = s.users || {};
  const storageInfo = m.storageBackend || 'local-disk';
  const dbLabel =
    s.analyticsBackend === 'postgresql'
      ? 'PostgreSQL (Persistent)'
      : s.analyticsPersistent === false
        ? 'SQLite (Ephemeral on Render Free Tier)'
        : 'SQLite (Local)';
  const ph = s.posthogEnabled ? ' · PostHog Sync ON' : '';
  els.dashMeta.textContent = `Window: Last ${s.windowDays}d · Analytics DB: ${dbLabel} · File Storage: ${storageInfo}${ph} · Active Uploads: ${m.activeUploads ?? 0}`;

  // 1. KPI Cards
  els.kpiGrid.innerHTML = '';
  const kpis = [
    { label: `Unique Users (${s.windowDays}d)`, val: u.uniqueWindow ?? 0, sub: `${u.uniqueAllTime ?? 0} all-time` },
    { label: 'Today (DAU)', val: u.dauToday ?? 0, sub: `${u.wau7d ?? 0} in last 7d` },
    { label: 'Active Now (15m)', val: u.activeNow15m ?? 0, sub: 'Live visitors' },
    { label: 'Portal Visits', val: u.totalVisits ?? 0, sub: `${u.returningUsers ?? 0} returning` },
    { label: 'Total Events', val: u.totalEvents ?? 0, sub: `${u.newUsers ?? 0} single-day` },
    { label: 'Security Blocks', val: (m.magicByteRejections || 0) + (m.rateLimitRejections || 0), sub: `${m.purgedUploads || 0} TTL purged` },
  ];
  for (const k of kpis) {
    const card = el('div', 'an-kpi');
    card.append(
      el('div', 'an-kpi-label', k.label),
      el('div', 'an-kpi-val', k.val.toLocaleString()),
      el('div', 'an-kpi-sub', k.sub)
    );
    els.kpiGrid.appendChild(card);
  }

  // 1b. Output Verification & Quality KPIs
  const q = s.quality || {};
  els.qualityGrid.innerHTML = '';
  const qualityKpis = [
    {
      label: 'Verified Pass Rate',
      val: `${q.passRatePct ?? 100}%`,
      sub: `${q.passedOutputs ?? 0} of ${q.totalVerifiedOutputs ?? 0} verified exports`,
    },
    {
      label: 'Outputs Audited',
      val: (q.totalVerifiedOutputs ?? 0).toLocaleString(),
      sub: 'Server parameter checks',
    },
    {
      label: 'Photo Advisories',
      val: (q.advisoryOutputs ?? 0).toLocaleString(),
      sub: 'Non-blocking helpful tips',
    },
    {
      label: 'Verify Tool Audits',
      val: (q.verifyToolChecks ?? 0).toLocaleString(),
      sub: `${q.verifyToolPassed ?? 0} compliant (/verify)`,
    },
  ];
  for (const k of qualityKpis) {
    const card = el('div', 'an-kpi');
    card.append(
      el('div', 'an-kpi-label', k.label),
      el('div', 'an-kpi-val', k.val),
      el('div', 'an-kpi-sub', k.sub)
    );
    els.qualityGrid.appendChild(card);
  }

  // 2. Daily Trend Bar Chart
  els.dailyTrendChart.innerHTML = '';
  const trend = s.dailyTrend || [];
  if (trend.length === 0) {
    els.dailyTrendChart.appendChild(el('div', 'an-empty', 'No daily traffic recorded in this window yet.'));
  } else {
    const wrap = el('div', 'an-trend-wrap');
    const maxU = Math.max(1, ...trend.map((d) => d.uniqueUsers));
    for (const d of trend.slice(-14)) {
      const col = el('div', 'an-trend-col');
      const bar = el('div', 'an-trend-bar');
      bar.style.height = `${Math.max(8, Math.round((d.uniqueUsers / maxU) * 100))}%`;
      bar.title = `${d.date}: ${d.uniqueUsers} users, ${d.visits} visits, ${d.operations} operations`;
      const lbl = el('div', 'an-trend-lbl', d.date.slice(5));
      col.append(bar, lbl);
      wrap.appendChild(col);
    }
    els.dailyTrendChart.appendChild(wrap);
  }

  // 3. Funnel Bars
  const funnel = s.funnel || [];
  const fMax = Math.max(1, funnel[0]?.uniqueUsers || 1);
  renderBars(
    els.funnelBars,
    funnel.map((f) => ({
      name: f.stage,
      meta: `${f.uniqueUsers} users (${Math.round((f.uniqueUsers / fMax) * 100)}%)`,
      pct: Math.round((f.uniqueUsers / fMax) * 100),
      green: true,
    }))
  );

  // 4. Sections Accessed
  const secs = s.sections || [];
  const sMax = Math.max(1, ...secs.map((x) => x.views));
  renderBars(
    els.sectionsBars,
    secs.map((x) => ({
      name: x.section,
      meta: `${x.uniqueUsers} users · ${x.views} views`,
      pct: Math.round((x.views / sMax) * 100),
    })),
    'No section views recorded yet.'
  );

  // 5. Formats & Passport Countries
  const fmts = s.formats || [];
  const fmtMax = Math.max(1, ...fmts.map((x) => x.count));
  renderBars(
    els.formatsBars,
    fmts.slice(0, 8).map((x) => ({
      name: `Format · ${x.format.toUpperCase()}`,
      meta: `${x.uniqueUsers} users · ${x.count} jobs`,
      pct: Math.round((x.count / fmtMax) * 100),
    })),
    'No format operations recorded yet.'
  );

  const countries = s.passportCountries || [];
  const cMax = Math.max(1, ...countries.map((x) => x.count));
  renderBars(
    els.countriesBars,
    countries.slice(0, 8).map((x) => ({
      name: `Passport/Visa · ${x.country}`,
      meta: `${x.uniqueUsers} users · ${x.count} photos`,
      pct: Math.round((x.count / cMax) * 100),
      green: true,
    })),
    ''
  );

  // 6. Operations Table
  renderTable(
    els.opsTableWrap,
    ['Operation', 'Users', 'Count', 'Avg ms', 'Errors'],
    (s.operations || []).map((o) => [
      o.eventType,
      o.uniqueUsers,
      o.count,
      o.avgMs > 0 ? `${Math.round(o.avgMs)} ms` : '—',
      o.errors,
    ]),
    'No operations recorded yet.'
  );

  // 7. Top Specific Workflows
  renderTable(
    els.topOpsTableWrap,
    ['Workflow / Spec', 'Type', 'Users', 'Count'],
    (s.topOperations || []).slice(0, 12).map((o) => [o.operation, o.eventType, o.uniqueUsers, o.count]),
    'No workflow details recorded yet.'
  );

  // 8. Recent Events
  renderTable(
    els.recentTableWrap,
    ['Time', 'Visitor', 'Event', 'Section', 'Workflow', 'Format', 'Latency'],
    (s.recentEvents || []).map((r) => [
      new Date(r.timestamp * 1000).toLocaleTimeString(),
      r.visitor,
      r.eventType,
      r.section,
      r.operation || '—',
      r.format ? r.format.toUpperCase() : '—',
      r.durationMs > 0 ? `${r.durationMs} ms` : '—',
    ]),
    'No recent activity yet.'
  );
}

function renderBars(container, rows, emptyMsg = 'No data yet.') {
  container.innerHTML = '';
  if (!rows.length) {
    if (emptyMsg) container.appendChild(el('div', 'an-empty', emptyMsg));
    return;
  }
  for (const r of rows) {
    const row = el('div', 'an-bar-row');
    const top = el('div', 'an-bar-top');
    top.append(el('span', 'an-bar-name', r.name), el('span', 'an-bar-meta', r.meta));
    const track = el('div', 'an-bar-track');
    const fill = el('div', `an-bar-fill${r.green ? ' green' : ''}`);
    fill.style.width = `${Math.max(4, Math.min(100, r.pct))}%`;
    track.appendChild(fill);
    row.append(top, track);
    container.appendChild(row);
  }
}

function renderTable(container, headers, rows, emptyMsg) {
  container.innerHTML = '';
  if (!rows.length) {
    container.appendChild(el('div', 'an-empty', emptyMsg));
    return;
  }
  const tbl = el('table', 'an-table');
  const thead = el('thead');
  const htr = el('tr');
  for (const h of headers) htr.appendChild(el('th', '', h));
  thead.appendChild(htr);
  tbl.appendChild(thead);

  const tbody = el('tbody');
  for (const r of rows) {
    const tr = el('tr');
    for (const cell of r) tr.appendChild(el('td', '', cell));
    tbody.appendChild(tr);
  }
  tbl.appendChild(tbody);
  container.appendChild(tbl);
}

async function exportCsv() {
  if (!activeToken) return;
  const res = await fetch(`/api/analytics/export.csv?days=${activeDays}`, {
    headers: { Authorization: `Bearer ${activeToken}` },
  });
  if (!res.ok) return;
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `visapassportimage-analytics-${activeDays}d.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

els.authForm.addEventListener('submit', (e) => {
  e.preventDefault();
  activeToken = els.tokenInput.value.trim();
  if (activeToken) fetchSummary();
});

els.daysSeg.querySelectorAll('[data-days]').forEach((btn) => {
  btn.addEventListener('click', () => {
    activeDays = Number(btn.dataset.days || 30);
    els.daysSeg.querySelectorAll('[data-days]').forEach((b) => b.classList.toggle('active', b === btn));
    fetchSummary();
  });
});

els.refreshBtn.addEventListener('click', fetchSummary);
els.exportCsvBtn.addEventListener('click', exportCsv);
els.lockBtn.addEventListener('click', () => {
  sessionStorage.removeItem(TOKEN_KEY);
  activeToken = '';
  els.tokenInput.value = '';
  showGate();
});

initTheme();
if (activeToken) {
  fetchSummary();
}
