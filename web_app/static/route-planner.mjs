import { stationExplorer } from './nearby-search.mjs?v=3.1-pre';
import { setupItineraryMap } from './itinerary-map.mjs?v=3.1-options';
import { createStationWeather } from './station-weather.mjs?v=3.1-agent';
import { candidateGroups, distanceText, matchesDraftRoute, optionRef, routeDetails, routeSelection } from './route-options.mjs';

const modes = { walking: '步行', cycling: '骑行', subway: '地铁', transit: '公共交通', driving: '驾车' };
const pendingModes = { cycling: '骑行路线待接入。', subway: '地铁路线待接入。' };
const legMessages = {
  NO_ROUTE: '没有查到可用路线。', RATE_LIMITED: '查询次数受限，稍后可重试。',
  AMAP_TIMEOUT: '路线查询超时。', MISSING_AMAP_KEY: '路线服务尚未配置。',
  INVALID_PROVIDER_RESPONSE: '上游路线数据不完整。',
  INSUFFICIENT_TRAVEL_TIME: '预估耗时超过已安排的段间时间。'
};

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function duration(seconds) {
  const minutes = Math.ceil(seconds / 60);
  return minutes >= 60 ? Math.floor(minutes / 60) + ' 小时 ' + minutes % 60 + ' 分钟' : minutes + ' 分钟';
}

function routeTotal(routes, count) {
  if (!count) return '单地点计划';
  const known = routes.filter(route => Number.isFinite(route?.duration_s));
  if (!known.length) return '全程预计耗时暂缺';
  const time = duration(known.reduce((total, route) => total + route.duration_s, 0));
  return known.length === count ? '全程交通约 ' + time + '，停留时间另计'
    : '已取得的路段约 ' + time + '，另有 ' + (count - known.length) + ' 段耗时待补';
}

function appendRouteMetrics(card, route) {
  const estimate = route.estimate_only === true;
  const metrics = [distanceText(route.distance_m), '约 ' + duration(route.duration_s)];
  if (estimate) metrics.push('骑行估算 · 无路线轨迹');
  else {
    if (route.cost_cny != null) metrics.push('¥' + route.cost_cny);
    if (Number.isFinite(route.transfer_count)) metrics.push('换乘 ' + route.transfer_count + ' 次');
    if (Number.isFinite(route.walking_distance_m)) metrics.push('步行接驳 ' + distanceText(route.walking_distance_m));
  }
  card.append(element('p', metrics.filter(Boolean).join(' · '), 'route-metrics'));
  const details = routeDetails(route);
  if (details) {
    if (details.combination) card.append(element('p', details.combination, 'route-combination'));
    if (details.connections.length) {
      const list = element('ul', undefined, 'route-connections');
      for (const item of details.connections) list.append(element('li', item));
      card.append(list);
    }
    return;
  }
  const connections = (route.steps || []).flatMap(({ instruction, transit }) => {
    if (!transit) return [];
    const stations = [transit.departure_stop, transit.arrival_stop].filter(Boolean);
    return [[instruction, stations.join(' → ')].filter(Boolean).join(' · ')];
  });
  if (connections.length) card.append(element('p', '主要接驳：' + [...new Set(connections)].join('；'), 'muted'));
}

function legCard(from, to, mode, route, message) {
  const card = element('article', undefined, 'route-leg');
  card.append(element('h4', from + ' → ' + to), element('p', modes[mode] || '交通方式待定', 'muted'));
  if (route) appendRouteMetrics(card, route);
  else card.append(element('p', message, 'route-gap'));
  return card;
}

function renderItinerary(target, itinerary, withWeather = false) {
  const names = new Map(itinerary.stops.map(stop => [stop.id, stop.name]));
  const cards = itinerary.legs.map(leg => legCard(
    names.get(leg.from_stop_id), names.get(leg.to_stop_id),
    leg.transport_mode || leg.requested_mode, leg.route || leg.route_estimate,
    pendingModes[leg.requested_mode] || (leg.route_status === 'pending' ? '此路段的路线待补充。'
      : legMessages[leg.route_error_code] || '暂未取得此路段的路线。')
  ));
  target.replaceChildren(element('p', routeTotal(itinerary.legs.map(leg => leg.route || leg.route_estimate),
    itinerary.legs.length),
    'route-total'));
  if (!withWeather) {
    target.append(...(cards.length ? cards : [element('p', itinerary.stops.map(stop => stop.name).join(' → '))]));
    return [];
  }
  const forecasts = itinerary.stops.map((stop, index) => {
    const section = element('article', undefined, 'preview-stop');
    const label = itinerary.stops.length === 1 ? '目的地' : index === 0 ? '起点' :
      index === itinerary.stops.length - 1 ? '终点' : '途经点 ' + index;
    const forecast = element('div', undefined, 'station-forecast');
    forecast.setAttribute('aria-live', 'polite');
    section.append(element('h3', label + ' · ' + stop.name), forecast);
    if (stop.address) section.insertBefore(element('p', stop.address, 'muted'), forecast);
    target.append(section);
    if (cards[index]) target.append(cards[index]);
    return { stop, forecast };
  });
  if (itinerary.alerts?.length) {
    const notes = element('section', undefined, 'preview-notes');
    notes.append(element('h3', '行程注意事项'));
    const list = element('ul');
    for (const alert of itinerary.alerts) {
      const leg = itinerary.legs.find(leg => leg.id === alert.leg_id);
      const description = leg ? names.get(leg.from_stop_id) + ' → ' + names.get(leg.to_stop_id)
        + '：' + alert.description : alert.description;
      list.append(element('li', description));
    }
    notes.append(list);
    target.append(notes);
  }
  return forecasts;
}

function point(place) {
  const { latitude, longitude, coordinate_system } = place;
  return { latitude, longitude, coordinate_system };
}

function lookupMessage(error) {
  const wait = error.details?.retry_after_seconds;
  if (error.code === 'RATE_LIMITED' && Number.isFinite(wait) && wait > 0) {
    return '查询次数受限，请约 ' + wait + ' 秒后重试。';
  }
  return legMessages[error.code] || error.message;
}

function nearEndpoint(marker, place) {
  return marker && place && Number.isFinite(marker.latitude) && Number.isFinite(marker.longitude)
    && marker.coordinate_system === place.coordinate_system
    && Math.hypot(marker.latitude - place.latitude, marker.longitude - place.longitude) < .003;
}

export function setupRoutePlanner({ api, openAuth, onDestination, onLegacySaved, onPlaceChange }) {
  const $ = id => document.getElementById(id);
  const rows = [];
  const status = $('routeStatus');
  const results = $('routeResults');
  const find = $('findRoutes');
  const preview = $('previewRoutes');
  const confirm = $('confirmRoutes');
  const confirmStatus = $('confirmStatus');
  const map = setupItineraryMap();
  const weather = createStationWeather(api);
  const legs = new Map();
  const groups = new Map();
  const selections = new Map();
  const stale = new Set();
  let account = null;
  let proposal = null;
  let previewKey = null;
  let version = 0;
  let savedVersion = 0;
  let cursor = null;
  let busy = false;
  let queried = false;
  let weatherVersion = 0;

  function clearPreview() {
    proposal = null;
    previewKey = null;
    $('routePreview').hidden = true;
    $('routePreviewResults').replaceChildren();
    confirmStatus.textContent = '';
  }

  function edges() {
    return rows.slice(0, -1).map((row, index) => {
      const from = row.place;
      const to = rows[index + 1].place;
      const mode = row.mode.value;
      const key = from && to ? JSON.stringify([point(from), point(to), mode]) : null;
      const group = [...groups.values()].find(item => from?.confirmation_ref === item.from_confirmation_ref
        && to?.confirmation_ref === item.to_confirmation_ref);
      return { from, to, mode, key, group };
    });
  }

  function selected(group) {
    return group?.route_options.find(option => optionRef(option) && optionRef(option) === selections.get(group.leg_id));
  }

  function candidateCard(edge) {
    const { from, to, group } = edge;
    const card = element('section', undefined, 'route-leg route-candidates');
    card.dataset.leg = group.leg_id;
    card.append(element('h4', from.name + ' → ' + to.name));
    if (stale.has(group.leg_id)) {
      card.append(element('p', '路线引用已失效，请在出行助手重新获取路线。', 'route-gap'));
      return card;
    }
    if (!group.route_options.length) {
      card.append(element('p', group.error?.message || '暂未找到路线候选。', 'route-gap'));
      return card;
    }
    const list = element('div', undefined, 'route-option-list');
    for (const [index, option] of group.route_options.entries()) {
      const ref = optionRef(option);
      const chosen = Boolean(ref && selected(group) === option);
      const recommended = Boolean(ref && ref === (option.estimate_only === true
        ? group.recommended_estimate_ref : group.recommended_route_ref));
      const item = element('article', undefined, 'route-option');
      item.classList.toggle('recommended', recommended);
      item.classList.toggle('selected', chosen);
      const name = option.estimate_only === true ? '骑行估算'
        : (modes[option.requested_mode] || '路线') + '方案 ' + (index + 1);
      item.append(element('h5', name));
      if (recommended) {
        item.append(element('p', 'Agent 推荐', 'route-recommendation'));
        if (group.recommendation_reason) item.append(element('p', group.recommendation_reason, 'muted'));
      }
      appendRouteMetrics(item, option);
      const button = element('button', chosen ? '已选方案' : '选择方案', 'outline');
      button.type = 'button';
      button.setAttribute('aria-label', '选择' + name);
      button.setAttribute('aria-pressed', String(chosen));
      button.disabled = !ref;
      button.onclick = () => {
        if (busy || chosen || groups.get(group.leg_id) !== group || !edges().some(item => item.group === group)) return;
        selections.set(group.leg_id, ref);
        rows.find(row => row.place === from).mode.value = group.requested_mode;
        invalidate();
        status.textContent = '已更新 ' + from.name + ' → ' + to.name + ' 的路线。';
        const updated = [...results.querySelectorAll('.route-candidates')]
          .find(node => node.dataset.leg === group.leg_id);
        updated?.querySelector('button[aria-pressed="true"]')?.focus();
      };
      item.append(button);
      list.append(item);
    }
    card.append(list);
    return card;
  }

  function renderRoutes() {
    const segments = edges();
    const cards = segments.flatMap(edge => {
      if (edge.group) return [candidateCard(edge)];
      const leg = legs.get(edge.key);
      return leg ? [legCard(edge.from.name, edge.to.name, edge.mode, leg.route, leg.message)] : [];
    });
    const routes = segments.map(({ key, group }) => group ? selected(group) : legs.get(key)?.route);
    results.replaceChildren();
    if (cards.length) results.append(element('p', routeTotal(routes, segments.length), 'route-total'), ...cards);
    map(rows.map(row => row.place), routes.map(route => route?.estimate_only === true ? null : route));
  }

  function invalidate(refresh = false) {
    version++;
    find.disabled = preview.disabled = false;
    status.textContent = '';
    clearPreview();
    const currentEdges = edges();
    const current = new Set(currentEdges.map(segment => segment.key));
    for (const key of legs.keys()) if (!current.has(key)) legs.delete(key);
    for (const id of groups.keys()) {
      if (!currentEdges.some(edge => edge.group?.leg_id === id)) clearGroup(id);
    }
    renderRoutes();
    if (refresh && rows.every(row => row.place) && !busy) void queryRoutes(false);
  }

  function clearGroup(id) {
    groups.delete(id);
    selections.delete(id);
    stale.delete(id);
  }

  function clearAgentReferences() {
    for (const row of rows) {
      if (!row.place?.confirmation_ref) continue;
      const { confirmation_ref, ...place } = row.place;
      row.place = place;
    }
    invalidate();
  }

  function labelStops() {
    rows.forEach((row, index) => {
      const first = index === 0;
      const last = index === rows.length - 1;
      const name = first ? '起点' : last ? '终点' : '途经点 ' + index;
      row.label.textContent = name;
      row.input.setAttribute('aria-label', name + '名称');
      row.search.setAttribute('aria-label', '搜索' + name);
      row.mode.setAttribute('aria-label', name + '出发的交通方式');
      row.mode.parentElement.hidden = last;
      row.remove.hidden = first || last;
      row.remove.setAttribute('aria-label', '移除' + name);
    });
    $('addRouteStop').disabled = rows.length >= 20;
  }

  function addStop(index = rows.length, destination = false) {
    const root = $('routeStopTemplate').content.firstElementChild.cloneNode(true);
    const part = key => root.querySelector('[data-' + key + ']');
    const row = {
      root, label: part('stop-label'), input: part('keyword'), search: part('search'),
      mode: part('mode'), remove: part('remove'), status: part('stop-status'),
      forecast: part('stop-weather'),
      options: part('options'), destination, choose: part('choose-destination'), place: null, searchVersion: 0
    };
    row.forecast.setAttribute('aria-live', 'polite');
    $('routeStops').insertBefore(root, rows[index]?.root || null);
    rows.splice(index, 0, row);
    part('stop-picker').hidden = row.search.hidden = destination;
    row.choose.hidden = !destination;
    row.setNearby = stationExplorer({
      api, container: root, destination,
      addStop: place => addFromNearby(row, place),
      setDestination: place => {
        if (isDuplicate(place)) return false;
        onDestination(place);
        return true;
      }
    });
    labelStops();
    row.input.oninput = () => {
      row.searchVersion++;
      row.place = null;
      notifyPlace(row);
      row.setNearby(null);
      weather.reset(row.forecast, null);
      updateWeatherButton();
      row.search.disabled = false;
      row.options.replaceChildren();
      row.status.textContent = '';
      invalidate();
    };
    row.input.onkeydown = event => {
      if (event.key === 'Enter' && !event.isComposing) {
        event.preventDefault();
        if (!row.search.disabled) row.search.click();
      }
    };
    row.mode.onchange = () => {
      const group = edges().find(edge => edge.from && edge.from === row.place)?.group;
      if (group) clearGroup(group.leg_id);
      invalidate(queried);
    };
    row.remove.onclick = () => {
      rows.splice(rows.indexOf(row), 1);
      root.remove();
      labelStops();
      updateWeatherButton();
      invalidate(queried);
      $('addRouteStop').focus();
    };
    row.search.onclick = () => findPlace(row);
    return row;
  }

  function setPlace(row, place, refresh = queried) {
    row.place = place;
    notifyPlace(row);
    row.input.value = place?.name || '';
    row.status.textContent = place ? ['已选 ' + place.name, place.address].filter(Boolean).join(' · ') : '';
    row.choose.hidden = !row.destination || Boolean(place);
    row.options.replaceChildren();
    row.setNearby(place);
    weather.reset(row.forecast, place);
    updateWeatherButton();
    invalidate(refresh);
  }

  function notifyPlace(row) {
    const role = row.destination ? 'destination' : row === rows[0] ? 'origin' : null;
    if (role) onPlaceChange?.(role, row.place);
  }

  function isDuplicate(place) {
    const key = JSON.stringify([place.name, point(place)]);
    if (!rows.some(row => row.place && JSON.stringify([row.place.name, point(row.place)]) === key)) return false;
    status.textContent = '该地点已在行程中。';
    return true;
  }

  function addFromNearby(row, place, deferRoutes = false) {
    if (isDuplicate(place)) return false;
    if (rows.length >= 20) {
      status.textContent = '每份行程最多可包含 20 个站点。';
      return false;
    }
    const index = Math.min(rows.indexOf(row) + 1, rows.length - 1);
    const stop = addStop(index);
    if (!deferRoutes) queried = true;
    setPlace(stop, place, !deferRoutes);
    stop.input.focus();
    return true;
  }

  async function findPlace(row) {
    const keyword = row.input.value.trim();
    if (!keyword) {
      row.status.textContent = '请输入地点名称。';
      row.input.focus();
      return;
    }
    const active = ++row.searchVersion;
    row.place = null;
    notifyPlace(row);
    row.setNearby(null);
    weather.reset(row.forecast, null);
    updateWeatherButton();
    invalidate();
    row.options.replaceChildren();
    row.search.disabled = true;
    row.status.textContent = '正在查找地点…';
    try {
      const { data } = await api.searchLocation({ keyword, city: '深圳' });
      if (active !== row.searchVersion || !row.root.isConnected) return;
      const places = [...data.exact_match, ...data.fuzzy_match];
      row.status.textContent = places.length ? '请选择一个候选地点。' : '没有找到候选地点。';
      for (const place of places) {
        const button = element('button', undefined, 'candidate');
        button.type = 'button';
        button.append(element('strong', place.name));
        if (place.address) button.append(element('span', place.address));
        button.onclick = () => {
          setPlace(row, place);
          row.input.focus();
        };
        row.options.append(button);
      }
    } catch (error) {
      if (active === row.searchVersion) row.status.textContent = lookupMessage(error);
    } finally {
      if (active === row.searchVersion) row.search.disabled = false;
    }
  }

  function chosenStops(allowSingle = false) {
    if (allowSingle && rows.length === 2 && !rows[0].place && !rows[0].input.value.trim() && rows[1].place) {
      const place = rows[1].place;
      return [{ id: 'destination', name: place.name, address: place.address || null, coordinates: point(place) }];
    }
    const missing = rows.find(row => !row.place);
    if (missing) {
      status.textContent = '请在每一站的候选地点中确认一个地点。';
      (missing.destination ? missing.choose : missing.input).focus();
      return null;
    }
    return rows.map((row, index) => ({
      name: row.place.name, address: row.place.address || null, coordinates: point(row.place),
      outbound_mode: index < rows.length - 1 ? row.mode.value : null
    }));
  }

  function setBusy(value) {
    busy = value;
    $('routeFields').disabled = value;
    confirm.disabled = value;
  }

  addStop();
  const end = addStop(rows.length, true);
  const date = $('date');
  function updateWeatherButton() {
    weatherVersion++;
    $('weatherStatus').textContent = '';
    $('weather').disabled = !rows.some(row => row.place);
  }
  function weatherHours() {
    const hours = { date: date.value, start_hour: Number($('start').value), end_hour: Number($('end').value) };
    if (!hours.date || hours.end_hour < hours.start_hour) {
      $('weatherStatus').textContent = '请选择日期，结束时间不能早于开始时间。';
      return null;
    }
    return hours;
  }
  function updateSchedule() {
    $('routeDateLabel').textContent = date.value ? '出行日期 · ' + date.value : '请选择出行日期';
    for (const row of rows) weather.reset(row.forecast, row.place);
    updateWeatherButton();
    invalidate();
  }
  updateSchedule();
  $('weatherForm').addEventListener('change', updateSchedule);
  $('weatherForm').addEventListener('submit', async event => {
    event.preventDefault();
    const hours = weatherHours();
    const selected = rows.filter(row => row.place);
    if (!hours || !selected.length) return;
    const active = ++weatherVersion;
    $('weather').disabled = true;
    $('weatherStatus').textContent = '正在查询各站天气…';
    await Promise.all(selected.map(row => weather.load(row.forecast, row.place, hours)));
    if (active !== weatherVersion) return;
    $('weather').disabled = false;
    $('weatherStatus').textContent = '请在各站下方查看天气结果。';
  });
  $('addRouteStop').onclick = () => {
    if (rows.length >= 20) return;
    const row = addStop(rows.length - 1);
    invalidate();
    row.input.focus();
  };
  async function queryRoutes(retry) {
    const active = ++version;
    const segments = edges();
    queried = true;
    find.disabled = true;
    preview.disabled = true;
    for (const [index, { from, to, mode, key, group }] of segments.entries()) {
      if (group || !key || (legs.has(key) && (!retry || legs.get(key).route))) continue;
      if (pendingModes[mode]) {
        legs.set(key, { message: pendingModes[mode] });
        continue;
      }
      status.textContent = '正在查询第 ' + (index + 1) + ' 段，共 ' + segments.length + ' 段…';
      let route, message;
      try {
        const reply = await api.getRoute({ origin: point(from), destination: point(to), mode });
        if (reply.meta.source !== 'real') throw new Error('当前路线为演示数据。');
        route = reply.data.routes[0];
      } catch (error) {
        message = lookupMessage(error);
      }
      if (active !== version) return;
      legs.set(key, { route, message });
      renderRoutes();
    }
    renderRoutes();
    find.disabled = preview.disabled = false;
    const missing = segments.some(segment => segment.group ? !selected(segment.group) : !legs.get(segment.key)?.route);
    status.textContent = missing ? '已查询所有路段，部分路线暂不可用。' : '路线查询完成。';
  }

  $('routeForm').onsubmit = event => {
    event.preventDefault();
    if (!busy && !find.disabled && chosenStops()) void queryRoutes(true);
  };

  preview.onclick = async () => {
    if (busy) return;
    const stops = chosenStops(true);
    const hours = weatherHours();
    if (!stops || !hours) return;
    if (!account) {
      status.textContent = '请先登录，再预览并保存行程。';
      openAuth();
      return;
    }
    const owner = account;
    if (proposal) {
      $('routePreviewTitle').focus();
      return;
    }
    const candidateEdges = edges().filter(edge => edge.group);
    if (candidateEdges.some(({ group }) => stale.has(group.leg_id) || !selected(group))) {
      status.textContent = '请先为有候选的路段选择方案。路线失效或暂无候选时，请在出行助手重新获取。';
      return;
    }
    const selectedOptions = candidateEdges.map(({ group }) => ({ group, option: selected(group) }));
    const single = stops.length === 1;
    const title = [...(single ? stops[0].name : stops[0].name + ' → ' + stops.at(-1).name)].slice(0, 100).join('');
    const active = version;
    setBusy(true);
    status.textContent = '正在生成行程草案…';
    try {
      let data;
      if (single) {
        const [stop] = stops;
        data = {
          candidate: { stops, legs: [], alerts: [] },
          legacy: {
            title, destination_name: stop.name, destination_lat: stop.coordinates.latitude,
            destination_lon: stop.coordinates.longitude,
            plan: { ...hours, coordinate_system: stop.coordinates.coordinate_system }
          }
        };
      } else {
        previewKey ||= crypto.randomUUID();
        const body = { title, travel_date: hours.date, stops };
        if (selectedOptions.length) body.route_selections = selectedOptions.map(({ group, option }) =>
          routeSelection(group, option));
        ({ data } = await api.previewTrip(body, previewKey));
      }
      if (owner !== account || active !== version) return;
      if (selectedOptions.some(({ group, option }) =>
        !matchesDraftRoute(data.candidate.legs.find(leg => leg.id === group.leg_id), option))) {
        clearPreview();
        status.textContent = '草案未保留已选路线，无法确认保存。请重新获取路线，或检查路线保存服务是否已接入。';
        return;
      }
      proposal = data;
      $('routePreviewNote').textContent = hours.date + ' · 等待确认';
      const forecasts = renderItinerary($('routePreviewResults'), data.candidate, true);
      map(data.candidate.stops.map(stop => stop.coordinates && { ...stop.coordinates, name: stop.name }),
        data.candidate.legs.map(leg => leg.route));
      $('routePreview').hidden = false;
      status.textContent = '请在页面下方核对完整行程。';
      confirmStatus.textContent = '正在补充各站天气…';
      $('routePreviewTitle').focus();
      await Promise.all(forecasts.map(({ stop, forecast }) => weather.load(forecast, stop, hours)));
      if (owner === account && active === version) {
        confirmStatus.textContent = '核对站点、交通和天气后，可确认保存。';
      }
    } catch (error) {
      if (owner === account && active === version) {
        if (selectedOptions.length && ['ROUTE_REFERENCE_EXPIRED', 'INVALID_ROUTE_REFERENCE',
          'ROUTE_SELECTION_MISMATCH'].includes(error.code)) {
          const affected = selectedOptions.some(({ group }) => group.leg_id === error.details?.leg_id)
            ? error.details.leg_id : null;
          for (const { group } of selectedOptions) {
            if (!affected || affected === group.leg_id) {
              stale.add(group.leg_id);
              selections.delete(group.leg_id);
            }
          }
          invalidate();
          status.textContent = '路线引用已失效，请在出行助手重新获取路线后再预览。';
        } else status.textContent = error.message;
      }
    } finally {
      setBusy(false);
    }
  };

  confirm.onclick = async () => {
    if (!proposal || busy) return;
    const owner = account;
    const saving = proposal;
    setBusy(true);
    confirmStatus.textContent = '正在确认并保存…';
    const saved = () => {
      if (proposal === saving) clearPreview();
      status.textContent = '';
      $('routeSavedFeedback').textContent = '行程已保存，可在「我的计划」查看。';
      $('routeSavedFeedback').focus();
    };
    try {
      if (saving.legacy) await api.savePlan(saving.legacy);
      else await api.confirmTrip(saving.id, {
        preview_token: saving.preview_token, expected_base_revision_no: saving.base_revision_no
      }, crypto.randomUUID());
      if (owner !== account) return;
      saved();
      if (saving.legacy) await onLegacySaved();
      else await loadSaved();
    } catch (error) {
      if (owner !== account) return;
      if (error.code === 'PROPOSAL_ALREADY_APPLIED') {
        saved();
        await loadSaved();
      } else {
        if (error.code === 'PROPOSAL_EXPIRED') {
          clearPreview();
          status.textContent = error.message;
        } else if (proposal === saving) confirmStatus.textContent = error.message;
      }
    } finally {
      setBusy(false);
    }
  };

  function savedCard(trip) {
    const details = element('details', undefined, 'route-leg');
    details.append(element('summary', [trip.title, trip.travel_date].filter(Boolean).join(' · ')));
    const body = element('div');
    details.append(body);
    let loading = false;
    let loaded = false;
    details.ontoggle = async () => {
      if (!details.open || loaded || loading) return;
      loading = true;
      body.textContent = '正在读取路段…';
      try {
        const { data } = await api.getTrip(trip.id);
        renderItinerary(body, data);
        if (data.legs.length) {
          const show = element('button', '在地图查看此行程', 'outline');
          show.type = 'button';
          show.onclick = () => {
            map(data.stops.map(stop => stop.coordinates && { ...stop.coordinates, name: stop.name }),
              data.legs.map(leg => leg.route));
            $('tripMapCanvas').closest('section').scrollIntoView();
          };
          body.append(show);
        }
        loaded = true;
      } catch (error) {
        body.textContent = error.message;
      } finally {
        loading = false;
      }
    };
    return details;
  }

  async function loadSaved(more = false) {
    const active = ++savedVersion;
    const list = $('savedTripList');
    const feedback = $('savedTripsStatus');
    const moreButton = $('moreTrips');
    if (!more) {
      list.replaceChildren();
      cursor = null;
    }
    moreButton.hidden = !more;
    moreButton.disabled = true;
    if (!account) return;
    feedback.textContent = '正在读取多地点行程…';
    try {
      const { data } = await api.listTrips(cursor);
      if (active !== savedVersion) return;
      list.append(...data.items.map(savedCard));
      cursor = data.next_cursor;
      feedback.textContent = list.children.length ? '' : '还没有保存多地点行程。';
    } catch (error) {
      if (active === savedVersion) feedback.textContent = error.message;
    } finally {
      if (active === savedVersion) {
        moreButton.hidden = !cursor;
        moreButton.disabled = false;
      }
    }
  }

  $('moreTrips').onclick = () => loadSaved(true);
  window.addEventListener('campusgo:trip-saved', () => void loadSaved());
  return {
    setOrigin(place) {
      const origin = rows[0];
      origin.searchVersion++;
      origin.search.disabled = false;
      setPlace(origin, place);
    },
    setDestination(place) {
      setPlace(end, place);
    },
    addSuggestedStop(place) {
      return !busy && addFromNearby(end, place, Boolean(place.confirmation_ref));
    },
    clearAgentReferences,
    confirmedStops() {
      return rows.length > 2 && rows.every(row => row.place?.confirmation_ref)
        ? rows.map(row => ({ source: 'real', data: row.place })) : null;
    },
    applyAgentEvidence(result, confirmed) {
      const outcome = { weather: false, route: false };
      if (busy) return outcome;
      const hours = date.value && Number($('end').value) >= Number($('start').value) ? weatherHours() : null;
      if (hours && result.weather) {
        for (const row of rows) {
          if (row.place && weather.accept(row.forecast, row.place, hours, result.weather)) outcome.weather = true;
        }
      }
      const candidates = candidateGroups(result);
      if (candidates !== null) {
        const current = edges();
        for (const group of candidates) {
          const edge = current.find(({ from, to }) => from?.confirmation_ref === group.from_confirmation_ref
            && to?.confirmation_ref === group.to_confirmation_ref);
          if (!edge) continue;
          if (edge.group?.leg_id !== group.leg_id && edge.group) clearGroup(edge.group.leg_id);
          if (groups.get(group.leg_id)?.route_search_id !== group.route_search_id) {
            selections.delete(group.leg_id);
            stale.delete(group.leg_id);
          }
          groups.set(group.leg_id, group);
          outcome.route = true;
        }
        if (outcome.route) invalidate();
        return outcome;
      }
      if (proposal || result.route?.source !== 'real' || !confirmed.origin || !confirmed.destination) return outcome;
      const route = result.route.data?.routes?.[0];
      const geometry = route?.geometry;
      if (!geometry?.length || geometry.length < 2) return outcome;
      const edge = edges().find(item => item.key && item.mode === result.route.data.mode
        && item.from.confirmation_ref === confirmed.origin.data.confirmation_ref
        && item.to.confirmation_ref === confirmed.destination.data.confirmation_ref
        && nearEndpoint(geometry[0], item.from) && nearEndpoint(geometry.at(-1), item.to));
      if (edge) {
        legs.set(edge.key, { route });
        renderRoutes();
        outcome.route = true;
      }
      return outcome;
    },
    setAccount(name) {
      if (name === account) return;
      account = name;
      groups.clear();
      selections.clear();
      stale.clear();
      clearAgentReferences();
      status.textContent = '';
      $('routeSavedFeedback').textContent = '';
      $('savedTrips').hidden = !account;
      void loadSaved();
    }
  };
}
