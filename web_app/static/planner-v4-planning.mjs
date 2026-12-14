const normalize = value => (value || '').normalize('NFKC').replace(/[\s()（）]/g, '').toLowerCase();
const station = /地铁站|地铁出入口|公交站|公交车站|火车站|铁路车站|轨道交通车站/;
const entrance = /登山口|登山入口|步道入口|景区入口|景区出入口|景区大门|山门/;
const scenic = /风景名胜|风景区|景区|景点|自然地名|山脉|旅游景点/;

export function placeKind(place) {
  const kind = place.type || '';
  if (station.test(place.name + kind)) return '交通站点';
  if (entrance.test(place.name + kind)) return '登山或景区入口';
  if (scenic.test(kind)) return '景区或景点';
  return kind.split(';').filter(Boolean).at(-1) || '其他地点';
}

export function placeTypeConflict(stop, place) {
  return stop.role === 'destination' && stop.activity_type === 'hiking' && placeKind(place) === '交通站点';
}

export function orderPlaceCandidates(stop, candidates) {
  if (stop.role !== 'destination' || stop.activity_type !== 'hiking') return candidates;
  const rank = place => {
    const kind = placeKind(place);
    if (kind === '景区或景点') return normalize(place.name) === normalize(stop.place_query) ? 0 : 1;
    if (kind === '登山或景区入口') return 2;
    return kind === '交通站点' ? 4 : 3;
  };
  return [...candidates].sort((a, b) => rank(a) - rank(b));
}

export function exactPlaceOperations(plan, request, candidates) {
  const text = normalize(request);
  return plan.stops.flatMap(stop => {
    if (stop.place || !stop.place_query || stop.activity_type === 'dining') return [];
    const options = candidates(stop.stop_id);
    if (options.length !== 1) return [];
    const [place] = options;
    const query = normalize(stop.place_query);
    if (query.length < 3 || !text.includes(query) || normalize(place.name) !== query
        || placeTypeConflict(stop, place)) return [];
    return [{ op: 'confirm_place', stop_id: stop.stop_id, confirmation_ref: place.confirmation_ref }];
  });
}

export const clockInput = instant => instant ? new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
}).format(new Date(instant)) : '';

export function departureChoice(plan, request = '') {
  const origin = plan.stops[0];
  if (!origin || !plan.travel_date) return null;
  const instant = origin.departure_at || plan.start_at;
  if (instant) return { time: clockInput(instant), confirmed: origin.departure_source === 'user_specified' };
  const hint = request.match(/(凌晨|早上|清晨|上午|中午|下午|傍晚|晚上)(?:[\d一二三四五六七八九十点时半左右\s]{0,12})?(?:从|由|出发|启程)/)?.[1];
  const times = { 凌晨: '05:00', 早上: '07:00', 清晨: '07:00', 上午: '07:00',
    中午: '12:00', 下午: '14:00', 傍晚: '17:00', 晚上: '19:00' };
  return { time: times[hint] || (plan.stops.some(stop => stop.activity_type === 'hiking') ? '08:00' : '09:00'),
    confirmed: false };
}

export function departureOperations(plan, time, real) {
  const value = time ? plan.travel_date + 'T' + time + ':00+08:00' : null;
  const operations = [{ op: 'update_trip', changes: { start_at: value } }];
  if (real && plan.stops[0]) operations.push({
    op: 'update_stop', stop_id: plan.stops[0].stop_id, changes: { departure_at: value }
  });
  return operations;
}

export function displayAgentMessage(message, choice) {
  if (!message || !choice) return message;
  const question = /出发时间|几点出发|何时出发|出发时刻|什么时候出发|出发的具体时间|几点.*出发/;
  const clauses = message.match(/[^。！？!?\n]+[。！？!?]?/g) || [];
  return clauses.filter(clause => !(
    question.test(clause) && /请|？|\?|能否/.test(clause)
      && !/哪天|哪日|日期|目的地|预算|地点|返程/.test(clause)
  )).join('\n').trim();
}
