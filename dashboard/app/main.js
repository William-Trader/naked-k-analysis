import { get, post, connect } from './api.js';
import { state, patch, subscribe } from './store.js';
import { initChart, setPayload, refit, updateLayers, downloadChart, focusPrice, focusChartEvent } from './chart.js';
import { renderPanels } from './panels.js';
import { bootModals, openUniverse, openSettings, bindSettings } from './settings.js';
import { fmtPrice, pct, colorOf, marketCN, esc, dirCN, timeHM } from './format.js';

import { bindResearch } from './research.js';
import { bindDecision, renderReplay } from './decision.js';
import { bindWorkstation } from './workstation.js';

const $ = id => document.getElementById(id);
let streamClose = null;
const inFlight = new Map();
const views = new Map();
const loadingViews = new Map();
let workstation;
const allowedIntervals = ['1m', '5m', '15m', '30m', '1h', '4h', '1d'];
const PREFERENCES = 'nka-chart-layers-v1';

function openInspectorPanel(name) {
  state.panel = name;
  for (const item of $('inspector-nav').querySelectorAll('button')) {
    item.setAttribute('aria-pressed', String(item.dataset.panel === name));
  }
  $('side-scroll').scrollTop = 0;
  renderPanels($('side-scroll'), state);
  if (window.matchMedia('(max-width:1020px)').matches) {
    document.querySelector('.side-pane')?.scrollIntoView({ block: 'start' });
  }
}

function supported(symbol) {
  const intervals = state.universe.find(item => item.symbol === symbol)?.intervals || allowedIntervals;
  return allowedIntervals.filter(item => intervals.includes(item));
}

function viewKey(symbol, interval) { return `${symbol}:${interval}`; }

function refreshView() {
  const symbol = state.active, interval = state.interval;
  const existing = state.symbols[symbol]?.intervals?.[interval];
  if (existing && !existing.error) return;
  const key = viewKey(symbol, interval);
  if (loadingViews.has(key) || Date.now() - (views.get(key)?.updated || 0) < 30_000) return;
  const job = get('/api/chart', { symbol, interval })
    .then(result => ({ ...result, updated: Date.now() }))
    .catch(() => ({ error: '行情暂不可用', updated: Date.now() }))
    .then(result => {
      if (views.size >= 40 && !views.has(key)) views.delete(views.keys().next().value);
      views.set(key, result);
    }).finally(() => {
      loadingViews.delete(key);
      if (key === viewKey(state.active, state.interval)) render(state);
    });
  loadingViews.set(key, job);
}


function parseHash() {
  const m = location.hash.match(/^#\/([A-Za-z0-9_.:^=\-]{1,32})(?:\/(1m|5m|15m|30m|1h|4h|1d))?/);
  if (m) {
    state.active = m[1].toUpperCase();
    if (m[2]) state.interval = m[2];
  }
}

function setHash() {
  const h = `#/${state.active}/${state.interval}`;
  if (location.hash !== h) history.replaceState(null, '', h);
}

async function boot() {
  initChart();
  parseHash();
  bindUI();
  bindResearch((symbol, tf, trade) => {
    workstation.stop(false);
    state.active = symbol;
    state.interval = tf;
    setHash();
    workstation.start(trade.signal_at, trade);
  });
  bindDecision(openSettings);
  workstation = bindWorkstation({current: () => ({symbol:state.active, tf:state.interval}),
    update: () => render(state), toast});
  subscribe(render);
  try {
    await bootModals();
    const [uni, settings, llm] = await Promise.all([
      get('/api/universe'), get('/api/settings'), get('/api/llm/status')
    ]);
    patch({ universe: uni.universe || [], settings, llm });
    if (!state.interval) state.interval = (settings.intervals || ['4h'])[0];
    await loadOverview();
    if (!state.symbols[state.active]) {
      const first = (settings.active_symbols || [])[0];
      if (first) { state.active = first; await loadSymbol(first); }
    }
    tickClock();
    setInterval(tickClock, 1000);
    startStream();
    window.addEventListener('pagehide', () => streamClose?.());
    window.addEventListener('pageshow', e => { if (e.persisted) startStream(); });
    setInterval(refreshActive, 25000);
    render(state);
    const qp = new URLSearchParams(location.search);
    if (qp.get('llm') === '1' || qp.get('setup') === '1') {
      await openSettings('model');
      setTimeout(() => {
        const el = document.getElementById('llm-key-input');
        if (el) { el.focus(); el.scrollIntoView({ block: 'center' }); }
      }, 200);
    }
  } catch (e) {
    patch({ lastError: String(e) });
    $('chart-empty').hidden = false;
    $('chart-empty').textContent = e.message.includes('HTTP 401')
      ? '需要访问令牌。请使用带 token 的终端访问链接重新打开。'
      : '初始化失败：' + e.message;
  }
}

async function loadOverview() {
  const syms = (state.settings.active_symbols || []).join(',');
  const ivs = (state.settings.mode === 'single')
    ? [state.settings.single_interval || '4h']
    : (state.settings.intervals || ['4h', '15m']);
  const r = await get('/api/overview', { symbols: syms, intervals: ivs.join(',') });
  const merged = Object.assign({}, state.symbols, r.symbols || {});
  patch({ symbols: merged, settings: r.settings || state.settings });
}

function loadSymbol(sym, force = false) {
  if (!sym) return Promise.resolve();
  if (!force && inFlight.has(sym)) return inFlight.get(sym);
  const request = get('/api/symbol', { symbol: sym, force: force ? 1 : 0 })
    .then(payload => {
      if (inFlight.get(sym) !== request) return;
      patch({ symbols: { ...state.symbols, [sym]: payload } });
    })
    .catch(error => {
      if (state.active === sym) toast('读取行情失败：' + error.message, 'err');
    })
    .finally(() => {
      if (inFlight.get(sym) === request) inFlight.delete(sym);
    });
  inFlight.set(sym, request);
  return request;
}

function refreshActive() {
  if (document.hidden) return;
  loadSymbol(state.active);
  refreshView();
}

function startStream() {
  if (streamClose) streamClose();
  let pending = null;
  streamClose = connect((ev, data) => {
    if (ev === 'symbol') {
      if (data.symbol !== state.active) return;
      const cur = state.symbols[state.active];
      if (cur) {
        const next = Object.assign({}, cur, {
          price: data.price ?? cur.price,
          plan: Object.hasOwn(data, "plan") ? data.plan : cur.plan,
          combined: data.combined ?? cur.combined
        });
        patch({ symbols: Object.assign({}, state.symbols, { [state.active]: next }) });
      }
      clearTimeout(pending);
      pending = setTimeout(() => loadSymbol(state.active), 1200);
    } else if (ev === 'plan') {
      if (!data.symbol || data.symbol === state.active) {
        clearTimeout(pending);
        pending = setTimeout(() => loadSymbol(state.active), 900);
      }
    } else if (ev === 'settings') {
      patch({ settings: data });
    } else if (ev === 'llm') {
      patch({ llm: data });
    }
  }, ok => patch({ connected: ok }));
}

function bindUI() {
  $('sym-rail').addEventListener('click', e => {
    const b = e.target.closest('button.tab');
    if (!b) return;
    switchSymbol(b.dataset.sym);
  });
  $('tf-rail').addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    setIntervalTF(b.dataset.tf);
  });
  $('chart-flags').addEventListener('change', e => {
    const cb = e.target.closest('input[data-layer]');
    if (!cb) return;
    updateLayers({ [cb.dataset.layer]: cb.checked });
    try {
      localStorage.setItem(PREFERENCES, JSON.stringify(Object.fromEntries(
        [...$('chart-flags').querySelectorAll('input[data-layer]')].map(item => [item.dataset.layer, item.checked])
      )));
    } catch (_) { /* Storage may be disabled. */ }
  });
  try {
    const prefs = JSON.parse(localStorage.getItem(PREFERENCES) || '{}');
    for (const input of $('chart-flags').querySelectorAll('input[data-layer]')) {
      if (typeof prefs[input.dataset.layer] === 'boolean') input.checked = prefs[input.dataset.layer];
      updateLayers({ [input.dataset.layer]: input.checked });
    }
  } catch (_) { /* Defaults remain available. */ }
  $('btn-refit').addEventListener('click', refit);
  $('btn-snapshot').addEventListener('click', () => {
    if (!downloadChart()) toast('图表没有可导出的数据', 'err');
  });
  $('btn-expand').addEventListener('click', () => {
    const on = document.body.classList.toggle('chart-expanded');
    $('btn-expand').setAttribute('aria-pressed', String(on));
  });
  $('btn-usage').addEventListener('click', () => openInspectorPanel('usage'));
  $('inspector-nav').addEventListener('click', e => {
    const button = e.target.closest('[data-panel]');
    if (!button) return;
    if (workstation?.replay()) return;
    openInspectorPanel(button.dataset.panel);
  });
  $('btn-reanalyze').addEventListener('click', () => analyzeNow());
  $('side-scroll').addEventListener('click', onPanelClick);
  window.addEventListener('hashchange', () => {
    workstation?.stop(false);
    parseHash();
    if (!state.symbols[state.active]) loadSymbol(state.active);
    render(state);
  });
  bindSettings({
    onSettingsSaved: async () => {
      views.clear();
      await loadOverview();
      const active = state.settings.active_symbols || [];
      if (!active.includes(state.active) && active.length) {
        state.active = active[0];
      }
      await loadSymbol(state.active, true);
      render(state);
    }
  });
  window.addEventListener('keydown', e => {
    if (document.querySelector('dialog[open],.modal:not([hidden])')) return;
    if (e.key === 'Escape' && document.body.classList.contains('chart-expanded')) {
      $('btn-expand').click();
      return;
    }
    if (!(e.target instanceof HTMLElement) || e.target.matches('input,textarea,select,button,a')) return;
    if (e.key === '1') setIntervalTF('15m');
    if (e.key === '2') setIntervalTF('4h');
    if (e.key === '3') setIntervalTF('1d');
    if (e.key === '/') { e.preventDefault(); openUniverse(); }
    if (e.key.toLowerCase() === 'r') analyzeNow();
  });
}

async function switchSymbol(sym) {
  if (!sym || sym === state.active) return;
  workstation?.stop(false);
  state.active = sym;
  if (!supported(sym).includes(state.interval)) state.interval = supported(sym)[0] || '4h';
  setHash();
  render(state);
  if (!state.symbols[sym]) await loadSymbol(sym);
  render(state);
}

function setIntervalTF(tf) {
  if (!supported(state.active).includes(tf) || tf === state.interval) return;
  workstation?.stop(false);
  state.interval = tf;
  setHash();
  render(state);
}

let toastTimer = null;
function toast(msg, kind = 'ok') {
  const el = $('toast');
  if (!el) return;
  el.textContent = msg;
  el.className = 'toast ' + kind;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 4500);
}

async function analyzeNow() {
  const btn = $('btn-reanalyze');
  if (btn.disabled) return;
  const symbol = state.active;
  inFlight.delete(symbol);
  if (btn) { btn.disabled = true; btn.textContent = '分析中…'; }
  try {
    const p = await post('/api/analyze', { symbol });
    if (p && p.error) {
      toast('分析失败：' + p.error, 'err');
      return;
    }
    patch({ symbols: Object.assign({}, state.symbols, { [symbol]: p }) });
    const c = p.combined || {};
    toast(`分析完成 · ${c.direction_cn || '中性'} · 置信 ${c.confidence ?? '—'} · ${new Date().toLocaleTimeString('zh-CN', {hour12:false})}`);
  } catch (e) {
    console.error(e);
    toast('分析请求失败：' + e.message, 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '重新分析'; }
  }
}

async function onPanelClick(e) {
  const btn = e.target.closest('[data-act]');
  if (!btn) return;
  const act = btn.dataset.act;
  if (act === 'analyze') return analyzeNow();
  if (act === 'void-plan') {
    if (!confirm('作废这条计划？')) return;
    try {
      const result = await post('/api/plan/action', { plan_id: Number(btn.dataset.id), action: 'void' });
      if (result.error) throw new Error(result.error);
      await loadSymbol(result.plan.symbol);
    } catch (error) {
      toast('计划作废失败：' + error.message, 'err');
    }
    return;
  }
  if (act === 'right-interval') {
    setIntervalTF(btn.dataset.tf);
    $('inspector-nav').querySelector('[data-panel=structure]').click();
    return;
  }
  if (act === 'focus-chart-event') { focusChartEvent(Number(btn.dataset.time), Number(btn.dataset.price)); return; }
  if (act === 'focus-price') { focusPrice(Number(btn.dataset.price)); return; }
  if (act === 'llm-annotate') {
    const symbol = state.active;
    btn.disabled = true; btn.textContent = '生成中…';
    try {
      const r = await post('/api/llm/annotate', { symbol });
      const notes = Object.assign({}, state.llmNotes, { [symbol]: r });
      patch({ llmNotes: notes });
    } catch (err) {
      patch({ llmNotes: Object.assign({}, state.llmNotes, { [symbol]: { error: String(err) } }) });
    } finally {
      btn.disabled = false; btn.textContent = '生成解读';
    }
    return;
  }
  if (act === 'open-settings') return openSettings();
  if (act === 'llm-key') {
    await openSettings('model');
    setTimeout(() => {
      const el = document.getElementById('llm-key-input');
      if (el) { el.focus(); el.scrollIntoView({ block: 'center' }); }
    }, 120);
    return;
  }
}

function tickClock() {
  const d = new Date();
  $('clock').textContent = d.toLocaleTimeString('zh-CN', { hour12: false });
}

function render(st) {
  const p = st.symbols[st.active];
  const timeframe = st.interval;
  const replay = workstation?.replay();
  if (replay && (replay.symbol !== st.active || replay.tf !== timeframe)) workstation.stop(false);
  const session = workstation?.replay();
  $('drawbar').hidden = $('inspector-nav').inert = $('btn-reanalyze').disabled = !!session;
  $('chart-stage').parentElement.classList.toggle('replaying', !!session);
  if (session) {
    const frame = session.frame?.data;
    renderRail(st);
    renderTop(st, {...p, change24h:null}, frame, false);
    $('freshness').textContent = 'Binance Spot · 历史回放';
    $('last-chg').textContent = '回放';
    $('side-sub').textContent = '逐时点研判';
    setPayload(frame ? {symbol:st.active,replay:true,at:session.frame.at,trade:session.trade,
      intervals:{[timeframe]:frame}} : null, timeframe);
    if (!frame) $('chart-empty').textContent = '校验冻结行情…';
    workstation.setChart(frame, st.active, timeframe, supported(st.active), false);
    renderReplay($('side-scroll'), session);
    return;
  }
  const separate = views.get(viewKey(st.active, timeframe));
  const chart = p?.intervals?.[timeframe];
  const frame = chart?.candles?.length ? chart : separate?.data;
  const displayed = workstation?.merged(frame, st.active, timeframe) || frame;
  renderRail(st);
  renderTop(st, p, frame, !chart?.candles?.length && separate?.cache_stale);
  if (frame) {
    setPayload({ ...p, symbol: st.active, intervals: { [timeframe]: displayed } }, timeframe);
    $('chart-empty').hidden = true;
  } else {
    setPayload(null, timeframe);
    $('chart-empty').textContent = separate?.error || '正在读取当前周期…';
  }
  const provider = st.universe.find(item => item.symbol === st.active)?.provider;
  const canLoadHistory = provider === 'binance' || (!provider && st.active.endsWith('USDT'));
  workstation?.setChart(displayed, st.active, timeframe, supported(st.active), canLoadHistory);
  state.currentChart = frame || null;
  renderPanels($('side-scroll'), st);
  if (!chart?.candles?.length && st.universe.length) refreshView();
  renderStatus(st, p);
}

function renderRail(st) {
  const active = st.settings.active_symbols || Object.keys(st.symbols);
  const markup = active.map(symbol => {
    const u = st.universe.find(x => x.symbol === symbol);
    const p = st.symbols[symbol];
    const selected = String(symbol === st.active);
    return `<button class="tab ${symbol === st.active ? 'on' : ''}" aria-pressed="${selected}" data-sym="${esc(symbol)}">
      <span class="watch-symbol"><b>${esc(symbol.replace('USDT', '/USDT'))}</b><small>${esc(u?.name || '')}</small></span>
      <span class="watch-price"><b>${fmtPrice(p?.price)}</b><small style="color:${colorOf(p?.change24h)}">${pct(p?.change24h)}</small></span>
    </button>`;
  }).join('');
  const el = $('sym-rail');
  if (el.dataset.content !== markup) {
    el.innerHTML = markup;
    el.dataset.content = markup;
  }
}

function renderTop(st, p, frame, stale) {
  const u = st.universe.find(item => item.symbol === st.active);
  const price = frame?.price;
  $('symbol-icon').textContent = st.active[0] || '—';
  $('sym-title').textContent = st.active.endsWith('USDT') ? st.active.replace('USDT', ' / USDT') : (p?.name || u?.name || st.active);
  $('market-tag').textContent = marketCN(p?.market || u?.market);
  $('last-price').textContent = fmtPrice(price);
  $('last-chg').textContent = (p?.change_window?.approximate ? '≈ ' : '') + pct(p?.change24h);
  $('last-chg').style.color = colorOf(p?.change24h);
  const unit = st.interval.toUpperCase();
  $('freshness').classList.toggle('stale', !!(stale || p?.cache_stale));
  $('freshness').textContent = frame ? `${stale || p?.cache_stale ? '缓存 · ' : ''}${p?.source || frame.source} · ${unit} 开盘 ${timeHM(frame.data_ts)}` : '行情读取中';
  $('watch-engine').textContent = `${st.settings.mode === 'single' ? '单周期' : '多周期'} · ${(p?.interval_order || st.settings.intervals || []).map(x => x.toUpperCase()).join(' / ')}`;
  renderTF(st);
  const live = $('live');
  live.classList.toggle('ok', !!st.connected);
  live.querySelector('span').textContent = st.connected ? '连接正常' : '轮询';
}

function renderTF(st) {
  const rail = $('tf-rail');
  const markup = supported(st.active).map(tf =>
    `<button data-tf="${esc(tf)}" aria-pressed="${tf === st.interval}" class="${tf === st.interval ? 'on' : ''}">${esc(tf.toUpperCase())}</button>`
  ).join('');
  if (rail.dataset.content !== markup) {
    rail.innerHTML = markup;
    rail.dataset.content = markup;
  }
}

function renderStatus(st, p) {
  const s = st.settings || {};
  $('st-engine').textContent = `引擎 ${s.auto_analyze ? '自动分析' : '手动'} · ${s.auto_trigger ? '自动触发' : '触发关闭'}`;
  $('st-symbols').textContent = `标的 ${(s.active_symbols || []).length}/${s.max_symbols || 6} · ${s.mode === 'single' ? '单周期' : '多周期'}`;
  const plan = p && p.plan;
  $('st-plan').textContent = plan
    ? `计划 #${plan.id} ${plan.side_cn || dirCN(plan.side)} ${plan.status_cn || plan.status}`
    : '计划 —';
  $('st-llm').textContent = st.llm && st.llm.enabled
    ? `LLM ${st.llm.model || 'on'}` : 'LLM off';
}

boot();
