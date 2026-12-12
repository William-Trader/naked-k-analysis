import {
  fmt, fmtPrice, pct, colorOf, dirCN, statusCN, agreeCN, esc,
  timeHM, timeFull, timeAgo, marketCN
} from './format.js';
import { get } from './api.js';

const $ = id => document.getElementById(id);
const structureCN = value => ({
  up: '上行', down: '下行', range: '区间', transition: '过渡', unknown: '未确定'
})[value] || value || '—';
const mtfCN = value => ({
  aligned_up:'同向上行', aligned_down:'同向下行', mixed:'结构混合', neutral:'结构中性'
})[value] || '—';

function card(title, sub, body, cls = '') {
  return `<section class="card ${cls}">
    <div class="card-h"><b>${esc(String(title))}</b><span>${esc(String(sub || ''))}</span></div>
    <div class="card-b">${body}</div>
  </section>`;
}

function verdictCard(p) {
  const c = p.combined || {};
  const dir = c.direction || 'neutral';
  const conf = c.confidence ?? null;
  const votes = (c.intervals || []).filter(row => row.direction === dir && dir !== 'neutral').length;
  const agreement = c.agreement === 'aligned' && votes < 2 ? '部分周期同向' : agreeCN(c.agreement);
  const rows = (c.intervals || []).map(x => {
    const col = x.direction === 'long' ? 'var(--up)' : x.direction === 'short' ? 'var(--down)' : 'var(--muted)';
    return `<div class="list-row"><span>${esc(x.interval)}</span>
      <span style="color:${col}">${dirCN(x.direction)} · ${x.confidence ?? '—'}</span>
      <span class="muted">结构 ${esc(structureCN(x.structure))}</span></div>`;
  }).join('');
  return card('综合研判', c.grade ? '等级 ' + c.grade : '', `
    <div class="verdict">
      <div>
        <div class="v-dir ${dir}">${dirCN(dir)}</div>
        <div class="chips">
          <span class="chip ${dir === 'long' ? 'long' : dir === 'short' ? 'short' : ''}">${esc(agreement)}</span>
          <span class="chip">${mtfCN(p.mtf?.label)}</span>
        </div>
      </div>
      <div class="v-meta">规则质量分<br><b style="font-size:18px;color:var(--gold)">${conf ?? '—'}</b><br>
        <span>${esc(p.name || p.symbol)}</span></div>
    </div>
    <div class="conf" aria-label="规则质量分以 0–100 显示，算法上限依模式而异"><i style="width:${Math.max(0, Math.min(100, conf || 0))}%"></i></div>
    <div class="v-reasons">${(c.reasons || []).slice(0, 3).map(esc).join('<br>') || '等待更多结构信息'}</div>
    ${rows ? `<div style="margin-top:8px">${rows}</div>` : ''}
  `);
}

function stepper(status) {
  const steps = ['armed', 'triggered', 'confirmed', 'managing'];
  const idx = Math.max(0, steps.indexOf(status));
  return `<div class="stepper">${steps.map((s, i) =>
    `<div class="st ${i < idx ? 'done' : ''} ${i === idx ? 'now' : ''}">${statusCN(s)}</div>`
  ).join('')}</div>`;
}

function multiTfCard(p) {
  const order = p.interval_order || Object.keys(p.intervals || {});
  const cur = window.__nkaRightInterval;
  const rows = order.map(tf => {
    const iv = (p.intervals || {})[tf] || {};
    const st = iv.stance || {};
    const tr = iv.trend || {};
    const col = st.direction === 'long' ? 'var(--up)' : st.direction === 'short' ? 'var(--down)' : 'var(--muted)';
    return `<button class="list-row tf-row" data-act="right-interval" data-tf="${esc(String(tf))}">
      <span class="mono" style="min-width:34px;color:${tf === cur ? 'var(--gold)' : 'var(--text-dim)'}">${tf.toUpperCase()}</span>
      <span style="color:${col};min-width:44px">${dirCN(st.direction)}</span>
      <span class="mono">${st.confidence ?? '—'}</span>
      <span class="muted">结构 ${esc(structureCN(iv.structure?.state))}</span>
      <span class="muted mono">${tr.score ?? '—'}</span>
    </button>`;
  }).join('');
  return card('多周期矩阵', `${order.length} 个周期`,
    rows ? '<div class="list-row muted"><span>周期</span><span>方向</span><span>质量</span><span>结构</span><span>趋势分</span></div>' + rows : '<div class="empty">无周期</div>');
}

function planCard(p) {
  const plan = p.plan;
  if (!plan) {
    return card('交易计划', 'PLAN', `
      <div class="empty">当前无有效计划。<br>引擎在结构成立时自动建立；也可立即分析。</div>
      <div class="plan-actions"><button class="ghost-btn" data-act="analyze">立即分析</button></div>
    `);
  }
  const sideCls = plan.side === 'long' ? 'long' : 'short';
  const ttl = plan.ttl_at ? timeFull(plan.ttl_at) : '—';
  const ev = (plan.snapshot && plan.snapshot.reasons) || [];
  return card('交易计划', `#${plan.id || '—'} · ${esc(plan.interval || '')}`, `
    ${stepper(plan.status)}
    <div class="plan-side">
      <span class="side-badge ${sideCls}">${plan.side_cn || dirCN(plan.side)}</span>
      <span class="plan-status">${statusCN(plan.status)}</span>
    </div>
    <div class="plan-levels">
      <div class="lvl entry"><span>触发</span><b>${fmtPrice(plan.trigger)}</b></div>
      <div class="lvl stop"><span>止损</span><b>${fmtPrice(plan.stop)}</b></div>
      <div class="lvl tp"><span>目标1</span><b>${fmtPrice(plan.target1)}</b></div>
    </div>
    <div class="plan-foot">
      <span>R:R <b style="color:var(--gold)">${plan.rr ?? '—'}</b></span>
      <span>质量 ${plan.confidence ?? '—'} · ${esc(plan.grade || '')}</span>
      <span>风险 ${plan.risk_pct ?? '—'}%</span>
    </div>
    <div class="plan-foot"><span>目标2 ${fmtPrice(plan.target2)}</span><span>失效 ${ttl}</span></div>
    ${plan.advice && plan.advice.action ? `<div class="plan-advice"><span>操作建议</span>${esc(plan.advice.action)}</div>` : ''}
    ${plan.invalidation ? `<div class="plan-inval">失效条件：${esc(plan.invalidation)}</div>` : ''}
    ${ev.length ? `<div class="v-reasons" style="margin-top:6px">${ev.slice(0, 2).map(esc).join('<br>')}</div>` : ''}
    <div class="plan-actions">
      <button class="ghost-btn" data-act="void-plan" data-id="${esc(String(plan.id))}">作废计划</button>
      <button class="ghost-btn" data-act="analyze">重新分析</button>
    </div>
  `);
}

function intervalCard(p, tf) {
  const iv = (p.intervals || {})[tf];
  if (!iv) return card('周期分析', '', '<div class="empty">暂无周期数据</div>');
  const st = iv.stance || {};
  const f = iv.features || {};
  const struct = iv.structure || {};
  const pats = (iv.patterns || []).slice(0, 4);
  const patRows = pats.length ? pats.map(x => {
    const col = x.direction === 'bullish' ? 'var(--up)' : x.direction === 'bearish' ? 'var(--down)' : 'var(--muted)';
    const q = Math.max(0, Math.min(100, x.quality || 0));
    return `<div class="pat-row"><span style="color:${col}">${esc(x.label || x.type)}</span>
      <span class="ql"><i><b style="width:${q}%"></b></i><span class="mono">${q}</span></span></div>`;
  }).join('') : '<div class="empty">无标准形态，等待结构</div>';
  return card('周期分析', tf.toUpperCase(), `

    <div class="kv">
      <div><span>趋势分 / 100</span><b>${fmt(iv.trend?.score, 1)}</b></div>
      <div><span>方向</span><b style="color:${st.direction === 'long' ? 'var(--up)' : st.direction === 'short' ? 'var(--down)' : 'var(--muted)'}">${dirCN(st.direction)}</b></div>
      <div><span>结构</span><b>${esc(structureCN(struct.state))}</b></div>
      <div><span>ADX</span><b>${fmt(f.adx, 1)}</b></div>
      <div><span>RSI</span><b>${fmt(f.rsi, 1)}</b></div>
      <div><span>ATR%</span><b>${fmt(f.atr_pct, 2)}</b></div>
      <div><span>VOL Z</span><b>${fmt(f.vol_z, 2)}</b></div>
      <div><span>20 根区间位置</span><b>${Number.isFinite(f.pos20) ? Math.round(f.pos20 * 100) + '%' : '—'}</b></div>
      <div><span>重叠</span><b>${fmt(f.overlap, 2)}</b></div>
    </div>
    <div style="margin-top:8px">${patRows}</div>
    ${struct.bos ? `<div class="muted" style="font-size:10px;margin-top:6px">BOS ${esc(struct.bos.kind)} @ ${fmtPrice(struct.bos.level)}${struct.choch ? ' · CHoCH' : ''}</div>` : ''}
    ${(st.reasons || []).length ? `<div class="v-reasons" style="margin-top:6px">${st.reasons.slice(0, 3).map(esc).join('<br>')}</div>` : ''}
  `);
}

function levelsCard(p, tf) {
  const iv = (p.intervals || {})[tf] || {};
  const ann = iv.annotations || {};
  const lv = ann.levels || {};
  const rows = (arr, cls) => (arr || []).slice(0, 4).map(x => `
    <button class="list-row tf-row" data-act="focus-price" data-price="${esc(x.price)}">
      <span class="lv" style="color:${cls}">${fmtPrice(x.price)}</span>
      <span class="muted">${x.touches || 0} 次</span>
      <span class="muted">${x.distance_pct > 0 ? '+' : ''}${fmt(x.distance_pct, 2)}%</span>
      <span class="strength">${[1, 2, 3, 4, 5].map(i => `<i class="${i <= (x.strength || 0) ? 'on' : ''}"></i>`).join('')}</span>
    </button>`).join('');
  return card('关键价位', tf.toUpperCase(), `
    <div class="muted" style="font-size:9.5px;letter-spacing:.1em;margin-bottom:3px">阻力 RESISTANCE</div>
    ${rows(lv.resistances, 'var(--resistance)') || '<div class="empty">—</div>'}
    <div class="muted" style="font-size:9.5px;letter-spacing:.1em;margin:8px 0 3px">支撑 SUPPORT</div>
    ${rows(lv.supports, 'var(--support)') || '<div class="empty">—</div>'}
  `);
}

function llmCard(p, st) {
  const status = st.llm || {};
  const note = st.llmNotes[p.symbol];
  let body = '';
  if (!status.enabled) {
    body = `<div class="empty">LLM 未启用。<br><span class="mono">${esc(status.reason || '')}</span></div>`;
  } else if (!note) {
    body = `<div class="empty">让模型基于当前结构写一段解读（不参与定价）。</div>`;
  } else if (note.error) {
    body = `<div class="empty" style="color:var(--amber)">解读失败：${esc(note.error)}</div>`;
  } else {
    body = `<div class="llm-box">
      <div class="sum">${esc(note.summary || '')}</div>
      <div>${esc(note.scenario || '')}</div>
      ${note.invalidation ? `<div class="muted" style="margin-top:4px">失效：${esc(note.invalidation)}</div>` : ''}
      ${(note.warnings || []).map(w => `<div class="warn">⚠ ${esc(w)}</div>`).join('')}
    </div>`;
  }
  return card('AI 解读', status.enabled ? esc(status.model || '') : 'OFF', `
    ${body}
    <div class="llm-actions">
      <button class="ghost-btn" data-act="llm-annotate" ${status.enabled ? '' : 'disabled'}>生成解读</button>
      <button class="ghost-btn" data-act="llm-key">配置 API Key</button>
      <button class="ghost-btn" data-act="open-settings">参数库</button>
    </div>
  `);
}

function eventsCard(p) {
  const events = ((p.history && p.history.events) || []).slice(0, 8);
  const rows = events.map(e => {
    const ev = e.event || {};
    const cls = (e.type || '').replace(/[^a-z0-9]/gi, '');
    return `<div class="event ${cls}">
      <span class="t">${timeHM(e.ts)}</span>
      <span class="ty">${esc(e.type)}</span>
      <span class="muted">${esc(ev.reason || '')}</span>
      <span class="px">${fmtPrice(e.price)}</span>
    </div>`;
  }).join('');
  return card('计划事件', 'LIFECYCLE', rows || '<div class="empty">暂无事件</div>');
}

function systemCard(p, st) {
  const s = st.settings || {};
  const prof = p.params_profile || {};
  const feed = (p.data_health || {}).intervals || {};
  const states = Object.entries(feed).map(([tf, data]) =>
    `<div><span>${esc(tf)} 收盘</span><b>${timeFull(data.last_closed_at)} · ${data.ready ? '可用' : '待恢复'}</b></div>`
  ).join('');
  const warning = p.cache_stale ? p.refresh_error : p.automation_paused;
  return card('数据与引擎', 'SYSTEM', `
    <div class="kv">
      <div><span>来源</span><b>${esc(p.source || '—')}</b></div>
      <div><span>市场</span><b>${marketCN(p.market)}</b></div>
      <div><span>数据时间</span><b>${timeFull(p.data_ts)}</b></div>
      <div><span>分析时间</span><b>${timeHM(p.as_of)}</b></div>
      <div><span>参数版本</span><b>v${prof.version ?? 0} · ${esc(prof.source || 'default')}</b></div>
      <div><span>周期模式</span><b>${s.mode === 'single' ? '单周期' : '多周期'}</b></div>
      <div><span>自动触发</span><b>${s.auto_trigger ? 'ON' : 'OFF'}</b></div>
      <div><span>推送</span><b>${s.auto_push ? 'QQ ON' : 'QQ OFF'}</b></div>
      ${states}
    </div>
    ${warning ? `<div class="feed-warning" role="status">${esc(warning)}</div>` : ''}
    <div class="muted" style="font-size:9.5px;margin-top:7px">计划由确定性引擎建立；LLM 只写解读与受限参数建议。</div>
  `);
}

function spacetimeCard(p) {
  const st = p.spacetime;
  if (!st) return '';
  if (st.error) return card('时空状态', 'SPACETIME',
    `<div class="muted">不可用：${esc(st.error)}</div>`);
  const s = st.state || {};
  if (!s.complete) return card('时空状态', 'SPACETIME',
    '<div class="muted">历史不足，状态未生成</div>');
  const scales = Object.entries(s.scale_scores || {})
    .map(([k, v]) => `${esc(k)}h ${Number(v).toFixed(2)}`).join(' · ');
  return card('时空状态', 'SPACETIME · ' + esc(st.rules || 'v2'), `
    <div class="kv">
      <div><span>主导尺度</span><b>${esc(String(s.dominant_scale_h))}h</b></div>
      <div><span>状态</span><b>${esc(s.regime)} / ${esc(s.position_bucket)}</b></div>
      <div><span>结构分位</span><b>${Number(s.position).toFixed(2)}</b></div>
      <div><span>路径效率</span><b>${Number(s.path_efficiency).toFixed(2)}</b></div>
      <div><span>速度 / 加速度</span><b>${Number(s.velocity).toFixed(2)} / ${Number(s.acceleration).toFixed(2)} ATR</b></div>
      <div><span>关键位触碰</span><b>${esc(String(s.level_touches))} 次 · 权重 ${Number(s.level_touch_weight).toFixed(2)}</b></div>
      <div><span>时段</span><b>${esc(s.session)}</b></div>
      <div><span>状态 ID</span><b>${esc(s.state_id)}</b></div>
    </div>
    <div class="muted" style="font-size:9.5px;margin-top:6px">各尺度效率 ${scales}</div>
    <div class="muted" style="font-size:9.5px">${esc(st.explain || '')}</div>
    <div class="muted" style="font-size:9.5px">描述性字段，不参与交易门禁。</div>
  `);
}

const paSetups = { pullback: '趋势回踩', breakout: '区间突破',
  failed_breakout: '假突破回归', legacy: '原价格行为' };
const paProfiles = { legacy: '原价格行为', structure: '三类结构', pullback: '趋势回踩',
  acceptance: '区间突破', rejection: '假突破回归', confirmed: '结构高质量', short_hold: '结构短持仓' };
const paReasons = { warmup: '连续 4H 数据尚未够 160 根', gap: '热身窗口有时间缺口',
  bad_range: '振幅或价格异常', configuration: '配置不可读取',
  quality: '形态出现，质量条件未达标', conflict: '同一时点出现反向结构', no_setup: '没有满足条件的结构',
  weak_trend: '趋势强度不足', no_ema_touch: '未回踩 EMA20', no_followthrough: '没有后续承接',
  no_close_outside_range: '未在区间外收盘', no_sweep_and_reclaim: '没有扫荡后回到区间' };
const paChecks = { original_stance: '原规则方向', strong_adx: 'ADX 强度', steep_slope: '均线斜率',
  volume_confirmation: '量能', clean_overlap: '低重叠', body_followthrough: '实体跟进',
  direction_alignment: '周期方向', strong_body: '实体强度', volume_expansion: '量能扩张',
  controlled_range: '振幅控制', rejection_wick: '拒绝影线', rejection_strength: '收盘位置',
  no_strong_countertrend: '反向趋势过滤', back_inside: '重新进入区间' };

function priceActionCard(frame, settings) {
  const evidence = frame?.price_action;
  if (!evidence) return '';
  if (!evidence.ready) return card('价格行为研究', '4H', `<div class="empty">${esc(paReasons[evidence.reason] || '暂无判断')}</div>`);
  const active = settings.pa_shadow_profile || 'off';
  const fallback = evidence.profiles?.confirmed ? 'confirmed' : Object.keys(evidence.profiles || {}).find(x => x !== 'legacy');
  const requested = active === 'off' ? (fallback || 'legacy') : active;
  const decision = evidence.profiles?.[requested];
  const status = active === 'off' ? '仅查看' : '影子记录配置';
  if (!decision) return '';
  const levels = decision.setup ? `<div class="plan-levels">
      <div class="lvl"><span>信号收盘</span><b>${fmtPrice(decision.reference_price)}</b></div>
      <div class="lvl stop"><span>研究止损</span><b>${fmtPrice(decision.indicative_stop)}</b></div>
      <div class="lvl tp"><span>研究目标</span><b>${fmtPrice(decision.indicative_target)}</b></div>
    </div><div class="research-evidence-checks">
    ${Object.entries(decision.checks || {}).map(([key, passed]) =>
      `<span class="chip ${passed ? 'long' : ''}">${esc(paChecks[key] || key)} ${passed ? '✓' : '—'}</span>`).join('')}
    </div>` : `<div class="empty">${esc(paReasons[decision.reason] || '暂无方向')}</div>`;
  const lines = ['pullback', 'breakout', 'failed_breakout'].map(key =>
    `<div class="list-row"><span>${paSetups[key]}</span><span class="muted">${esc(paReasons[evidence.blocked?.[key]] || '检测到')}</span></div>`
  ).join('');
  return card('价格行为研究', status, `<div class="research-evidence-head">
    <b>${esc(evidence.profile_labels?.[requested] || paProfiles[requested] || requested)}</b>
    <span>${decision.setup ? esc(paSetups[decision.setup] + ' · ' + dirCN(decision.side)) : '等待'}</span>
  </div>${levels}
  <div class="research-evidence-head muted">前 20 根区间 ${fmtPrice(evidence.range[0])} – ${fmtPrice(evidence.range[1])}</div>
  ${lines}`);
}

function annotationPanel(frame) {
  const events = frame?.annotations?.price_action_events || [];
  return `<div class="card"><div class="card-h"><b>价格行为标注</b><span>收盘确认</span></div>
    <div class="card-b annotation-list">
    ${events.length ? events.slice(-18).reverse().map(event => `
      <button class="tf-row annotation-row" data-act="focus-chart-event" data-time="${event.t}" data-price="${event.price}">
        <b class="${event.side > 0 ? 'radar-positive' : 'radar-negative'}">${esc(event.label)} · ${event.side > 0 ? '多' : '空'}</b>
        <small>${esc(timeFull(event.t))} · 结构位 ${fmtPrice(event.price)}</small>
      </button>`).join('') : '<p class="radar-empty">当前图表暂无已确认事件。</p>'}</div></div>`;
}

/* ── Token 用量 ─────────────────────────────────────────────── */
const usageNames = {
  annotate: '图表解读', optimize: '参数调优', strategy_draft: '策略草稿',
  probe: '连通检测', chat: '通用调用'
};
const usageWindows = [['24h', '24 小时'], ['7d', '7 天'], ['30d', '30 天']];
const usageLabel = w => (usageWindows.find(([k]) => k === w) || [w, w])[1];
let usageWindow = '7d';
let usageBound = false;

function tok(n) {
  const v = Number(n) || 0;
  if (v >= 1e9) return (v / 1e9).toFixed(2) + 'B';
  if (v >= 1e6) return (v / 1e6).toFixed(2) + 'M';
  if (v >= 1e3) return (v / 1e3).toFixed(1) + 'K';
  return String(v);
}

function usageKpi(label, value, sub) {
  return `<div><span>${esc(label)}</span><b>${esc(value)}</b>${sub ? `<small>${esc(sub)}</small>` : ''}</div>`;
}

function usageBody(data) {
  const t = data.totals || {};
  if (!t.requests) {
    return '<div class="empty">该窗口内没有 LLM 调用记录。<br><span class="mono">生成一次解读或参数调优后即会记账</span></div>';
  }
  const rows = (data.by_caller || []).map(x => `<tr>
      <td>${esc(usageNames[x.caller] || x.caller)}</td>
      <td>${esc(String(x.requests))}</td>
      <td>${esc(tok(x.prompt_tokens))}</td>
      <td>${esc(tok(x.completion_tokens))}</td>
      <td><b>${esc(tok(x.total_tokens))}</b></td>
      <td>${esc(Number(x.share || 0).toFixed(1) + '%')}</td>
    </tr>`).join('');
  const daily = (data.daily || []).slice(-7);
  const peak = Math.max(1, ...daily.map(d => Number(d.total_tokens) || 0));
  const bars = daily.map(d => `<div class="row">
      <span>${esc(String(d.date || '').slice(5))}</span>
      <span class="usage-bar"><i style="width:${Math.max(2, Math.round((Number(d.total_tokens) || 0) * 100 / peak))}%"></i></span>
      <span>${esc(tok(d.total_tokens))}</span>
    </div>`).join('');
  const model = (data.by_model || []).map(m => esc(m.model) + ' ' + tok(m.total_tokens)).join(' · ');
  return `
    <div class="usage-kpis">
      ${usageKpi('请求', String(t.requests), t.failed ? t.failed + ' 次失败' : '全部成功')}
      ${usageKpi('总 tokens', tok(t.total_tokens), usageLabel(data.window))}
      ${usageKpi('prompt', tok(t.prompt_tokens), '缓存命中 ' + tok(t.cached_tokens))}
      ${usageKpi('completion', tok(t.completion_tokens), '平均 ' + esc(String(t.avg_latency_ms || 0)) + 'ms')}
    </div>
    <div class="usage-note">占比按窗口内总 tokens 计 · 缓存命中率 ${esc(String(t.cache_hit_rate || 0))}% · 模型 ${model || '—'}</div>
    <table class="usage-tbl">
      <thead><tr><th>接口</th><th>请求</th><th>prompt</th><th>completion</th><th>合计</th><th>占比</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>
    ${bars ? `<div class="usage-daily">${bars}</div>` : ''}
    <div class="usage-note">账本 ${esc(String(data.ledger?.file || ''))} · ${esc(String(data.ledger?.rows || 0))} 行 · ${esc(String(Math.round((data.ledger?.bytes || 0) / 1024)))} KB</div>`;
}

function usagePanel(data) {
  const buttons = usageWindows.map(([k, label]) =>
    `<button class="ghost-btn${k === usageWindow ? ' on' : ''}" data-usage-win="${k}">${label}</button>`).join('');
  return card('Token 用量', '按接口记账', `
    <div class="usage-win">${buttons}</div>
    <div id="usage-body">${data ? usageBody(data) : '<div class="empty">读取中…</div>'}</div>`);
}

async function loadUsage(el) {
  if (!usageBound) {
    usageBound = true;
    el.addEventListener('click', async event => {
      const button = event.target.closest('[data-usage-win]');
      if (!button) return;
      usageWindow = button.dataset.usageWin;
      for (const item of el.querySelectorAll('[data-usage-win]')) {
        item.classList.toggle('on', item === button);
      }
      await loadUsage(el);
    });
  }
  const body = el.querySelector('#usage-body');
  if (!body) return;
  body.innerHTML = '<div class="empty">读取中…</div>';
  try {
    body.innerHTML = usageBody(await get('/api/llm/usage', { window: usageWindow }));
  } catch (error) {
    body.innerHTML = `<div class="empty" style="color:var(--amber)">读取失败：${esc(error.message)}</div>`;
  }
}

export function renderPanels(el, st) {
  const p = st.symbols[st.active];
  const frame = st.currentChart;
  const period = st.interval;
  window.__nkaRightInterval = period;
  const mode = st.panel || 'verdict';
  const analysis = p?.interval_order?.map(t => t.toUpperCase()).join(' / ') || '—';
  $('side-sub').textContent = `图表 ${period.toUpperCase()} · 分析 ${analysis}`;
  if (mode === 'usage') {
    el.innerHTML = usagePanel(null);
    loadUsage(el);
    return;
  }
  if (mode === 'events') {
    el.innerHTML = annotationPanel(frame);
    return;
  }
  if (!p || p.error) {
    if (mode === 'structure' && frame) {
      const view = { intervals: { [period]: frame } };
      el.innerHTML = intervalCard(view, period) + priceActionCard(frame, st.settings) + levelsCard(view, period);
      return;
    }
    el.innerHTML = `<div class="skeleton-card">${p ? '数据不可用：' + esc(p.error) : '加载中…'}</div>`;
    return;
  }
  if (mode === 'structure') {
    const view = frame ? { ...p, intervals: { ...p.intervals, [period]: frame } } : p;
    el.innerHTML = intervalCard(view, period) + priceActionCard(frame, st.settings) + levelsCard(view, period) + spacetimeCard(p);
  } else if (mode === 'plans') {
    el.innerHTML = planCard(p) + eventsCard(p);
  } else if (mode === 'system') {
    el.innerHTML = systemCard(p, st) + llmCard(p, st);
  } else {
    el.innerHTML = verdictCard(p) + multiTfCard(p);
  }
}
