const modules = {
  location: '地点', weather: '天气', route: '路线', nearby: '周边',
  recommendation: '出行建议', agent: '对话'
};
const modes = { walking: '步行', transit: '公共交通', driving: '驾车', cycling: '骑行', subway: '地铁' };
const roles = { origin: '起点', destination: '目的地' };
const statusMessages = {
  needs_input: '等待补充出行信息',
  needs_confirmation: '请确认地点后继续',
  completed: '方案已返回'
};

function element(tag, label, className) {
  const node = document.createElement(tag);
  if (label) node.textContent = label;
  if (className) node.className = className;
  return node;
}

function choice(label, action) {
  const button = element('button', label, 'outline');
  button.type = 'button';
  button.onclick = action;
  return button;
}

function isPlace(place) {
  return typeof place?.name === 'string' && place.name.trim()
    && Number.isFinite(place.latitude) && Math.abs(place.latitude) <= 90
    && Number.isFinite(place.longitude) && Math.abs(place.longitude) <= 180
    && ['GCJ-02', 'WGS84'].includes(place.coordinate_system);
}

function errorMessage(error) {
  if (error.status === 401) return '登录已失效，请重新登录后再试。';
  if (error.code === 'INVALID_PLACE_REFERENCE') return '地点候选已失效，请重新搜索并确认。';
  if (error.status === 429) {
    const wait = Number(error.details?.retry_after_seconds ?? error.retryAfter);
    return Number.isFinite(wait) && wait > 0 ? '请求过多，请约 ' + Math.ceil(wait) + ' 秒后重试。'
      : '请求过多，请稍后重试。';
  }
  if (error.status === 502) return '出行助手的上游服务暂不可用，请稍后重试。';
  if (error.status === 504 || error.code === 'AGENT_TIMEOUT') return '出行助手响应超时，请稍后重试。';
  if (error.status === 501) return '当前服务尚未启用出行助手。仍可手动规划行程。';
  return error.message || '对话请求失败，请稍后重试。';
}

export function setupAgentChat({
  api, openAuth, onUnauthorized, onPlace, onWaypoint, getConfirmedStops, onInvalidReferences, onResult
}) {
  const $ = id => document.getElementById(id);
  const form = $('agentForm');
  const input = $('agentMessage');
  const send = $('agentSend');
  const next = $('agentContinue');
  const log = $('agentLog');
  const feedback = $('agentStatus');
  const bindings = $('agentConfirmed');
  const confirmed = {};
  let account = null;
  let history = [];
  let current = null;
  let lastResult = null;

  function updateBindings() {
    bindings.textContent = Object.keys(roles).flatMap(role =>
      confirmed[role] ? ['已确认' + roles[role] + '：' + confirmed[role].data.name] : []
    ).join(' · ');
    next.hidden = !Object.keys(confirmed).length;
    next.disabled = Boolean(current);
  }

  function selectPlace(role, evidence) {
    if (role === 'waypoint') {
      feedback.textContent = onWaypoint(evidence.data) ? '已加入途经点。' : '请检查行程中的站点。';
      return;
    }
    confirmed[role] = evidence;
    onPlace(role, evidence.data);
    updateBindings();
    feedback.textContent = '已设为' + roles[role] + '。可继续提问，或用已确认地点继续。';
    input.focus();
  }

  function renderResult(envelope, mapped) {
    const result = envelope.data;
    const real = envelope.meta?.source === 'real';
    const section = element('article', undefined, 'agent-answer');
    section.append(element('strong', '出行助手'));
    section.append(element('p', result.message, 'agent-message'));
    const status = statusMessages[result.status];
    const used = (result.tool_modules || []).map(name => modules[name]).filter(Boolean);
    const reason = [real ? '' : '演示结果', status, used.length ? '成功查询：' + used.join('、') : '']
      .filter(Boolean).join(' · ');
    if (reason) section.append(element('p', reason, 'muted'));
    if (result.missing_fields?.length) {
      section.append(element('p', '待补充：' + result.missing_fields.join('、'), 'muted'));
    }

    const candidates = (result.candidates || []).filter(evidence => isPlace(evidence.data));
    if (candidates.length) {
      const list = element('div', undefined, 'agent-candidates');
      list.append(element('h3', '地点候选'));
      for (const evidence of candidates) {
        const place = evidence.data;
        const card = element('div', undefined, 'agent-card');
        card.append(element('strong', place.name));
        if (place.address) card.append(element('span', place.address, 'muted'));
        if (real && evidence.source === 'real' && typeof place.confirmation_ref === 'string' && place.confirmation_ref) {
          const actions = element('div', undefined, 'route-actions');
          for (const role of Object.keys(roles)) {
            const button = choice('设为' + roles[role], () => selectPlace(role, evidence));
            button.setAttribute('aria-label', '设为' + roles[role] + '：' + place.name);
            actions.append(button);
          }
          actions.append(choice('加入途经点', () => selectPlace('waypoint', evidence)));
          card.append(actions);
        } else card.append(element('span', '当前候选无法用于会话确认。', 'muted'));
        list.append(card);
      }
      section.append(list);
    }

    const weather = result.weather?.data;
    if (weather) {
      const temperatures = (weather.weather || []).map(hour => hour.temperature).filter(Number.isFinite);
      const range = temperatures.length ? ' · ' + Math.min(...temperatures) + '–' + Math.max(...temperatures) + ' °C' : '';
      section.append(element('p', '天气 · ' + weather.date + range
        + (mapped.weather ? ' · 已显示在对应站点' : ' · 仅在本对话展示'), 'muted'));
    }
    const route = result.route?.data;
    if (Array.isArray(result.leg_routes)) {
      const count = result.leg_routes.reduce((total, leg) => total + (leg.route_options?.length || 0), 0);
      if (result.leg_routes.length) {
        section.append(element('p', count + ' 个路线候选 · '
          + (mapped.route ? '前往路线规划按路段比较和选择' : '请先核对路线规划中的站点'), 'muted'));
      }
    } else if (route?.routes?.length) {
      const option = route.routes[0];
      const mins = Math.ceil(option.duration_s / 60);
      section.append(element('p', '路线 · ' + (modes[route.mode] || '已返回')
        + ' · 约 ' + (option.distance_m / 1000).toFixed(1) + ' 公里 · ' + mins + ' 分钟'
        + (mapped.route ? ' · 已显示在路线规划' : ' · 仅在本对话展示'), 'muted'));
    }
    const places = result.nearby?.data?.places?.filter(isPlace) || [];
    if (places.length) {
      const nearby = element('details');
      nearby.append(element('summary', '查看周边建议（' + places.length + '）'));
      for (const place of places) {
        const row = element('div', undefined, 'agent-card');
        row.append(element('strong', place.name));
        if (place.address) row.append(element('span', place.address, 'muted'));
        if (real && result.nearby.source === 'real') {
          row.append(choice('加入途经点', () => {
            feedback.textContent = onWaypoint(place) ? '已加入途经点，可在路线规划中查看。' : '请检查行程中的站点。';
          }));
        }
        nearby.append(row);
      }
      section.append(nearby);
    }
    const recommendation = result.recommendation?.data;
    if (recommendation) {
      const notes = [...(recommendation.risks || []), ...(recommendation.precautions || []),
        ...(recommendation.suggestions || [])];
      if (notes.length) {
        const list = element('ul', undefined, 'agent-notes');
        for (const note of notes) list.append(element('li', note));
        section.append(list);
      }
    }
    if (real && (mapped.route || mapped.weather || result.status === 'completed')) {
      const link = element('a', '查看路线与行程预览', 'plan-link');
      link.href = '#routes';
      section.append(link);
    }
    log.append(section);
  }

  async function submit(message) {
    if (!message || current) return;
    if (!account) {
      feedback.textContent = '请先登录，再使用出行助手。';
      openAuth();
      return;
    }
    const controller = new AbortController();
    current = controller;
    const snapshot = { ...confirmed };
    const body = { message, history: history.slice(-20), route_view: 'leg_routes' };
    const stops = getConfirmedStops?.();
    if (stops) body.confirmed_stops = stops;
    else {
      if (snapshot.origin) body.confirmed_origin = snapshot.origin;
      if (snapshot.destination) body.confirmed_destination = snapshot.destination;
    }
    const user = element('p', message, 'agent-user agent-message');
    log.append(user);
    input.value = '';
    send.disabled = true;
    updateBindings();
    log.setAttribute('aria-busy', 'true');
    feedback.textContent = '出行助手正在处理…';
    try {
      const result = await api.processUserRequest(body, { signal: controller.signal });
      if (current !== controller) return;
      if (!result?.success || typeof result.data?.message !== 'string') {
        throw new Error('出行助手返回内容不完整，请稍后重试。');
      }
      lastResult = result;
      history = [...body.history, { role: 'user', content: message },
        { role: 'assistant', content: [...result.data.message].slice(0, 2000).join('').trim() }]
        .filter(item => item.content).slice(-20);
      const mapped = lastResult.meta?.source === 'real' ? onResult(lastResult.data, snapshot) : {};
      renderResult(lastResult, mapped);
      feedback.textContent = '';
    } catch (error) {
      if (current !== controller) return;
      if (error.status === 401) onUnauthorized();
      if (error.code === 'INVALID_PLACE_REFERENCE') {
        delete confirmed.origin;
        delete confirmed.destination;
        onInvalidReferences?.();
        for (const button of log.querySelectorAll('.agent-candidates button')) button.disabled = true;
      }
      if (!input.value) input.value = message;
      feedback.textContent = errorMessage(error);
    } finally {
      if (current === controller) {
        current = null;
        log.setAttribute('aria-busy', 'false');
        send.disabled = false;
        updateBindings();
      }
    }
  }

  form.onsubmit = event => {
    event.preventDefault();
    void submit(input.value.trim());
  };
  next.onclick = () => void submit('请用我已确认的地点继续规划。');
  return {
    setAccount(name) {
      if (account === name) return;
      if (account) {
        current?.abort();
        current = null;
        history = [];
        lastResult = null;
        delete confirmed.origin;
        delete confirmed.destination;
        input.value = '';
        log.replaceChildren();
        log.setAttribute('aria-busy', 'false');
        send.disabled = false;
      }
      account = name;
      feedback.textContent = '';
      updateBindings();
    },
    syncPlace(role, place) {
      if (confirmed[role] && confirmed[role].data.confirmation_ref !== place?.confirmation_ref) {
        delete confirmed[role];
        updateBindings();
      }
    },
    setAvailability(status) {
      $('agentAvailability').textContent = status === 'ready' ? '' : status === 'mock'
        ? '当前出行助手处于演示模式。' : '当前服务尚未启用出行助手。';
    }
  };
}
