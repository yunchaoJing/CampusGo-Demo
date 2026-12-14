const labels = {
  walking: '步行', transit: '公共交通', bus: '公交', subway: '地铁', cycling: '骑行', driving: '驾车'
};

export const optionRef = option => option.estimate_only === true ? option.estimate_ref : option.route_ref;

export function routeSelection(group, option) {
  return {
    leg_id: group.leg_id,
    route_search_id: group.route_search_id,
    from_confirmation_ref: group.from_confirmation_ref,
    to_confirmation_ref: group.to_confirmation_ref,
    [option.estimate_only === true ? 'estimate_ref' : 'selected_route_ref']: optionRef(option)
  };
}

export function distanceText(meters) {
  if (!Number.isFinite(meters)) return '';
  return meters < 1000 ? Math.round(meters) + ' 米'
    : (meters / 1000).toLocaleString('zh-CN', { maximumFractionDigits: 1 }) + ' 公里';
}

export function routeDetails(route) {
  if (!route?.segments?.length) return null;
  const modes = [];
  const connections = [];
  for (const segment of route.segments) {
    const transit = segment.transit;
    const name = transit?.line_name || labels[segment.mode];
    if (name && modes.at(-1) !== name) modes.push(name);
    if (transit) {
      const stops = [transit.departure_stop && '上车 ' + transit.departure_stop,
        transit.arrival_stop && '下车 ' + transit.arrival_stop].filter(Boolean).join(' → ');
      const description = [name, stops, transit.transfer_info?.instruction].filter(Boolean).join(' · ');
      if (description && !connections.includes(description)) connections.push(description);
    }
  }
  return { combination: modes.join(' → '), connections };
}

export function candidateGroups(result) {
  if (!Array.isArray(result.leg_routes)) return null;
  return result.leg_routes.filter(group => group?.leg_id && group.route_search_id
    && group.from_confirmation_ref && group.to_confirmation_ref).map(group => ({
    ...group,
    route_options: Array.isArray(group.route_options) ? group.route_options.filter(Boolean).slice(0, 3) : []
  }));
}

export function matchesDraftRoute(leg, option) {
  const estimate = option.estimate_only === true;
  const snapshot = estimate ? leg?.route_estimate : leg?.route;
  if (!snapshot || (estimate && leg.route) || (!estimate && leg.route_estimate)) return false;
  function normalize(value) {
    if (Array.isArray(value)) return value.map(normalize);
    if (value && typeof value === 'object') {
      return Object.fromEntries(Object.keys(value).sort().filter(key =>
        !['route_ref', 'estimate_ref'].includes(key) && value[key] != null
      ).map(key => [key, normalize(value[key])]));
    }
    return value;
  }
  return leg.requested_mode === option.requested_mode && leg.transport_mode === option.requested_mode
    && leg.route_status === 'available'
    && JSON.stringify(normalize(snapshot)) === JSON.stringify(normalize(option));
}
