import test from 'node:test';
import assert from 'node:assert/strict';
import { departureChoice, departureOperations, displayAgentMessage,
  exactPlaceOperations, orderPlaceCandidates, placeKind, placeTypeConflict } from '../web_app/static/planner-v4-planning.mjs';

test('Wutong Mountain and the subway station remain distinct choices', () => {
  const stop = { stop_id: 'a', role: 'destination', activity_type: 'hiking', place_query: '梧桐山' };
  const mountain = { name: '梧桐山', type: '风景名胜;景区', confirmation_ref: 'mountain' };
  const station = { name: '梧桐山南（地铁站）', type: '交通设施;地铁站', confirmation_ref: 'station' };
  assert.equal(placeKind(mountain), '景区或景点');
  assert.equal(placeKind(station), '交通站点');
  assert.equal(placeKind({ name: '梧桐山登山口', type: '' }), '登山或景区入口');
  assert.deepEqual(exactPlaceOperations({ stops: [stop] }, '去梧桐山徒步', () => [mountain, station]), []);
  assert.deepEqual(exactPlaceOperations({ stops: [stop] }, '去梧桐山徒步', () => [station]), []);
  assert.equal(placeTypeConflict(stop, station), true);
  assert.deepEqual(orderPlaceCandidates(stop, [station, mountain]), [mountain, station]);
  assert.deepEqual(exactPlaceOperations({ stops: [stop] }, '去梧桐山徒步', () => [mountain]), [
    { op: 'confirm_place', stop_id: 'a', confirmation_ref: 'mountain' }
  ]);
});

test('departure choices distinguish a proposal from user time and write both existing fields', () => {
  const origin = { stop_id: 'original', role: 'origin' };
  const plan = { travel_date: '2026-12-13', stops: [origin, { activity_type: 'hiking' }] };
  assert.deepEqual(departureChoice(plan, '上午从深大出发'), { time: '07:00', confirmed: false });
  assert.deepEqual(departureChoice(plan, '我想徒步'), { time: '08:00', confirmed: false });
  plan.start_at = '2026-12-12T23:00:00Z';
  assert.deepEqual(departureChoice(plan), { time: '07:00', confirmed: false });
  origin.departure_source = 'user_specified';
  origin.departure_at = '2026-12-13T01:00:00Z';
  assert.deepEqual(departureChoice(plan), { time: '09:00', confirmed: true });
  assert.deepEqual(departureOperations(plan, '09:30', true), [
    { op: 'update_trip', changes: { start_at: '2026-12-13T09:30:00+08:00' } },
    { op: 'update_stop', stop_id: 'original', changes: { departure_at: '2026-12-13T09:30:00+08:00' } }
  ]);
  assert.equal(displayAgentMessage('请选择目的地。请问几点出发？', departureChoice(plan)), '请选择目的地。');
});
