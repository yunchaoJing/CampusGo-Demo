import { selectedOption } from './planner-v4-timeline.mjs';

const styles = {
  walking: { color: '#287b5f', dash: [6, 4] },
  bus: { color: '#176ba3', dash: [] },
  subway: { color: '#7941a2', dash: [] },
  cycling: { color: '#935a16', dash: [9, 4] }
};

export function renderPlannerMap(canvas, plan, activeId) {
  const context = canvas.getContext('2d');
  const { width, height } = canvas;
  context.clearRect(0, 0, width, height);
  const markers = new Map();
  for (const stop of plan.stops) {
    const place = stop.place || stop;
    const point = place.point || mapPoint(place.coordinates);
    if (!point) continue;
    const key = point.join(',');
    if (!markers.has(key)) markers.set(key, { point, numbers: [] });
    markers.get(key).numbers.push(stop.sequence);
  }
  const routes = plan.legs.map(leg => ({
    active: (leg.leg_id || leg.id) === activeId,
    segments: (selectedOption(leg)?.segments ?? leg.route?.segments ?? []).flatMap(segment => {
      const geometry = segment.geometry.map(point => Array.isArray(point) ? point : mapPoint(point));
      return geometry.length > 1 && geometry.every(Boolean) ? [{ ...segment, geometry }] : [];
    })
  })).sort((a, b) => Number(a.active) - Number(b.active));
  const active = plan.legs.find(leg => (leg.leg_id || leg.id) === activeId);
  canvas.dataset.activeLeg = active?.leg_id || active?.id || '';
  canvas.dataset.modes = routes.find(route => route.active)?.segments.map(segment => segment.mode).join(' ') || '';
  canvas.dataset.hasGeometry = String(routes.some(route => route.segments.length > 0));
  const locations = [...markers.values()].map(marker => marker.point)
    .concat(routes.flatMap(route => route.segments.flatMap(segment => segment.geometry)));
  if (!locations.length) return;
  const xs = locations.map(point => point[0]);
  const ys = locations.map(point => point[1]);
  const [west, east, south, north] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const scale = Math.min((width - 82) / Math.max(east - west, .002),
    (height - 56) / Math.max(north - south, .002));
  const project = ([x, y]) => [width / 2 + (x - (west + east) / 2) * scale,
    height / 2 - (y - (north + south) / 2) * scale];
  for (const route of routes) {
    for (const segment of route.segments) {
      const style = styles[segment.mode];
      if (!style) continue;
      context.strokeStyle = route.active ? style.color : '#90aaa1';
      context.lineWidth = route.active ? 5 : 3;
      context.setLineDash(style.dash);
      context.beginPath();
      context.moveTo(...project(segment.geometry[0]));
      for (const point of segment.geometry.slice(1)) context.lineTo(...project(point));
      context.stroke();
    }
  }
  context.font = 'bold 13px system-ui';
  context.textBaseline = 'middle';
  context.textAlign = 'center';
  for (const { point, numbers } of markers.values()) {
    const [x, y] = project(point);
    const label = numbers.join(' / ');
    const markerWidth = Math.max(27, context.measureText(label).width + 14);
    context.fillStyle = '#164e3e';
    context.beginPath();
    context.roundRect(x - markerWidth / 2, y - 13, markerWidth, 26, 10);
    context.fill();
    context.fillStyle = '#fff';
    context.fillText(label, x, y);
  }
}

function mapPoint(point) {
  // Route and marker projection use the same provider coordinate system.
  return point?.coordinate_system === 'GCJ-02'
    && Number.isFinite(point.longitude) && Number.isFinite(point.latitude) ? [point.longitude, point.latitude] : null;
}
