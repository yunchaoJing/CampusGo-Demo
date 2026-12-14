async function request(path, body, method = body === undefined ? 'GET' : 'POST', headers = {}, fetchOptions = {}) {
  const options = { ...fetchOptions, method };
  if (body !== undefined) {
    options.headers = { 'Content-Type': 'application/json', ...headers };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (response.ok) return data;
  const field = Array.isArray(data.detail) ? data.detail[0]?.loc?.at(-1) : '';
  const messages = { username: '用户名需为 3～40 个字符。', password: '密码需为 8～128 个字符。' };
  const message = data.error?.message || messages[field]
    || (typeof data.detail === 'string' && data.detail)
    || (response.status === 422 ? '请检查输入内容和时间格式。' : '请求失败，请稍后重试。');
  throw Object.assign(new Error(message), {
    status: response.status, field, code: data.error?.code, details: data.error?.details,
    response: data, retryAfter: response.headers?.get('Retry-After') ?? null
  });
}

async function requestAgent(body, { token, signal, timeoutMs = 60000, idempotencyKey } = {}) {
  const controller = new AbortController();
  let expired = false;
  const abort = () => controller.abort(signal?.reason);
  if (signal?.aborted) abort();
  else signal?.addEventListener('abort', abort, { once: true });
  const timer = setTimeout(() => {
    expired = true;
    controller.abort();
  }, timeoutMs);
  try {
    const headers = token ? { Authorization: 'Bearer ' + token } : {};
    if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey;
    const response = await request('/api/agent', body, 'POST', headers,
      { credentials: 'same-origin', signal: controller.signal });
    if (controller.signal.aborted) throw controller.signal.reason;
    return response;
  } catch (error) {
    if (expired) throw Object.assign(new Error('出行助手响应超时，请稍后重试。'), { code: 'AGENT_TIMEOUT' });
    throw error;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', abort);
  }
}

export const campusApi = {
  capabilities: () => request('/api/capabilities'),
  searchLocation: body => request('/api/location', body),
  getForecast: body => request('/api/weather/forecast', body),
  getRoute: body => request('/api/routes', body),
  getTripAdvice: (context, signal) => request('/api/v3/trip-advice', { plan_context: context }, 'POST', {},
    { credentials: 'same-origin', signal }),
  previewTrip: (body, key) => request('/api/v3/trips', body, 'POST', { 'Idempotency-Key': key }),
  confirmTrip: (id, body, key) => request(
    '/api/v3/plan-proposals/' + encodeURIComponent(id) + '/confirm', body, 'POST', { 'Idempotency-Key': key }
  ),
  listTrips: cursor => request('/api/v3/trips' + (cursor ? '?cursor=' + encodeURIComponent(cursor) : '')),
  getTrip: id => request('/api/v3/trips/' + encodeURIComponent(id)),
  searchPlaces: body => request('/api/nearby', body),
  recommendOuting: body => request('/api/recommendations', body),
  processUserRequest: requestAgent,
  getAgentPlan: id => request('/api/agent/plans/' + encodeURIComponent(id)),
  getStructuredTrip: id => request('/api/v3/trips/' + encodeURIComponent(id) + '?view=structured_trip'),
  listTripRevisions: id => request('/api/v3/trips/' + encodeURIComponent(id) + '/revisions'),
  getStructuredRevision: (id, revision) => request('/api/v3/trips/' + encodeURIComponent(id)
    + '/revisions/' + encodeURIComponent(revision) + '?view=structured_trip'),
  previewRestore: (id, revision, base, key) => request('/api/v3/trips/' + encodeURIComponent(id)
    + '/revisions/' + encodeURIComponent(revision) + '/restore-proposals', { base_revision_no: base },
    'POST', { 'Idempotency-Key': key }),
  legacySearch: body => request('/api/location/search', body),
  legacyWeather: body => request('/api/weather', body),
  authenticate: (mode, body) => request(mode === 'register' ? '/api/auth/register' : '/api/auth/login', body),
  account: () => request('/api/auth/me'),
  logout: () => request('/api/auth/logout', {}),
  listPlans: () => request('/api/plans'),
  savePlan: body => request('/api/plans', body),
  deletePlan: id => request('/api/plans/' + encodeURIComponent(id), undefined, 'DELETE')
};
