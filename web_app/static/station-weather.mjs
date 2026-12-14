import { summarizeWeather } from './weather-summary.mjs?v=2.1';

const hourMs = 60 * 60 * 1000;
const forecastGaps = new Set(['NO_WEATHER_DATA', 'DATE_OUT_OF_RANGE', 'PAST_DATE_NOT_SUPPORTED']);
const hourLabel = hour => String(hour).padStart(2, '0') + ':00';

function timestamp(value) {
  return typeof value === 'string' && /(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? Date.parse(value) : NaN;
}

export function forecastWindow(stop, { date, start_hour, end_hour }) {
  const fallback = { date, start_hour, end_hour, scheduled: false };
  const midnight = timestamp(date + 'T00:00:00+08:00');
  const arrival = timestamp(stop.arrival_at);
  const departure = timestamp(stop.departure_at);
  const stay = Number.isFinite(stop.stay_duration_s) && stop.stay_duration_s > 0 ? stop.stay_duration_s * 1000 : 0;
  const first = Number.isFinite(arrival) ? arrival : departure - stay;
  const last = Number.isFinite(departure) ? departure : arrival + stay;
  if (!Number.isFinite(midnight) || !Number.isFinite(first) || !Number.isFinite(last)
      || first > last || last < midnight || first >= midnight + 24 * hourMs) return fallback;
  return {
    date, start_hour: Math.max(0, Math.floor((first - midnight) / hourMs)),
    end_hour: Math.min(23, Math.floor((last - midnight) / hourMs)), scheduled: true
  };
}

function text(tag, value, className) {
  const node = document.createElement(tag);
  node.textContent = value;
  if (className) node.className = className;
  return node;
}

function show(target, forecast, window) {
  target.dataset.weatherState = 'success';
  const section = document.createElement('div');
  section.className = 'weather-overview';
  const rain = forecast.rainWindows;
  const heading = rain.length ? '有降雨风险' : forecast.incomplete ? '预报信息有限'
    : forecast.hasHeat || forecast.hasWind ? '出行前留意天气' : '天气总体平稳';
  section.append(text('strong', heading));
  if (forecast.temperature) {
    const [low, high] = forecast.temperature;
    section.append(text('p', (low === high ? low : low + '–' + high) + ' °C', 'temperature'));
  }
  section.append(text('small',
    window.date + ' · ' + hourLabel(window.start_hour) + '–' + hourLabel(window.end_hour)
    + (window.scheduled ? ' · 预计停靠时段' : ' · 共用出行时段') + ' · Open-Meteo'));
  if (rain.length) {
    const times = rain.map(({ start, end }) => start === end ? hourLabel(start) : hourLabel(start) + '–' + hourLabel(end));
    section.append(text('p', times.join('、') + ' 有降雨信号，建议携带雨伞。', 'rain-note'));
  }
  if (forecast.incomplete) section.append(text('p', '预报数据不完整，建议出发前复核。', 'muted'));
  if (forecast.hasHeat) section.append(text('p', '部分时段较热，建议补水并减少暴晒。', 'muted'));
  if (forecast.hasWind) section.append(text('p', '部分时段风较大，经过开阔路段时请留意。', 'muted'));
  target.replaceChildren(section);
}

export function createStationWeather(api) {
  const versions = new WeakMap();
  const cache = new Map();

  function feedback(target, state, message) {
    target.dataset.weatherState = state;
    target.replaceChildren(text('p', message, 'muted'));
  }

  return {
    accept(target, stop, hours, evidence) {
      const data = evidence?.data;
      if (evidence?.source !== 'real' || !data || !Array.isArray(data.weather)) return false;
      const { latitude, longitude, coordinate_system = 'GCJ-02' } = stop.coordinates || stop;
      if (!Number.isFinite(latitude) || !Number.isFinite(longitude)
          || !Number.isFinite(data.latitude) || !Number.isFinite(data.longitude)
          || Math.abs(data.latitude - latitude) > .00001 || Math.abs(data.longitude - longitude) > .00001
          || data.coordinate_system !== coordinate_system || data.date !== hours.date) return false;
      const window = forecastWindow(stop, hours);
      const report = summarizeWeather(data.weather, window, data.summary?.data_quality?.complete);
      if (!report.hasRecords) return false;
      versions.set(target, {});
      target.hidden = false;
      show(target, report, window);
      if (!report.incomplete) {
        const { date, start_hour, end_hour } = window;
        const key = JSON.stringify({ latitude, longitude, coordinate_system, date, start_hour, end_hour });
        if (cache.size >= 60) cache.delete(cache.keys().next().value);
        cache.set(key, { forecast: Promise.resolve(report), expires: Date.now() + 5 * 60 * 1000 });
      }
      return true;
    },
    reset(target, place) {
      versions.delete(target);
      target.hidden = !place;
      feedback(target, 'idle', '可查询本站天气。');
    },
    async load(target, stop, hours) {
      const token = {};
      versions.set(target, token);
      target.hidden = false;
      const { latitude, longitude, coordinate_system = 'GCJ-02' } = stop.coordinates || stop;
      if (!Number.isFinite(latitude) || !Number.isFinite(longitude)) {
        feedback(target, 'empty', '缺少站点坐标，暂无预报。');
        return;
      }
      const window = forecastWindow(stop, hours);
      const { date, start_hour, end_hour } = window;
      const params = { latitude, longitude, coordinate_system, date, start_hour, end_hour };
      const key = JSON.stringify(params);
      feedback(target, 'loading', '正在查询本站天气…');
      let cached = cache.get(key);
      if (!cached || cached.expires <= Date.now()) {
        const forecast = api.legacyWeather(params).then(data => {
          if (!data.success) {
            const error = new Error(data.error || '天气服务暂不可用。');
            error.code = data.error_code;
            throw error;
          }
          if (data.source === 'mock') return null;
          const report = summarizeWeather(Array.isArray(data.weather) ? data.weather : [], params,
            data.summary?.data_quality?.complete);
          return report.hasRecords ? report : null;
        });
        cached = { forecast, expires: Date.now() + 5 * 60 * 1000 };
        if (cache.size >= 60) cache.delete(cache.keys().next().value);
        cache.set(key, cached);
      }
      try {
        const report = await cached.forecast;
        if (!report && cache.get(key) === cached) cache.delete(key);
        if (versions.get(target) !== token || !target.isConnected) return;
        if (report) show(target, report, window);
        else feedback(target, 'empty', '本站所选时段暂无预报。');
      } catch (error) {
        if (cache.get(key) === cached) cache.delete(key);
        if (versions.get(target) !== token || !target.isConnected) return;
        const empty = forecastGaps.has(error.code);
        feedback(target, empty ? 'empty' : 'error', error.message);
      }
    }
  };
}
