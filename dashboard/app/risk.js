// Quote-currency risk for a single hypothetical position. Round down by lot size.
export function sizeRisk({side, equity, budgetPct, entry, stop, target, bps, gapBps, lot}) {
  if (![-1,1].includes(side) || ![equity,budgetPct,entry,stop,target,bps,gapBps,lot].every(Number.isFinite)
      || Math.min(equity,entry,stop,target,lot) <= 0 || budgetPct <= 0 || budgetPct > 10
      || bps < 0 || bps > 500 || gapBps < 0 || gapBps > 2500
      || side * (entry - stop) <= 0 || side * (target - entry) <= 0) return null;
  const fee = bps / 20_000;
  const risk = side * (entry - stop) + (entry + stop) * fee;
  const capped = Math.min(equity * budgetPct / 100 / risk, equity / (entry * (1 + fee)));
  const units = Math.floor(capped / lot) * lot;
  const gapPrice = stop * (1 - side * gapBps / 10_000);
  const gapRisk = side * (entry - gapPrice) + (entry + gapPrice) * fee;
  const reward = side * (target - entry) - (entry + target) * fee;
  if (![units, gapRisk, reward].every(Number.isFinite)) return null;
  return {units, notional:units * entry, stopLoss:units * risk, stressLoss:units * gapRisk,
    reward:units * reward, netRR:reward / risk, cappedByCash: capped < equity * budgetPct / 100 / risk};
}

export function renderRisk(root, plan) {
  const fields = [['equity','账户权益','10000'],['budgetPct','单笔风险预算 (%)','0.5'],
    ['entry','参考入场',plan?.trigger],['stop','止损参考',plan?.stop],['target','目标参考',plan?.target1],
    ['bps','往返成本 (bp)','12'],['gapBps','止损外额外跳空 (bp)','25'],['lot','最小数量步长','0.0001']];
  root.innerHTML = `<div class="radar-study-controls"><div><b>单笔风险测算</b><p>权益、价格和损益使用同一报价币种。可载入当前计划，或填入自己的假设。</p></div>
    <button class="ghost-btn" id="risk-plan" ${plan?.trigger && plan?.stop && plan?.target1 ? '' : 'disabled'}>载入当前计划</button></div>
    <div class="risk-inputs"><label>方向<select id="risk-side"><option value="1">多</option><option value="-1">空</option></select></label>
    ${fields.map(([id,label,value]) => `<label for="risk-${id}">${label}<input id="risk-${id}" inputmode="decimal" type="number" step="any"
      placeholder="输入数值" value="${['entry','stop','target'].includes(id) ? '' : value}"></label>`).join('')}</div>
    <div id="risk-result" class="radar-metrics" aria-live="polite"></div>
    <p class="radar-method">名义金额受权益上限约束，数量按步长向下取整。跳空压力额是给定情形的估算。</p>`;
  const get = id => root.querySelector('#risk-' + id);
  const format = new Intl.NumberFormat('zh-CN',{maximumFractionDigits:8});
  function draw() {
    const args = Object.fromEntries(fields.map(([id]) => [id,get(id).valueAsNumber]));
    const result = sizeRisk({...args,side:Number(get('side').value)});
    const stats = get('result');
    if (!result) {
      stats.textContent = '填写有效参数。多头须满足止损 < 入场 < 目标，空头顺序相反。';
      return;
    }
    stats.innerHTML = [['建议数量上限',result.units],['名义金额',result.notional],['计划止损损失',result.stopLoss],
      ['跳空压力损失',result.stressLoss],['目标净损益',result.reward],['扣成本盈亏比',result.netRR]].map(([name,value]) =>
      `<div><small>${name}</small><strong>${format.format(value)}</strong></div>`).join('');
  }
  root.querySelector('.risk-inputs').addEventListener('input',draw);
  get('plan').onclick = () => {
    get('side').value = plan.side === 'short' ? '-1' : '1';
    for (const [id,key] of [['entry','trigger'],['stop','stop'],['target','target1']]) get(id).value = Number(plan[key]);
    draw();
  };
  draw();
}
