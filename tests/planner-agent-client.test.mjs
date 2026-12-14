import assert from 'node:assert/strict';
import { test } from 'node:test';
import { campusApi } from '../web_app/static/api-client.mjs';

test('Agent client sends cookies and preserves signed evidence and raw result fields', async t => {
  const confirmation = { source: 'real', data: {
    name: '深大', latitude: 22.53, longitude: 113.93, coordinate_system: 'GCJ-02', confirmation_ref: 'fixture-ref'
  } };
  const request = { message: '请规划路线', confirmed_origin: confirmation, history: [] };
  const payload = { success: true, data: {
    weather: { data: { weather: [{ time: '09:00', humidity: 65 }] } },
    route: { data: { routes: [{ geometry: [{ latitude: 22.53, longitude: 113.93 }] }] } }
  }, meta: { source: 'real' } };
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/api/agent');
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.method, 'POST');
    assert.deepEqual(JSON.parse(options.body), request);
    assert.equal(options.headers.Authorization, undefined);
    return { ok: true, json: async () => payload };
  });
  assert.strictEqual(await campusApi.processUserRequest(request), payload);
});

test('Agent client accepts an explicit Bearer session and preserves structured errors', async t => {
  const mock = t.mock.method(globalThis, 'fetch');
  for (const [status, code] of [[401, 'AUTH_REQUIRED'], [422, 'INVALID_PLACE_REFERENCE'],
    [429, 'AGENT_RATE_LIMITED'], [502, 'UPSTREAM_ERROR'], [504, 'UPSTREAM_TIMEOUT']]) {
    const details = status === 429 ? { retry_after_seconds: 17 } : null;
    const payload = { success: false, error: { code, message: 'fixture', details }, meta: { source: 'none' } };
    mock.mock.mockImplementationOnce(async (_url, options) => {
      assert.equal(options.headers.Authorization, 'Bearer temporary-session');
      return { ok: false, status, json: async () => payload,
        headers: new Headers(status === 429 ? { 'Retry-After': '17' } : {}) };
    });
    await assert.rejects(campusApi.processUserRequest({ message: '你好' }, { token: 'temporary-session' }), error => {
      assert.equal(error.status, status);
      assert.equal(error.code, code);
      assert.deepEqual(error.details, details);
      assert.equal(error.retryAfter, status === 429 ? '17' : null);
      assert.strictEqual(error.response, payload);
      return true;
    });
  }
});

test('Agent client aborts at a deadline and also supports caller cancellation', async t => {
  t.mock.method(globalThis, 'fetch', async (_url, { signal }) => new Promise((resolve, reject) => {
    if (signal.aborted) reject(signal.reason);
    else signal.addEventListener('abort', () => reject(signal.reason), { once: true });
  }));
  await assert.rejects(campusApi.processUserRequest({ message: '慢请求' }, { timeoutMs: 10 }),
    { code: 'AGENT_TIMEOUT' });
  const controller = new AbortController();
  const pending = campusApi.processUserRequest({ message: '已取消请求' }, { signal: controller.signal });
  controller.abort();
  await assert.rejects(pending, { name: 'AbortError' });
});
