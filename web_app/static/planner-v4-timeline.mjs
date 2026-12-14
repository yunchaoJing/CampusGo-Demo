export function selectedOption(leg) {
  return leg?.route_options?.find(option => option.route_ref
    ? option.route_ref === leg.selection?.selected_route_ref : option.estimate_ref === leg.selection?.estimate_ref);
}

export function formatDuration(seconds) {
  const minutes = Math.ceil(seconds / 60);
  if (minutes < 60) return minutes + ' 分钟';
  const hours = Math.floor(minutes / 60);
  return hours + ' 小时' + (minutes % 60 ? ' ' + minutes % 60 + ' 分钟' : '');
}

export function timelineFor(plan) {
  let elapsed = 0;
  let provisional = false;
  const stops = plan.stops.map((stop, index) => {
    if (!stop.place || elapsed == null) {
      elapsed = null;
      return { arrival: null, departure: null };
    }
    if (index === 0) return { arrival: null, departure: 0 };
    const leg = plan.legs[index - 1];
    const selected = selectedOption(leg);
    const route = selected || leg.route_options[0];
    if (!route) {
      elapsed = null;
      return { arrival: null, departure: null };
    }
    provisional ||= !selected;
    const arrival = elapsed + route.duration_s;
    if (index === plan.stops.length - 1) {
      elapsed = arrival;
      return { arrival, departure: null };
    }
    elapsed = stop.stay_duration_s == null ? null : arrival + stop.stay_duration_s;
    return { arrival, departure: elapsed };
  });
  return { stops, total: elapsed, provisional };
}

export function formatTime(seconds, startAt, travelDate) {
  if (seconds == null) return '待定';
  if (!startAt) return seconds === 0 ? '出发时' : '+' + formatDuration(seconds);
  const midnight = Date.parse(travelDate + 'T00:00:00+08:00');
  const minutes = Math.ceil(((Date.parse(startAt) - midnight) / 1000 + seconds) / 60);
  const clock = minutes % 1440;
  const time = String(Math.floor(clock / 60)).padStart(2, '0') + ':' + String(clock % 60).padStart(2, '0');
  return minutes >= 1440 ? '+' + Math.floor(minutes / 1440) + ' 天 ' + time : time;
}
