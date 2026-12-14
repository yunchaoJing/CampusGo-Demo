import test from 'node:test';
import assert from 'node:assert/strict';
import { planningFacts, verifyDraft } from '../web_app/static/planner-v4-save.mjs';

const coordinates = { latitude: 22.5, longitude: 114.1, coordinate_system: 'GCJ-02' };
const start = '2026-12-13T08:00:00+08:00';
const stops = [
  { stop_id: 'origin', role: 'origin', place: { name: '学校', coordinates }, departure_at: start },
  { stop_id: 'destination', role: 'destination', place: { name: '目的地', coordinates },
    activity_type: 'hiking', stay_duration_s: 10800 }
];
const savedRoute = { requested_mode: 'walking', distance_m: 1500, duration_s: 900 };
const leg = { leg_id: 'leg', from_stop_id: 'origin', to_stop_id: 'destination',
  selection: { selected_route_ref: 'reference' }, route_options: [{ ...savedRoute, route_ref: 'reference', label: '方案' }] };
const plan = { title: '出行', travel_date: '2026-12-13', start_at: start, stops, legs: [leg],
  travel_advice: { items: [{ category: 'weather', evidence: ['预报记录'] }] } };
const snapshot = { ...plan, start_at: '2026-12-13T00:00:00Z',
  stops: stops.map(stop => ({ ...stop, ...stop.place })),
  legs: [{ ...leg, transport_mode: 'walking', route: savedRoute }] };

test('Draft must preserve confirmed Stop order, time, route data and weather advice evidence', () => {
  assert.doesNotThrow(() => verifyDraft(plan, snapshot));
  for (const changed of [
    { ...snapshot, stops: [...snapshot.stops].reverse() },
    { ...snapshot, stops: [snapshot.stops[0], { ...snapshot.stops[1], stay_duration_s: 0 }] },
    { ...snapshot, legs: [{ ...snapshot.legs[0], route: { ...savedRoute, duration_s: 0 } }] },
    { ...snapshot, travel_advice: null }
  ]) assert.throws(() => verifyDraft(plan, changed), /不一致/);
});
test('candidate lookup does not affect the saved authority signature, route references do', () => {
  assert.equal(planningFacts(plan), planningFacts({ ...plan, stop_candidates: ['replacement'] }));
  assert.notEqual(planningFacts(plan), planningFacts({ ...plan,
    legs: [{ ...leg, selection: { selected_route_ref: 'new-reference' } }] }));
});
