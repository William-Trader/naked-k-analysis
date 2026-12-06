import { post } from './api.js';
import { esc, timeFull } from './format.js';

export function renderExecution(body, review, eventId, reload) {
  const rows = review.receipts.map(row => `<tr><td>${esc(row.ref)}</td><td>${esc(row.symbol)}</td><td>#${row.event_id}</td>
    <td>${esc(timeFull(row.exit_at))}</td><td>${row.net_bps} bp</td></tr>`).join('');
  body.innerHTML = `
    <div class="radar-study-controls"><div><b>前瞻执行核对 · 近 30 天</b><p>模型等待确认的事件按同一批样本核对规则与模型时点的模拟收益。</p></div></div>
    <div class="radar-metrics">
      <div><small>规则模拟 · ${review.settled} 笔</small><strong>${review.rule_net_bps ?? '—'} bp</strong></div>
      <div><small>同事件规则 / 模型 · ${review.paired} 对</small><strong>${review.paired_rule_net_bps ?? '—'} / ${review.paired_model_net_bps ?? '—'}</strong></div>
      <div><small>已录入实际成交 · ${review.actual_count} 笔</small><strong>${review.actual_net_bps ?? '—'} bp</strong></div>
    </div>
    <form id="decision-fills-form">
    <div class="risk-inputs">
      <label>成交对编号<input name="ref" maxlength="64" required placeholder="例如 venue:receipt-01"></label>
      <label>关联事件 #<input name="event_id" type="number" inputmode="numeric" min="1" step="1" value="${eventId || ''}" required></label>
      <label>方向<select name="side"><option value="1">多</option><option value="-1">空</option></select></label>
      <label>开仓成交时间 · UTC<input name="entry_at" type="datetime-local" step="1" required></label>
      <label>平仓成交时间 · UTC<input name="exit_at" type="datetime-local" step="1" required></label>
      <label>已平仓数量<input name="quantity" type="number" step="any" inputmode="decimal" required></label>
      <label>开仓均价<input name="entry" type="number" step="any" inputmode="decimal" required></label>
      <label>平仓均价<input name="exit" type="number" step="any" inputmode="decimal" required></label>
      <label>双边费用 · 报价币<input name="fees" type="number" step="any" inputmode="decimal" min="0" required></label>
    </div>
    <div class="radar-actions"><button class="primary-btn" type="submit">记录已完成成交</button><span id="decision-fill-status" role="status"></span></div>
    </form>
    <p class="radar-method">同一成交对编号只记录一次。请使用实际成交回单中的均价、数量及双边总费用。模型模拟使用复核后下一根完整分钟开盘，亏损与收益都计入。</p>
    ${rows ? `<div class="table-wrap"><table><thead><tr><th>成交对编号</th><th>标的</th><th>事件</th><th>平仓</th><th>实际净收益</th></tr></thead><tbody>${rows}</tbody></table></div>` : ''}`;
  const form = body.querySelector('#decision-fills-form'), status = body.querySelector('#decision-fill-status');
  form.onsubmit = async event => {
    event.preventDefault();
    const values = new FormData(form), button = event.submitter;
    const payload = {ref:values.get('ref').trim()};
    for (const name of ['event_id','side','quantity','entry','exit','fees']) payload[name] = Number(values.get(name));
    for (const name of ['entry_at','exit_at']) payload[name] = Date.parse(values.get(name) + 'Z');
    if (payload.entry_at >= payload.exit_at || !Number.isFinite(payload.entry_at) || !Number.isFinite(payload.exit_at)) {
      status.textContent = '请核对开仓和平仓时间。';
      return;
    }
    button.disabled = true;
    status.textContent = '正在核对并记录…';
    try {
      const saved = await post('/api/decision/fills',payload);
      if (form.isConnected) await reload(saved.duplicate ? '该记录已存在' : `已记录，实际净收益 ${saved.net_bps} bp`);
    } catch (error) {
      status.textContent = error.message.includes('409') ? '该成交编号已用于其他记录。' : '写入失败。请核对事件、UTC 时间和成交数值。';
    } finally { button.disabled = false; }
  };
}
