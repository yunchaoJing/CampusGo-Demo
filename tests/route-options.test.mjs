import assert from 'node:assert/strict';
import { test } from 'node:test';
import { candidateGroups, matchesDraftRoute, routeSelection } from '../web_app/static/route-options.mjs';

const group = {
  leg_id: 'leg', route_search_id: 'search',
  from_confirmation_ref: 'start', to_confirmation_ref: 'end'
};

test('a legacy result stays distinguishable from a new result with no routes', () => {
  assert.equal(candidateGroups({ route: { data: {} } }), null);
  assert.deepEqual(candidateGroups({ route: null, leg_routes: [] }), []);
  const option = { route_ref: 'route' };
  assert.equal(candidateGroups({ leg_routes: [{ ...group, route_options: [option, option, option, option] }] })
    [0].route_options.length, 3);
});

test('Draft receives one server reference and the Leg binding without route geometry', () => {
  assert.deepEqual(routeSelection(group, { route_ref: 'route', geometry: [] }),
    { ...group, selected_route_ref: 'route' });
  assert.deepEqual(routeSelection(group, { estimate_only: true, estimate_ref: 'estimate' }),
    { ...group, estimate_ref: 'estimate' });
});

test('Draft snapshot must retain the selected traffic type and segment geometry', () => {
  const snapshot = { requested_mode: 'transit', estimate_only: false,
    segments: [{ mode: 'bus', geometry: [{ latitude: 22.5 }, { latitude: 22.6 }] }] };
  const leg = { route_status: 'available', transport_mode: 'transit', requested_mode: 'transit', route: snapshot };
  assert.ok(matchesDraftRoute(leg, { route_ref: 'issued', cost_cny: null, ...snapshot }));
  assert.equal(matchesDraftRoute({ ...leg, transport_mode: 'walking' }, snapshot), false);
  assert.equal(matchesDraftRoute({ ...leg, route: { ...snapshot, segments: [] } }, snapshot), false);
});
