import { get, post } from './api.js';
import { esc, fmtPrice, timeFull } from './format.js';
import { chartTheme, palette } from './appearance.js';

const FIELD = 'nka-strategy-draft-v1';
let metadata;

function download(data, name) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data,null,2)], {type:'application/json'}));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function results(output, report, onReplay) {
  const names = {first:'前 14 天',later:'后 14 天'};
  const outcomes = {stop:'止损',double_touch_stop:'同根先止损',target:'目标',
    time:'时间退出',gap_stop:'下跳止损',gap_target:'跳过目标'};
  const entries = Object.entries(report.periods);
  output.innerHTML = `
    <div class="strategy-summary"><div><b>${esc(report.strategy.name)}</b><small>${report.symbol} · ${report.interval.toUpperCase()} · 往返 ${report.strategy.exit.cost_bps} bp</small></div>
      <button class="ghost-btn" data-save-report>导出报告 JSON</button></div>
    <div class="table-wrap"><table><thead><tr><th>时段</th><th>模拟笔数</th><th>正收益占比</th><th>平均净 bp</th><th>最大回撤 R</th></tr></thead><tbody>
      ${entries.map(([key,p]) => `<tr><td>${names[key]}</td><td>${p.trades}</td><td>${p.hit_pct == null ? '—' : p.hit_pct + '%'}</td>
        <td class="${p.mean_net_bps < 0 ? 'radar-negative' : ''}">${p.mean_net_bps ?? '—'}</td><td>${p.max_drawdown_r}</td></tr>`).join('')}
    </tbody></table></div>
    <div class="strategy-curve"></div>
    <div class="strategy-summary"><div><b>逐笔信号</b><small>选择记录可在 K 线上复盘确认、入场、止损和目标</small></div>
      <label><select id="strategy-period"><option value="later">后 14 天</option><option value="first">前 14 天</option></select></label></div>
    <div class="table-wrap strategy-ledger"></div>
    <p class="radar-method">每个时段以 0 R 单独起算，同一标的同时模拟一个头寸。信号在收盘生成，下一分钟开盘模拟入场。同根同时触及止损与目标按止损处理。</p>`;
  const curve = output.querySelector('.strategy-curve');
  const ledger = output.querySelector('.strategy-ledger');
  const select = output.querySelector('#strategy-period');
  const draw = () => {
    const period = report.periods[select.value];
    output.curve?.remove();
    if (output.onTheme) window.removeEventListener('nka-appearance',output.onTheme);
    output.curve = null;
    output.onTheme = null;
    curve.replaceChildren();
    curve.hidden = period.equity.length <= 1;
    if (!curve.hidden) {
      const theme = chartTheme();
      output.curve = LightweightCharts.createChart(curve,{
        ...theme,autoSize:true,layout:{...theme.layout,fontSize:10},
        timeScale:{...theme.timeScale,timeVisible:true,secondsVisible:false},
      });
      const values = new Map(period.equity.map(([time,value]) => [time/1000,value]));
      const points = [...values].map(([time,value]) => ({time,value}));
      const getColors = () => ({lineColor:palette().gold,topColor:palette().gold + '4a',bottomColor:palette().bg + '18'});
      const series = output.curve.addAreaSeries({...getColors(),
        lineWidth:2,priceLineVisible:false,priceFormat:{type:'price',precision:1,minMove:.1}});
      output.onTheme = () => { output.curve?.applyOptions(chartTheme()); series.applyOptions(getColors()); };
      window.addEventListener('nka-appearance',output.onTheme);
      series.setData(points);
      const chart = output.curve;
      chart.timeScale().fitContent();
      requestAnimationFrame(() => {
        if (curve.isConnected && output.curve === chart) chart.timeScale().fitContent();
      });
    }
    const rows = period.ledger.slice(-60).reverse();
    ledger.innerHTML = rows.length ? `<table><thead><tr><th>信号时点</th><th>方向</th><th>入场</th><th>退出</th><th>净 R</th></tr></thead><tbody>
      ${rows.map((trade,i) => `<tr><td><button class="radar-id" data-study-index="${i}">${esc(timeFull(trade.signal_at))}</button></td>
        <td>${trade.side > 0 ? '多' : '空'}</td><td>${fmtPrice(trade.entry)}</td><td>${outcomes[trade.reason]}</td><td>${trade.net_r.toFixed(2)}</td></tr>`).join('')}</tbody></table>`
      : '<p class="radar-empty">该时段没有可模拟成交。</p>';
    ledger.onclick = event => {
      const index = event.target.closest('[data-study-index]')?.dataset.studyIndex;
      if (index !== undefined) {
        const trade = rows[Number(index)];
        onReplay(report.symbol, report.interval, {...trade, conditions:report.strategy[trade.side > 0 ? 'long' : 'short']});
      }
    };
  };
  output.querySelector('[data-save-report]').onclick = () => download(report,'nka-strategy-result.json');
  select.onchange = draw;
  draw();
}

export function clearStrategy(root) {
  const result = root.querySelector('.strategy-results');
  result?.curve?.remove();
  if (result?.onTheme) window.removeEventListener('nka-appearance',result.onTheme);
  if (result) { result.curve = null; result.onTheme = null; }
}

export async function strategyMetadata() {
  metadata ||= await get('/api/research/strategy');
  return metadata;
}

export function renderStrategy(root, meta, onReplay, activeSymbol) {
  let draft;
  try { draft = JSON.parse(localStorage.getItem(FIELD)); } catch (_) {}
  root.innerHTML = `
    <div class="strategy-grid">
      <div class="strategy-config">
        <div class="strategy-controls">
          <label>模板<select id="strategy-template"><option value="">自定义</option>
            ${Object.entries(meta.examples).map(([key,spec])=>`<option value="${key}">${esc(spec.name)}</option>`).join('')}</select></label>
          <label>标的<select id="strategy-symbol">${meta.symbols.map(s=>`<option>${esc(s)}</option>`).join('')}</select></label>
          <label>周期<select id="strategy-interval">${meta.intervals.map(tf=>`<option value="${tf}">${tf.toUpperCase()}</option>`).join('')}</select></label>
        </div>
        <label class="strategy-label" for="strategy-code">策略规则 · JSON</label>
        <textarea id="strategy-code" aria-label="策略规则 JSON" rows="14" spellcheck="false"></textarea>
        <div class="radar-actions"><button class="primary-btn" id="strategy-run">运行回测</button>
          <button class="ghost-btn" id="strategy-save">导出规则</button></div>
        <details class="strategy-reference"><summary>可用字段与比较条件</summary>
          <p>每条规则为 [字段, 比较符, 数值]，同方向全部满足时触发。支持 &gt;、&gt;=、&lt;、&lt;=、==。</p>
          ${Object.entries(meta.features).map(([key,desc]) => `<div><code>${esc(key)}</code> <span>${esc(desc)}</span></div>`).join('')}</details>
        <details class="strategy-reference"><summary>让 LLM 转成策略草稿</summary>
          <textarea id="strategy-idea" aria-label="策略想法" rows="3" maxlength="1200" placeholder="例如：有结构突破、成交量放大时等待顺势，ATR 止损"></textarea>
          <button class="ghost-btn" id="strategy-draft">生成草稿</button></details>
        <p id="strategy-status" class="radar-method" role="status"></p>
      </div>
      <div class="strategy-results"><p class="radar-empty">用 BTC 或 ETH 的冻结分钟档案检验规则。运行后可查看分段表现和逐笔成交。</p></div>
    </div>`;
  const find = id => root.querySelector('#' + id);
  const code = find('strategy-code'), template = find('strategy-template'), output = root.querySelector('.strategy-results');
  const status = find('strategy-status');
  find('strategy-symbol').value = meta.symbols.includes(activeSymbol) ? activeSymbol : meta.symbols[0];
  find('strategy-interval').value = '5m';
  function put(rule) { code.value = JSON.stringify(rule,null,2); }
  put(draft || meta.examples.structure);
  template.value = draft ? '' : 'structure';
  template.onchange = () => {
    if (template.value) put(meta.examples[template.value]);
  };
  code.oninput = () => { template.value = ''; };
  const run = find('strategy-run'), model = find('strategy-draft');
  function parsed() {
    try { return JSON.parse(code.value); }
    catch (_) { status.textContent = 'JSON 格式有误，请检查引号、逗号和括号。'; return null; }
  }
  find('strategy-save').onclick = () => {
    const strategy = parsed();
    if (strategy) download(strategy, 'nka-strategy.json');
  };
  run.onclick = async () => {
    const strategy = parsed();
    if (!strategy) return;
    const symbol = find('strategy-symbol').value, interval = find('strategy-interval').value;
    run.disabled = true;
    status.textContent = '按时点重放并核对分钟执行…';
    try {
      const report = await post('/api/research/strategy',{strategy,symbol,interval});
      if (!run.isConnected) return;
      if (report.error) throw new Error(report.error);
      clearStrategy(root);
      results(output,report,onReplay);
      if (matchMedia('(max-width:700px)').matches) output.scrollIntoView({block:'start'});
      status.textContent = '回测完成。前后时段分别计算。';
      try { localStorage.setItem(FIELD,JSON.stringify(report.strategy)); } catch (_) {}
    } catch (error) { status.textContent = '回测失败 · ' + error.message; }
    finally { run.disabled = false; }
  };
  model.onclick = async () => {
    model.disabled = true;
    status.textContent = '模型正在编写草稿…';
    try {
      const reply = await post('/api/llm/strategy-draft',{idea:find('strategy-idea').value});
      if (!model.isConnected) return;
      if (reply.error) throw new Error(reply.error);
      put(reply.strategy);
      template.value = '';
      status.textContent = '草稿已校验。检查条件后运行回测。';
    } catch (error) { status.textContent = error.message; }
    finally { model.disabled = false; }
  };
}
