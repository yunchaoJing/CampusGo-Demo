import test from 'node:test';
import assert from 'node:assert/strict';
import { visibleAdvice } from '../web_app/static/planner-v4-advice.mjs';

test('only action cards are shown, warnings first, with at most three items', () => {
  const items = [
    { category: 'activity', level: 'normal' },
    { category: 'schedule', level: 'reminder' },
    { category: 'weather', level: 'warning' },
    { category: 'transport', level: 'reminder' },
    { category: 'risk', level: 'reminder' }
  ];
  assert.deepEqual(visibleAdvice({ items }).map(item => item.category), ['weather', 'schedule', 'transport']);
  assert.deepEqual(visibleAdvice({ items: [items[0]] }), []);
});
