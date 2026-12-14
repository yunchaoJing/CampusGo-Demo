import { selectedOption } from './planner-v4-timeline.mjs';

const instant = value => value ? Date.parse(value) : null;
const endpoints = leg => [leg.leg_id, leg.from_stop_id, leg.to_stop_id];
const stopFacts = stop => [
  stop.stop_id, stop.role, stop.activity_type, stop.stay_duration_s,
  instant(stop.arrival_at), instant(stop.departure_at)
];

export function planningFacts(plan) {
  return JSON.stringify([
    plan.title, plan.travel_date, instant(plan.start_at), instant(plan.time_window?.end_at),
    plan.stops.map(stop => [...stopFacts(stop), stop.confirmation_ref, stop.notes]),
    plan.legs.map(leg => [...endpoints(leg), leg.selection])
  ]);
}

function comparableRoute(option) {
  if (!option) return null;
  const { route_ref, estimate_ref, label, connection, transfers, walking, ...facts } = option;
  return facts;
}

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (!value || typeof value !== 'object') return value;
  return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]));
}

const equivalent = (first, second) => JSON.stringify(canonical(first)) === JSON.stringify(canonical(second));

export function verifyDraft(plan, snapshot) {
  const valid = plan.title === snapshot.title && plan.travel_date === snapshot.travel_date
    && instant(plan.start_at) === instant(snapshot.start_at)
    && instant(plan.time_window?.end_at) === instant(snapshot.end_at)
    && equivalent(plan.stops.map(stopFacts), snapshot.stops.map(stopFacts))
    && plan.stops.every((stop, index) => stop.place?.name === snapshot.stops[index].name
      && equivalent(stop.place?.coordinates, snapshot.stops[index].coordinates))
    && equivalent(plan.legs.map(endpoints), snapshot.legs.map(endpoints))
    && plan.legs.every((leg, index) => {
      const saved = snapshot.legs[index];
      const selected = selectedOption(leg);
      return selected && saved.transport_mode === selected.requested_mode
        && equivalent(comparableRoute(selected), saved.route || saved.route_estimate);
    })
    && equivalent(plan.travel_advice ?? null, snapshot.travel_advice ?? null);
  if (!valid) throw new Error('服务端预览与当前确认内容不一致。原行程已保留，请重新生成预览。');
}
