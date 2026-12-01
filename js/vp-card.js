// vp-card.js — Volume Profile V3.1 Sentinel
// Verdict-driven card with delta, OI, funding, ADX, shape, and confidence engine

const VP_JSON_PATH = './data/vp_card.json';

// ── Verdict config ──────────────────────────────
const VERDICT_CONFIG = {
  BULLISH_ACCEPTANCE:  { icon: '🟢', cls: 'verdict--bullish',   label: 'Bullish Acceptance' },
  BEARISH_ACCEPTANCE:  { icon: '🔴', cls: 'verdict--bearish',   label: 'Bearish Acceptance' },
  UPPER_REJECTION:     { icon: '🔻', cls: 'verdict--reject-up', label: 'Upper Rejection' },
  LOWER_REJECTION:     { icon: '🔺', cls: 'verdict--reject-dn', label: 'Lower Rejection' },
  BALANCED_ROTATION:   { icon: '⚖️', cls: 'verdict--balanced',  label: 'Balanced Rotation' },
  NO_TRADE:            { icon: '⛔', cls: 'verdict--notrade',   label: 'No Trade' },
};

const CONFIDENCE_TIERS = [
  { min: 75, label: 'STRONG',     cls: 'conf--strong' },
  { min: 60, label: 'MODERATE',   cls: 'conf--moderate' },
  { min: 50, label: 'DEVELOPING', cls: 'conf--developing' },
  { min: 1,  label: 'WEAK',       cls: 'conf--weak' },
  { min: 0,  label: 'NONE',       cls: 'conf--none' },
];

const SOURCE_LABELS = {
  binance_vision: 'Binance Vision',
  binance_spot: 'Binance Spot',
  binance_fapi: 'Binance Perp',
  okx_swap: 'OKX Perp',
  unavailable: 'Unavailable',
};

// ── Format & safety helpers ──────────────────────
const escHtml = (str) => String(str ?? '')
  .replace(/&/g, '&amp;')
  .replace(/</g, '&lt;')
  .replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;')
  .replace(/'/g, '&#39;');

const fmt = (n) => n != null ? `$${Number(n).toLocaleString()}` : '—';
const fmtPct = (n) => n != null ? `${n >= 0 ? '+' : ''}${Number(n).toFixed(2)}%` : '—';
const fmtNum = (n, decimals = 1) => n != null ? Number(n).toFixed(decimals) : '—';

const fmtTime = (iso) => {
  if (!iso) return '—';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return escHtml(iso);
    return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' }) + ' ' +
           d.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'UTC' }) + ' UTC';
  } catch {
    return escHtml(iso);
  }
};

const fmtSetupType = (t) => {
  if (!t) return '';
  return String(t)
    .toLowerCase()
    .split('_')
    .map(w => w ? w[0].toUpperCase() + w.slice(1) : '')
    .join(' ');
};

const getStaleInfo = (iso) => {
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return null;
  const ageHours = (Date.now() - ts) / 3600_000;
  if (ageHours <= 2) return null;
  if (ageHours >= 24) {
    return `Stale data · ${Math.floor(ageHours / 24)}d ago`;
  }
  return `Stale data · ${Math.floor(ageHours)}h ago`;
};

// ── Context strip ────────────────────────────────
function renderContextStrip(d) {
  const shape = ['D', 'P', 'b', 'B'].includes(d.shape) ? d.shape : 'D';
  const session = d.session ? escHtml(d.session) : '—';
  const adxVal = d.adx != null ? fmtNum(d.adx, 1) : '—';
  const sizeRec = d.size_recommendation ? escHtml(String(d.size_recommendation).replace(/_/g, ' ')) : '—';

  return `
  <div class="vp-context-strip">
    <span class="vp-pill vp-pill--price" title="Latest spot BTCUSDT price">BTC ${fmt(d.btc_price)}</span>
    <span class="vp-pill vp-pill--shape-${shape}" title="Market Profile Shape (${shape})">Shape ${shape}</span>
    <span class="vp-pill" title="Active UTC market session">${session}</span>
    <span class="vp-pill" title="14-period hourly ADX trend strength">ADX ${adxVal}</span>
    <span class="vp-pill" title="Suggested position size tier">Size: ${sizeRec}</span>
  </div>`;
}

// ── Confidence bar ───────────────────────────────
function renderConfidence(score) {
  const numericScore = Number.isFinite(Number(score)) ? Number(score) : 0;
  const tier = CONFIDENCE_TIERS.find(t => numericScore >= t.min) || CONFIDENCE_TIERS[CONFIDENCE_TIERS.length - 1];
  const pct = Math.max(0, Math.min(100, numericScore));
  return `
  <div class="vp-conf-bar-wrap">
    <div class="vp-conf-header">
      <span class="vp-conf-label">Setup Confidence</span>
      <span class="vp-conf-score ${tier.cls}">${pct}% · ${tier.label}</span>
    </div>
    <div class="vp-conf-track">
      <div class="vp-conf-fill ${tier.cls}" style="width:${pct}%"></div>
    </div>
  </div>`;
}

// ── Evidence list ─────────────────────────────────
function renderEvidence(items, type) {
  if (!items || items.length === 0) return '';
  const config = {
    evidence:            { icon: '✓', cls: 'ev--for',     label: 'Evidence' },
    warnings:            { icon: '⚠', cls: 'ev--warn',    label: 'Warnings' },
    confirmation_needed: { icon: '→', cls: 'ev--pending', label: 'Confirmation Needed' },
  };
  const cfg = config[type] || { icon: '·', cls: '', label: 'Notes' };
  return `
  <div class="vp-evidence-block ${cfg.cls}">
    <div class="vp-evidence-title">${cfg.label}</div>
    ${items.map(e => `<div class="vp-evidence-row"><span class="ev-icon">${cfg.icon}</span> ${escHtml(e)}</div>`).join('')}
  </div>`;
}

// ── Trade setup ──────────────────────────────────
function renderTradeSetup(setup, label, session) {
  const dir = setup.direction === 'SHORT' ? 'SHORT' : 'LONG';
  const t1Label = escHtml(setup.t1_label || 'POC');
  const t2Label = escHtml(setup.t2_label || (dir === 'SHORT' ? 'VAL' : 'VAH'));
  const setupBadge = setup.setup_type
    ? `<span class="vp-setup-badge">${escHtml(fmtSetupType(setup.setup_type))}</span>`
    : '';
  const rrClass1 = setup.rr_t1 != null ? `<span class="trade-rr">${Number(setup.rr_t1).toFixed(2)}:1</span>` : '';
  const rrClass2 = setup.rr_t2 != null ? `<span class="trade-rr">${Number(setup.rr_t2).toFixed(2)}:1</span>` : '';
  const isPending = setup.status === 'PENDING';
  const dimClass = isPending ? ' style="opacity:0.5"' : '';
  const sessionText = session ? ` — ${escHtml(session)} Session` : '';

  return `
  <div class="vp-trade-setup"${dimClass}>
    <div class="block-title-row">
      <span class="block-title">${escHtml(label)}${sessionText}</span>
      ${setupBadge}
    </div>
    <div class="vp-trade-row" title="Suggested entry price">
      <span class="trade-label">Entry</span>
      <span class="trade-value trade-entry">${fmt(setup.entry)}</span>
    </div>
    <div class="vp-trade-row" title="First profit target">
      <span class="trade-label">T1 — ${t1Label}</span>
      <span class="trade-value trade-t1">${fmt(setup.t1)} ${rrClass1}</span>
    </div>
    <div class="vp-trade-row" title="Second profit target">
      <span class="trade-label">T2 — ${t2Label}</span>
      <span class="trade-value trade-t2">${fmt(setup.t2)} ${rrClass2}</span>
    </div>
    <div class="vp-trade-row" title="Stop loss">
      <span class="trade-label">Stop</span>
      <span class="trade-value trade-stop">${fmt(setup.stop_loss)}</span>
    </div>
    ${setup.invalidation != null ? `
    <div class="vp-trade-row" title="Invalidation level">
      <span class="trade-label">Invalidation</span>
      <span class="trade-value" style="color:#6b7280">${fmt(setup.invalidation)}</span>
    </div>` : ''}
  </div>`;
}

// ── Metrics bar ───────────────────────────────────
function renderMetricsBar(d) {
  const deltaCls = (v) => v == null ? '' : (Number(v) >= 0 ? 't-green' : 't-red');
  const devPoc = d.developing_poc || 'flat';
  const pocCls = devPoc === 'rising' ? 't-green' : devPoc === 'falling' ? 't-red' : '';

  return `
  <div class="vp-metrics-bar">
    <div class="vp-metric" title="24h spot taker buy/sell delta">
      <span class="met-label">Spot Δ</span>
      <span class="met-value ${deltaCls(d.spot_delta_pct)}">${fmtPct(d.spot_delta_pct)}</span>
    </div>
    <div class="vp-metric" title="24h perpetual futures taker buy/sell delta">
      <span class="met-label">Perp Δ</span>
      <span class="met-value ${deltaCls(d.perp_delta_pct)}">${fmtPct(d.perp_delta_pct)}</span>
    </div>
    <div class="vp-metric" title="1-hour open interest change">
      <span class="met-label">OI Δ</span>
      <span class="met-value ${deltaCls(d.oi_change_pct)}">${fmtPct(d.oi_change_pct)}</span>
    </div>
    <div class="vp-metric" title="Current perpetual funding rate">
      <span class="met-label">Funding</span>
      <span class="met-value">${d.funding_rate != null ? `${Number(d.funding_rate).toFixed(4)}%` : '—'}</span>
    </div>
    <div class="vp-metric" title="Developing POC migration direction">
      <span class="met-label">POC</span>
      <span class="met-value ${pocCls}">${escHtml(devPoc)}</span>
    </div>
  </div>`;
}

// ── Invalidation / Target bar ─────────────────────
function renderInvTarget(verdict) {
  if (!verdict || verdict.verdict === 'NO_TRADE' || verdict.verdict === 'BALANCED_ROTATION') return '';
  return `
  <div class="vp-inv-target">
    <div class="vp-it-row">
      <span class="it-label">Invalidation</span>
      <span class="it-value">${escHtml(verdict.invalidation || '—')}</span>
    </div>
    ${verdict.target ? `
    <div class="vp-it-row">
      <span class="it-label">Target</span>
      <span class="it-value t-green">${escHtml(verdict.target)}</span>
    </div>` : ''}
  </div>`;
}

// ── Main render ──────────────────────────────────
function renderVPCard(raw, mountId = 'vp-card-mount') {
  const d = raw.vp_card || {};
  const verdict = d.verdict || {};
  const verdictKey = verdict.verdict || 'NO_TRADE';
  const vc = VERDICT_CONFIG[verdictKey] || VERDICT_CONFIG.NO_TRADE;
  const setups = d.trade_setups || [];
  const direction = d.direction || 'NEUTRAL';
  const staleText = getStaleInfo(d.last_updated);

  // Trade block — hidden on NO_TRADE / BALANCED_ROTATION
  let tradeBlock = '';
  const showTrade = verdictKey !== 'NO_TRADE' && verdictKey !== 'BALANCED_ROTATION';
  if (showTrade && setups.length === 2) {
    tradeBlock = `
  <div class="vp-trade-block">
    ${renderTradeSetup(setups[0], '🔵 LONG Setup', d.session)}
    ${renderTradeSetup(setups[1], '🔴 SHORT Setup', d.session)}
  </div>`;
  } else if (showTrade && setups.length > 0) {
    tradeBlock = `
  <div class="vp-trade-block">
    ${renderTradeSetup(setups[0], `${direction} Setup`, d.session)}
  </div>`;
  }

  const hvnFormatted = d.hvn_range
    ? escHtml(String(d.hvn_range).split('-').map(p => '$' + Number(p).toLocaleString()).join('–'))
    : '—';

  const sources = d.data_sources || {};
  const spotLabel = SOURCE_LABELS[sources.spot] || sources.spot || 'Binance';
  const perpLabel = SOURCE_LABELS[sources.perp] || sources.perp || 'Perp';
  const windowHours = d.profile_window_hours || 168;

  const html = `
<div class="vp-card">

  <div class="vp-card___header">
    <span class="vp-cardtitle">Volume Profile Sentinel</span>
    <div class="vp-card___header-right">
      ${staleText ? `<span class="vp-pill vp-pill--stale">${escHtml(staleText)}</span>` : ''}
      <span class="vp-card___updated">Updated ${fmtTime(d.last_updated)}</span>
    </div>
  </div>

  ${renderContextStrip(d)}

  <!-- VERDICT BANNER -->
  <div class="vp-verdict-banner ${vc.cls}">
    <span class="verdict-icon">${vc.icon}</span>
    <div class="verdict-main">
      <span class="verdict-label">${vc.label}</span>
      <span class="verdict-status">${escHtml(verdict.status || '')}</span>
    </div>
  </div>

  <div class="vp-verdict-summary">${escHtml(verdict.summary || '')}</div>

  ${renderConfidence(verdict.confidence || 0)}

  <!-- EVIDENCE / WARNINGS -->
  ${renderEvidence(verdict.evidence, 'evidence')}
  ${renderEvidence(verdict.warnings, 'warnings')}
  ${renderEvidence(verdict.confirmation_needed, 'confirmation_needed')}

  ${renderInvTarget(verdict)}

  <!-- LEVELS GRID -->
  <div class="vp-levels">
    <div class="vp-level-item level-poc" title="Point of Control: busiest price, acts as magnet">
      <div class="level-label">POC</div>
      <div class="level-value">${fmt(d.poc)}</div>
      <div class="level-sub">Primary magnet</div>
    </div>
    <div class="vp-level-item level-vah" title="Value Area High: ceiling of fair value">
      <div class="level-label">VAH</div>
      <div class="level-value">${fmt(d.vah)}</div>
      <div class="level-sub">Touches: ${d.touch_count_vah || 0}</div>
    </div>
    <div class="vp-level-item level-val" title="Value Area Low: floor of fair value">
      <div class="level-label">VAL</div>
      <div class="level-value">${fmt(d.val)}</div>
      <div class="level-sub">Touches: ${d.touch_count_val || 0}</div>
    </div>
    <div class="vp-level-item level-hvn" title="High Volume Node: thick trading zone">
      <div class="level-label">HVN</div>
      <div class="level-value">${hvnFormatted}</div>
      <div class="level-sub">Magnet zone</div>
    </div>
  </div>

  <!-- METRICS BAR -->
  ${renderMetricsBar(d)}

  ${tradeBlock}

  ${verdictKey === 'NO_TRADE' ? `
  <div class="vp-notrade-note">
    ⛔ <strong>NO TRADE</strong> — The system is withholding a trade recommendation because evidence is conflicting or insufficient. This is a feature, not a failure. Not trading is often the best trade.
  </div>` : ''}

  ${verdictKey === 'BALANCED_ROTATION' ? `
  <div class="vp-balanced-note">
    ⚖️ <strong>BALANCED ROTATION</strong> — Price is rotating inside the 70% Value Area without a confirmed boundary rejection or breakout. Wait for a clean test of VAH/VAL or acceptance outside value.
  </div>` : ''}

  <div class="vp-links">
    <a class="vp-link-btn" href="https://aikeluargalee-tech.github.io/pipeline-dashboard-v3/market-regime/" target="_blank">↗ Market Regime</a>
  </div>

  <div id="vp-chart-container" class="vp-chart"></div>

  <div class="vp-source-footer">
    ${escHtml(windowHours)}h rolling 1h profile · Spot: ${escHtml(spotLabel)} · Perp: ${escHtml(perpLabel)}
  </div>

</div>`;

  const mount = document.getElementById(mountId);
  if (mount) mount.innerHTML = html;

  if (raw.chart_data && raw.chart_data.bins) {
    renderVPChart(raw, 'vp-chart-container');
  }
}

// ── Fetch + render ───────────────────────────────
async function loadVPCard(mountId = 'vp-card-mount') {
  try {
    const res = await fetch(`${VP_JSON_PATH}?t=${Date.now()}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderVPCard(data, mountId);
  } catch (err) {
    const mount = document.getElementById(mountId);
    if (mount) mount.innerHTML =
      `<div class="vp-card" style="color:#f87171;padding:20px">VP card load failed: ${escHtml(err.message)}</div>`;
  }
}

loadVPCard();
setInterval(() => loadVPCard(), 60_000);
