import { get } from './api.js';
import { esc, fmtPrice, timeFull } from './format.js';
import { state } from './store.js';
import { renderStrategy, strategyMetadata, clearStrategy } from './strategy.js';
import { renderWalk, clearResearchChart } from './walk-research.js';

const labels = {
  persistence: '上根涨跌延续', ema_align: '均线排列', legacy_trend: '原趋势分',
  stance: '原价格行为信号', symmetric_trend: '对称趋势分 60/40',
  symmetric_55: '对称趋势分 55/45', symmetric_65: '对称趋势分 65/35',
  symmetric_confirmed: '趋势与结构同时确认', stance_v22: '原信号 + v2.2 门禁',
  stance_quality: '原信号 + 质量分', stance_continuation: '原信号 + 均线斜率'
};
const percentage = v => Number.isFinite(v) ? v + '%' : '—';
const interval = v => v?.length ? v.map(percentage).join(' 至 ') : '样本不足';
const utc = ms => new Date(ms).toISOString().slice(0, 10);
let report;

export function bindResearch(replayTrade) {
  const dialog = document.getElementById('research-dialog');
  const body = document.getElementById('research-body');
  const nav = document.getElementById('research-nav');
  let sequence = 0;
  let walk;
  document.getElementById('btn-close-research').onclick = () => dialog.close();
  dialog.addEventListener('close', () => { sequence += 1; clearResearchChart(); clearStrategy(body); });
  nav.onclick = event => {
    const target = event.target.closest('[data-research-tab]');
    if (target) open(target.dataset.researchTab);
  };
  document.getElementById('btn-research').onclick = () => {
    dialog.showModal();
    open('walk');
  };
  async function open(tab) {
    for (const button of nav.querySelectorAll('button')) {
      button.setAttribute('aria-pressed', String(tab === button.dataset.researchTab));
    }
    const request = ++sequence;
    clearResearchChart();
    clearStrategy(body);
    body.textContent = '正在读取研究数据…';
    try {
      if (tab === 'strategy') {
        const meta = await strategyMetadata();
        if (request === sequence && dialog.open) renderStrategy(body, meta, (symbol, tf, trade) => {
          dialog.close();
          replayTrade(symbol, tf, trade);
        }, state.active);
      } else if (tab === 'walk') {
        walk ||= await get('/api/research/walk-forward');
        if (walk.error) { const error = walk.error; walk = null; throw new Error(error); }
        if (request === sequence && dialog.open) renderWalk(body, walk);
      } else if (tab === 'shadow') {
        const result = await get('/api/price-action', { symbol: state.active, limit: 120 });
        if (result.error) throw new Error(result.error);
        if (request === sequence && dialog.open) drawShadow(body, result);
      } else {
        report ||= await get('/api/research');
        if (report.error) { const error = report.error; report = null; throw new Error(error); }
        if (request === sequence && dialog.open) draw(report.forward ? 'forward' : 'test');
      }
    } catch (error) {
      if (request === sequence && dialog.open) body.textContent = '读取失败：' + error.message;
    }
  }
  function draw(which) {
    const forward = which === 'forward' && report.forward;
    const sample = forward ? report.forward.scores : report.test;
    const candidate = report.selection.candidate;
    const range = forward
      ? utc(Math.min(...Object.values(report.forward.manifest.starts))) + ' 至 ' + utc(report.forward.manifest.ends_before_ms)
      : utc(report.split.test_start_ms) + ' 至 ' + utc(report.split.last_exit_ms);
    const options = '<option value="test">历史留出时段</option>' +
      (report.forward ? '<option value="forward">快照后独立时段</option>' : '');
    body.innerHTML = `<div class="research-summary">
      <span>${esc(range)} UTC · 往返成本 ${report.cost_bps} bp</span>
      <select id="research-window" aria-label="验证时段">${options}</select>
    </div>
    <div class="table-wrap"><table><thead><tr><th>规则</th><th>方向命中</th><th>命中区间</th><th>覆盖</th><th>模拟笔数</th><th>平均净收益</th>${forward ? '' : '<th>20 bp</th>'}</tr></thead><tbody>
    ${Object.entries(sample).map(([key, item]) => `<tr>
      <td>${esc(labels[key] || key)}${key === candidate ? ' · 候选' : ''}</td>
      <td>${percentage(item.direction_accuracy_pct)}</td><td>${interval(item.accuracy_weekly_ci)}</td>
      <td>${percentage(item.coverage_pct)}</td><td>${item.trades}</td>
      <td style="color:${item.mean_net_pct > 0 ? 'var(--up)' : item.mean_net_pct < 0 ? 'var(--down)' : 'var(--muted)'}">${percentage(item.mean_net_pct)}</td>
      ${forward ? '' : '<td>' + percentage(report.cost_stress_mean_net_pct[key]?.['20']) + '</td>'}
    </tr>`).join('')}
    </tbody></table></div>
    <p>方向命中按相邻 4H 收盘涨跌核对，覆盖率分母为可用时点。平均净收益按下一根开盘到收盘扣除成本，采用固定时段模拟。</p>
    <p>${report.selection.passes_promotion && !forward ? '历史门槛通过。实盘与外部样本仍需验证。' : '证据不足以替换现有自动计划规则。'} ${forward ? '独立段样本较短，周分块不足时不展示区间。' : '区间采用 BTC 和 ETH 共用 UTC 周分块重采样。'}</p>`;
    const select = document.getElementById('research-window');
    select.value = which;
    select.onchange = () => draw(select.value);
  }
}

const shadowStatus = { pending: '待收盘', missing: '目标 K 线缺失', abstained: '弃权',
  hit: '命中', miss: '未命中', flat: '平盘' };
const setupLabels = { legacy: '原规则', pullback: '趋势回踩', breakout: '区间突破', failed_breakout: '假突破回归' };

function drawShadow(body, result) {
  const names = new Map(result.profiles.map(profile => [profile.id, profile.label]));
  const groups = new Map();
  for (const row of result.counts) {
    const key = [row.profile, row.protocol_hash, row.params_version].join(':');
    if (!groups.has(key)) groups.set(key, { ...row, totals: {} });
    groups.get(key).totals[row.status] = row.n;
  }
  body.innerHTML = `<div class="research-summary"><b>${esc(state.active)} · ${esc(names.get(result.profile) || '记录关闭')}</b>
    <button class="ghost-btn" id="research-shadow-export" ${result.rows.length ? '' : 'disabled'}>导出记录</button></div>
    <div class="table-wrap"><table><thead><tr><th>配置</th><th>已结算方向</th><th>命中</th><th>待结算</th><th>弃权</th><th>数据缺口</th></tr></thead><tbody>
      ${[...groups.values()].map(row => {
        const total = row.totals;
        const n = (total.hit || 0) + (total.miss || 0);
        return `<tr><td>${esc(names.get(row.profile) || row.profile)} · ${esc(row.protocol_hash.slice(0, 8))} · 参数 v${row.params_version}</td>
          <td>${n}</td><td>${n ? ((total.hit || 0) * 100 / n).toFixed(1) + '%' : '—'}</td><td>${total.pending || 0}</td>
          <td>${total.abstained || 0}</td><td>${total.missing || 0}</td></tr>`;
      }).join('') || '<tr><td colspan="6">暂无影子观察</td></tr>'}
    </tbody></table></div>
    <p>「设置 → 研究模式」可以选择记录配置。这里只计前瞻方向，并按协议哈希和参数版本对照。</p>
    <h3>最近记录</h3>
    <div class="table-wrap"><table><thead><tr><th>信号收盘</th><th>规则</th><th>方向</th><th>目标收盘</th><th>状态</th><th>原价变动</th></tr></thead><tbody>
      ${result.rows.slice(0, 30).map(row => `<tr><td>${timeFull(row.signal_at)}</td><td>${esc(setupLabels[row.setup] || names.get(row.profile) || row.profile)}</td>
        <td>${row.side === 1 ? '偏多' : row.side === -1 ? '偏空' : '弃权'}</td>
        <td>${fmtPrice(row.target_price)}</td><td>${esc(shadowStatus[row.status] || row.status)}</td>
        <td>${Number.isFinite(row.change_pct) ? row.change_pct.toFixed(3) + '%' : '—'}</td></tr>`).join('') || '<tr><td colspan="6">暂无观察记录</td></tr>'}
    </tbody></table></div>`;
  document.getElementById('research-shadow-export').onclick = () => {
    const blob = new Blob([JSON.stringify(result, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'nka-shadow-' + state.active + '.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
}
