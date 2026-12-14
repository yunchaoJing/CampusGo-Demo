import { summarizeWeather } from './weather-summary.mjs';

const hourMs = 3600000;
const dayMs = 24 * hourMs;

export function stopWeatherWindow(stop) {
  const start = Date.parse(stop.arrival_at || (stop.role === 'origin' ? stop.departure_at : null));
  const point = stop.place?.coordinates;
  if (!point || !Number.isFinite(start)) return null;
  const departure = stop.arrival_at ? Date.parse(stop.departure_at) : start;
  const end = Number.isFinite(departure) ? departure
    : Number.isFinite(stop.stay_duration_s) ? start + stop.stay_duration_s * 1000 : start;
  const first = Math.floor(start / hourMs) + 8;
  const last = Math.floor(Math.max(start, end) / hourMs) + 8;
  const days = [];
  for (let day = Math.floor(first / 24); day <= Math.floor(last / 24) && days.length < 8; day++) {
    days.push({ ...point, date: new Date(day * dayMs).toISOString().slice(0, 10),
      start_hour: Math.max(0, first - day * 24), end_hour: Math.min(23, last - day * 24) });
  }
  return { days, hours: last - first + 1 };
}

export async function forecastForActivity(api, { days, hours }) {
  const rows = [];
  const reports = [];
  let incomplete = false;
  for (const query of days) {
    try {
      const { data, meta } = await api.getForecast(query);
      if (meta?.source !== 'real') { incomplete = true; continue; }
      const records = data.weather.filter(row => {
        const match = /^(\d{4}-\d{2}-\d{2})T([01]\d|2[0-3]):00(?::00)?$/.exec(row.time);
        return match && match[1] === query.date && +match[2] >= query.start_hour && +match[2] <= query.end_hour;
      });
      reports.push(summarizeWeather(records, query, data.summary?.data_quality?.complete));
      rows.push(...records);
    } catch {
      incomplete = true;
    }
  }
  incomplete ||= new Set(rows.map(row => row.time.slice(0, 16))).size !== hours || reports.some(report => report.incomplete);
  const temperatures = reports.flatMap(report => report.temperature || []);
  const risks = [reports.some(report => report.rainWindows.length) ? '降雨风险' : '',
    reports.some(report => report.hasWind) ? '大风' : '', reports.some(report => report.hasHeat) ? '高温' : ''].filter(Boolean);
  const low = Math.min(...temperatures), high = Math.max(...temperatures);
  const temperature = temperatures.length ? (low === high ? low : low + '–' + high) + ' °C' : '';
  if (!rows.length) return { label: '活动时段暂无预报', failed: true, rows };
  return { label: [hours > 1 ? '活动时段' : '', temperature, ...risks, incomplete ? '预报覆盖不完整' : '']
    .filter(Boolean).join(' · ') || '已获取到访小时预报', source: 'real', rows };
}
