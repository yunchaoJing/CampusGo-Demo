function position(point) {
  if (!point || point.coordinate_system !== 'GCJ-02') return null;
  const { longitude, latitude } = point;
  return Number.isFinite(longitude) && Math.abs(longitude) <= 180
    && Number.isFinite(latitude) && Math.abs(latitude) <= 90 ? [longitude, latitude] : null;
}

const lineStyles = {
  walking: { color: '#167659', dashed: true },
  bus: { color: '#1468ac', dashed: false },
  subway: { color: '#76399a', dashed: false },
  cycling: { color: '#a34b10', dashed: true },
  route: { color: '#167659', dashed: false }
};

function routeLines(route) {
  const line = (geometry, mode) => {
    const path = Array.isArray(geometry) ? geometry.map(position) : [];
    return path.length >= 2 && path.every(Boolean) ? [{ path, mode }] : [];
  };
  const segments = route?.segments?.flatMap(segment => line(segment.geometry, segment.mode)) || [];
  return segments.length && segments.length === route.segments.length ? segments
    : line(route?.geometry, 'route');
}

function drawOverview(canvas, markers, lines) {
  const context = canvas.getContext('2d');
  if (!context) return;
  const { width, height } = canvas;
  context.clearRect(0, 0, width, height);
  if (!markers.length && !lines.length) return;
  const coords = [...markers.map(marker => marker.point), ...lines.flatMap(line => line.path)];
  const bounds = coords.reduce(([west, east, south, north], [x, y]) =>
    [Math.min(west, x), Math.max(east, x), Math.min(south, y), Math.max(north, y)],
  [Infinity, -Infinity, Infinity, -Infinity]);
  const [west, east, south, north] = bounds;
  const longitudeScale = Math.max(.01, Math.cos((north + south) * Math.PI / 360));
  const scale = Math.min((width - 72) / Math.max((east - west) * longitudeScale, .001),
    (height - 72) / Math.max(north - south, .001));
  const project = ([x, y]) => [width / 2 + (x - (west + east) / 2) * scale * longitudeScale,
    height / 2 - (y - (south + north) / 2) * scale];
  context.lineWidth = 5;
  context.lineJoin = 'round';
  for (const { path, mode } of lines) {
    const style = lineStyles[mode] || lineStyles.route;
    context.strokeStyle = style.color;
    context.setLineDash(style.dashed ? [8, 6] : []);
    context.beginPath();
    context.moveTo(...project(path[0]));
    for (const point of path.slice(1)) context.lineTo(...project(point));
    context.stroke();
  }
  context.font = 'bold 16px system-ui';
  context.textAlign = 'center';
  context.textBaseline = 'middle';
  for (const marker of markers) {
    const [x, y] = project(marker.point);
    context.fillStyle = '#143e34';
    context.beginPath();
    context.arc(x, y, 13, 0, 2 * Math.PI);
    context.fill();
    context.fillStyle = '#fff';
    context.fillText(marker.order, x, y);
  }
}

function loadAmap(key) {
  return new Promise((resolve, reject) => {
    window._AMapSecurityConfig = { serviceHost: location.origin + '/_AMapService' };
    const script = document.createElement('script');
    const timeout = setTimeout(() => reject(new Error('Map SDK timed out')), 8000);
    script.src = 'https://webapi.amap.com/maps?v=2.0&key=' + encodeURIComponent(key);
    script.onload = () => {
      clearTimeout(timeout);
      if (window.AMap?.Map) resolve(window.AMap);
      else reject(new Error('Map SDK unavailable'));
    };
    script.onerror = () => {
      clearTimeout(timeout);
      reject(new Error('Map SDK failed to load'));
    };
    document.head.append(script);
  });
}

export function setupItineraryMap() {
  const canvas = document.getElementById('tripMapCanvas');
  const status = document.getElementById('tripMapStatus');
  const list = document.getElementById('tripMapStops');
  const surface = document.getElementById('amapView');
  let markers = [];
  let lines = [];
  let mappedLegs = 0;
  let expectedLegs = 0;
  let map;
  let sdk;
  let initializing = false;

  function render() {
    canvas.dataset.stops = markers.length;
    canvas.dataset.segments = lines.length;
    canvas.dataset.modes = lines.map(line => line.mode).join(' ');
    const coverage = markers.length ? '已标记 ' + markers.length + ' 站，显示 ' + mappedLegs + '/'
      + expectedLegs + ' 段已取得的路线。' : '确认地点后将显示站点和路线。';
    if (map) {
      const overlays = markers.map(marker => new sdk.Marker({ position: marker.point, title: String(marker.order) }));
      overlays.push(...lines.map(({ path, mode }) => {
        const style = lineStyles[mode] || lineStyles.route;
        return new sdk.Polyline({ path, strokeColor: style.color, strokeWeight: 5,
          strokeStyle: style.dashed ? 'dashed' : 'solid' });
      }));
      map.clearMap();
      if (overlays.length) {
        map.add(overlays);
        map.setFitView(overlays);
      }
      status.textContent = coverage;
    } else {
      drawOverview(canvas, markers, lines);
      status.textContent = '坐标概览（无街道底图）。' + coverage;
    }
  }

  async function initBasemap() {
    initializing = true;
    let timer;
    try {
      const response = await fetch('/api/map/config');
      if (!response.ok) return;
      const { key } = await response.json();
      if (!key) return;
      sdk = await loadAmap(key);
      surface.hidden = false;
      const candidate = new sdk.Map(surface, { viewMode: '2D', zoom: 13 });
      await new Promise((resolve, reject) => {
        candidate.on('complete', resolve);
        timer = setTimeout(() => {
          candidate.destroy();
          reject(new Error('Map failed to initialize'));
        }, 8000);
      });
      map = candidate;
      render();
      canvas.hidden = true;
    } catch {
      surface.hidden = true;
      map = null;
      render();
    } finally {
      clearTimeout(timer);
    }
  }

  return (stops, routes) => {
    markers = stops.flatMap((stop, index) => {
      const point = position(stop);
      return point ? [{ point, name: stop.name, order: index + 1 }] : [];
    });
    expectedLegs = Math.max(0, stops.length - 1);
    const byLeg = routes.map(routeLines);
    lines = byLeg.flat();
    mappedLegs = byLeg.filter(parts => parts.length).length;
    list.replaceChildren(...markers.map(marker => {
      const item = document.createElement('li');
      item.value = marker.order;
      item.textContent = marker.name;
      return item;
    }));
    render();
    if (markers.length && !initializing) void initBasemap();
  };
}
