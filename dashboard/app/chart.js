import { fmtPrice, pct, colorOf, timeFull, chartTime, chartTick } from './format.js';
import { atTime } from './indicators.js';
import { createDrawings } from './drawing.js';

import { chartTheme, palette } from './appearance.js';

let C = palette();

let chart = null, candles = null, e20 = null, e50 = null, volume = null;
let wrap = null, overlay = null, ctx = null, ohlcEl = null;
let payload = null, interval = '4h';
let layers = { structure: true, patterns: true, pa: true, zones: true, plan: true, ema: true, volume: true };
let closeLine = null, style = 'candle';
let lastKey = '';
let lastBars = null;
let focusedLine = null;
const labels = [];
let ro = null;
let drawings = null;

function autoFmt(p) {
  if (p === null || p === undefined) return '';
  const a = Math.abs(p);
  if (a >= 1000) return p.toFixed(1);
  if (a >= 10) return p.toFixed(2);
  if (a >= 1) return p.toFixed(3);
  return p.toFixed(4);
}

export function initChart() {
  wrap = document.getElementById('chart-wrap');
  overlay = document.getElementById('overlay');
  ohlcEl = document.getElementById('ohlc');
  ctx = overlay.getContext('2d');
  const el = document.getElementById('chart');
  if (!window.LightweightCharts) {
    document.getElementById('chart-empty').hidden = false;
    document.getElementById('chart-empty').textContent = '图表库未加载';
    return;
  }
  const theme = chartTheme(C);
  chart = LightweightCharts.createChart(el, {
    autoSize: true,
    layout: {
      ...theme.layout, fontSize: 10,
      fontFamily: 'Inter, -apple-system, "PingFang SC", sans-serif'
    },
    grid: theme.grid,
    rightPriceScale: {
      borderColor: C.line, scaleMargins: { top: 0.06, bottom: 0.22 },
      entireTextOnly: false
    },
    timeScale: {
      borderColor: C.line, timeVisible: true, secondsVisible: false,
      rightOffset: 10, barSpacing: 8, minBarSpacing: 2, tickMarkFormatter: chartTick
    },
    crosshair: {
      mode: 0,
      vertLine: {...theme.crosshair.vertLine,width:1,style:2},
      horzLine: {...theme.crosshair.horzLine,width:1,style:2}
    },
    localization: { priceFormatter: autoFmt, timeFormatter: chartTime },
    handleScroll: true, handleScale: true
  });

  candles = chart.addCandlestickSeries({
    upColor: C.up, downColor: C.down, borderUpColor:C.up,borderDownColor:C.down,borderVisible: false,
    wickUpColor: C.up, wickDownColor: C.down,
    priceLineVisible: false, lastValueVisible: true
  });
  closeLine = chart.addLineSeries({ color: C.gold, lineWidth: 2, visible: false,
    priceLineVisible: false, lastValueVisible: true, crosshairMarkerVisible: false });
  e20 = chart.addLineSeries({
    color: C.gold, lineWidth: 1, priceLineVisible: false,
    lastValueVisible: false, crosshairMarkerVisible: false
  });
  e50 = chart.addLineSeries({
    color: C.blue, lineWidth: 1, priceLineVisible: false,
    lastValueVisible: false, crosshairMarkerVisible: false
  });
  volume = chart.addHistogramSeries({
    priceFormat: { type: 'volume' }, priceScaleId: 'vol',
    priceLineVisible: false, lastValueVisible: false
  });
  chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 }, visible: false });

  chart.subscribeCrosshairMove(param => {
    if (!param || !param.time || !payload) return updateOHLC(null);
    const bar = param.seriesData && param.seriesData.get(candles);
    if (bar || param.seriesData?.has(closeLine)) updateOHLC({ time: param.time });
    else updateOHLC(null);
  });
  chart.timeScale().subscribeVisibleLogicalRangeChange(() => redraw());
  chart.timeScale().subscribeVisibleTimeRangeChange(() => redraw());
  ro = new ResizeObserver(() => { sizeCanvas(); redraw(); });
  ro.observe(wrap);
  window.addEventListener('resize', () => { sizeCanvas(); redraw(); });
  drawings = createDrawings({
    chart, getSeries: getPriceSeries, overlay, wrap, ctx,
    toX: X, toY: Y, rightEdge,
    redraw: () => redraw(), isReadOnly: () => !!payload?.replay,
    getBars: () => {
      const iv = payload && payload.intervals && payload.intervals[interval];
      return (iv && iv.candles) || [];
    }
  });
  sizeCanvas();
  updateLayers(layers);
  window.addEventListener('nka-appearance', () => {
    C = palette();
    chart.applyOptions(chartTheme(C));
    candles.applyOptions({ upColor:C.up,downColor:C.down,wickUpColor:C.up,wickDownColor:C.down,
      borderUpColor:C.up,borderDownColor:C.down });
    closeLine.applyOptions({color:C.gold});
    e20.applyOptions({color:C.gold});
    e50.applyOptions({color:C.blue});
    if (style === 'hollow') setPriceSeries();
    if (lastBars) paintVolume(lastBars);
    if (focusedLine) focusedLine.line.applyOptions({color:C.gold});
    requestAnimationFrame(redraw);
  });
}

function sizeCanvas() {
  if (!overlay || !wrap) return;
  const dpr = window.devicePixelRatio || 1;
  const w = wrap.clientWidth, h = wrap.clientHeight;
  overlay.width = Math.max(1, Math.round(w * dpr));
  overlay.height = Math.max(1, Math.round(h * dpr));
  overlay.style.width = w + 'px';
  overlay.style.height = h + 'px';
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}

export function updateLayers(l) {
  layers = Object.assign({}, layers, l || {});
  if (candles) {
    e20.applyOptions({ visible: layers.ema });
    e50.applyOptions({ visible: layers.ema });
    volume.applyOptions({ visible: layers.volume });
  }
  redraw();
}

export function setPayload(p, tf) {
  if (p?.replay && !payload?.replay) drawings?.setTool('cursor');
  payload = p;
  interval = tf || interval;
  const iv = payload && payload.intervals && payload.intervals[interval];
  if (!candles) return;
  const empty = document.getElementById('chart-empty');
  if (!iv || !iv.candles || !iv.candles.length) {
    if (empty) { empty.hidden = false; empty.textContent = '该周期暂无数据'; }
    if (lastBars) [candles, closeLine, volume, e20, e50].forEach(series => series.setData([]));
    lastBars = null;
    clearFocus();
    lastKey = '';
    ohlcEl.textContent = '—';
    redraw();
    return;
  }
  if (empty) empty.hidden = true;
  const key = payload.symbol + ':' + interval + (payload.replay ? ':replay' : '');
  const first = key !== lastKey;
  if (!first && lastBars === iv.candles) {
    requestAnimationFrame(redraw);
    return;
  }
  const oldFirst = lastBars?.[0]?.t, oldSize = lastBars?.length || 0;
  const visible = !first && chart.timeScale().getVisibleLogicalRange();
  lastBars = iv.candles;
  setPriceSeries();
  if (visible && oldFirst > lastBars[0].t) {
    const added = lastBars.findIndex(bar => bar.t === oldFirst);
    if (added > 0) chart.timeScale().setVisibleLogicalRange({from: visible.from + added, to: visible.to + added});
  } else if (p.replay && visible && lastBars.length !== oldSize && visible.to >= oldSize - 2) {
    const delta = lastBars.length - oldSize;
    chart.timeScale().setVisibleLogicalRange({from: visible.from + delta, to: visible.to + delta});
  }
  e20.setData((iv.ema20_series || []).map((v, i) => {
    const k = iv.candles[i];
    return k && v != null ? { time: Math.floor(k.t / 1000), value: v } : null;
  }).filter(Boolean));
  e50.setData((iv.ema50_series || []).map((v, i) => {
    const k = iv.candles[i];
    return k && v != null ? { time: Math.floor(k.t / 1000), value: v } : null;
  }).filter(Boolean));
  paintVolume(iv.candles);
  updateOHLC(null);
  if (drawings && !payload.replay) drawings.setSymbol(payload.symbol, interval);
  if (first) {
    clearFocus();
    chart.timeScale().fitContent();
    // show a readable amount of recent history for the viewport, not the whole history
    setTimeout(() => {
      try {
        if (lastKey !== key) return;
        const n = iv.candles.length;
        const count = Math.max(48, Math.min(140, Math.floor(wrap.clientWidth / 5.5)));
        chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - count), to: n + 6 });
      } catch (e) {}
    }, 20);
    lastKey = key;
  }
  requestAnimationFrame(redraw);
}

export function refit() {
  if (chart) chart.timeScale().fitContent();
}

function paintVolume(bars) {
  volume.setData(bars.map(k => ({time:Math.floor(k.t / 1000),value:k.v,
    color:k.c >= k.o ? C.up + '55' : C.down + '49'})));
}

function updateOHLC(bar) {
  if (!ohlcEl || !payload) return;
  const iv = payload.intervals && payload.intervals[interval];
  if (!iv || !iv.candles || !iv.candles.length) return;
  const row = bar ? atTime(iv.candles, bar.time) : iv.candles.at(-1);
  const index = iv.candles.indexOf(row);
  if (!row) return;
  const k = { open: row.o, high: row.h, low: row.l, close: row.c, volume: row.v };
  const prev = iv.candles[index - 1];
  const chg = prev ? (k.close - prev.c) / prev.c * 100 : 0;
  ohlcEl.innerHTML =
    `<span class="muted">${timeFull(row.t)}</span> <span style="color:${colorOf(chg)}">${fmtPrice(k.close)} ${pct(chg)}</span>` +
    ` <span class="muted">O</span> ${fmtPrice(k.open)}` +
    ` <span class="muted">H</span> ${fmtPrice(k.high)}` +
    ` <span class="muted">L</span> ${fmtPrice(k.low)}` +
    ` <span class="muted">V</span> ${fmtNum(k.volume)}`;
}

function fmtNum(v) {
  if (v == null) return '—';
  if (v >= 1e9) return (v / 1e9).toFixed(2) + 'B';
  if (v >= 1e6) return (v / 1e6).toFixed(2) + 'M';
  if (v >= 1e3) return (v / 1e3).toFixed(1) + 'K';
  return String(Math.round(v));
}

function ts() { return chart.timeScale(); }
function rightEdge() {
  try {
    const w = chart.priceScale('right').width();
    return wrap.clientWidth - w - 2;
  } catch (e) { return wrap.clientWidth - 62; }
}
function X(t) {
  const x = ts().timeToCoordinate(t);
  if (x != null) return x;
  const last = payload && payload.intervals && payload.intervals[interval] &&
    payload.intervals[interval].candles;
  if (!last || !last.length) return null;
  const lastT = Math.floor(last[last.length - 1].t / 1000);
  const firstT = Math.floor(last[0].t / 1000);
  if (t > lastT) return rightEdge();
  if (t < firstT) return 0;
  return null;
}
function Y(p) {
  const y = getPriceSeries().priceToCoordinate(p);
  return y == null ? null : y;
}

function line(x1, y1, x2, y2, color, width = 1, dash = []) {
  if ([x1, y1, x2, y2].some(v => v == null)) return;
  ctx.save();
  ctx.strokeStyle = color; ctx.lineWidth = width; ctx.setLineDash(dash);
  ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
  ctx.restore();
}

function label(x, y, text, color, align = 'right',
               bg = C.tag, priority = 1) {
  if (Number.isFinite(x) && Number.isFinite(y) && text) {
    labels.push({ x, y, text, color, align, bg, priority });
  }
}

function drawLabels() {
  const occupied = [];
  const right = rightEdge();
  const bottom = wrap.clientHeight - 30;
  ctx.save();
  ctx.font = '10px "SF Mono", ui-monospace, Menlo, monospace';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'middle';
  for (const { x, y, text, color, align, bg } of labels.sort((a, b) => b.priority - a.priority)) {
    const h = 15, w = ctx.measureText(text).width + 8;
    if (y < 0 || y >= bottom || x < 0 || w + 4 > right) continue;
    const bx = Math.max(2, Math.min(right - w - 2, align === 'right' ? x - w : x));
    const offsets = [0, -16, 16, -32, 32];
    const by = offsets.map(offset => Math.round(y - h / 2 + offset)).find(top =>
      top >= 25 && top + h <= bottom && !occupied.some(box =>
        bx < box.x + box.w + 2 && bx + w + 2 > box.x && top < box.y + h + 2 && top + h + 2 > box.y));
    if (by === undefined) continue;
    occupied.push({ x: bx, y: by, w });
    ctx.fillStyle = bg;
    ctx.fillRect(bx, by, w, h);
    ctx.strokeStyle = color;
    ctx.globalAlpha = .45;
    ctx.strokeRect(bx + .5, by + .5, w - 1, h - 1);
    ctx.globalAlpha = 1;
    ctx.fillStyle = color;
    ctx.fillText(text, bx + 4, by + h / 2 + .5);
  }
  ctx.restore();
}

function boxPoly(points, fill, stroke) {
  const pts = points.map(p => ({ x: X(p.t), y: Y(p.p) })).filter(p => p.x != null && p.y != null);
  if (pts.length < 2) return;
  ctx.save();
  ctx.beginPath();
  ctx.moveTo(pts[0].x, pts[0].y);
  for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i].x, pts[i].y);
  ctx.closePath();
  ctx.fillStyle = fill; ctx.fill();
  ctx.strokeStyle = stroke; ctx.lineWidth = 1; ctx.setLineDash([3, 3]); ctx.stroke();
  ctx.restore();
  return pts;
}

function rect(x1, y1, x2, y2, fill, stroke) {
  if ([x1, y1, x2, y2].some(v => v == null)) return;
  ctx.save();
  ctx.fillStyle = fill; ctx.fillRect(x1, y1, x2 - x1, y2 - y1);
  ctx.strokeStyle = stroke; ctx.lineWidth = 1; ctx.setLineDash([3, 3]);
  ctx.strokeRect(x1 + .5, y1 + .5, x2 - x1 - 1, y2 - y1 - 1);
  ctx.restore();
}

export function redraw() {
  if (!ctx || !chart) return;
  ctx.clearRect(0, 0, wrap.clientWidth, wrap.clientHeight);
  labels.length = 0;
  if (!payload) return;
  const iv = payload.intervals && payload.intervals[interval];
  if (!iv || !iv.candles || !iv.candles.length) return;
  const ann = iv.annotations || {};
  const now = Math.floor(Date.now() / 1000);
  const right = rightEdge();

  // ---------- supply / demand zones ----------
  if (layers.zones) {
    for (const z of ann.zones || []) {
      const y1 = Y(z.top), y2 = Y(z.bottom);
      if (y1 == null || y2 == null) continue;
      const x1 = X(z.from_t) ?? 0;
      rect(x1, Math.min(y1, y2), right, Math.max(y1, y2),
        z.kind === 'demand' ? 'rgba(63,157,122,.09)' : 'rgba(209,122,90,.08)',
        z.kind === 'demand' ? 'rgba(63,157,122,.45)' : 'rgba(209,122,90,.42)');
      label(right - 4, Math.max(10, Math.min(y1, y2) - 4),
        z.label, z.kind === 'demand' ? C.support : C.resistance, 'right',
        C.tag);
    }
  }

  // ---------- horizontal levels ----------
  if (layers.structure) {
    const levels = ann.levels || {};
    for (const s of (levels.supports || []).slice(0, 4)) {
      const y = Y(s.price); if (y == null) continue;
      line(0, y, right, y, 'rgba(63,157,122,.38)', 1, [2, 4]);
      label(right - 4, y, 'S ' + fmtPrice(s.price), C.support, 'right', undefined, 2);
    }
    for (const r of (levels.resistances || []).slice(0, 4)) {
      const y = Y(r.price); if (y == null) continue;
      line(0, y, right, y, 'rgba(209,122,90,.38)', 1, [2, 4]);
      label(right - 4, y, 'R ' + fmtPrice(r.price), C.resistance, 'right', undefined, 2);
    }
  }

  // ---------- channels ----------
  if (layers.structure) {
    for (const ch of ann.channels || []) {
      const pts = ch.points || [];
      if (pts.length < 2) continue;
      const x1 = X(pts[0].t), y1 = Y(pts[0].p);
      const x2 = X(pts[1].t) ?? right, y2 = Y(pts[1].p);
      let x3 = right, y3 = y2;
      if (ch.extend_to && ch.points && ch.points[1]) {
        const slope = (y2 - y1) / Math.max(1, (x2 - x1));
        y3 = y2 + slope * (right - x2);
      }
      line(x1, y1, x2, y2, 'rgba(91,115,145,.55)', 1, [5, 4]);
      line(x2, y2, x3, y3, 'rgba(91,115,145,.35)', 1, [2, 5]);
      label(right - 4, y3, ch.label, C.muted);
    }
  }

  // ---------- zigzag / pivots ----------
  if (layers.structure && ann.zigzag && ann.zigzag.length > 1) {
    ctx.save();
    ctx.beginPath();
    let started = false;
    for (const p of ann.zigzag) {
      const x = X(p.t), y = Y(p.p);
      if (x == null || y == null) continue;
      if (!started) { ctx.moveTo(x, y); started = true; }
      else ctx.lineTo(x, y);
    }
    ctx.strokeStyle = 'rgba(122,148,178,.35)';
    ctx.lineWidth = 1; ctx.stroke();
    ctx.restore();
  }

  // ---------- patterns ----------
  if (layers.patterns) {
    (ann.patterns || []).forEach((p, pi) => {
      const bull = p.direction === 'bullish';
      const col = bull ? C.up : p.direction === 'bearish' ? C.down : C.gold;
      const fill = bull ? 'rgba(66,214,162,.07)' : p.direction === 'bearish'
        ? 'rgba(255,126,134,.07)' : 'rgba(224,185,104,.05)';
      const pts = boxPoly(p.points || [], fill, col);
      if (p.box) {
        const y1 = Y(p.box.top), y2 = Y(p.box.bottom);
        const x1 = X(p.box.from_t) ?? 0;
        rect(x1, Math.min(y1, y2), right, Math.max(y1, y2), fill, col);
      }
      for (const ln of p.lines || []) {
        const y = Y(ln.price); if (y == null) continue;
        const x1 = X(ln.from_t) ?? 0;
        line(x1, y, right, y, col, ln.strength >= 3 ? 1.4 : 1,
          ln.dashed === false ? [] : [4, 4]);
        label(right - 4, y, ln.label + ' ' + fmtPrice(ln.price), col);
      }
      if (pts && pts.length) {
        const cx = pts.reduce((a, b) => a + b.x, 0) / pts.length;
        const cy = Math.min(...pts.map(p => p.y)) - 8;
        if (pi < 3) label(cx + 34, cy, p.label + (p.quality ? ' ' + p.quality : ''), col, 'right');
      }
    });
  }

  // ---------- plan ----------
  const plan = payload.plan;
  if (layers.plan && plan && plan.status !== 'closed' && plan.status !== 'void') {
    const t = Number(plan.trigger), s = Number(plan.stop);
    const tp1 = Number(plan.target1), tp2 = Number(plan.target2);
    const long = plan.side === 'long';
    const x0 = Math.max(0, X(plan.created_at ? Math.floor(plan.created_at / 1000) : now) ?? 0);
    const yT = Y(t), yS = Y(s), y1 = Y(tp1), y2 = tp2 ? Y(tp2) : null;
    if (yT != null && yS != null) {
      const za = Math.min(yT, yS), zb = Math.max(yT, yS);
      rect(x0, za, right, zb, long ? 'rgba(255,138,76,.06)' : 'rgba(255,138,76,.06)',
        'rgba(255,138,76,.35)');
      line(x0, yT, right, yT, C.gold, 1.4, [6, 4]);
      label(right - 4, yT, '触发 ' + fmtPrice(t), C.gold, 'right', undefined, 3);
      line(x0, yS, right, yS, C.risk, 1.2, [3, 4]);
      label(right - 4, yS, '止损 ' + fmtPrice(s), C.risk, 'right', undefined, 3);
    }
    if (y1 != null) {
      line(x0, y1, right, y1, C.blue, 1.2, [3, 4]);
      label(right - 4, y1, '目标1 ' + fmtPrice(tp1), C.blue, 'right', undefined, 3);
    }
    if (y2 != null) {
      line(x0, y2, right, y2, 'rgba(79,156,249,.55)', 1, [2, 5]);
      label(right - 4, y2, '目标2 ' + fmtPrice(tp2), 'rgba(79,156,249,.8)', 'right', undefined, 3);
    }
    ctx.save();
    ctx.font = '700 11px Inter, sans-serif';
    ctx.fillStyle = long ? C.up : C.down;
    ctx.fillText((long ? 'LONG' : 'SHORT') + ' · ' + (plan.status_cn || plan.status),
      12, 34);
    ctx.restore();
  } else if (layers.plan && plan && (plan.status === 'void' || plan.status === 'closed')) {
    ctx.save();
    ctx.font = '700 11px Inter, sans-serif';
    ctx.fillStyle = C.muted;
    ctx.fillText('计划已结束 · ' + (plan.status_cn || plan.status), 12, 34);
    ctx.restore();
  }

  if (layers.pa) drawPriceActionEvents(ann, iv.candles, right);
  if (payload.trade) drawStrategyTrade(payload.trade, iv.candles, right);
  drawLabels();
  if (drawings && !payload.replay) drawings.render(ctx);

  // ---------- pivot labels ----------
  if (layers.structure) {
    for (const m of (ann.markers || []).slice(-16)) {
      if (m.kind !== 'pivot') continue;
      const x = X(m.t), y = Y(m.p);
      if (x == null || y == null) continue;
      const below = m.side === 'below';
      ctx.save();
      ctx.fillStyle = m.label === 'HH' || m.label === 'HL' ? C.up :
        m.label === 'LH' || m.label === 'LL' ? C.down : C.muted;
      ctx.font = '9px "SF Mono", monospace';
      ctx.textAlign = 'center';
      ctx.fillText(m.label, x, y + (below ? 12 : -6));
      ctx.restore();
    }
  }
}

function marker(x, y, side, color) {
  ctx.save();
  ctx.beginPath();
  ctx.moveTo(x, y);
  ctx.lineTo(x - 4, y + 6 * side);
  ctx.lineTo(x + 4, y + 6 * side);
  ctx.closePath();
  ctx.fillStyle = color;
  ctx.fill();
  ctx.restore();
}

function drawPriceActionEvents(ann, bars, right) {
  const events = ann.price_action_events || [];
  let labelX = Infinity;
  for (let i = events.length - 1; i >= 0; i--) {
    const event = events[i], t = event.t / 1000;
    const x = ts().timeToCoordinate(t);
    if (x == null || x < 20 || x >= right - 4) continue;
    const bar = atTime(bars, t);
    if (!bar) continue;
    const y = Y(event.side > 0 ? bar.l : bar.h);
    if (y == null || y < 22 || y > wrap.clientHeight - 25) continue;
    const tagY = y + event.side * 8, highlight = event.priority === 0;
    const color = highlight ? C.amber : event.side > 0 ? C.up : C.down;
    marker(x, tagY, event.side, color);
    if (labelX - x > 74) {
      label(x + 27, tagY + event.side * 11, event.label, color, 'right', C.tag, 2);
      labelX = x;
    }
  }
}

function drawStrategyTrade(trade, bars, right) {
  const widths = {'1m':60,'5m':300,'15m':900,'30m':1800,'1h':3600,'4h':14400,'1d':86400};
  const span = widths[interval];
  const signal = atTime(bars, trade.signal_at / 1000 - span, span);
  if (!signal) return;
  const x = ts().timeToCoordinate(signal.t / 1000);
  const y = Y(trade.side > 0 ? signal.l : signal.h);
  if (x != null && y != null) {
    marker(x, y + 10 * trade.side, trade.side, C.gold);
    label(x + 32, y + 26 * trade.side, trade.side > 0 ? '策略做多' : '策略做空', C.gold, 'right', undefined, 4);
  }
  if (payload.at < trade.entry_at) return;
  const entryBar = atTime(bars, trade.entry_at / 1000, span);
  const anchor = entryBar ? ts().timeToCoordinate(entryBar.t / 1000) : null;
  if (anchor == null) return;
  for (const [price, text, color] of [[trade.entry,'模拟入场',C.gold],[trade.stop,'模拟止损',C.risk],[trade.target,'模拟目标',C.blue]]) {
    const level = Y(price);
    if (level == null) continue;
    line(Math.max(0, anchor), level, right, color, 1.2, [4,4]);
    label(right - 4, level, text + ' ' + fmtPrice(price), color, 'right', undefined, 4);
  }
}

export function focusChartEvent(time, price) {
  if (!chart || !lastBars?.length) return;
  const bar = atTime(lastBars, time / 1000);
  if (!bar) return;
  const index = lastBars.indexOf(bar);
  const range = ts().getVisibleLogicalRange();
  if (range && (index < range.from + 6 || index > range.to - 6)) {
    ts().setVisibleLogicalRange({from:index - 32,to:index + 24});
  }
  focusPrice(price);
  chart.setCrosshairPosition(bar.c, bar.t / 1000, getPriceSeries());
}

function clearFocus() {
  if (focusedLine) focusedLine.series.removePriceLine(focusedLine.line);
  focusedLine = null;
}

export function focusPrice(price) {
  if (!candles || !lastBars || !Number.isFinite(price)) return;
  clearFocus();
  const series = getPriceSeries();
  focusedLine = {series, line: series.createPriceLine({price, color: C.gold, axisLabelVisible: true,
    lineWidth: 1, lineStyle: 2, title: '关注价位'})};
}

export function downloadChart() {
  if (!chart || !lastBars || typeof chart.takeScreenshot !== 'function') return false;
  const canvas = chart.takeScreenshot();
  canvas.getContext('2d').drawImage(overlay, 0, 0, canvas.width, canvas.height);
  canvas.toBlob(blob => {
    if (!blob) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `nka-${payload?.symbol || 'chart'}-${interval}.png`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  return true;
}

function setPriceSeries() {
  if (!lastBars) return;
  const points = lastBars.map(k => ({
    time: Math.floor(k.t / 1000), open: k.o, high: k.h, low: k.l, close: k.c,
    ...(style === 'hollow' && k.c >= k.o ? { color: C.bg, borderColor: C.up, wickColor: C.up } : {})
  }));
  candles.setData(points);
  closeLine.setData(style === 'line' ? points.map(k => ({time: k.time, value: k.close})) : []);
}

export function configureChart(next, mode) {
  if (!chart) return;
  const changed = style !== next;
  style = next;
  const visible = chart.timeScale().getVisibleLogicalRange();
  candles.applyOptions({ visible: style !== 'line', borderVisible: style === 'hollow' });
  closeLine.applyOptions({ visible: style === 'line' });
  chart.priceScale('right').applyOptions({mode: {normal: 0, log: 1, percent: 2}[mode] ?? 0});
  if (changed) {
    clearFocus();
    setPriceSeries();
    if (visible) chart.timeScale().setVisibleLogicalRange(visible);
  }
  requestAnimationFrame(redraw);
}

export function getChart() { return chart; }
export function getPriceSeries() { return style === 'line' ? closeLine : candles; }
