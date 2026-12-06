import { esc, fmt, fmtPrice, timeFull } from './format.js';
import { get } from './api.js';
import { chartTheme, palette } from './appearance.js';

const pct = value => Number.isFinite(value) ? (value > 0 ? '+' : '') + value.toFixed(2) + '%' : '—';
const day = ts => new Date(ts).toISOString().slice(0, 10);
const color = value => value < 0 ? 'negative' : value > 0 ? 'positive' : '';
const checks = {
  selected_profile: '锁定候选', rolling_trade_count: '滚动成交量',
  rolling_cost_stress: '成本压力', paired_week_interval: '同周对照区间',
  transfer_and_forward: '新标的和后续时段'
};
const rejects = { sample: '样本量', asset_coverage: '标的覆盖', non_positive: '收益为负', cost: '成本压力' };
let chart, series;
window.addEventListener('nka-appearance', () => {
  chart?.applyOptions(chartTheme());
  series?.forEach(([item, color]) => item.applyOptions({color:palette()[color]}));
});

export function clearResearchChart() {
  chart?.remove();
  chart = null;
  series = null;
}

function renderCurve(summary) {
  const target = document.getElementById('research-equity');
  if (!target || !window.LightweightCharts) return;
  const theme = chartTheme();
  chart = LightweightCharts.createChart(target, {
    ...theme, autoSize:true,
    layout:{...theme.layout,fontFamily:'ui-monospace, monospace',attributionLogo:true},
    timeScale:{...theme.timeScale,minBarSpacing:.1},
  });
  series = [['selected','gold'],['legacy','amber']].map(([key,color]) => {
    const line = chart.addLineSeries({color:palette()[color],lineWidth:2,priceLineVisible:false});
    line.setData(summary[key].daily_equity.map(([ts,equity]) => ({time:ts/1000,value:100*equity})));
    return [line,color];
  });
  chart.timeScale().fitContent();
}

function approval(model) {
  return `<div class="research-checks">${Object.entries(model.promotion.checks).map(([key, pass]) =>
    `<span class="chip ${pass ? 'long' : ''}">${esc(checks[key] || key)} ${pass ? '通过' : '未通过'}</span>`
  ).join('')}</div>`;
}

function foldRows(model, cost) {
  const name = id => id === 'cash' ? '空仓' : model.labels[id] || id;
  return model.folds.map(fold => {
    const rows = fold.tests[cost];
    return `<details class="research-fold"><summary>
      <span>${day(fold.test_start)} 至 ${day(fold.test_end)}</span>
      <b>${esc(name(fold.profile))}</b>
      <span class="${color(rows.selected.return_pct)}">${pct(rows.selected.return_pct)}</span>
      <span class="muted">基线 ${pct(rows.legacy.return_pct)}</span>
    </summary><div class="table-wrap"><table><thead><tr><th>配置</th><th>训练收益</th><th>验证收益</th><th>验证笔数</th><th>验证压力</th><th>选择依据</th></tr></thead>
      <tbody>${Object.entries(fold.selection).map(([id, row]) => `<tr>
      <td>${esc(name(id))}</td><td>${pct(row.train_return_pct)}</td><td>${pct(row.validation_return_pct)}</td>
      <td>${row.validation_n}</td><td>${pct(row.validation_stress_pct)}</td>
      <td>${row.rejected.length ? row.rejected.map(key => esc(rejects[key] || key)).join(' · ') : '通过初筛'}</td>
    </tr>`).join('')}</tbody></table></div>
    <div class="research-ledger-toolbar"><button class="ghost-btn" data-execution-fold="${fold.fold}">查看逐笔成交</button>
      <span class="muted">基础成本 ${esc(model.ledger.cost_bps)} bp</span></div>
    <div class="research-ledger" id="execution-fold-${fold.fold}"></div></details>`;
  }).join('');
}

function cohortRows(model, cohort, cost) {
  const cohortReport = model.frozen.external[cohort];
  const pair = cohortReport.results[cost];
  const variants = model.profile_comparisons[cohort];
  const label = model.frozen.profile === 'cash' ? '空仓' : model.labels[model.frozen.profile];
  return `<p class="cohort-note">${day(cohortReport.start)} 至 ${day(cohortReport.end)} UTC · 冻结选择 ${esc(label)} ${pct(pair.selected.return_pct)} · 原规则 ${pct(pair.legacy.return_pct)}</p>
    <div class="table-wrap"><table><thead><tr><th>固定配置（探索性）</th><th>笔数</th><th>累计净值</th><th>最大回撤</th><th>平均 R</th></tr></thead>
    <tbody>${Object.entries(variants).map(([key, values]) => {
      const row = values[cost];
      return `<tr><td>${esc(model.labels[key] || key)}</td><td>${row.trades}</td><td class="${color(row.return_pct)}">${pct(row.return_pct)}</td>
      <td>${row.drawdown_pct.toFixed(2)}%</td><td>${row.mean_r ?? '—'}</td></tr>`;
    }).join('')}</tbody></table></div>`;
}

const exits = {stop_gap: '跳空止损', target_gap: '跳空到目标', double_touch: '双触 · 先止损',
  stop: '止损', target: '止盈', timeout: '持仓到期', data_gap: '数据断档', last_observed_close: '末尾可见收盘'};

function exportLedger(rows, fold) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(rows, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'nka-execution-fold-' + fold + '.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function fillLedger(button, model) {
  const fold = button.dataset.executionFold;
  const box = document.getElementById('execution-fold-' + fold);
  if (!box || button.disabled) return;
  button.disabled = true;
  box.textContent = '正在校验并读取逐笔账本…';
  try {
    const data = await get('/api/research/walk-forward/ledger', { fold });
    if (data.error) throw new Error(data.error);
    if (!box.isConnected) return;
    box.innerHTML = `<div class="research-ledger-toolbar">
      <button class="ghost-btn" data-ledger-export>导出本折 ${data.rows.length} 笔</button>
      <span class="muted">账本 SHA-256 ${esc(data.metadata.sha256.slice(0, 12))}</span></div>
      <div class="table-wrap execution-table"><table><thead><tr>
      <th>入场</th><th>标的 / 配置</th><th>方向</th><th>成交价</th><th>退出原因</th><th>费用</th><th>净盈亏 R</th></tr></thead><tbody>
      ${data.rows.map(row => `<tr><td>${timeFull(row.entry_at)}</td>
        <td>${esc(row.symbol)} · ${esc(model.labels[row.profile] || row.profile)}</td>
        <td>${row.side === 1 ? '多' : '空'}</td>
        <td>${fmtPrice(row.entry)} → ${fmtPrice(row.exit)}</td>
        <td>${esc(exits[row.reason] || row.reason)}</td><td>${fmt(row.commission, 2)}</td>
        <td class="${color(row.r)}">${fmt(row.r, 3)}</td></tr>`).join('') || '<tr><td colspan="7">本折没有模拟成交</td></tr>'}
      </tbody></table></div>`;
    box.querySelector('[data-ledger-export]').onclick = () => exportLedger(data, fold);
  } catch (error) { box.textContent = '读取失败：' + error.message; }
  finally { button.disabled = false; }
}

export function renderWalk(body, model, selectedCost = model.study.base_cost_bps, cohort = 'transfer_assets') {
  clearResearchChart();
  const summary = model.summary[selectedCost];
  const frozenName = model.frozen.profile === 'cash' ? '空仓' : model.labels[model.frozen.profile];
  const paired = summary.paired;
  body.innerHTML = `<div class="research-summary">
    <div><b>${model.folds.length} 折样本外</b> · BTC / ETH · 1H 撮合</div>
    <label>往返成本 <select id="walk-cost" aria-label="往返成本">${Object.keys(model.summary).map(cost => `<option value="${esc(cost)}">${esc(cost)} bp</option>`).join('')}</select></label>
  </div>
  <div class="research-kpis">
    <div><span>滚动选择</span><b class="${color(summary.selected.return_pct)}">${pct(summary.selected.return_pct)}</b><small>${summary.selected.trades} 笔 · 回撤 ${summary.selected.drawdown_pct}%</small></div>
    <div><span>原价格行为对照</span><b class="${color(summary.legacy.return_pct)}">${pct(summary.legacy.return_pct)}</b><small>${summary.legacy.trades} 笔 · 回撤 ${summary.legacy.drawdown_pct}%</small></div>
    <div><span>冻结选择</span><b>${esc(frozenName)}</b><small>${model.promotion.eligible ? '通过研究门槛' : '未晋级'}</small></div>
  </div>
  <div id="research-equity" aria-label="滚动组合净值与原规则净值"></div>
  <p class="research-legend"><span>滚动选择</span><span>原规则</span>${paired ? '同周平均差 95% 区间 ' + esc(paired.ci95.join(' 至 ')) + ' pp' : ''}</p>
  ${model.configuration_matches ? '' : '<p class="research-danger">当前配置与冻结报告哈希不一致。请重新运行报告以核对配置。</p>'}
  ${approval(model)}
  <h3>每折选择与拒绝</h3><div class="research-folds">${foldRows(model, selectedCost)}</div>
  <div class="research-summary external-head"><h3>外部复核</h3><select id="walk-cohort" aria-label="外部样本">
    <option value="transfer_assets">未参与选参 · SOL / BNB</option><option value="later_dates">快照后 · BTC / ETH</option>
  </select></div>
  ${cohortRows(model, cohort, selectedCost)}
  <p>每笔按实际止损距离约束仓位，计入两边费用和滑点。同根双触优先止损。探索性行仅用于观察配置差异。</p>`;
  const picker = document.getElementById('walk-cost');
  picker.value = selectedCost;
  picker.onchange = () => renderWalk(body, model, picker.value, cohort);
  const asset = document.getElementById('walk-cohort');
  asset.value = cohort;
  asset.onchange = () => renderWalk(body, model, selectedCost, asset.value);
  for (const button of body.querySelectorAll("[data-execution-fold]")) {
    button.onclick = () => fillLedger(button, model);
  }
  renderCurve(summary);
}
