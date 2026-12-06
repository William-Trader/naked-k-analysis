import { get, post } from './api.js';
import { appearance, setAppearance } from './appearance.js';
import { state, patch } from './store.js';
import { esc, marketCN, timeFull } from './format.js';

const $ = id => document.getElementById(id);
const intervals = ['15m', '30m', '1h', '4h', '1d'];
const eventLabels = {
  armed: '建立', triggered: '到达触发区', confirmed: '确认', tp1: '目标一', tp2: '目标二',
  stopped: '止损', invalidated: '失效', expired: '过期', state_change: '市场状态', confirm_error: '确认异常'
};
const parameterLabels = {
  stance_adx_trend: '方向门禁 · ADX', stance_overlap_max: '最大 K 线重叠',
  stance_pos_short: '追空位置下限', stance_pos_long: '追多位置上限',
  stance_stop_atr: '止损 ATR 倍数', stance_target_atr: '目标 ATR 倍数',
  stance_min_vol_z: '成交量 Z 下限', trend_adx_trend: '趋势强度 • ADX',
  trend_label_up: '上行分数', trend_label_down: '下行分数',
  trend_label_strong_up: '强上行分数', trend_label_strong_down: '强下行分数',
  signalbar_min_quality: '信号 K 线质量下限'
};
let handlers = {};
let baseline = null;
let activeSymbols = [];
let selected = new Set();
let profileInfo;
let profileSeq = 0;
let paramsSpec = {};
let researchProfiles = [];
let activeTab = 'market';
let universeStage = false;
let openedSettings = 0;
let saving = false;
let discard = false;
const modalFocus = new Map();
const parameterDrafts = new Map();

export function bindSettings(value) { handlers = value || {}; }

function visibleModals() { return [...document.querySelectorAll('.modal:not([hidden])')]; }
function syncFocus() {
  const modals = visibleModals();
  document.querySelector('.app').inert = modals.length > 0;
  for (const modal of modals) modal.inert = modal !== modals.at(-1);
}
function openModal(id, focusId) {
  const el = $(id);
  if (el.hidden) modalFocus.set(el, document.activeElement);
  el.hidden = false;
  syncFocus();
  ($(focusId) || el.querySelector('button')).focus();
}
function closeModal(id, abandon = false) {
  const el = $(id);
  if (id === 'settings-modal') {
    if (saving) return;
    if (!abandon && (changed() || dirtyParams().length) && !discard) {
      discard = true;
      status('存在未保存的更改。再次关闭将放弃草稿。', 'dirty');
      return;
    }
    openedSettings += 1;
  }
  el.hidden = true;
  el.inert = false;
  syncFocus();
  modalFocus.get(el)?.focus();
  modalFocus.delete(el);
}
function status(message, variant = '') {
  $('settings-status').textContent = message;
  $('settings-status').className = 'settings-status ' + variant;
}
function field(name, label, input) {
  return `<div class="field"><label for="${esc(name)}">${esc(label)}</label>${input}</div>`;
}
function number(name, label, value, min, max) {
  return field(name, label, `<input id="${name}" type="number" min="${min}" max="${max}" step="1" value="${esc(value)}" required>`);
}
function toggle(key, label, enabled) {
  return `<label class="toggle"><span>${esc(label)}</span><input type="checkbox" data-setting="${key}" ${enabled ? 'checked' : ''}></label>`;
}
function tab(name) {
  activeTab = ['display', 'market', 'analysis', 'auto', 'decision', 'model', 'params', 'research'].includes(name) ? name : 'market';
  for (const button of $('settings-nav').querySelectorAll('[data-settings-tab]')) {
    button.setAttribute('aria-pressed', String(button.dataset.settingsTab === activeTab));
  }
  for (const section of $('settings-body').querySelectorAll('[data-section]')) {
    section.hidden = section.dataset.section !== activeTab;
  }
  $('settings-body').scrollTop = 0;
  if (activeTab === 'params' && profileInfo === null) loadProfile($('set-param-symbol')?.value);
}

export async function bootModals() {
  for (const button of document.querySelectorAll('[data-close]')) {
    button.addEventListener('click', () => closeModal(button.closest('.modal').id));
  }
  document.addEventListener('keydown', event => {
    const modal = visibleModals().at(-1);
    if (!modal) return;
    if (event.key === 'Escape') { event.preventDefault(); closeModal(modal.id); }
    if (event.key !== 'Tab') return;
    const controls = [...modal.querySelectorAll('button,input,select,a[href]')].filter(
      node => !node.disabled && node.getClientRects().length);
    if (event.shiftKey && document.activeElement === controls[0]) {
      event.preventDefault(); controls.at(-1)?.focus();
    } else if (!event.shiftKey && document.activeElement === controls.at(-1)) {
      event.preventDefault(); controls[0]?.focus();
    }
  });
  $('btn-settings').onclick = () => openSettings();
  $('btn-universe').onclick = () => openUniverse();
  $('universe-search').oninput = event => renderUniverse(event.target.value);
  $('btn-apply-universe').onclick = applyUniverse;
  $('universe-list').onchange = selectSymbol;
  $('btn-save-settings').onclick = saveSettings;
  $('settings-nav').onclick = event => {
    const button = event.target.closest('[data-settings-tab]');
    if (button) tab(button.dataset.settingsTab);
  };
  $('settings-body').onclick = handleSettings;
  $('settings-body').onchange = event => {
    if (event.target.id === 'set-appearance') setAppearance(event.target.value);
    if (event.target.id === 'set-param-symbol') loadProfile(event.target.value);
    if (event.target.id === 'pa-shadow-profile') describeResearchProfile();
    updateDirty();
  };
  $('settings-body').oninput = event => {
    const key = event.target.dataset.pkey;
    if (key && profileInfo) profileInfo.values[key] = event.target.value;
    if (event.target.id !== 'llm-key-input') updateDirty();
  };
}

export function openUniverse(stage = false) {
  universeStage = stage;
  selected = new Set(stage ? activeSymbols : state.settings.active_symbols || []);
  $('universe-search').value = '';
  renderUniverse('');
  openModal('universe-modal', 'universe-search');
}
function selectionLimit() { return Number(universeStage ? $('set-max').value : state.settings.max_symbols) || 6; }
function renderUniverse(query) {
  const term = query.trim().toLowerCase();
  const groups = new Map();
  for (const item of state.universe) {
    if (!`${item.symbol} ${item.name} ${item.market_label || ''}`.toLowerCase().includes(term)) continue;
    const group = item.market_label || marketCN(item.market);
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push(item);
  }
  $('universe-list').innerHTML = [...groups].map(([group, items]) =>
    `<div class="ugroup">${esc(group)}</div>${items.map(item => `<label class="uitem ${selected.has(item.symbol) ? 'on' : ''}">
      <input type="checkbox" data-sym="${esc(item.symbol)}" ${selected.has(item.symbol) ? 'checked' : ''}>
      <span class="code">${esc(item.symbol)}</span><span class="nm">${esc(item.name)}</span>
      <span class="tag">${esc(item.provider)}</span>
    </label>`).join('')}`).join('') || '<div class="empty">没有匹配的标的</div>';
  updateCount();
}
function updateCount(message) {
  $('universe-count').textContent = message || `已选 ${selected.size} / ${selectionLimit()}`;
  $('btn-apply-universe').disabled = !selected.size || selected.size > selectionLimit();
}
function selectSymbol(event) {
  const input = event.target.closest('input[data-sym]');
  if (!input) return;
  const symbol = input.dataset.sym;
  if (input.checked && selected.size >= selectionLimit()) {
    input.checked = false;
    updateCount('已达标的数量上限');
    return;
  }
  if (input.checked) selected.add(symbol);
  else selected.delete(symbol);
  input.closest('.uitem').classList.toggle('on', input.checked);
  updateCount();
}
async function applyUniverse() {
  if (!selected.size || selected.size > selectionLimit()) return;
  if (universeStage) {
    activeSymbols = [...selected];
    renderSymbols();
    const list = $('set-param-symbol');
    const prior = list.value;
    list.replaceChildren(...activeSymbols.map(symbol => new Option(symbol, symbol)));
    if (activeSymbols.includes(prior)) list.value = prior;
    else profileInfo = null;
    updateDirty();
    closeModal('universe-modal');
    return;
  }
  const button = $('btn-apply-universe');
  button.disabled = true;
  try {
    const settings = await post('/api/settings', { active_symbols: [...selected] });
    if (settings.error) throw new Error(settings.error);
    patch({ settings });
    closeModal('universe-modal');
    handlers.onSettingsSaved?.(settings);
  } catch (error) { updateCount(error.message); } finally { button.disabled = false; }
}

function describeResearchProfile() {
  const node = $('research-profile-values');
  if (!node) return;
  const profile = researchProfiles.find(item => item.id === $('pa-shadow-profile').value);
  node.textContent = profile
    ? `止损 ${profile.stop_atr} ATR · 目标 ${profile.reward_r}R · 最长 ${profile.hold_hours}h · 入场跳空上限 ${profile.max_gap_atr} ATR`
    : '';
}

function renderSymbols() {
  $('pool-chips').innerHTML = activeSymbols.map(symbol => `<span class="chip">${esc(symbol)}</span>`).join('');
}

export async function openSettings(section = 'market') {
  if (!$('settings-modal').hidden && baseline) { tab(section); return; }
  const request = ++openedSettings;
  baseline = null;
  profileInfo = null;
  parameterDrafts.clear();
  discard = false;
  $('settings-body').textContent = '正在读取设置…';
  $('btn-save-settings').disabled = true;
  status('');
  openModal('settings-modal', 'settings-title');
  try {
    const [settings, params, llm, research] = await Promise.all([
      get('/api/settings'), get('/api/symbol-params'), get('/api/llm/status'),
      get('/api/price-action', { limit: 1 }).catch(() => ({ error: '研究配置读取失败' }))
    ]);
    if (request !== openedSettings) return;
    activeSymbols = [...(settings.active_symbols || [])];
    paramsSpec = params;
    researchProfiles = research.profiles || [];
    patch({ settings, llm });
    const chosen = (settings.mode === 'single' ? [settings.single_interval] : settings.intervals) || [];
    const opts = intervals.map(x => `<option ${x === settings.single_interval ? 'selected' : ''}>${x}</option>`).join('');
    $('settings-body').innerHTML = `
      <section class="section" data-section="display"><h3>终端外观</h3>
        ${field('set-appearance','配色',`<select id="set-appearance">
          ${[['dark','深色'],['light','浅色'],['system','跟随设备']].map(([value,label]) =>
            `<option value="${value}" ${appearance() === value ? 'selected' : ''}>${label}</option>`).join('')}</select>`)}
        <p class="settings-message">即时应用到图表、面板和研究工作台，并保存在本设备。</p>
      </section>
      <section class="section" data-section="market"><h3>标的池</h3>
        <div id="pool-chips" class="chips"></div>
        <div class="plan-actions"><button class="ghost-btn" data-act="open-universe">管理自选标的</button></div>
        ${number('set-max', '同时启用标的上限', settings.max_symbols, 1, 24)}
      </section>
      <section class="section" data-section="analysis"><h3>分析周期</h3>
        <div class="seg" id="set-mode" aria-label="分析模式">
          <button data-mode="multi" class="${settings.mode !== 'single' ? 'on' : ''}">多周期</button>
          <button data-mode="single" class="${settings.mode === 'single' ? 'on' : ''}">单周期</button>
        </div>
        <div class="iv-picks" id="multi-control">${intervals.map(iv => `<label><input type="checkbox" value="${iv}" data-setting="intervals" ${chosen.includes(iv) ? 'checked' : ''}>${iv.toUpperCase()}</label>`).join('')}</div>
        <div id="single-control">${field('set-single','单周期选择', `<select id="set-single">${opts}</select>`)}</div>
        <p class="settings-message">图表周期可以独立切换。此处只决定自动分析和计划确认用哪些周期。</p>
      </section>
      <section class="section" data-section="auto"><h3>引擎</h3>
        ${toggle('auto_analyze','定时分析',settings.auto_analyze)}
        ${toggle('auto_trigger','到价确认与计划跟踪',settings.auto_trigger)}
        <div class="row2">${number('set-ttl','分析有效期（分钟）',settings.analysis_ttl_min,2,240)}
          ${number('set-trigger','触发轮询（秒）',settings.trigger_seconds,5,300)}</div>
        ${number('set-open-plans','同时有效计划上限',settings.max_open_plans,1,8)}
        <h3>QQ 单群推送</h3>${toggle('auto_push','启用 QQ 投递',settings.auto_push)}
        ${field('set-qq-target','QQ 群目标',`<input id="set-qq-target" maxlength="200" value="${esc(settings.qq_target)}" placeholder="留空读取环境变量">`)}
        ${field('set-push-ssh','SSH 网关（可选）',`<input id="set-push-ssh" maxlength="120" value="${esc(settings.push_ssh)}" placeholder="留空使用本机 OpenClaw">`)}
        <div class="iv-picks">${Object.entries(eventLabels).map(([key, label]) => `<label><input type="checkbox" data-push="${key}" ${(settings.push_severity || []).includes(key) || key === 'armed' && settings.push_armed ? 'checked' : ''}>${label}</label>`).join('')}</div>
        <div class="row2">${number('set-quiet-start','静默开始（本机小时）',settings.quiet_hours?.[0] ?? 23,0,23)}
          ${number('set-quiet-end','静默结束（本机小时）',settings.quiet_hours?.[1] ?? 8,0,23)}</div>
        <div class="plan-actions"><button class="ghost-btn" data-act="diagnostics">读取投递诊断</button></div>
        <div class="settings-message" id="diagnostics" role="status"></div>
      </section>
      <section class="section" data-section="decision"><h3>决策雷达</h3>
        ${toggle('decision_enabled','监测 Binance 现货分钟行情',settings.decision_enabled)}
        ${toggle('decision_llm','让模型复核盘面事件',settings.decision_llm)}
        ${toggle('decision_push','将事件和复核推送到已设置的 QQ 群',settings.decision_push)}
        <div class="row2">${number('set-decision-hour','模型调用 / 滚动 1 小时',settings.decision_calls_hour,1,120)}
          ${number('set-decision-day','模型调用 / 滚动 24 小时',settings.decision_calls_day,1,1000)}</div>
        ${number('set-decision-qq','普通事件投递上限 / 滚动 1 小时',settings.decision_push_hour,1,30)}
        <p class="settings-message">突发波动走优先队列。1M 波动、5M 突破与收回、15M 状态与 4H 背景。QQ 投递需同时启用「引擎与 QQ」中的 QQ 投递，模型连接在「模型连接」配置。</p>
      </section>
      <section class="section" data-section="model"><h3>模型连接</h3>
        ${toggle('llm_annotate','图表解读',settings.llm_annotate)}
        ${toggle('llm_autotune','独立引擎自动应用受限参数建议',settings.llm_autotune)}
        <p class="settings-message">模型生成解读和受限参数建议。计划价位由规则计算。</p>
        ${field('llm-key-input','API Key', '<input type="password" id="llm-key-input" autocomplete="off" placeholder="粘贴新的密钥">')}
        <div class="plan-actions"><button class="ghost-btn" data-act="save-key">保存密钥</button><button class="ghost-btn" data-act="clear-key">清除本机密钥</button></div>
        <div class="settings-message" id="llm-key-state" role="status">${esc(llm.key_configured ? '已配置 · ' + (llm.model || llm.key_source) : '尚未配置')}</div>
      </section>
      <section class="section" data-section="research"><h3>前瞻影子记录</h3>
        ${field('pa-shadow-profile', '记录使用的研究配置', `<select id="pa-shadow-profile" ${research.error ? 'disabled' : ''}>
          <option value="off">关闭</option>${(research.profiles || []).map(profile =>
            `<option value="${esc(profile.id)}" ${settings.pa_shadow_profile === profile.id ? 'selected' : ''}>${esc(profile.label)}</option>`).join('')}</select>`)}
        <p class="settings-message" id="research-profile-values" role="status"></p>
        <p class="settings-message">${esc(research.error || ('协议 ' + research.protocol_version + ' · SHA-256 ' + research.protocol_hash.slice(0, 12)))}</p>
        <p class="settings-message">启用后，记录 Binance 4H 实际观察到的研究方向或弃权，等待下一根 4H 收盘核对。依照你选定的研究配置，与现有自动计划规则分别运行。</p>
      </section>
      <section class="section" data-section="params"><h3>标的参数</h3>
        ${field('set-param-symbol', '选择标的', `<select id="set-param-symbol">${activeSymbols.map(s => `<option>${esc(s)}</option>`).join('')}</select>`)}
        <div id="param-status" class="settings-message" role="status"></div>
        <div id="param-fields"></div>
        <div class="plan-actions"><button class="ghost-btn" data-act="save-params">保存当前标的</button>
          <button class="ghost-btn" data-act="revert-params">回滚</button>
          <button class="ghost-btn" data-act="llm-optimize">获取模型建议</button></div>
      </section>`;
    renderSymbols();
    describeResearchProfile();
    syncMode();
    baseline = collect();
    tab(section);
    updateDirty();
    if (section === 'model') $('llm-key-input').focus();
  } catch (error) {
    if (request === openedSettings) {
      $('settings-body').textContent = '读取设置失败，可以关闭后重试。';
      status(error.message, 'error');
    }
  }
}

function mode() { return $('set-mode')?.querySelector('.on')?.dataset.mode || 'multi'; }
function syncMode() {
  const single = mode() === 'single';
  $('single-control').hidden = !single;
  $('multi-control').hidden = single;
  for (const button of $('set-mode').querySelectorAll('button')) {
    button.setAttribute('aria-pressed', String(button.classList.contains('on')));
  }
}
function collect() {
  const body = {};
  for (const input of $('settings-body').querySelectorAll('input[data-setting]:not([data-setting=intervals])')) {
    body[input.dataset.setting] = input.checked;
  }
  const events = [...$('settings-body').querySelectorAll('[data-push]:checked')].map(input => input.dataset.push);
  return { ...body, mode: mode(), active_symbols: [...activeSymbols], single_interval: $('set-single').value,
    intervals: [...$('settings-body').querySelectorAll('[data-setting=intervals]:checked')].map(input => input.value),
    max_symbols: $('set-max').valueAsNumber, analysis_ttl_min: $('set-ttl').valueAsNumber,
    trigger_seconds: $('set-trigger').valueAsNumber, max_open_plans: $('set-open-plans').valueAsNumber,
    decision_push_hour: $('set-decision-qq').valueAsNumber,
    decision_calls_hour: $('set-decision-hour').valueAsNumber, decision_calls_day: $('set-decision-day').valueAsNumber,
    qq_target: $('set-qq-target').value.trim(), push_ssh: $('set-push-ssh').value.trim(),
    push_armed: events.includes('armed'), push_severity: events,
    push_state_change: events.includes('state_change'),
    pa_shadow_profile: $('pa-shadow-profile').disabled ? (state.settings.pa_shadow_profile || 'off') : $('pa-shadow-profile').value,
    quiet_hours: [$('set-quiet-start').valueAsNumber, $('set-quiet-end').valueAsNumber] };
}
function delta() {
  if (!baseline) return {};
  return Object.fromEntries(Object.entries(collect()).filter(([key, value]) =>
    JSON.stringify(baseline[key]) !== JSON.stringify(value)));
}
function changed() { return !!Object.keys(delta()).length; }
function dirtyParams() {
  return [...parameterDrafts.values()].filter(profile => Object.keys(profile.values).some(key =>
    String(profile.values[key]) !== String(profile.effective[key] ?? '')));
}
function updateDirty() {
  if (!baseline || saving) return;
  discard = false;
  const dirty = changed();
  $('btn-save-settings').disabled = !dirty;
  status(dirty ? '有未保存的系统设置' : (dirtyParams().length ? '标的参数有未保存的更改' : '当前设置已同步'),
    dirty || dirtyParams().length ? 'dirty' : '');
}
function settingsError(body) {
  const invalid = [...$('settings-body').querySelectorAll('input[type=number]:not([data-pkey])')]
    .find(input => !input.checkValidity());
  if (invalid) return '请检查「' + invalid.labels[0].textContent + '」的范围。';
  if (body.mode === 'multi' && !body.intervals.length) return '请至少选择一个分析周期。';
  if (body.pa_shadow_profile !== 'off' && !(body.mode === 'single' ? body.single_interval === '4h' : body.intervals.includes('4h'))) {
    return '影子记录需要把 4H 加入分析周期。';
  }
  if (!body.active_symbols.length || body.active_symbols.length > body.max_symbols) return '已选标的数量超出上限。请调整标的池。';
  if (/[\s,;，；]/.test(body.qq_target)) return 'QQ 目标仅支持一个群。';
  if (/^-|\s/.test(body.push_ssh)) return 'SSH 网关必须是有效主机名或别名。';
  return '';
}
async function saveSettings() {
  if (saving || !changed()) return;
  const body = collect();
  const error = settingsError(body);
  if (error) { status(error, 'error'); return; }
  saving = true;
  $('btn-save-settings').disabled = true;
  status('正在保存…');
  try {
    const intended = delta();
    // Single-mode editing should not accidentally persist a discarded multi list.
    if (body.mode === 'multi' && 'mode' in intended) intended.intervals = body.intervals;
    const saved = await post('/api/settings', intended);
    if (saved.error) throw new Error(saved.error);
    patch({ settings: saved });
    baseline = collect();
    status('已保存');
    handlers.onSettingsSaved?.(saved);
  } catch (error) {
    status('保存失败：' + error.message, 'error');
    $('btn-save-settings').disabled = false;
  } finally { saving = false; }
}

async function loadProfile(symbol, refresh = false) {
  const seq = ++profileSeq;
  const request = openedSettings;
  const message = $('param-status');
  if (!symbol || !message) return;
  message.textContent = '正在读取参数…';
  $('param-fields').replaceChildren();
  profileInfo = undefined;
  try {
    let draft = refresh ? null : parameterDrafts.get(symbol);
    if (!draft) {
      const response = await get('/api/symbol-params', { symbol });
      if (response.error || !response.profile) throw new Error(response.error || '缺少配置');
      const result = response.profile;
      draft = { ...result, values: { ...result.effective } };
      parameterDrafts.set(symbol, draft);
    }
    if (seq !== profileSeq || request !== openedSettings) return;
    profileInfo = draft;
    message.textContent = `${symbol} · v${draft.version || 0} · ${draft.source || 'default'}`;
    $('param-fields').innerHTML = Object.entries(paramsSpec.bounds || {}).map(([key, bound]) =>
      field('p-' + key, parameterLabels[key] || key, `<input id="p-${esc(key)}" type="number" min="${esc(bound[0])}" max="${esc(bound[1])}" step="any" required data-pkey="${esc(key)}" value="${esc(draft.values[key] ?? '')}">`)
    ).join('');
  } catch (error) {
    if (seq === profileSeq && request === openedSettings) message.textContent = '读取失败：' + error.message;
  }
}
async function handleSettings(event) {
  const button = event.target.closest('button');
  if (!button) return;
  if (button.dataset.mode) {
    for (const item of $('set-mode').querySelectorAll('button')) item.classList.toggle('on', item === button);
    syncMode();
    updateDirty();
    return;
  }
  const action = button.dataset.act;
  if (action === 'open-universe') return openUniverse(true);
  if (!action || button.disabled) return;
  const symbol = $('set-param-symbol').value;
  const destination = ['save-key', 'clear-key'].includes(action) ? $('llm-key-state') :
    action === 'diagnostics' ? $('diagnostics') : $('param-status');
  if (['clear-key', 'revert-params'].includes(action) && button.dataset.confirm !== 'yes') {
    button.dataset.confirm = 'yes';
    destination.textContent = '再次按此按钮确认操作。';
    setTimeout(() => { delete button.dataset.confirm; }, 5000);
    return;
  }
  delete button.dataset.confirm;
  button.disabled = true;
  try {
    if (action === 'diagnostics') {
      const result = await get('/api/health');
      const queue = result.qq_outbox || {};
      destination.textContent = `待发 ${queue.counts?.pending || 0} · 已发 ${queue.counts?.sent || 0} · 失败 ${queue.counts?.failed || 0} · 最早待发 ${timeFull(queue.oldest_pending_at)}`;
    } else if (action === 'save-key' || action === 'clear-key') {
      const input = $('llm-key-input');
      const key = input.value.trim();
      if (action === 'save-key' && !/^[!-~]{8,}$/.test(key)) throw new Error('请输入有效密钥');
      const response = await post('/api/llm/key', action === 'clear-key' ? { clear: true } : { api_key: key });
      if (!response.ok) throw new Error(response.error || '密钥写入失败');
      input.value = '';
      const llm = response.status || await get('/api/llm/status');
      patch({ llm });
      destination.textContent = llm.key_configured ? '已配置 · ' + (llm.model || llm.key_source) : '未配置';
    } else if (action === 'llm-optimize') {
      const response = await post('/api/llm/optimize', { symbol });
      if (response.error) throw new Error(response.error);
      destination.textContent = response.patch && Object.keys(response.patch).length
        ? Object.entries(response.patch).map(([key, value]) => `${parameterLabels[key] || key} ${value}`).join(' / ')
        : '当前样本未产生建议';
    } else if (action === 'save-params' || action === 'revert-params') {
      if (!profileInfo || profileInfo.symbol !== symbol) throw new Error('当前参数尚未加载');
      const edits = {};
      if (action === 'save-params') {
        for (const control of $('param-fields').querySelectorAll('input')) {
          if (!control.checkValidity()) throw new Error('参数超出允许范围：' + control.labels[0].textContent);
          if (control.valueAsNumber !== profileInfo.effective[control.dataset.pkey]) {
            edits[control.dataset.pkey] = control.valueAsNumber;
          }
        }
        if (!Object.keys(edits).length) { destination.textContent = '没有参数修改'; return; }
      }
      const response = await post('/api/symbol-params', action === 'revert-params' ? { symbol, revert: true } :
        { symbol, patch: edits, source: 'manual' });
      if (response.error || !response.profile) throw new Error(response.error || '参数保存失败');
      if ($('set-param-symbol').value === symbol) await loadProfile(symbol, true);
      handlers.onSettingsSaved?.(state.settings);
      updateDirty();
    }
  } catch (error) {
    destination.textContent = '操作失败：' + error.message;
  } finally { button.disabled = false; }
}
