import assert from 'node:assert/strict';
import { test } from 'node:test';
import { candidatesFor, createRealPlanner, PLAN_KEY, structuredPlan } from '../web_app/static/planner-v4-real.mjs';
import { forecastForActivity, stopWeatherWindow } from '../web_app/static/planner-v4-weather.mjs';

const context = { plan_id: 'plan', revision: 3 };
const data = {
  message: '地点待确认',
  trip_plan: {
    title: '徒步', plan_context: context, time_window: { start_at: '2026-12-12T01:00:00Z' },
    stops: [{ stop_id: 'end', sequence: 2 }, { stop_id: 'start', sequence: 1 }],
    legs: [{ leg_id: 'leg', from_stop_id: 'start', to_stop_id: 'end',
      selection_basis: 'recommended', selection: { selected_route_ref: 'r1' } }],
    stop_candidates: [
      { stop_id: 'start', candidates: [{ source: 'mock', data: { confirmation_ref: 'm' } }] },
      { stop_id: 'end', candidates: [{ source: 'real', data: { name: '餐厅', confirmation_ref: 'poi' } }] }
    ]
  },
  leg_routes: [{ leg_id: 'leg', from_stop_id: 'start', to_stop_id: 'end',
    route_options: [{ route_ref: 'r1', duration_s: 300, requested_mode: 'walking' }] }]
};

function memory() {
  const values = new Map();
  return { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key) };
}

test('V4 normalizes by stable IDs, keeps recommendation separate and bounds the candidates', () => {
  const plan = structuredPlan({ ...data, leg_routes: [{
    ...data.leg_routes[0], route_options: Array(4).fill(data.leg_routes[0].route_options[0])
  }] });
  assert.deepEqual(plan.stops.map(stop => stop.stop_id), ['start', 'end']);
  assert.equal(plan.legs[0].route_options.length, 3);
  assert.equal(plan.legs[0].selection, null);
  assert.deepEqual(candidatesFor(plan, 'start'), []);
  assert.deepEqual(candidatesFor(plan, 'end'), [{ name: '餐厅', confirmation_ref: 'poi' }]);
});

test('V4 edits via the same agent endpoint and sends only the context for Draft', async () => {
  const calls = [];
  const api = {
    async processUserRequest(body, options) { calls.push([body, options]); return { data }; },
    async previewTrip(body, key) { calls.push([body, key]); return { data: { id: 'draft' } }; }
  };
  const storage = memory();
  const real = createRealPlanner(api, storage);
  await real.generate('徒步');
  assert.equal(storage.getItem(PLAN_KEY), 'plan');
  const operation = { op: 'set_leg_mode', leg_id: 'leg', requested_mode: 'cycling' };
  await real.update({ plan_view: 'structured_trip', plan_context: context, plan_operations: [operation] });
  assert.deepEqual(calls[1][0].plan_operations, [operation]);
  assert.ok(calls[1][1].idempotencyKey);
  assert.deepEqual(await real.preview(context), { id: 'draft' });
  assert.deepEqual(calls[2][0], { plan_context: context });
  assert.ok(calls[2][1]);
});

test('a disposed real session cannot repopulate a previous Plan ID', async () => {
  const storage = memory();
  let finish;
  const real = createRealPlanner({ processUserRequest: () => new Promise(resolve => { finish = resolve; }) }, storage);
  const pending = real.generate('徒步');
  real.dispose();
  finish({ data });
  await assert.rejects(pending, /会话已结束/);
  assert.equal(storage.getItem(PLAN_KEY), undefined);
});

test('V4 forecast uses the local date and hour after crossing midnight', () => {
  const coordinates = { latitude: 22.5, longitude: 114, coordinate_system: 'GCJ-02' };
  assert.deepEqual(stopWeatherWindow({
    place: { coordinates }, arrival_at: '2026-12-13T16:25:00Z'
  }), { days: [{ ...coordinates, date: '2026-12-14', start_hour: 0, end_hour: 0 }], hours: 1 });
  assert.equal(stopWeatherWindow({ place: { coordinates }, role: 'waypoint', arrival_at: null }), null);
});

test('activity forecast spans midnight and warns about one missing hour without inventing data', async () => {
  const coordinates = { latitude: 22.5, longitude: 114, coordinate_system: 'GCJ-02' };
  const window = stopWeatherWindow({ place: { coordinates }, arrival_at: '2026-12-13T15:00:00Z',
    stay_duration_s: 3 * 3600 });
  assert.deepEqual(window.days.map(({ date, start_hour, end_hour }) => [date, start_hour, end_hour]),
    [['2026-12-13', 23, 23], ['2026-12-14', 0, 2]]);
  const api = { getForecast: async query => ({ meta: { source: 'real' }, data: {
    summary: { data_quality: { complete: true } },
    weather: (query.start_hour === 23 ? [23] : [0, 2]).map(hour => ({
      time: query.date + 'T' + String(hour).padStart(2, '0') + ':00', temperature: 20,
      precipitation: hour === 2 ? 2 : 0, precipitation_probability: hour === 2 ? 95 : 1, wind_speed: 5
    }))
  } }) };
  const result = await forecastForActivity(api, window);
  assert.match(result.label, /降雨风险.*预报覆盖不完整/);
  assert.equal(result.rows.length, 3);
});
