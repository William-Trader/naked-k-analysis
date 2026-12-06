import { get } from './api.js';
import { esc, fmtPrice, timeFull } from './format.js';
import { renderRisk } from './risk.js';
import { renderExecution } from './execution.js';
import { state } from './store.js';

const $ = id => document.getElementById(id);
const kinds = {shock:'突发波动',breakout:'收盘突破',failed_breakout:'假突破收回',regime:'趋势状态切换'};
const regimes = {up:'上行',down:'下行',range:'震荡'};
const actions = {watch:'继续观察',conditional:'等待确认',avoid:'暂避'};
const tracking = {off:'模型关闭',queued:'等待模型',working:'模型分析中',expired:'分析已过期',
  ready:'模型已评估',failed:'模型不可用',sent:'已发送',pending:'等待发送',stale:'通知已过期'};
const sources = {ok:'行情正常',rate_limited:'交易所限频',provider_error:'行情读取失败',
  awaiting_close:'等待交易所更新',gap_or_warmup:'缺口或预热中'};

function net(result) {
  if (!result) return '待观察';
  if (result.status !== 'settled') return ({conflict:'方向冲突', data_gap:'数据缺口', invalid_geometry:'价位不可用'})[result.status] || '待观察';
  return `${result.net_r > 0 ? '+' : ''}${result.net_r.toFixed(2)} R`;
}

function statement(event) {
  const ev = event.facts;
  if (event.kind === 'shock') return `${ev.change_bps > 0 ? '+' : ''}${ev.change_bps.toFixed(1)} bp · 量比 ${ev.volume_ratio.toFixed(2)}×`;
  if (event.kind === 'regime') return `${regimes[ev.from]} → ${regimes[ev.to]} · 效率 ${ev.efficiency.toFixed(2)}`;
  return '结构位 ' + fmtPrice(ev.level);
}

function facts(evidence) {
  return evidence.events.map(event => `<div class="decision-fact">
      <b>${event.minutes}M · ${esc(kinds[event.kind])}</b>
      <span class="${event.side > 0 ? 'radar-positive' : 'radar-negative'}">${event.side > 0 ? '偏多' : '偏空'}</span>
      <small>${esc(statement(event))}</small></div>`).join('');
}

function record(row) {
  const ev = row.evidence, note = row.model_note;
  const conflict = new Set(ev.events.map(event => event.side)).size > 1;
  return `<article class="decision-event">
    <header><div><b>${esc(row.symbol)}</b><time>${esc(timeFull(ev.closed_at))}</time></div>
      <span class="radar-tag ${row.priority === 2 ? 'radar-warn' : ''}">${row.priority === 2 ? '突发' : '结构'}</span></header>
    <div class="radar-context">收盘 ${fmtPrice(ev.price)} · 15M ${esc(regimes[ev.regime_15m])} · 4H ${esc(regimes[ev.context_4h?.regime] || '待同步')}${conflict ? ' · 方向冲突' : ''}</div>
    <div class="decision-facts">${facts(ev)}</div>
    ${note ? `<div class="radar-note"><b>${esc(actions[note.action])}</b><span>${esc(note.summary)}</span>
      <div><small>确认</small> ${esc(note.confirmation)}</div><div><small>失效</small> ${esc(note.invalidation)}</div></div>` : ''}
    <footer><span>${esc(tracking[row.model_status] || row.model_status)}</span>
      <span>QQ ${esc(tracking[row.delivery] || (row.delivery ? row.delivery : '未入队'))}</span>
      ${row.model_delivery ? `<span>复核投递 ${esc(tracking[row.model_delivery] || row.model_delivery)}</span>` : ''}
      <button class="radar-id" data-fill-event="${row.id}" title="记录与此事件关联的实际成交">事件 #${row.id}</button>
      <span>规则模拟 ${esc(net(row.outcome))}</span>${note ? `<span>复核时点模拟 ${esc(net(row.model_outcome))}</span>` : ''}
      ${row.model_at ? `<span>复核延迟 ${Math.round((row.model_at - row.observed_at)/1000)}s</span>` : ''}
    </footer>
  </article>`;
}

function renderLive(body, result) {
  const firstScroll = body.scrollTop;
  const pills = result.feed.map(feed => {
    const stale = result.enabled && result.now - feed.checked_at > 90_000;
    return `<span class="radar-tag ${stale || feed.status !== 'ok' ? 'radar-warn' : ''}">${esc(feed.symbol)} · ${stale ? '行情待恢复' : esc(sources[feed.status] || feed.status)}</span>`;
  });
  body.innerHTML = `
    <div class="radar-metrics">
      <div><small>行情监测</small><strong>${result.enabled ? '已启用' : '关闭'}</strong></div>
      <div><small>模型 · 近 1 小时 / 24 小时</small><strong>${result.llm ? `${result.calls.hour}/${result.limits.hour} · ${result.calls.day}/${result.limits.day}` : '关闭'}</strong></div>
      <div><small>QQ 事件投递</small><strong>${result.qq ? '已启用' : '关闭'}</strong></div>
    </div>
    ${pills.length || result.unsupported.length ? `<div class="radar-feed">${pills.join('')}${result.unsupported.map(symbol => `<span class="radar-tag">${esc(symbol)} · 无分钟雷达</span>`).join('')}</div>` : ''}
    <div class="decision-events">${result.rows.length ? result.rows.map(record).join('') :
    `<p class="radar-empty">${result.enabled ? '等待首个符合条件的收盘事件。' : '在设置中启用行情监测后，事件会出现在这里。'}</p>`}</div>`;
  body.scrollTop = firstScroll;
}

function study(body, report, cost) {
  const rows = [
    ['all', '全部事件'], ['first_14d','前 14 天'], ['later_14d','后 14 天'],
    ['later_14d/BTCUSDT','后半段 BTC'], ['later_14d/ETHUSDT','后半段 ETH'],
    ...Object.entries(kinds).map(([key,label]) => ['event/'+key,label])
  ];
  const result = report.groups.all[cost];
  body.innerHTML = `
    <div class="radar-study-controls"><div><b>BTC / ETH · 真实 1M K 线</b><p>2026-10-05 至 2026-11-02 UTC · 固定规则重放</p></div>
      <label>往返成本 <select id="decision-cost"><option value="12">12 bp</option><option value="20">20 bp</option></select></label></div>
    <div class="radar-metrics">
      <div><small>可评估事件</small><strong>${result.trades.toLocaleString('zh-CN')}</strong></div>
      <div><small>正净收益占比</small><strong>${result.win_pct}%</strong></div>
      <div><small>每笔平均净收益</small><strong class="${result.mean_net_bps < 0 ? 'radar-negative' : 'radar-positive'}">${result.mean_net_bps} bp</strong></div>
    </div>
    <div class="table-wrap"><table><thead><tr><th>分组</th><th>事件</th><th>模拟成交</th><th>平均净 R</th><th>每笔净 bp</th></tr></thead><tbody>
    ${rows.filter(([key]) => report.groups[key]).map(([key,label]) => {
      const r = report.groups[key][cost];
      return `<tr><td>${esc(label)}</td><td>${r.events}</td><td>${r.trades}</td><td>${r.mean_net_r ?? '—'}</td><td>${r.mean_net_bps ?? '—'}</td></tr>`;
    }).join('')}</tbody></table></div>
    <p class="radar-method">按实际可知时点之后第一根完整分钟开盘入场，最长 30 分钟。同根触及止损和目标时先计止损。多个事件可能属于同一笔观察，表中各形态分组可重叠。</p>
    <p class="radar-method">当前规则的含成本历史净期望为负。事件可作为观察线索。模型复核的前瞻表现和运行延迟在实际启用后单独记录。</p>`;
  $('decision-cost').value = cost;
  $('decision-cost').onchange = event => study(body, report, event.target.value);
}

export function bindDecision(openSettings) {
  const dialog = $('decision-dialog'), body = $('decision-body');
  let mode = 'live', generation = 0, timer, report, eventId = null;
  async function refresh(loading = true) {
    const request = ++generation;
    if (loading) body.textContent = '读取中…';
    $('decision-live').setAttribute('aria-pressed', String(mode === 'live'));
    $('decision-study').setAttribute('aria-pressed', String(mode === 'study'));
    $('decision-risk').setAttribute('aria-pressed', String(mode === 'risk'));
    $('decision-execution').setAttribute('aria-pressed', String(mode === 'execution'));
    try {
      if (mode === 'live') {
        const data = await get('/api/decision', {limit: 35});
        if (request === generation && dialog.open && !body.querySelector('select:focus')) renderLive(body, data);
      } else if (mode === 'risk') {
        renderRisk(body, state.symbols[state.active]?.plan);
      } else if (mode === 'execution') {
        const result = await get('/api/decision/review');
        if (request === generation && dialog.open) renderExecution(body, result, eventId, async message => {
          await refresh();
          const status = $('decision-fill-status');
          if (status) status.textContent = message;
        });
      } else {
        report ||= await get('/api/research/decision');
        if (request === generation && dialog.open) study(body, report, '12');
      }
    } catch (_) {
      if (request === generation && dialog.open && loading) body.textContent = '数据暂不可用，可切换视图重试。';
    } finally {
      if (request === generation && dialog.open && mode === 'live') timer = setTimeout(() => refresh(false), 10_000);
    }
  }
  function show(next) {
    clearTimeout(timer);
    mode = next;
    refresh();
  }
  $('btn-decision').onclick = () => { dialog.showModal(); show('live'); };
  $('close-decision').onclick = () => dialog.close();
  $('decision-live').onclick = () => show('live');
  $('decision-study').onclick = () => show('study');
  $('decision-risk').onclick = () => show('risk');
  $('decision-execution').onclick = () => { eventId = null; show('execution'); };
  body.addEventListener('click', event => {
    const id = event.target.closest('[data-fill-event]')?.dataset.fillEvent;
    if (id) { eventId = Number(id); show('execution'); }
  });
  $('decision-config').onclick = () => { dialog.close(); openSettings('decision'); };
  dialog.addEventListener('close', () => { generation += 1; clearTimeout(timer); });
}

export function renderReplay(root, session) {
  const frame = session.frame, evidence = frame?.decision;
  if (!frame) {
    root.innerHTML = '<p class="radar-empty">校验历史数据并生成价格行为快照…</p>';
    return;
  }
  const v = frame.data;
  const grade = v.structure?.state || '待评估';
  const trade = session.trade;
  const mark = v.annotations?.price_action_events?.at(-1);
  const currentMark = mark?.t === v.candles.at(-1)?.t ? mark : null;
  root.innerHTML = `<article class="decision-event replay-summary">
    <header><b>${esc(session.symbol)} · ${session.tf.toUpperCase()}</b><span class="radar-tag">历史回放</span></header>
    <div class="radar-context">仅截至当前指针的已收盘行情</div>
    <div class="decision-facts"><div class="decision-fact"><b>结构</b><small>${esc(grade)}</small></div>
      <div class="decision-fact"><b>ADX</b><small>${esc(v.features.adx)}</small></div>
      <div class="decision-fact"><b>主要形态</b><small>${esc(v.primary_pattern?.label || v.primary_pattern?.name || '暂无')}</small></div>
      ${currentMark ? `<div class="decision-fact"><b>${esc(currentMark.label)}</b><small>结构位 ${fmtPrice(currentMark.price)}</small></div>` : ''}
      ${evidence?.events.length ? facts(evidence) : '<div class="decision-fact"><b>雷达</b><small>当前时点无分钟事件</small></div>'}
      ${trade ? `<div class="decision-fact"><b>策略信号</b><small>${trade.side > 0 ? '偏多' : '偏空'} · ${esc(timeFull(trade.signal_at))}</small></div>
        ${frame.at >= trade.entry_at ? `<div class="decision-fact"><b>模拟入场 / 止损 / 目标</b><small>${fmtPrice(trade.entry)} / ${fmtPrice(trade.stop)} / ${fmtPrice(trade.target)}</small></div>` : ''}
        ${frame.at >= trade.exit_at ? `<div class="decision-fact"><b>模拟成交结果</b><small>${trade.net_r.toFixed(2)} R</small></div>` : ''}` : ''}
    </div>
    ${trade?.conditions?.length ? `<details class="strategy-reference"><summary>本次条件与实际值</summary>
      ${trade.conditions.map(([field,op,threshold]) =>
        `<div><code>${esc(field)}</code> ${esc(op)} ${esc(threshold)} · 实际 ${esc(trade.evidence[field])}</div>`).join('')}</details>` : ''}
    </article>`;
}
