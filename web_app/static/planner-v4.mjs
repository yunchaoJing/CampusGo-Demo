import { createMockPlanner } from './planner-v4-mock.mjs';
import { routeSelection } from './route-options.mjs';
import { formatDuration, formatTime, selectedOption, timelineFor } from './planner-v4-timeline.mjs';
import { renderPlannerMap } from './planner-v4-map.mjs';
import { createRealPlanner, recommendedOption, PLAN_KEY, TRIP_KEY } from './planner-v4-real.mjs';
import { planningFacts, verifyDraft } from './planner-v4-save.mjs';
import { renderAdvice } from './planner-v4-advice.mjs';
import { clockInput, departureChoice, departureOperations, displayAgentMessage, exactPlaceOperations,
  orderPlaceCandidates, placeKind, placeTypeConflict } from './planner-v4-planning.mjs';
import { forecastForActivity, stopWeatherWindow } from './planner-v4-weather.mjs';

const roles = { origin: '起点', destination: '主要目的地', waypoint: '途经点', return: '返程站' };
const activities = { hiking: '徒步', dining: '用餐', rest: '休息', sightseeing: '游览', shopping: '购物', other: '其他' };
const modes = { walking: '步行', transit: '公共交通', cycling: '骑行' };

function element(tag, content, css) {
  const node = document.createElement(tag);
  if (content !== undefined) node.textContent = content;
  if (css) node.className = css;
  return node;
}

function button(label, action, key, disabled = false) {
  const node = element('button', label, 'outline');
  node.type = 'button';
  node.disabled = disabled;
  if (key) node.dataset.focusKey = key;
  node.onclick = action;
  return node;
}

export async function setupPlannerPreview(container, api = createMockPlanner(), initialMode = 'mock') {
  const timeline = container.querySelector('[data-v4-timeline]');
  const summary = container.querySelector('[data-v4-summary]');
  const status = container.querySelector('[data-v4-status]');
  const add = container.querySelector('[data-v4-add]');
  const resume = container.querySelector('[data-v4-resume]');
  const adoptAll = container.querySelector('[data-v4-adopt-all]');
  const start = container.querySelector('[data-v4-start]');
  const departureHint = container.querySelector('[data-v4-departure-hint]');
  const adoptDeparture = container.querySelector('[data-v4-adopt-departure]');
  const date = container.querySelector('[data-v4-date]');
  const weatherButton = container.querySelector('[data-v4-weather]');
  const total = container.querySelector('[data-v4-total]');
  const map = container.querySelector('[data-v4-map]');
  const canvas = map.querySelector('canvas');
  const mapStatus = map.querySelector('[data-v4-map-status]');
  const sourceMode = container.querySelector('[data-v4-source-mode]');
  const realPane = container.querySelector('[data-v4-real]');
  const saving = container.querySelector('[data-v4-saving]');
  const conversation = container.querySelector('[data-v4-conversation]');
  const agentMessage = container.querySelector('[data-v4-agent-message]');
  const previewButton = container.querySelector('[data-v4-preview]');
  const draftHint = container.querySelector('[data-v4-draft-hint]');
  const savedList = container.querySelector('[data-v4-saved-list]');
  const savedStatus = container.querySelector('[data-v4-saved-status]');
  const moreSaved = container.querySelector('[data-v4-more-saved]');
  const chat = container.querySelector('[data-v4-chat]');
  const skills = container.querySelector('[data-v4-skills]');
  const adviceSection = container.querySelector('[data-v4-advice]');
  const adviceContent = container.querySelector('[data-v4-advice-content]');
  const adviceStatus = container.querySelector('[data-v4-advice-status]');
  const adviceButton = container.querySelector('[data-v4-advice-request]');
  const planState = container.querySelector('[data-v4-plan-state]');
  const snapshotPane = container.querySelector('[data-v4-snapshot]');
  const previewCard = container.querySelector('[data-v4-preview-card]');
  const previewActions = container.querySelector('[data-v4-preview-actions]');
  const saveFeedback = container.querySelector('[data-v4-save-feedback]');
  const confirm = container.querySelector('[data-v4-confirm]');
  const confirmRestore = container.querySelector('[data-v4-confirm-restore]');
  const revisionSelect = container.querySelector('[data-v4-revision]');
  const historyPicker = container.querySelector('[data-v4-history]');
  const restore = container.querySelector('[data-v4-restore]');
  const expanded = new Set();
  const searches = new Map();
  const diningStatus = new Map();

  function diningNotice(code) {
    if (code === 'NO_RESULTS') return '附近暂未找到符合条件的餐厅。';
    if (code === 'RATE_LIMITED') return '高德请求受限，请稍后重新推荐。';
    if (['AMAP_INVALID_JSON', 'AMAP_INVALID_RESPONSE', 'INVALID_PROVIDER_RESPONSE'].includes(code))
      return '餐厅数据解析失败，请重新推荐。';
    return '餐厅查询失败，请稍后重新推荐。';
  }
  const openRoutes = new Set();
  let plan = await api.read();
  let changing = false;
  let dragging = null;
  let pending = null;
  let activeLeg = plan.legs[0]?.leg_id;
  let proposal = null;
  let restoreProposal = null;
  let weatherEnabled = false;
  let planningRequest = '';
  const forecasts = new Map();
  let weatherQueue = Promise.resolve();
  let latestSaved = null;
  let historyView = null;
  let modeVersion = 0;
  let savedRequest = 0;
  let nextSavedCursor = null;
  let savedContext = null;
  let advice = null;
  let adviceEnabled = false;
  let advicePending = false;
  let adviceError = '';
  let adviceTimer;
  let adviceController;
  const savedContextKey = 'campusgo.v4.savedContext';

  const fail = error => {
    const wait = Number(error.retryAfter || error.details?.retry_after_seconds);
    status.textContent = error.message + (wait > 0 ? ' 请等待 ' + wait + ' 秒再试。'
      : ['GLM_NETWORK_ERROR', 'GLM_REQUEST_FAILED', 'GLM_TIMEOUT', 'AGENT_TIMEOUT'].includes(error.code)
        ? ' 需求仍在输入框中，可以重试。' : '');
    if (error.status === 401) window.dispatchEvent(new Event('campusgo:login-required'));
  };

  function adviceReady() {
    return api.real && plan.plan_context && plan.travel_date && plan.stops.length > 1
      && plan.stops.some(stop => stop.role === 'destination') && plan.stops.every(stop => stop.place)
      && plan.timeline_status !== 'conflict' && plan.legs.every(leg => selectedOption(leg));
  }

  function cancelAdvice({ clear = false } = {}) {
    clearTimeout(adviceTimer);
    adviceController?.abort();
    adviceController = null;
    advicePending = false;
    adviceError = '';
    if (clear) advice = null;
  }

  function queueAdvice(delay = 0) {
    cancelAdvice();
    if (!adviceReady()) return;
    const context = plan.plan_context;
    const controller = new AbortController();
    adviceController = controller;
    advicePending = true;
    adviceTimer = setTimeout(async () => {
      const timeout = setTimeout(() => controller.abort(new Error('生成综合建议超时，可以重试。')), 95000);
      try {
        const result = await api.getAdvice(context, controller.signal);
        if (adviceController === controller && !controller.signal.aborted
            && result.plan_revision === context.revision) advice = result;
      } catch (error) {
        if (adviceController === controller) adviceError = controller.signal.reason?.message || error.message;
      } finally {
        clearTimeout(timeout);
        if (adviceController === controller) {
          advicePending = false;
          render();
        }
      }
    }, delay);
  }

  adviceButton.onclick = () => {
    adviceEnabled = true;
    queueAdvice();
    render();
  };

  function acceptPlan(next) {
    if (!next) return;
    if (proposal && (next.plan_context?.plan_id !== plan.plan_context?.plan_id
        || planningFacts(next) !== planningFacts(plan))) {
      proposal = null;
      previewCard.hidden = previewActions.hidden = true;
      saveFeedback.textContent = '行程已更新，请重新生成预览。';
    }
    diningStatus.clear();
    const previousPlanId = plan.plan_context?.plan_id;
    const contextChanged = next.plan_context?.plan_id !== previousPlanId
      || next.plan_context?.revision !== plan.plan_context?.revision;
    plan = next;
    if (contextChanged) {
      cancelAdvice({ clear: next.plan_context?.plan_id !== previousPlanId });
      advice = next.travel_advice || advice;
      adviceEnabled ||= Boolean(advice);
      if (adviceEnabled && advice?.plan_revision !== next.plan_context?.revision) queueAdvice(550);
    }
    agentMessage.textContent = [api.real ? displayAgentMessage(plan.message, departureChoice(plan, planningRequest)) : plan.message, ...(plan.issues || []).map(issue => issue.message)].filter(Boolean).join(' · ');
  }

  function focus(key) {
    if (!key) return;
    const match = [...container.querySelectorAll('[data-focus-key]')].find(node => node.dataset.focusKey === key);
    match?.focus();
  }

  async function update(op, feedback, key) {
    if (changing) return false;
    const version = modeVersion;
    changing = true;
    pending = null;
    const operations = Array.isArray(op) ? op : [op];
    const diningIds = api.real ? plan.stops.filter(stop => !stop.place && stop.activity_type === 'dining'
      && operations.some(op => (op.op === 'update_stop' && op.stop_id === stop.stop_id && op.changes.place_query)
        || (op.op === 'confirm_place' && plan.stops.some(s => s.stop_id === op.stop_id && s.role === 'destination'))))
      .map(stop => stop.stop_id) : [];
    if (diningIds.length) {
      for (const id of diningIds) diningStatus.set(id, '正在搜索附近餐厅…');
      render();
    }
    try {
      const next = await api.update({
        plan_view: 'structured_trip', plan_context: plan.plan_context, plan_operations: operations
      });
      if (version !== modeVersion) return false;
      acceptPlan(next);
      for (const operation of operations) {
        if (operation.op === 'confirm_place' || operation.op === 'remove_stop') searches.delete(operation.stop_id);
        if (operation.op === 'confirm_place' && plan.stops.some(stop =>
          stop.stop_id === operation.stop_id && stop.role === 'destination')) {
          for (const stop of plan.stops) {
            if (stop.activity_type === 'dining' && !stop.place) searches.delete(stop.stop_id);
          }
        }
        if (operation.op === 'remove_stop') expanded.delete(operation.stop_id);
        if (operation.op === 'select_route') openRoutes.delete(operation.selection.leg_id);
      }
      if (operations.length === 1 && operations[0].op === 'select_route') activeLeg = operations[0].selection.leg_id;
      status.textContent = feedback;
      return true;
    } catch (error) {
      if (version !== modeVersion) return false;
      for (const id of diningIds) diningStatus.set(id, diningNotice(error.code));
      if (['STALE_PLAN_REVISION', 'ROUTE_REFERENCE_EXPIRED', 'INVALID_ROUTE_REFERENCE',
        'ROUTE_SELECTION_MISMATCH', 'INVALID_PLACE_REFERENCE'].includes(error.code)) {
        try {
          acceptPlan(await api.read());
          const stopIds = new Set(plan.stops.map(stop => stop.stop_id));
          if (error.code === 'STALE_PLAN_REVISION' && operations.every(item => (!item.stop_id || stopIds.has(item.stop_id))
            && (!item.after_stop_id || stopIds.has(item.after_stop_id))
            && !['select_route', 'confirm_place'].includes(item.op)
            && (!item.leg_id || plan.legs.some(leg => leg.leg_id === item.leg_id)))) pending = { op, feedback, key };
        } catch (readError) {
          fail(readError);
          return false;
        }
      }
      fail(error);
      return false;
    } finally {
      if (version === modeVersion) {
        changing = false;
        render();
        focus(key);
      }
    }
  }

  function move(id, afterId, key) {
    if (id === afterId) return;
    const index = plan.stops.findIndex(stop => stop.stop_id === id);
    if (index < 1 || index === plan.stops.length - 1 || plan.stops[index - 1]?.stop_id === afterId) return;
    void update({ op: 'move_stop', stop_id: id, after_stop_id: afterId }, '站点顺序已更新。', key);
  }

  function addAfter() {
    const anchor = plan.stops.at(plan.stops.at(-1)?.role === 'return' ? -2 : -1);
    void update({ op: 'add_stop', after_stop_id: anchor?.stop_id ?? null,
      stop: { role: 'waypoint', activity_type: null } }, '已添加途经点，请选择地点。', 'append');
  }

  async function searchPlaces(id, state, query) {
    if (!query || (api.real && changing)) return;
    const version = ++state.version;
    const mode = modeVersion;
    state.candidates = [];
    state.message = '正在查找地点…';
    state.loading = true;
    if (api.real) changing = true;
    render();
    try {
      const result = await api.search(id, query);
      acceptPlan(result.plan);
      if (result.stop_id !== id || searches.get(id) !== state || state.version !== version) return;
      state.candidates = result.candidates;
      state.message = result.candidates.length ? '选择一个地点' : '未找到匹配地点，可换一个关键词。';
    } catch (error) {
      if (mode !== modeVersion) return;
      if (searches.get(id) === state && state.version === version) state.message = error.message;
      if (error.code === 'STALE_PLAN_REVISION') {
        try { acceptPlan(await api.read()); } catch (readError) { fail(readError); }
      } else if (error.status === 401) fail(error);
    } finally {
      if (mode === modeVersion) {
        if (api.real) changing = false;
        if (searches.get(id) === state && state.version === version) state.loading = false;
        render();
      }
    }
  }

  function panelFor(stop) {
    const id = stop.stop_id;
    const state = searches.get(id);
    const panel = element('div', undefined, 'v4-search');
    const dining = stop.activity_type === 'dining';
    panel.append(element('h4', dining ? '餐厅候选' : roles[stop.role] + '候选'));
    if (api.real && dining && state.candidates.length) {
      panel.append(element('p', '人均价格待核实。距离来自高德周边搜索，实际步行距离以路线为准。', 'muted'));
    }
    const form = element('form', undefined, 'v4-search-form');
    const label = element('label', api.real && dining ? '附近餐厅关键词或名称' : '地点名称');
    const input = element('input');
    input.maxLength = 100;
    input.value = state.query;
    input.dataset.focusKey = id + '-input';
    input.oninput = () => {
      state.query = input.value;
      state.version++;
      state.candidates = [];
      state.warningRef = null;
      state.message = '';
      state.loading = false;
      message.textContent = '';
      choices.replaceChildren();
      find.disabled = false;
    };
    label.append(input);
    if (api.real && dining) input.placeholder = '例如：粤菜、面馆';
    const find = element('button', '搜索');
    find.type = 'submit';
    find.disabled = state.loading;
    form.append(label, find);
    const message = element('p', state.message, 'muted');
    message.setAttribute('role', 'status');
    const choices = element('div', undefined, 'v4-places');
    for (const place of orderPlaceCandidates(stop, state.candidates)) {
      const conflict = api.real && placeTypeConflict(stop, place);
      const confirmTransit = conflict && state.warningRef === place.confirmation_ref;
      const choice = button(confirmTransit ? '仍选择 ' + place.name : place.name, () => {
        if (conflict && !confirmTransit) {
          state.warningRef = place.confirmation_ref;
          state.message = '这是交通站点。若它确实是你想去的地点，请再确认一次。';
          render();
          return;
        }
        void update({ op: 'confirm_place', stop_id: id, confirmation_ref: place.confirmation_ref },
          '已确认' + place.name + '。', id + '-search');
      });
      choice.append(element('small', [placeKind(place), place.address || '地址未提供',
        Number.isFinite(place.distance_m) ? '距上一站约 ' + Math.round(place.distance_m) + ' 米' : ''
      ].filter(Boolean).join(' · ')));
      choices.append(choice);
    }
    if (api.real && stop.role === 'destination' && !state.warningRef && !state.loading) {
      if (state.candidates.length && state.candidates.every(place => placeTypeConflict(stop, place))) {
        message.textContent = '当前候选均为交通站点，可改搜景区名或具体登山入口。';
      } else if (state.candidates.length > 1) {
        message.textContent = '请核对名称和类型。景区、登山入口和交通站点可能不同。';
      }
    }
    panel.append(form, message, choices);
    form.onsubmit = event => {
      event.preventDefault();
      void searchPlaces(id, state, input.value.trim());
    };
    return panel;
  }

  function diningRecommendations(stop, index) {
    const candidates = api.candidates(stop.stop_id).slice(0, 3);
    const anchor = plan.stops.slice(0, index).find(item => item.role === 'destination') || plan.stops[index - 1];
    const section = element('section', undefined, 'v4-dining');
    section.append(element('h4', '餐厅候选'));
    const issue = plan.issues?.find(item => item.details?.stop_id === stop.stop_id);
    const notice = diningStatus.get(stop.stop_id) || (issue && diningNotice(issue.code));
    const message = element('p', notice || (candidates.length ? '已找到 ' + candidates.length + ' 家候选'
      : anchor?.place ? '暂无餐厅候选，请重新推荐。' : '确认主要目的地后，会自动搜索附近餐厅。'), 'muted');
    message.setAttribute('role', 'status');
    section.append(message);
    if (anchor?.place) section.append(button('重新推荐', () => void update({
      op: 'update_stop', stop_id: stop.stop_id, changes: { place_query: '餐厅' }
    }, '已更新餐厅候选。', stop.stop_id + '-retry'), stop.stop_id + '-retry', changing));
    if (!candidates.length) return section;
    const list = element('ul', undefined, 'v4-dining-list');
    for (const place of candidates) {
      const item = element('li');
      const choice = button(undefined, () => void update({
        op: 'confirm_place', stop_id: stop.stop_id, confirmation_ref: place.confirmation_ref
      }, '已选餐厅：' + place.name, stop.stop_id + '-search'), null, changing);
      choice.classList.add('v4-dining-choice');
      choice.setAttribute('aria-label', '选择 ' + place.name);
      choice.append(element('strong', place.name), element('small', [
        place.address || '地址未提供',
        Number.isFinite(place.distance_m) && '距' + (anchor?.place?.name || '搜索中心') + '约 '
          + Math.round(place.distance_m) + ' 米',
        '人均价格待核实'
      ].filter(Boolean).join(' · '), 'muted'), element('span', '选择'));
      item.append(choice);
      list.append(item);
    }
    section.append(list);
    return section;
  }

  function routeCard(leg) {
    const section = element('section', undefined, 'v4-leg');
    section.dataset.legId = leg.leg_id;
    const selected = selectedOption(leg);
    const canChangeMode = api.real && leg.status !== 'blocked_by_place';
    section.classList.toggle('v4-leg-current', leg.leg_id === activeLeg && Boolean(selected));
    const header = element('div', undefined, 'v4-leg-header');
    header.append(element('strong', selected ? '已确认 · ' + (api.real && !selected.estimate_only
      ? modes[selected.requested_mode] || selected.label : selected.label)
      + ' · ' + formatDuration(selected.duration_s)
      + (Number.isFinite(selected.distance_m) ? ' · ' + (selected.distance_m / 1000).toFixed(1) + ' 公里' : '')
      : leg.route_options.length ? '待选择 · 已推荐'
      : canChangeMode ? leg.error ? '查询失败 · ' + leg.error.message : '待查询' : '等待确认相邻站点'));
    section.append(header);
    if (!leg.route_options.length && !canChangeMode) return section;
    const toggle = button(openRoutes.has(leg.leg_id) ? '收起路线' : selected ? '更换路线'
      : leg.route_options.length ? '比较路线' : '更换交通方式', () => {
      if (openRoutes.has(leg.leg_id)) openRoutes.delete(leg.leg_id);
      else openRoutes.add(leg.leg_id);
      render();
      focus(leg.leg_id + '-options');
    }, leg.leg_id + '-options');
    toggle.setAttribute('aria-expanded', String(openRoutes.has(leg.leg_id)));
    header.append(toggle);
    const recommended = recommendedOption(leg);
    if (recommended && !selected && !openRoutes.has(leg.leg_id)) header.append(button('采用推荐方案', () => void update({
      op: 'select_route', selection: routeSelection(leg, recommended)
    }, '已采用该段推荐路线。', leg.leg_id + '-options')));
    if (selected && selected.segments?.length) header.append(button('在地图查看', () => {
      activeLeg = leg.leg_id;
      render();
      map.focus();
      map.scrollIntoView({ block: 'nearest' });
    }));
    if (!openRoutes.has(leg.leg_id)) return section;
    const modeLabel = element('label', '交通方式', 'v4-mode');
    const mode = element('select');
    for (const [value, text] of Object.entries(modes)) mode.add(new Option(text, value));
    mode.value = leg.requested_mode;
    mode.dataset.focusKey = leg.leg_id + '-mode';
    mode.onchange = () => void update({ op: 'set_leg_mode', leg_id: leg.leg_id, requested_mode: mode.value },
      '已更新该路段的候选。', mode.dataset.focusKey);
    modeLabel.append(mode);
    section.append(modeLabel);
    if (!leg.route_options.length && canChangeMode && leg.requested_mode) {
      section.append(button('重新查询', () => void update({
        op: 'set_leg_mode', leg_id: leg.leg_id, requested_mode: leg.requested_mode
      }, '已更新该路段的候选。', mode.dataset.focusKey)));
    }
    for (const option of leg.route_options) {
      const isRecommended = option === recommended;
      const card = element('article', undefined, 'v4-option');
      card.classList.toggle('v4-option-active', option === selected);
      card.append(element('strong', option.label + (isRecommended ? ' · 推荐' : '')),
        element('p', option.connection + ' · 约 ' + formatDuration(option.duration_s)));
      if (Number.isFinite(option.distance_m)) card.append(element('p', (option.distance_m / 1000).toFixed(1)
        + ' 公里' + (option.transfers == null ? '' : ' · 换乘 ' + option.transfers + ' 次'), 'muted'));
      if (isRecommended && leg.recommendation_reason) card.append(element('p', leg.recommendation_reason, 'muted'));
      card.append(button(option === selected ? '已选' : isRecommended ? '采用推荐方案' : '选择此路线', () => void update({
        op: 'select_route', selection: routeSelection(leg, option)
      }, '路线已选定。', leg.leg_id + '-options'), null, option === selected));
      section.append(card);
    }
    return section;
  }

  function stopCard(stop, index, timing) {
    const id = stop.stop_id;
    const movable = index > 0 && index < plan.stops.length - 1;
    const card = element('article', undefined, 'v4-stop');
    card.dataset.stopId = id;
    card.classList.toggle('v4-stop-destination', stop.role === 'destination');
    const header = element('div', undefined, 'v4-stop-header');
    const title = element('div', undefined, 'v4-stop-title');
    title.append(element('span', String(stop.sequence), 'v4-stop-marker'),
      element('span', roles[stop.role], 'v4-role'),
      element('h3', stop.place?.name || (api.real ? stop.place_query || '选择地点'
        : stop.activity_type === 'dining' ? (stop.place_query ? stop.place_query + '餐厅' : '待选餐厅') : '选择地点')));
    header.append(title);
    const toggle = button(expanded.has(id) ? '收起详情' : '展开详情', () => {
      if (expanded.has(id)) expanded.delete(id);
      else expanded.add(id);
      render();
      focus(id + '-details');
    }, id + '-details');
    toggle.setAttribute('aria-expanded', String(expanded.has(id)));
    header.append(toggle);
    card.append(header);
    if (stop.activity_type) card.append(element('p',
      [activities[stop.activity_type], stop.stay_duration_s == null ? '' : '停留 ' + formatDuration(stop.stay_duration_s)]
        .filter(Boolean).join(' · '), 'v4-activity'));
    const clock = value => formatTime(value, plan.start_at, plan.travel_date);
    const actualTime = (value, source) => value ? new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'
    }).format(new Date(value)) + (source === 'user_specified' ? '（用户指定）' : '（预计）') : '待定';
    const schedule = api.real && (plan.start_at || plan.stops[0]?.departure_at)
      ? (index === 0 ? '出发 ' + actualTime(stop.departure_at, stop.departure_source)
        : '预计到达 ' + actualTime(stop.place && stop.arrival_at, stop.arrival_source)
          + (stop.place && stop.departure_at && stop.departure_at !== stop.arrival_at && index < plan.stops.length - 1
            ? ' · 离开 ' + actualTime(stop.departure_at, stop.departure_source) : ''))
      : index === 0 ? clock(timing.departure) + (plan.start_at ? ' 出发 · 用户指定' : '')
      : timing.arrival == null ? '预计到达待定'
      : '到达 ' + clock(timing.arrival) + (timing.departure != null && timing.departure !== timing.arrival
        ? ' · 离开 ' + clock(timing.departure) : '');
    card.append(element('p', api.real && index === 0 && stop.departure_at && stop.departure_source !== 'user_specified'
      ? schedule.replace('（预计）', '（系统推荐，待确认）') : schedule, 'v4-stop-time'));
    let weather;
    if (api.real && weatherEnabled && stop.place) {
      const query = stopWeatherWindow(stop);
      weather = query && weatherFor(query);
      card.append(element('p', '天气 · ' + (weather?.label || '到站时间待定'), 'v4-stop-time'));
    }
    const actions = element('div', undefined, 'v4-actions');
    const automaticDining = api.real && stop.activity_type === 'dining' && !stop.place;
    const search = button(searches.has(id) ? '收起搜索' : automaticDining ? '手动搜索餐厅' : stop.place ? (api.real && stop.activity_type === 'dining' ? '更换餐厅' : '更换地点')
      : stop.place_query ? '选择候选地点' : '搜索地点', () => {
      if (searches.has(id)) searches.delete(id);
      else {
        const candidates = api.candidates?.(id) || [];
        const state = { query: automaticDining ? '' : stop.place_query || '', candidates, message: '', version: 0, loading: false };
        searches.set(id, state);
        if (!api.real && !stop.place && state.query) void searchPlaces(id, state, state.query);
      }
      render();
      focus(id + (searches.has(id) ? '-input' : '-search'));
    }, id + '-search');
    search.setAttribute('aria-expanded', String(searches.has(id)));
    if (!stop.place) actions.append(element('span', '地点待确认', 'v4-pending'));
    actions.append(search);
    if (api.real && !stop.place && stop.role === 'return' && plan.stops[0]?.place) {
      actions.append(button('使用已确认起点', () => void update({
        op: 'confirm_place', stop_id: id, reuse_confirmed_stop_id: plan.stops[0].stop_id
      }, '已确认返程地点。', id + '-search')));
    }
    if (movable) {
      const handle = element('span', '↕ 拖动', 'v4-drag');
      handle.draggable = true;
      handle.title = '拖动调整站点顺序';
      handle.ondragstart = event => {
        dragging = id;
        event.dataTransfer.setData('text/plain', id);
        event.dataTransfer.effectAllowed = 'move';
      };
      handle.ondragend = () => {
        dragging = null;
        timeline.querySelectorAll('.v4-drop').forEach(node => node.classList.remove('v4-drop'));
      };
      actions.append(handle,
        button('上移', () => move(id, plan.stops[index - 2].stop_id, id + '-details'), id + '-up', index <= 1),
        button('下移', () => move(id, plan.stops[index + 1].stop_id, id + '-details'), id + '-down',
          index >= plan.stops.length - 2));
    }
    card.ondragover = event => {
      if (!dragging || !movable || dragging === id) return;
      event.preventDefault();
      card.classList.add('v4-drop');
    };
    card.ondragleave = event => {
      if (!card.contains(event.relatedTarget)) card.classList.remove('v4-drop');
    };
    card.ondrop = event => {
      event.preventDefault();
      card.classList.remove('v4-drop');
      if (!dragging || !movable || dragging === id) return;
      const box = card.getBoundingClientRect();
      const previousId = plan.stops[index - 1]?.stop_id;
      const target = event.clientY >= box.top + box.height / 2 || previousId === dragging ? id : previousId;
      move(dragging, target, dragging + '-details');
      dragging = null;
    };
    card.append(actions);
    if (searches.has(id)) card.append(panelFor(stop));
    else if (automaticDining) card.append(diningRecommendations(stop, index));
    if (expanded.has(id)) {
      const detail = element('div', undefined, 'v4-detail');
      detail.append(element('p', stop.place?.address || '地点待确认', 'muted'));
      if (stop.place?.weather_preview) detail.append(element('p', '天气示例 · ' + stop.place.weather_preview, 'muted'));
      if (stop.notes) detail.append(element('p', stop.notes, 'muted'));
      if (api.real && stop.activity_type === 'dining') {
        detail.append(element('p', '周边地点数据未核实人均价格。', 'muted'));
      }
      for (const row of weather?.rows || []) {
        detail.append(element('p', [row.time, row.temperature + ' °C',
          '降水概率 ' + row.precipitation_probability + '%', '降水量 ' + row.precipitation + ' mm', '风速 ' + row.wind_speed + ' km/h'].join(' · '), 'muted'));
      }
      if (movable) {
        const stayForm = element('form', undefined, 'v4-stay-form');
        const label = element('label', '停留时间（分钟）');
        const minutes = element('input');
        minutes.type = 'number';
        minutes.min = '0';
        minutes.max = '10080';
        minutes.step = '1';
        minutes.value = stop.stay_duration_s == null ? '' : stop.stay_duration_s / 60;
        minutes.dataset.focusKey = id + '-stay';
        label.append(minutes);
        const saveStay = element('button', '更新停留', 'outline');
        saveStay.type = 'submit';
        stayForm.append(label, saveStay);
        stayForm.onsubmit = event => {
          event.preventDefault();
          void update({ op: 'update_stop', stop_id: id,
            changes: { stay_duration_s: minutes.value === '' ? null : Number(minutes.value) * 60 }
          }, '已更新时间线。', id + '-stay');
        };
        detail.append(stayForm, button('移除此站', () => void update({
          op: 'remove_stop', stop_id: id
        }, '站点已移除。', 'append')));
      }
      card.append(detail);
    }
    return card;
  }

  function weatherFor(query) {
    const key = JSON.stringify(query);
    if (!forecasts.has(key)) {
      const version = modeVersion;
      const provider = api;
      const pendingForecast = { label: '查询中' };
      forecasts.set(key, pendingForecast);
      weatherQueue = weatherQueue.then(async () => {
        if (version !== modeVersion || forecasts.get(key) !== pendingForecast) return;
        let result;
        try { result = await forecastForActivity(provider, query); }
        catch { result = { label: '天气查询失败', failed: true }; }
        if (version !== modeVersion || forecasts.get(key) !== pendingForecast) return;
        forecasts.set(key, result);
        render();
      });
    }
    return forecasts.get(key);
  }

  function render() {
    const focusKey = document.activeElement?.dataset.focusKey;
    summary.textContent = plan.title + ' · ' + plan.stops.length + ' 站';
    const timing = timelineFor(plan);
    const first = plan.stops[0];
    const last = plan.stops.at(-1);
    const realSeconds = first?.departure_at && last?.arrival_at
      ? (Date.parse(last.arrival_at) - Date.parse(first.departure_at)) / 1000 : null;
    const elapsed = api.real && (plan.start_at || first?.departure_at) ? realSeconds : timing.total;
    total.textContent = elapsed == null ? '全程耗时待定'
      : '预计全程 ' + formatDuration(elapsed) + (!api.real && timing.provisional ? ' · 含未选推荐路线' : '');
    const departure = api.real ? departureChoice(plan, planningRequest) : null;
    start.value = clockInput(api.real ? first?.departure_at || plan.start_at : plan.start_at);
    departureHint.hidden = !departure || departure.confirmed;
    adoptDeparture.hidden = departureHint.hidden;
    adoptDeparture.disabled = changing;
    departureHint.textContent = departure && !departure.confirmed
      ? '建议 ' + departure.time + ' 出发。系统推荐时间，可修改，尚未由用户确认。' : '';
    date.value = plan.travel_date || '';
    date.disabled = changing || !plan.plan_context;
    container.querySelector('[data-v4-date-label]').hidden = !api.real;
    container.querySelector('[data-v4-schedule]').hidden = !plan.plan_context;
    container.querySelector('[data-v4-weather-section]').hidden = !api.real;
    container.querySelector('[data-v4-skills-panel]').hidden = !api.real;
    weatherButton.disabled = !plan.stops.some(stopWeatherWindow);
    const hero = document.getElementById('v4HeroDestination');
    const destination = plan.stops.find(stop => stop.role === 'destination');
    hero.hidden = !api.real || !plan.plan_context;
    hero.querySelector('strong').textContent = destination?.place?.name || '主要目的地待确认';
    const legIds = new Set(plan.legs.map(leg => leg.leg_id));
    for (const id of openRoutes) if (!legIds.has(id)) openRoutes.delete(id);
    if (!plan.legs.some(leg => leg.leg_id === activeLeg && selectedOption(leg))) {
      activeLeg = plan.legs.find(leg => selectedOption(leg))?.leg_id;
    }
    timeline.replaceChildren(...plan.stops.map((stop, index) => {
      const item = element('li', undefined, 'v4-timeline-item');
      item.append(stopCard(stop, index, timing.stops[index]));
      const leg = plan.legs[index];
      if (leg) item.append(routeCard(leg));
      return item;
    }));
    add.disabled = changing || !plan.plan_context || plan.stops.length >= 20;
    start.disabled = changing || !plan.travel_date;
    adoptAll.disabled = changing || !plan.legs.some(leg =>
      recommendedOption(leg) && recommendedOption(leg) !== selectedOption(leg));
    resume.hidden = !pending;
    sourceMode.disabled = changing;
    conversation.querySelector('button').disabled = changing;
    conversation.elements.message.disabled = changing;
    const blocker = !plan.stops.length ? '先用出行需求生成行程。'
      : !plan.travel_date ? '请在出行需求中补充日期。'
      : !plan.stops.some(stop => stop.role === 'destination' && stop.place) || plan.stops.some(stop => !stop.place)
        ? '请先确认所有停靠地点。'
      : plan.timeline_status === 'conflict' ? '先处理上方的时间冲突。'
      : plan.legs.some(leg => !selectedOption(leg)) ? '请为每段路线明确选择方案。' : '';
    const context = plan.plan_context;
    const isSaved = context && savedContext?.plan_id === context.plan_id && savedContext.revision === context.revision;
    previewButton.disabled = changing || advicePending || Boolean(blocker) || Boolean(isSaved);
    draftHint.textContent = blocker || (isSaved ? '当前版本已保存，可在下方打开。' : '');
    planState.textContent = proposal ? 'Draft · 待最终确认' : isSaved ? '已保存' : blocker ? '待确认' : '规划完成';
    moreSaved.disabled = changing;
    confirm.disabled = confirmRestore.disabled = changing;
    revisionSelect.disabled = changing;
    restore.disabled = changing;
    renderPlannerMap(canvas, plan, activeLeg);
    adviceSection.hidden = !api.real;
    adviceButton.disabled = changing || advicePending || !adviceReady();
    adviceButton.textContent = advice ? '更新综合建议' : '生成综合建议';
    const previousAdvice = advice && advice.plan_revision !== plan.plan_context?.revision;
    const adviceNotice = advicePending ? '正在更新综合建议…'
      : adviceError ? '建议更新失败。' + adviceError
      : (!advice && (adviceReady() ? '可根据活动天气和已选路线生成建议。'
        : '确认地点并选择每段路线后，可生成建议。')) || '';
    adviceStatus.textContent = [adviceNotice, previousAdvice ? '以下为上一个行程版本的建议，待更新。'
      : advice && adviceError ? '继续显示本版本上次成功的建议。' : ''].filter(Boolean).join(' ');
    if (adviceContent.renderedAdvice !== advice) {
      adviceContent.renderedAdvice = advice;
      renderAdvice(adviceContent, advice);
    }
    const modules = new Set(plan.tool_modules);
    const evidence = [
      ['GLM Agent', Boolean(advice) || modules.has('agent'), advice ? '已生成综合出行建议' : '生成结构化行程'],
      ['Location Skill · 高德地点', modules.has('location'), '返回地点候选'],
      ['Route Skill · 高德路线', modules.has('route'), '返回路段方案'],
      ['Places Skill · 高德 POI', modules.has('nearby'), '返回周边候选'],
      ['Weather Skill · Open-Meteo', advice?.weather_stops > 0
        || [...forecasts.values()].some(report => report.source === 'real'), '返回到访及活动时段预报'],
      ['时间线引擎', plan.stops.some(stop => ['arrival_source', 'departure_source']
        .some(key => stop[key] === 'backend_calculated')), '已计算站点时间'],
      ['地图', canvas.dataset.hasGeometry === 'true', '已绘制路线轨迹']
    ];
    skills.replaceChildren(...evidence.flatMap(([name, hasResult, label]) =>
      [element('dt', name), element('dd', hasResult ? label : '当前无结果记录')]));
    const activeIndex = plan.legs.findIndex(leg => leg.leg_id === activeLeg);
    if (activeIndex < 0) {
      mapStatus.textContent = '已确认的站点会显示在图上。选择路线后可查看分段。';
    } else {
      const option = selectedOption(plan.legs[activeIndex]);
      mapStatus.textContent = (activeIndex + 1) + ' → ' + (activeIndex + 2) + ' 站 · ' + option.connection
        + (option.estimate_only ? ' · 估算路线，无实际轨迹' : '');
    }
    focus(focusKey);
  }

  add.dataset.focusKey = 'append';
  add.onclick = addAfter;
  adoptAll.dataset.focusKey = 'adopt-all';
  adoptAll.onclick = () => {
    const operations = plan.legs.flatMap(leg => {
      const recommended = recommendedOption(leg);
      return recommended && recommended !== selectedOption(leg)
        ? [{ op: 'select_route', selection: routeSelection(leg, recommended) }] : [];
    });
    if (operations.length) void update(operations, '已采用可选路段的推荐方案。', 'adopt-all');
  };
  start.dataset.focusKey = 'start-at';
  function setDeparture(time) {
    void update(departureOperations(plan, time, api.real), '已更新出发时间和后续安排。', 'start-at');
  }
  start.onchange = () => setDeparture(start.value);
  adoptDeparture.onclick = () => {
    const suggested = departureChoice(plan, planningRequest);
    if (suggested && !suggested.confirmed) setDeparture(suggested.time);
  };
  date.onchange = () => {
    const next = date.value;
    if (!next || next === plan.travel_date) { render(); return; }
    const delta = plan.travel_date ? Date.parse(next) - Date.parse(plan.travel_date) : 0;
    const shift = value => value ? new Date(Date.parse(value) + delta).toISOString() : value;
    const trip = { travel_date: next };
    for (const [key, value] of Object.entries(plan.time_window || {})) trip[key] = shift(value);
    const operations = [{ op: 'update_trip', changes: trip }];
    for (const stop of plan.stops) {
      const changes = {};
      for (const event of ['arrival', 'departure']) {
        if (stop[event + '_source'] === 'user_specified') changes[event + '_at'] = shift(stop[event + '_at']);
      }
      if (Object.values(stop.time_constraints || {}).some(Boolean)) {
        changes.time_constraints = Object.fromEntries(Object.entries(stop.time_constraints)
          .map(([key, value]) => [key, shift(value)]));
      }
      if (Object.keys(changes).length) operations.push({ op: 'update_stop', stop_id: stop.stop_id, changes });
    }
    // The Agent contract caps a single batch at 20 operations.
    if (operations.length > 20) { status.textContent = '固定时刻过多，请先调整部分停靠时间再改日期。'; render(); return; }
    void update(operations, '出行日期已更新。', null);
  };
  weatherButton.onclick = () => {
    weatherEnabled = true;
    forecasts.clear();
    if (adviceEnabled) queueAdvice(550);
    render();
  };
  resume.onclick = () => {
    if (!pending) return;
    const { op, feedback, key } = pending;
    void update(op, feedback, key);
  };

  function showSnapshot(snapshot, title, pane = snapshotPane) {
    pane.querySelector('[data-v4-snapshot-title]').textContent =
      [title, snapshot.title, snapshot.travel_date].filter(Boolean).join(' · ');
    pane.hidden = false;
    const savedAdvice = pane.querySelector('[data-v4-snapshot-advice]');
    savedAdvice.hidden = !snapshot.travel_advice;
    renderAdvice(savedAdvice.querySelector('[data-v4-snapshot-advice-content]'), snapshot.travel_advice);
    const legsByStop = new Map(snapshot.legs.map(leg => [leg.from_stop_id, leg]));
    pane.querySelector('[data-v4-snapshot-stops]').replaceChildren(...snapshot.stops.map(stop => {
      const leg = legsByStop.get(stop.stop_id || stop.id);
      const travel = leg?.route || leg?.route_estimate;
      const item = element('li', [roles[stop.role], stop.name].filter(Boolean).join(' · '));
      const facts = [activities[stop.activity_type], stop.stay_duration_s > 0 ? '停留 ' + formatDuration(stop.stay_duration_s) : ''];
      for (const [label, value] of [['到达', stop.arrival_at], ['离开', stop.departure_at]]) {
        if (value) facts.push(label + ' ' + new Intl.DateTimeFormat('zh-CN', {
          timeZone: 'Asia/Shanghai', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'
        }).format(new Date(value)));
      }
      if (facts.some(Boolean)) item.append(element('p', facts.filter(Boolean).join(' · '), 'v4-activity'));
      if (travel) item.append(element('p', [
        travel.estimate_only ? '骑行估算' : modes[leg.transport_mode],
        Number.isFinite(travel.distance_m) ? (travel.distance_m / 1000).toFixed(1) + ' 公里' : null,
        formatDuration(travel.duration_s)
      ].filter(Boolean).join(' · '), 'muted'));
      return item;
    }));
    const firstRoute = snapshot.legs.find(leg => leg.route?.segments?.length);
    renderPlannerMap(pane.querySelector('canvas'), snapshot, firstRoute?.leg_id || firstRoute?.id);
    const weatherPane = pane.querySelector('[data-v4-snapshot-weather]');
    const weatherEvidence = snapshot.travel_advice?.items.find(item => item.category === 'weather')?.evidence;
    const localWeather = pane === previewCard ? plan.stops.flatMap(stop => {
      const window = stopWeatherWindow(stop);
      const forecast = window && forecasts.get(JSON.stringify(window));
      return forecast?.source === 'real' ? [stop.place.name + ' · ' + forecast.label] : [];
    }) : [];
    const weather = weatherEvidence?.length ? weatherEvidence : localWeather;
    weatherPane.replaceChildren();
    if (weather.length) {
      const details = element('details');
      const list = element('ul');
      list.append(...weather.map(fact => element('li', fact)));
      details.append(element('summary', '天气依据'), list);
      weatherPane.append(details);
    }
    if (pane === previewCard) return;
    historyPicker.hidden = !latestSaved || latestSaved.legacy || Boolean(restoreProposal);
    container.querySelector('[data-v4-legacy-history]').hidden = !latestSaved?.legacy || Boolean(restoreProposal);
    confirmRestore.hidden = !restoreProposal;
    restore.hidden = latestSaved?.legacy || Boolean(restoreProposal) || !historyView
      || historyView.revision?.revision_number === latestSaved?.current_revision;
  }

  async function loadTrip(id) {
    const version = modeVersion;
    const [trip, versions] = await Promise.all([api.detail(id), api.revisions(id)]);
    if (modeVersion !== version) return;
    latestSaved = historyView = trip;
    revisionSelect.replaceChildren(...versions.map(version =>
      new Option('版本 ' + version.revision_number, version.revision_number)));
    revisionSelect.value = latestSaved.revision?.revision_number ?? latestSaved.current_revision;
    showSnapshot(latestSaved, '已保存行程');
  }

  async function refreshSaved(more = false) {
    if (!api.real) return;
    const request = ++savedRequest;
    const cursor = more ? nextSavedCursor : null;
    const provider = api;
    try {
      const { items, next_cursor } = await provider.listSaved(cursor);
      if (request !== savedRequest) return;
      if (!more) savedList.replaceChildren();
      for (const trip of items) {
        const item = element('li');
        const name = trip.title + (trip.travel_date ? ' · ' + trip.travel_date : '');
        item.append(button(name, () => void run(async () => {
          restoreProposal = null;
          await loadTrip(trip.id);
          status.textContent = '已读取保存的行程。';
        }, '正在读取已保存行程…')));
        savedList.append(item);
      }
      savedStatus.textContent = savedList.childElementCount ? '' : '还没有保存出行计划。';
      nextSavedCursor = next_cursor;
      moreSaved.hidden = !next_cursor;
      if (!savedContext) {
        try {
          const record = JSON.parse(sessionStorage.getItem(savedContextKey));
          if (items.some(trip => trip.id === record?.trip_id)) savedContext = record;
        } catch { sessionStorage.removeItem(savedContextKey); }
      }
      render();
    } catch (error) {
      if (request !== savedRequest) return;
      savedStatus.textContent = error.status === 401 ? '登录后可查看保存的行程。' : '读取计划列表失败，请刷新后重试。';
    }
  }

  moreSaved.onclick = () => void refreshSaved(true);

  async function run(action, progress, feedback) {
    if (changing) return;
    const version = modeVersion;
    changing = true;
    (feedback || status).textContent = progress;
    render();
    try { await action(); }
    catch (error) {
      if (version !== modeVersion) return;
      if (feedback) {
        feedback.textContent = error.message + ' 可以重试。';
        if (error.status === 401) window.dispatchEvent(new Event('campusgo:login-required'));
        return;
      }
      if (['STALE_PLAN_REVISION', 'ROUTE_REFERENCE_EXPIRED'].includes(error.code) && plan.plan_context) {
        try { acceptPlan(await api.read()); } catch (readError) { fail(readError); return; }
      }
      fail(error);
    } finally {
      if (version === modeVersion) {
        changing = false;
        render();
      }
    }
  }

  conversation.onsubmit = event => {
    event.preventDefault();
    const message = conversation.elements.message.value.trim();
    if (!message) return;
    void run(async () => {
      planningRequest = message;
      const generated = await api.generate(message);
      acceptPlan(generated);
      searches.clear();
      if (api.real) {
        const operations = exactPlaceOperations(plan, message, id => api.candidates(id));
        if (operations.length) {
          try {
            acceptPlan(await api.update({
              plan_view: 'structured_trip', plan_context: plan.plan_context, plan_operations: operations
            }));
          } catch {
            // The original candidates remain available for explicit selection.
          }
        }
      }
      conversation.elements.message.value = '';
      chat.hidden = false;
      chat.append(element('li', '我 · ' + message));
      const reply = displayAgentMessage(generated.message, departureChoice(plan, planningRequest));
      if (reply) chat.append(element('li', 'Agent · ' + reply));
      chat.scrollTop = chat.scrollHeight;
      status.textContent = plan.issues?.length ? '行程已生成，部分信息查询失败。请查看上方提示。'
        : '已更新行程，请核对待确认地点与路线。';
    }, 'GLM 正在规划行程…');
  };
  previewButton.onclick = () => void run(async () => {
    const latest = await api.prepare(plan.plan_context);
    if (planningFacts(latest) !== planningFacts(plan) || latest.legs.some(leg => !selectedOption(leg))) {
      throw new Error('服务器上的行程或路线引用已变化，请核对选择。');
    }
    const draft = await api.preview(latest.plan_context);
    verifyDraft(latest, draft.candidate);
    proposal = draft;
    showSnapshot(draft.candidate, '行程预览', previewCard);
    previewActions.hidden = false;
    saveFeedback.textContent = '请核对预览，然后确认并保存。';
    previewCard.querySelector('[data-v4-snapshot-title]').focus();
  }, '正在生成服务端预览…', saveFeedback);

  async function saveDraft(restoring) {
    const saved = await api.confirm(restoring ? restoreProposal : proposal);
    if (restoring) {
      restoreProposal = null;
      confirmRestore.hidden = true;
    } else {
      savedContext = { ...plan.plan_context, trip_id: saved.trip_id };
      sessionStorage.setItem(savedContextKey, JSON.stringify(savedContext));
      proposal = null;
      previewActions.hidden = true;
    }
    saveFeedback.textContent = restoring ? '历史版本已恢复。' : '行程已保存。';
    window.dispatchEvent(new Event('campusgo:trip-saved'));
    await refreshSaved();
    try { await loadTrip(saved.trip_id); }
    catch { savedStatus.textContent = '行程已保存，快照暂时无法读取。请从列表重新打开。'; }
  }

  confirm.onclick = () => void run(() => saveDraft(false), '正在确认保存…', saveFeedback);
  confirmRestore.onclick = () => void run(() => saveDraft(true), '正在恢复历史版本…', saveFeedback);
  revisionSelect.onchange = () => void run(async () => {
    const version = modeVersion;
    const snapshot = await api.history(latestSaved.id, Number(revisionSelect.value));
    if (version !== modeVersion) return;
    historyView = snapshot;
    showSnapshot(historyView, '历史版本 ' + historyView.revision.revision_number);
    status.textContent = '已读取历史快照。';
  }, '正在读取历史版本…');
  restore.onclick = () => void run(async () => {
    restoreProposal = await api.restore(latestSaved.id, historyView.revision.revision_number, latestSaved.current_revision);
    showSnapshot(restoreProposal.candidate, '历史恢复预览');
    status.textContent = '确认后将把此快照保存为新版本。';
  }, '正在预览历史恢复…');

  async function useMode(real) {
    cancelAdvice({ clear: true });
    adviceEnabled = false;
    api.dispose?.();
    modeVersion++;
    changing = false;
    api = real ? createRealPlanner() : createMockPlanner();
    ++savedRequest;
    savedContext = nextSavedCursor = null;
    savedList.replaceChildren();
    moreSaved.hidden = true;
    chat.replaceChildren();
    chat.hidden = true;
    realPane.hidden = saving.hidden = !real;
    container.querySelector('[data-v4-source]').textContent = real ? '真实 GLM Agent' : 'Agent 行程示例 · Mock';
    searches.clear();
    expanded.clear();
    openRoutes.clear();
    proposal = restoreProposal = latestSaved = historyView = pending = null;
    previewCard.hidden = previewActions.hidden = true;
    saveFeedback.textContent = '';
    weatherEnabled = false;
    planningRequest = '';
    forecasts.clear();
    snapshotPane.hidden = true;
    agentMessage.textContent = '';
    conversation.elements.message.value = '';
    plan = { title: '新行程', stops: [], legs: [] };
    await run(async () => {
      acceptPlan(await api.read());
      status.textContent = '';
    }, '正在加载 V4 行程…');
    await refreshSaved();
  }

  sourceMode.onchange = () => void useMode(sourceMode.value === 'real');
  window.addEventListener('campusgo:account', event => {
    if (!event.detail && api.real) {
      sessionStorage.removeItem(PLAN_KEY);
      sessionStorage.removeItem(TRIP_KEY);
      sessionStorage.removeItem(savedContextKey);
      void useMode(true);
    } else if (event.detail) {
      void refreshSaved();
    }
  });
  if (initialMode === 'real') {
    sourceMode.value = 'real';
    await useMode(true);
  }
  render();
}

const preview = document.getElementById('plannerV4');
const view = new URLSearchParams(location.search).get('view');
const legacy = view === 'legacy' || (!view && ['#workspace', '#agent', '#routes', '#saved'].includes(location.hash));
document.querySelector('[data-legacy-workspace]').hidden = !legacy;
document.getElementById('saved').hidden = !legacy;
const savedNav = document.getElementById('v4SavedNav');
savedNav.hidden = legacy;
if (!legacy && view !== 'mock') {
  document.getElementById('v4AssistantNav').href = '#plannerV4';
  savedNav.href = '#v4Saved';
}
if (preview && !legacy) {
  preview.hidden = false;
  void setupPlannerPreview(preview, createMockPlanner(), view === 'mock' ? 'mock' : 'real');
}
