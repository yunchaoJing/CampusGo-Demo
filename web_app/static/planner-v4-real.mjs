import { campusApi } from './api-client.mjs?v=4';

export const PLAN_KEY = 'campusgo.v4.plan';
export const TRIP_KEY = 'campusgo.v4.trip';
const EMPTY = { title: '新行程', start_at: null, stops: [], legs: [], stop_candidates: [], issues: [] };
const segmentNames = { walking: '步行', bus: '公交', subway: '地铁', cycling: '骑行' };
const modeNames = { walking: '步行', transit: '公共交通', cycling: '骑行' };

function routeOption(route, index) {
  const combination = route.segments?.map(segment =>
    segment.transit?.line_name || segmentNames[segment.mode]).filter(Boolean).join(' → ');
  return {
    ...route,
    label: route.estimate_only ? '骑行估算' : (modeNames[route.requested_mode] || '路线') + '方案 ' + (index + 1),
    connection: combination || modeNames[route.requested_mode] || '路线',
    transfers: route.transfer_count,
    walking: route.walking_distance_m
  };
}

export function structuredPlan(data) {
  const snapshot = data?.trip_plan;
  if (!snapshot?.plan_context || !Array.isArray(data.leg_routes)) {
    throw new Error('当前服务未返回 V4 结构化行程。请使用支持 V4 的 GLM 后端。');
  }
  const groups = new Map(data.leg_routes.map(leg => [leg.leg_id, leg]));
  return {
    ...snapshot, start_at: snapshot.time_window?.start_at ?? null, message: data.message,
    tool_modules: data.tool_modules || [],
    stops: [...snapshot.stops].sort((a, b) => a.sequence - b.sequence),
    legs: snapshot.legs.map(leg => {
      const group = groups.get(leg.leg_id);
      const matching = group?.from_stop_id === leg.from_stop_id && group?.to_stop_id === leg.to_stop_id;
      return {
        ...leg,
        ...(matching ? group : {}),
        route_options: matching ? group.route_options.slice(0, 3).map(routeOption) : [],
        selection: matching && leg.selection_basis === 'user_selected'
          && leg.selection?.leg_id === leg.leg_id && leg.selection.route_search_id === group.route_search_id
          && leg.selection.from_confirmation_ref === group.from_confirmation_ref
          && leg.selection.to_confirmation_ref === group.to_confirmation_ref ? leg.selection : null,
        recommendation_reason: matching ? group.recommendation_reason : null
      };
    })
  };
}

export function candidatesFor(plan, id) {
  return (plan.stop_candidates?.find(group => group.stop_id === id)?.candidates || [])
    .filter(candidate => candidate.source === 'real' && candidate.data?.confirmation_ref)
    .map(candidate => candidate.data);
}

export function recommendedOption(leg) {
  return leg.route_options.find(option => (option.route_ref && option.route_ref === leg.recommended_route_ref)
    || (option.estimate_ref && option.estimate_ref === leg.recommended_estimate_ref))
    || leg.route_options[0];
}

export function createRealPlanner(api = campusApi, storage = sessionStorage) {
  let current = EMPTY;
  let history = [];
  let active = true;
  const ensureActive = () => {
    if (!active) throw new Error('会话已结束。');
  };
  const remember = ({ data }) => {
    ensureActive();
    current = structuredPlan(data);
    storage.setItem(PLAN_KEY, current.plan_context.plan_id);
    return current;
  };
  // Retain the key if a timed-out write is retried from the same view.
  let writeAttempt;
  async function write(body, send) {
    const payload = JSON.stringify(body);
    if (writeAttempt?.payload !== payload) writeAttempt = { payload, key: crypto.randomUUID() };
    const attempt = writeAttempt;
    const result = await send(body, attempt.key);
    ensureActive();
    if (writeAttempt === attempt) writeAttempt = null;
    return result;
  }
  function update(body) {
    return write(body, (payload, idempotencyKey) => api.processUserRequest(payload,
      { idempotencyKey, timeoutMs: 90000 })).then(remember);
  }
  return {
    real: true,
    getForecast: query => api.getForecast(query),
    getAdvice: (context, signal) => api.getTripAdvice(context, signal).then(result => result.data),
    async prepare(context) {
      const result = await api.getAgentPlan(context.plan_id);
      ensureActive();
      const latest = structuredPlan(result.data);
      if (latest.plan_context.revision !== context.revision) {
        throw Object.assign(new Error('行程已更新，请核对最新版本后再预览。'), { code: 'STALE_PLAN_REVISION' });
      }
      return latest;
    },
    dispose: () => { active = false; },
    async read() {
      const id = current.plan_context?.plan_id || storage.getItem(PLAN_KEY);
      if (!id) return EMPTY;
      try { return remember(await api.getAgentPlan(id)); }
      catch (error) {
        ensureActive();
        if (![401, 404].includes(error.status)) throw error;
        storage.removeItem(PLAN_KEY);
        history = [];
        current = EMPTY;
        if (error.status === 401) throw error;
        return EMPTY;
      }
    },
    async generate(message) {
      const body = { plan_view: 'structured_trip', message, history };
      if (current.plan_context) body.plan_context = current.plan_context;
      const plan = await update(body);
      history = [...history, { role: 'user', content: message },
        { role: 'assistant', content: [...(plan.message || '')].slice(0, 2000).join('') }]
        .filter(turn => turn.content).slice(-20);
      return plan;
    },
    update,
    candidates(id) {
      return candidatesFor(current, id);
    },
    async search(id, query) {
      const plan = await update({
        plan_view: 'structured_trip', plan_context: current.plan_context,
        plan_operations: [{ op: 'update_stop', stop_id: id, changes: { place_query: query } }]
      });
      return { plan, stop_id: id, candidates: candidatesFor(plan, id) };
    },
    preview(context) {
      return write({ plan_context: context }, (body, key) => api.previewTrip(body, key)).then(result => result.data);
    },
    async confirm(proposal) {
      const { id, preview_token, base_revision_no } = proposal;
      const result = await write({ id, preview_token, expected_base_revision_no: base_revision_no },
        ({ id: proposalId, ...body }, key) => api.confirmTrip(proposalId, body, key));
      storage.setItem(TRIP_KEY, result.data.trip_id);
      return result.data;
    },
    lastTrip: () => storage.getItem(TRIP_KEY),
    listSaved: cursor => api.listTrips(cursor).then(result => result.data),
    async detail(id) {
      try { return (await api.getStructuredTrip(id)).data; }
      catch (error) {
        if (error.code !== 'STRUCTURED_HISTORY_UNAVAILABLE') throw error;
        return { ...(await api.getTrip(id)).data, legacy: true };
      }
    },
    revisions: id => api.listTripRevisions(id).then(result => result.data.items),
    history: (id, revision) => api.getStructuredRevision(id, revision).then(result => result.data),
    restore: (id, revision, base) => write({ id, revision, base },
      (body, key) => api.previewRestore(body.id, body.revision, body.base, key)).then(result => result.data)
  };
}
