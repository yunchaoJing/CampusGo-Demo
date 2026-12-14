import assert from 'node:assert/strict';
import { test } from 'node:test';
import { forecastWindow } from '../web_app/static/station-weather.mjs';

const hours = { date: '2026-12-08', start_hour: 8, end_hour: 20 };

test('selects the forecast hours that cover declared arrival and stay in Shenzhen', () => {
  assert.deepEqual(forecastWindow({ arrival_at: '2026-12-08T07:45:00Z', stay_duration_s: 3600 }, hours),
    { date: hours.date, start_hour: 15, end_hour: 16, scheduled: true });
  assert.deepEqual(forecastWindow({
    arrival_at: '2026-12-08T23:30:00+08:00', departure_at: '2026-12-09T00:15:00+08:00'
  }, hours), { date: hours.date, start_hour: 23, end_hour: 23, scheduled: true });
});

test('uses the shared forecast window for missing or out-of-day schedules', () => {
  for (const stop of [{}, { arrival_at: '2026-12-09T08:00:00+08:00' },
    { arrival_at: '2026-12-08T11:00:00' }]) {
    assert.deepEqual(forecastWindow(stop, hours), { ...hours, scheduled: false });
  }
});
