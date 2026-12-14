import assert from 'node:assert/strict';
import { test } from 'node:test';
import { summarizeWeather } from '../web_app/static/weather-summary.mjs';

const period = { date: '2026-12-08', start_hour: 14, end_hour: 17 };
const row = (hour, temperature, probability, precipitation = 0) => ({
  time: period.date + 'T' + hour + ':00',
  temperature,
  precipitation_probability: probability,
  precipitation
});

test('summarizes selected hours and joins only adjacent rain signals', () => {
  const records = [row(17, 25, 30, 0.5), row(15, 21, 70), row(14, 20, 50),
    row(16, 23, 20), row(18, 99, 99)];
  const summary = summarizeWeather(records, period, true);
  assert.deepEqual(summary.temperature, [20, 25]);
  assert.deepEqual(summary.rainWindows, [{ start: 14, end: 15 }, { start: 17, end: 17 }]);
  assert.equal(summary.incomplete, false);
});

test('does not invent missing hours, temperatures or rain signals', () => {
  const summary = summarizeWeather([row(14, null, 70), row(16, 23, null, null)], period, true);
  assert.equal(summary.incomplete, true);
  assert.deepEqual(summary.temperature, [23, 23]);
  assert.deepEqual(summary.rainWindows, [{ start: 14, end: 14 }]);
  assert.equal(summarizeWeather([row(18, 24, 50)], period, true).hasRecords, false);
});
