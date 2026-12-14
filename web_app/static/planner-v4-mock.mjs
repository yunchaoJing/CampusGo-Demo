const places = [
  ['深圳大学粤海校区', '南山区 · 南海大道', '深大 校园 深圳大学', [113.937, 22.534]],
  ['梧桐山', '罗湖区 · 梧桐山风景区', '登山 徒步 景点', [114.222, 22.583]],
  ['梧桐山脚餐厅', '罗湖区 · 梧桐山村', '梧桐山附近 餐饮 午餐 餐厅 吃饭', [114.197, 22.607]],
  ['深圳北站', '龙华区 · 民治街道', '高铁 地铁 火车', [114.028, 22.612]],
  ['深圳湾公园', '南山区 · 滨海大道', '公园 景点 散步', [113.987, 22.518]],
  ['校园咖啡馆', '南山区 · 粤海校区', '咖啡 饮品 休息', [113.940, 22.537]],
  ['梧桐山村家常菜', '罗湖区 · 梧桐山村', '梧桐山附近 餐饮 午餐 餐厅 吃饭', [114.202, 22.601]]
].map(([name, address, keywords, point], index) => ({
  name, address, keywords, point, confirmation_ref: String(index + 1).repeat(32)
}));

function stop(fields) {
  return {
    stop_id: crypto.randomUUID(), role: 'waypoint', place: null, place_query: null,
    confirmation_ref: null, activity_type: null, stay_duration_s: null, ...fields
  };
}

function confirmed(place) {
  const weather_preview = place === places[0] ? '多云 · 22°C' : place === places[1] ? '山顶有风 · 19°C' : null;
  return {
    place: { name: place.name, address: place.address, point: place.point, weather_preview },
    confirmation_ref: place.confirmation_ref
  };
}

function fixtures(leg, start, end) {
  const variants = {
    walking: [['步行到达', 18, ['walking']], ['沿主路步行', 22, ['walking']]],
    transit: [['少换乘', 75, ['walking', 'subway', 'walking']], ['少步行', 82, ['walking', 'bus', 'walking']],
      ['公交接驳', 90, ['walking', 'bus', 'subway', 'walking']]],
    cycling: [['骑行估算', 106, ['cycling']]]
  };
  const estimate = leg.requested_mode === 'cycling';
  const labels = { walking: '步行', bus: '公交', subway: '地铁', cycling: '骑行' };
  const [x1, y1] = start;
  const [x2, y2] = end;
  const delta = Math.hypot(x2 - x1, y2 - y1);
  return variants[leg.requested_mode].map(([label, minutes, modes], optionIndex) => {
    const option = {
      label, duration_s: minutes * 60, connection: modes.map(mode => labels[mode]).join(' → '),
      requested_mode: leg.requested_mode, estimate_only: estimate,
      [estimate ? 'estimate_ref' : 'route_ref']: (estimate ? 'er_' : 'rr_') + crypto.randomUUID().replaceAll('-', '')
    };
    if (!estimate) {
      // Only the local demonstration draws these illustrative paths.
      function point(fraction) {
        const bend = Math.sin(Math.PI * fraction) * (optionIndex + 1) * .07 * delta;
        return [x1 + (x2 - x1) * fraction, y1 + (y2 - y1) * fraction + bend];
      }
      option.segments = modes.map((mode, index) => ({
        mode, geometry: [point(index / modes.length), point((index + .5) / modes.length),
          point((index + 1) / modes.length)]
      }));
    }
    return option;
  });
}

function refreshLegs(plan) {
  const existing = new Map(plan.legs.map(leg => [leg.from_stop_id + '/' + leg.to_stop_id, leg]));
  plan.stops.forEach((item, index) => { item.sequence = index + 1; });
  plan.legs = plan.stops.slice(0, -1).map((from, index) => {
    const to = plan.stops[index + 1];
    const old = existing.get(from.stop_id + '/' + to.stop_id);
    const leg = old || {
      leg_id: crypto.randomUUID(), from_stop_id: from.stop_id, to_stop_id: to.stop_id,
      requested_mode: from.activity_type === 'hiking' && to.activity_type === 'dining' ? 'walking' : 'transit'
    };
    const ready = Boolean(from.place && to.place);
    if (old && old.from_confirmation_ref === from.confirmation_ref && old.to_confirmation_ref === to.confirmation_ref
        && old.route_search_id) return leg;
    return {
      ...leg, from_confirmation_ref: from.confirmation_ref, to_confirmation_ref: to.confirmation_ref,
      route_search_id: ready ? crypto.randomUUID() : null,
      route_options: ready ? fixtures(leg, from.place.point, to.place.point) : [], selection: null
    };
  });
}

export function createMockPlan() {
  const plan = {
    plan_context: { plan_id: crypto.randomUUID(), revision: 1 }, title: '梧桐山徒步一日行',
    travel_date: '2026-12-09', start_at: null,
    stops: [
      stop({ role: 'origin', stay_duration_s: 0, ...confirmed(places[0]) }),
      stop({ role: 'destination', activity_type: 'hiking', stay_duration_s: 5400, ...confirmed(places[1]) }),
      stop({ activity_type: 'dining', stay_duration_s: 3600, place_query: '梧桐山附近' }),
      stop({ role: 'return', stay_duration_s: 0, ...confirmed(places[0]) })
    ],
    legs: []
  };
  refreshLegs(plan);
  return plan;
}

export function createMockPlanner() {
  let current = createMockPlan();
  return {
    read: async () => structuredClone(current),
    search: async (id, query) => ({
      stop_id: id,
      candidates: places.filter(place => [place.name, place.address, place.keywords].join(' ').includes(query))
        .map(({ name, address, confirmation_ref }) => ({ name, address, confirmation_ref }))
    }),
    async update({ plan_context, plan_operations }) {
      if (plan_context.plan_id !== current.plan_context.plan_id || plan_context.revision !== current.plan_context.revision) {
        throw Object.assign(new Error('行程已更新，请核对后再应用本次编辑。'), { code: 'STALE_PLAN_REVISION' });
      }
      const next = structuredClone(current);
      const getStop = id => next.stops.find(item => item.stop_id === id);
      function insert(item, after) {
        const at = after === null ? -1 : next.stops.findIndex(value => value.stop_id === after);
        if (after !== null && at === -1) throw new Error('插入位置已失效。');
        next.stops.splice(at + 1, 0, item);
      }
      for (const action of plan_operations) {
        const item = getStop(action.stop_id);
        const leg = next.legs.find(value => value.leg_id === (action.leg_id || action.selection?.leg_id));
        switch (action.op) {
          case 'add_stop':
            if (next.stops.length >= 20) throw new Error('最多添加 20 个站点。');
            insert(stop(action.stop), action.after_stop_id);
            break;
          case 'move_stop':
          case 'remove_stop':
            if (!item || ['origin', 'return'].includes(item.role)) throw new Error('无法编辑此站的位置。');
            next.stops.splice(next.stops.indexOf(item), 1);
            if (action.op === 'move_stop') insert(item, action.after_stop_id);
            break;
          case 'update_stop':
            if (!item) throw new Error('此站已移除。');
            Object.assign(item, action.changes);
            if (Object.hasOwn(action.changes, 'place_query')) Object.assign(item, { place: null, confirmation_ref: null });
            break;
          case 'confirm_place': {
            if (!item) throw new Error('此站已移除。');
            const reused = getStop(action.reuse_confirmed_stop_id);
            const place = places.find(value => value.confirmation_ref === action.confirmation_ref);
            if (reused?.place) Object.assign(item, { place: reused.place, confirmation_ref: reused.confirmation_ref });
            else if (place) Object.assign(item, confirmed(place));
            else throw new Error('地点候选已失效，请重新搜索。');
            break;
          }
          case 'set_leg_mode':
            if (!leg) throw new Error('此路段已失效。');
            leg.requested_mode = action.requested_mode;
            leg.route_search_id = null;
            break;
          case 'select_route':
            if (!leg || leg.route_search_id !== action.selection.route_search_id || !leg.route_options.some(option =>
              option.route_ref ? option.route_ref === action.selection.selected_route_ref
                : option.estimate_ref === action.selection.estimate_ref)) throw new Error('路线候选已失效。');
            leg.selection = action.selection;
            break;
          case 'update_trip':
            Object.assign(next, action.changes);
            break;
          default:
            throw new Error('未知行程操作。');
        }
        refreshLegs(next);
        if (next.stops[0]?.role !== 'origin' || next.stops.at(-1)?.role !== 'return') {
          throw new Error('起点和返程站须保留在首尾。');
        }
      }
      if (JSON.stringify(next) !== JSON.stringify(current)) next.plan_context.revision++;
      current = next;
      return structuredClone(current);
    }
  };
}
