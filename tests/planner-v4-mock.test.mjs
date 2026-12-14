import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createMockPlanner } from '../web_app/static/planner-v4-mock.mjs';
import { routeSelection } from '../web_app/static/route-options.mjs';
import { formatTime, timelineFor } from '../web_app/static/planner-v4-timeline.mjs';

const update = (api, plan, ...operations) => api.update({
  plan_view: 'structured_trip', plan_context: plan.plan_context, plan_operations: operations
});

test('the Mock Plan assigns unique Stop IDs and commits a batch once', async () => {
  const api = createMockPlanner();
  const first = await api.read();
  const [origin, destination, , end] = first.stops;
  assert.equal(origin.place.name, end.place.name);
  assert.notEqual(origin.stop_id, end.stop_id);
  const next = await update(api, first,
    { op: 'add_stop', after_stop_id: origin.stop_id, stop: { role: 'waypoint', activity_type: null } },
    { op: 'update_stop', stop_id: destination.stop_id, changes: { stay_duration_s: 1200 } });
  assert.equal(next.plan_context.revision, 2);
  assert.equal(next.stops[2].stop_id, destination.stop_id);
  assert.equal(next.stops[2].stay_duration_s, 1200);
  assert.ok(!first.stops.some(stop => stop.stop_id === next.stops[1].stop_id));
  await assert.rejects(update(api, first, { op: 'remove_stop', stop_id: destination.stop_id }),
    { code: 'STALE_PLAN_REVISION' });
  assert.deepEqual(await api.read(), next);
});

test('a new candidate family invalidates only the changed Leg and supports estimate_ref', async () => {
  const api = createMockPlanner();
  const first = await api.read();
  const ready = await update(api, first, { op: 'confirm_place', stop_id: first.stops[2].stop_id,
    confirmation_ref: '3'.repeat(32) });
  const [left, right] = ready.legs;
  const next = await update(api, ready, { op: 'set_leg_mode', leg_id: right.leg_id, requested_mode: 'cycling' });
  assert.deepEqual(next.legs[0], left);
  const estimate = next.legs[1].route_options[0];
  const selection = routeSelection(next.legs[1], estimate);
  assert.equal(selection.estimate_ref, estimate.estimate_ref);
  const final = await update(api, next, { op: 'select_route', selection });
  assert.deepEqual(final.legs[1].selection, selection);
  assert.deepEqual(final.legs[0], left);
});

test('timeline stops at an unresolved restaurant and computes both relative and anchored times', async () => {
  const api = createMockPlanner();
  const first = await api.read();
  const before = timelineFor(first);
  assert.equal(before.total, null);
  assert.deepEqual(before.stops.slice(2), [{ arrival: null, departure: null }, { arrival: null, departure: null }]);
  assert.equal(formatTime(before.stops[1].arrival, null, first.travel_date), '+1 小时 15 分钟');
  const plan = await update(api, first, { op: 'confirm_place', stop_id: first.stops[2].stop_id,
    confirmation_ref: '3'.repeat(32) });
  const timing = timelineFor(plan);
  assert.equal(timing.total, 318 * 60);
  assert.equal(formatTime(timing.stops[3].arrival, plan.travel_date + 'T09:00:00+08:00', plan.travel_date), '14:18');
  assert.equal(formatTime(120 * 60, plan.travel_date + 'T23:00:00+08:00', plan.travel_date), '+1 天 01:00');
});

test('reordering preserves an unaffected selected route and a rejected batch changes nothing', async () => {
  const api = createMockPlanner();
  const first = await api.read();
  const [origin, destination, meal, end] = first.stops;
  let plan = await update(api, first, {
    op: 'add_stop', after_stop_id: meal.stop_id, stop: { role: 'waypoint', activity_type: 'rest' }
  });
  const rest = plan.stops[3];
  plan = await update(api, plan, { op: 'confirm_place', stop_id: rest.stop_id, reuse_confirmed_stop_id: end.stop_id });
  const last = plan.legs.at(-1);
  const selection = routeSelection(last, last.route_options[1]);
  plan = await update(api, plan, { op: 'select_route', selection });
  const reordered = await update(api, plan, { op: 'move_stop', stop_id: meal.stop_id, after_stop_id: origin.stop_id });
  assert.deepEqual(reordered.stops.map(stop => stop.stop_id),
    [origin.stop_id, meal.stop_id, destination.stop_id, rest.stop_id, end.stop_id]);
  assert.deepEqual(reordered.legs.at(-1).selection, selection);
  assert.equal(reordered.legs.at(-1).leg_id, last.leg_id);
  await assert.rejects(update(api, reordered,
    { op: 'update_trip', changes: { title: 'Rejected batch' } },
    { op: 'remove_stop', stop_id: origin.stop_id }));
  assert.deepEqual(await api.read(), reordered);
});
