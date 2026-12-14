export const thresholds = Object.freeze({
  rainProbability: 50, // %
  rainAmount: 0.5, // mm per hourly forecast record
  heat: 35, // °C
  wind: 35 // km/h
});

const valid = (value, min = -Infinity, max = Infinity) =>
  Number.isFinite(value) && value >= min && value <= max;

export function summarizeWeather(records, { date, start_hour, end_hour }, complete) {
  const byHour = new Map();
  for (const row of records) {
    const match = /^(\d{4}-\d{2}-\d{2})T([01]\d|2[0-3]):00(?::00)?$/.exec(row?.time);
    if (!match || match[1] !== date) continue;
    const hour = Number(match[2]);
    if (hour >= start_hour && hour <= end_hour && !byHour.has(hour)) byHour.set(hour, row);
  }
  const hours = [...byHour.keys()].sort((a, b) => a - b);
  const temperatures = [];
  const rainWindows = [];
  let hasHeat = false;
  let hasWind = false;
  let rainCoverage = true;
  for (const hour of hours) {
    const row = byHour.get(hour);
    if (valid(row.temperature)) temperatures.push(row.temperature);
    hasHeat ||= valid(row.temperature, thresholds.heat);
    hasWind ||= valid(row.wind_speed, thresholds.wind);
    const probability = valid(row.precipitation_probability, 0, 100) ? row.precipitation_probability : null;
    const amount = valid(row.precipitation, 0) ? row.precipitation : null;
    rainCoverage &&= probability !== null || amount !== null;
    if ((probability ?? 0) < thresholds.rainProbability && (amount ?? 0) < thresholds.rainAmount) continue;
    const previous = rainWindows.at(-1);
    if (previous?.end === hour - 1) previous.end = hour;
    else rainWindows.push({ start: hour, end: hour });
  }
  return {
    hasRecords: hours.length > 0,
    incomplete: complete !== true || hours.length !== end_hour - start_hour + 1
      || temperatures.length !== hours.length || !rainCoverage,
    temperature: temperatures.length ? [Math.min(...temperatures), Math.max(...temperatures)] : null,
    rainWindows,
    hasHeat,
    hasWind
  };
}
