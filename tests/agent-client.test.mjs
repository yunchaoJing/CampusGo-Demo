import assert from 'node:assert/strict';
import { test } from 'node:test';
import { campusApi } from '../web_app/static/api-client.mjs';

test('Agent client posts the selected candidate unchanged and preserves the route geometry', async (t) => {
  const candidate = { source: 'real', data: { name: '校园', confirmation_ref: 'fixture-ref' } };
  const query = { message: '请规划路线', confirmed_origin: candidate };
  const data = { route: { data: { routes: [{ geometry: [{ latitude: 22.53, longitude: 113.93 }] }] } } };
  const payload = { success: true, data, error: null, meta: { source: 'real', module: 'agent' } };
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, '/api/agent');
    assert.equal(options.method, 'POST');
    assert.equal(options.credentials ?? 'same-origin', 'same-origin');
    assert.deepEqual(JSON.parse(options.body), query);
    return { ok: true, json: async () => payload };
  });
  assert.deepEqual(await campusApi.processUserRequest(query), payload);
});

test('Agent client preserves auth, invalid reference and quota errors', async (t) => {
  for (const [status, code, details] of [
    [401, 'AUTH_REQUIRED', null],
    [422, 'INVALID_PLACE_REFERENCE', null],
    [429, 'AGENT_RATE_LIMITED', { retry_after_seconds: 30 }],
  ]) {
    await t.test(code, async (subtest) => {
      subtest.mock.method(globalThis, 'fetch', async () => ({
        ok: false, status, json: async () => ({ error: { code, message: '请求失败', details } }),
      }));
      await assert.rejects(campusApi.processUserRequest({ message: '校园出行' }), (error) => {
        assert.equal(error.status, status);
        assert.equal(error.code, code);
        assert.deepEqual(error.details, details);
        return true;
      });
    });
  }
});
