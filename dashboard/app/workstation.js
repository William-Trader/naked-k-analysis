import { get } from './api.js';
import { getChart, getPriceSeries, configureChart } from './chart.js';
import { atTime, indicators } from './indicators.js';
import { fmtPrice, chartTime, chartTick } from './format.js';
import { chartTheme, palette } from './appearance.js';

const $ = id => document.getElementById(id);
const STEP = { '1m': 60, '5m': 300, '15m': 900, '30m': 1800, '1h': 3600, '4h': 14400, '1d': 86400 };
const OPTIONS = 'nka-workstation-v4';
const chartSelects = ['chart-style', 'chart-scale', 'chart-indicator'];
const archiveSymbols = new Set(['BTCUSDT', 'ETHUSDT']);
const archiveIntervals = Object.keys(STEP).filter(tf => tf !== '1d');

export function bindWorkstation({ current, update, toast }) {
  const primary = getChart();
  const indicator = { host: $('indicator-chart'), label: $('indicator-label'), bars: [], series: [] };
  const compare = { host: $('compare-chart'), label: $('compare-label'), bars: [], series: [] };
  const prefixes = new Map();
  let replay = null, historyJob, modelGeneration = 0, mainBars = [], mainTf = '4h', rangeBusy = false;
  let lastLiveKey = '', indicatorBars = null, indicatorMode = '', compareKey = '', compareFetchAt = 0, timer;
  let preferences = {};
  try { preferences = JSON.parse(localStorage.getItem(OPTIONS)) || {}; } catch (_) {}
  for (const id of chartSelects) {
    const select = $(id);
    if ([...select.options].some(option => option.value === preferences[id])) select.value = preferences[id];
    select.onchange = () => {
      configureChart($('chart-style').value, $('chart-scale').value);
      try { localStorage.setItem(OPTIONS, JSON.stringify(Object.fromEntries(chartSelects.map(key => [key, $(key).value])))); }
      catch (_) {}
      update();
    };
  }
  configureChart($('chart-style').value, $('chart-scale').value);

  function setup(pane) {
    if (pane.chart) return;
    const theme = chartTheme();
    pane.chart = LightweightCharts.createChart(pane.host, {
      ...theme, autoSize: true, layout: {...theme.layout,fontSize:10},
      timeScale: { timeVisible: true, secondsVisible: false, rightOffset: 5, minBarSpacing: 1, tickMarkFormatter: chartTick },
      localization: {timeFormatter:chartTime},
      rightPriceScale: { scaleMargins: { top: .14, bottom: .1 }, borderColor:palette().line, minimumWidth: 58 },
      leftPriceScale: { visible: false }, crosshair: {...theme.crosshair,mode:0}
    });
    pane.chart.timeScale().subscribeVisibleLogicalRangeChange(range => syncRange(pane.chart, range));
    pane.chart.subscribeCrosshairMove(event => syncCursor(pane.chart, event.time));
  }
  function charts() {
    return [primary, ...[indicator, compare].filter(pane => pane.chart && pane.visible && pane.bars.length).map(pane => pane.chart)];
  }
  function syncRange(source, range) {
    if (rangeBusy || !range || !mainBars.length) return;
    rangeBusy = true;
    try {
      if (source === indicator.chart && indicator.visible) {
        primary.timeScale().setVisibleLogicalRange(range);
      } else if (source === compare.chart && compare.visible) {
        const time = source.timeScale().getVisibleRange();
        const baseFirst = mainBars[0].t / 1000, baseLast = mainBars.at(-1).t / 1000;
        if (time && time.to >= baseFirst && time.from <= baseLast) primary.timeScale().setVisibleRange(time);
      }
      const logical = primary.timeScale().getVisibleLogicalRange();
      if (indicator.chart && indicator.visible && indicator.bars.length && source !== indicator.chart && logical) {
        indicator.chart.timeScale().setVisibleLogicalRange(logical);
      }
      const time = primary.timeScale().getVisibleRange();
      if (compare.chart && compare.visible && compare.bars.length && source !== compare.chart && time) {
        const first = compare.bars[0].t / 1000, last = compare.bars.at(-1).t / 1000;
        if (time.to >= first && time.from <= last) compare.chart.timeScale().setVisibleRange(time);
      }
    } finally { rangeBusy = false; }
  }
  function syncCursor(source, time) {
    if (rangeBusy) return;
    rangeBusy = true;
    try {
      for (const chart of charts()) {
        if (chart === source) continue;
        const pane = chart === indicator.chart ? indicator : chart === compare.chart ? compare : null;
        const bars = pane?.bars || mainBars, span = STEP[pane?.tf || mainTf] || 60;
        const row = time && atTime(bars, time, span);
        const series = pane?.series[0] || getPriceSeries();
        const value = pane === indicator ? row?.indicator : row?.c;
        if (row && value != null && series) chart.setCrosshairPosition(value, row.t / 1000, series);
        else chart.clearCrosshairPosition();
      }
    } finally { rangeBusy = false; }
  }
  primary?.timeScale().subscribeVisibleLogicalRangeChange(range => syncRange(primary, range));
  primary?.subscribeCrosshairMove(event => syncCursor(primary, event.time));

  function show(pane, yes) {
    if (pane.visible === yes) return;
    pane.visible = yes;
    pane.host.parentElement.hidden = !yes;
    if (yes) setup(pane);
    const stage = $('chart-stage');
    stage.classList.toggle('with-compare', !!compare.visible);
    stage.classList.toggle('with-indicator', !!indicator.visible);
  }
  function applyIndicator(bars, tf) {
    const mode = $('chart-indicator').value;
    show(indicator, !!mode);
    if (!mode || (indicatorBars === bars && indicatorMode === mode)) return;
    indicatorBars = bars;
    const changed = indicatorMode !== mode;
    const c = palette();
    indicatorMode = mode;
    rangeBusy = true;
    try {
      const specs = indicators(bars, mode);
      indicator.tf = tf;
      indicator.bars = bars.map((bar, i) => ({ ...bar, indicator: specs[0].values[i] }));
      if (changed) {
        for (const series of indicator.series) indicator.chart.removeSeries(series);
        const opts = {priceLineVisible:false,lastValueVisible:false,priceFormat:{type:'price',precision:2,minMove:.01}};
        indicator.series = specs.map((spec,i) => spec.type === 'histogram' ? indicator.chart.addHistogramSeries(opts)
          : indicator.chart.addLineSeries({...opts,color:mode === 'macd' ? (i === 0 ? c.gold : c.signal) : c.violet,lineWidth:1}));
        if (mode === 'rsi') {
          for (const price of [30, 70]) indicator.series[0].createPriceLine({price, color:c.cross,lineStyle:2,axisLabelVisible:false});
        }
      }
      specs.forEach((spec, index) => {
        indicator.series[index].setData(bars.map((bar, i) => {
          const time = bar.t / 1000, value = spec.values[i];
          if (value == null) return {time};
          return spec.type === 'histogram' ? {time,value,color:value >= 0 ? c.up : c.down} : {time,value};
        }));
      });
      indicator.label.textContent = specs.map(spec => spec.name + (spec.values.at(-1) == null ? '' : ' ' + spec.values.at(-1).toFixed(2))).join(' · ');
    } finally { rangeBusy = false; }
  }
  async function applyCompare(symbol, tf, allowed) {
    const select = $('chart-compare'), range = allowed.filter(value => value !== tf);
    const prev = select.value;
    const key = range.join(',');
    if (select.dataset.key !== key) {
      select.replaceChildren(new Option('对照', ''), ...range.map(value => new Option(value.toUpperCase(), value)));
      select.value = range.includes(prev) ? prev : '';
      select.dataset.key = key;
    }
    select.disabled = !!replay;
    const choice = replay ? '' : select.value;
    show(compare, !!choice);
    if (!choice) {
      if (compareKey) modelGeneration += 1;
      compareKey = '';
      compare.bars = [];
      return;
    }
    const nextKey = symbol + ':' + choice;
    if (compareKey === nextKey && Date.now() - compareFetchAt < 30_000) return;
    if (compareKey !== nextKey) {
      compare.bars = [];
      compare.series[0]?.setData([]);
    }
    compareKey = nextKey;
    compareFetchAt = Date.now();
    const seq = ++modelGeneration;
    compare.label.textContent = symbol + ' · ' + choice.toUpperCase() + ' · 读取中';
    try {
      const payload = await get('/api/chart', {symbol, interval: choice});
      if (seq !== modelGeneration) return;
      if (!payload.data?.candles?.length) throw new Error();
      compare.tf = choice;
      compare.bars = payload.data.candles;
      if (!compare.series.length) compare.series.push(compare.chart.addCandlestickSeries({
        ...candleColors(),borderVisible:false,priceLineVisible:false
      }));
      compare.series[0].setData(compare.bars.map(bar => ({
        time:bar.t / 1000, open:bar.o, high:bar.h, low:bar.l, close:bar.c
      })));
      compare.label.textContent = symbol + ' · ' + choice.toUpperCase() + ' · ' + fmtPrice(payload.data.price);
      const range = primary.timeScale().getVisibleRange();
      if (!range || range.to < compare.bars[0].t / 1000 || range.from > compare.bars.at(-1).t / 1000) {
        compare.chart.timeScale().fitContent();
        compare.label.textContent += ' · 当前时段无重叠';
      } else {
        syncRange(primary, primary.timeScale().getVisibleLogicalRange());
      }
    } catch (_) {
      if (seq === modelGeneration) {
        compare.bars = [];
        compare.series[0]?.setData([]);
        compare.label.textContent = choice.toUpperCase() + ' · 行情不可用';
      }
    }
  }
  function candleColors() {
    const c = palette();
    return {upColor:c.up,downColor:c.down,wickUpColor:c.up,wickDownColor:c.down};
  }
  window.addEventListener('nka-appearance', () => {
    for (const pane of [indicator,compare]) pane.chart?.applyOptions(chartTheme());
    compare.series[0]?.applyOptions(candleColors());
    indicatorMode = '';
    if (indicator.visible) applyIndicator(mainBars,mainTf);
    if (primary) syncRange(primary,primary.timeScale().getVisibleLogicalRange());
  });
  $('chart-compare').onchange = update;

  function setChart(frame, symbol, tf, available, historic) {
    if (!primary) return;
    mainBars = frame?.candles || [];
    mainTf = tf;
    const key = symbol + ':' + tf;
    if (key !== lastLiveKey) {
      lastLiveKey = key;
      $('chart-history').textContent = '历史';
    }
    $('chart-history').disabled = !!replay || !historic || !frame?.candles?.length || historyJob === key;
    $('replay-toggle').disabled = !replay && (!archiveSymbols.has(symbol) || !archiveIntervals.includes(tf));
    applyIndicator(mainBars, tf);
    applyCompare(symbol, tf, available);
    syncRange(primary, primary.timeScale().getVisibleLogicalRange());
  }

  function merged(frame, symbol, tf) {
    const item = prefixes.get(symbol + ':' + tf);
    if (!item?.bars.length || !frame?.candles.length) return frame;
    if (item.frame === frame) return item.merged;
    const bars = item.bars.filter(bar => bar.t < frame.candles[0].t);
    // A resumed tab can have a gap between its retained pages and the current feed.
    const end = bars.at(-1);
    if (!end || frame.candles[0].t - end.t !== STEP[tf] * 1000) return frame;
    item.frame = frame;
    item.merged = {...frame, candles: [...bars, ...frame.candles],
      ema20_series: [...Array(bars.length).fill(null), ...(frame.ema20_series || [])],
      ema50_series: [...Array(bars.length).fill(null), ...(frame.ema50_series || [])]};
    return item.merged;
  }

  $('chart-history').onclick = async () => {
    const {symbol, tf} = current(), key = symbol + ':' + tf;
    if (historyJob || !mainBars.length || replay) return;
    const before = mainBars[0].t;
    if (mainBars.length >= 2800) return toast('已达图表历史加载上限');
    historyJob = key;
    $('chart-history').disabled = true;
    try {
      const result = await get('/api/chart/history', {symbol, interval: tf, before});
      if (!result.candles?.length) {
        toast('没有更早的行情');
        return;
      }
      const old = prefixes.get(key)?.bars || [];
      if (prefixes.size >= 8 && !prefixes.has(key)) prefixes.delete(prefixes.keys().next().value);
      prefixes.set(key, {bars:[...result.candles, ...old.filter(bar => bar.t >= before)]});
      if (lastLiveKey === key) toast('载入 ' + result.candles.length + ' 根历史 K 线，可向左查看');
    } catch (_) {
      toast('历史行情暂不可用', 'err');
    } finally {
      historyJob = null;
      update();
    }
  };

  function pause() {
    clearTimeout(timer);
    if (replay) replay.playing = false;
    $('replay-play').textContent = '播放';
  }
  async function seek(at) {
    const session = replay;
    if (!session?.bounds) return;
    const {first, last, step} = session.bounds;
    at = Math.max(first, Math.min(last, Math.floor(at / step) * step));
    if (session.cursor === at && session.frame && !session.error) return;
    session.cursor = at;
    const request = ++session.seq;
    $('replay-range').value = at;
    $('replay-date').value = new Date(at).toISOString().slice(0, 16);
    $('replay-status').textContent = '读取中…';
    try {
      const frame = await get('/api/chart/replay', {symbol: session.symbol, interval: session.tf, at});
      if (replay !== session || request !== session.seq) return;
      session.frame = frame;
      session.error = false;
      const stamp = new Date(frame.at).toISOString().slice(5, 16).replace('T', ' ');
      $('replay-status').textContent = stamp + ' UTC · 已收盘';
      update();
    } catch (_) {
      if (replay !== session || request !== session.seq) return;
      pause();
      session.error = true;
      $('replay-status').textContent = '读取失败，可重新选点';
    }
  }
  async function start(at = null, trade = null) {
    const {symbol, tf} = current();
    const session = {symbol, tf, frame:null, seq:0, playing:false, trade};
    replay = session;
    $('replay-controls').hidden = false;
    $('replay-toggle').textContent = '退出回放';
    $('replay-toggle').setAttribute('aria-pressed', 'true');
    $('replay-status').textContent = '校验冻结行情…';
    update();
    try {
      const bounds = await get('/api/chart/replay', {symbol, interval:tf});
      if (replay !== session) return;
      session.bounds = bounds;
      const {first, last, step} = bounds;
      const slider = $('replay-range');
      slider.min = first;
      slider.max = last;
      slider.step = step;
      await seek(at ?? Math.max(first, last - 34 * step));
    } catch (_) {
      if (replay !== session) return;
      stop();
      toast('回放档案暂不可用', 'err');
    }
  }
  function stop(render = true) {
    if (!replay) return;
    pause();
    replay = null;
    $('replay-controls').hidden = true;
    $('replay-toggle').textContent = '回放';
    $('replay-toggle').setAttribute('aria-pressed', 'false');
    if (render) update();
  }
  function tick() {
    const session = replay;
    if (!session?.playing) return;
    const {last, step} = session.bounds;
    if (session.cursor >= last) return pause();
    seek(session.cursor + step).finally(() => {
      if (replay === session && session.playing) timer = setTimeout(tick, 520);
    });
  }
  $('replay-toggle').onclick = () => replay ? stop() : start();
  $('replay-play').onclick = () => {
    if (!replay?.bounds) return;
    if (replay.playing) return pause();
    replay.playing = true;
    $('replay-play').textContent = '暂停';
    tick();
  };
  for (const [id, direction] of [['replay-back', -1], ['replay-next', 1]]) {
    $(id).onclick = () => {
      if (!replay?.bounds) return;
      pause();
      seek(replay.cursor + direction * replay.bounds.step);
    };
  }
  $('replay-range').onchange = event => { pause(); seek(Number(event.target.value)); };
  $('replay-date').onchange = event => {
    const time = Date.parse(event.target.value + 'Z');
    if (Number.isFinite(time)) { pause(); seek(time); }
  };
  window.addEventListener('pagehide', pause);
  return {setChart, merged, start, stop, replay: () => replay};
}
