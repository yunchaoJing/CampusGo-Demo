export function stationExplorer({ api, container, destination, addStop, setDestination }) {
  const template = document.getElementById('stationNearbyTemplate');
  const panel = template.content.firstElementChild.cloneNode(true);
  const field = id => panel.querySelector('#' + id);
  const label = field('nearbyCenter');
  const keyword = field('nearbyKeyword');
  const category = field('nearbyCategory');
  const radius = field('nearbyRadius');
  const button = field('nearbySearch');
  const status = field('nearbyStatus');
  const results = field('nearbyResults');
  if (!destination) {
    panel.removeAttribute('id');
    panel.setAttribute('aria-label', '站点周边');
    for (const node of panel.querySelectorAll('[id]')) node.removeAttribute('id');
  }
  container.append(panel);
  let center = null;
  let revision = 0;

  function reset() {
    revision++;
    button.disabled = false;
    results.replaceChildren();
    status.textContent = '';
  }

  for (const field of [keyword, category, radius]) field.oninput = reset;
  keyword.onkeydown = event => {
    if (event.key === 'Enter' && !event.isComposing) {
      event.preventDefault();
      if (!button.disabled) button.click();
    }
  };
  for (const shortcut of panel.querySelectorAll('[data-nearby-keyword]')) {
    shortcut.onclick = () => {
      reset();
      const value = shortcut.dataset.nearbyKeyword;
      category.value = { 餐饮: 'dining', 景点: 'attraction', 公园: 'park' }[value] || '';
      keyword.value = category.value ? '' : value;
      (category.value ? category : keyword).focus();
    };
  }

  function appendPlace(place) {
    const item = document.createElement('li');
    item.className = 'plan-row';
    const detail = document.createElement('div');
    detail.className = 'plan-detail';
    const name = document.createElement('strong');
    name.textContent = place.name;
    const metadata = document.createElement('div');
    metadata.className = 'plan-time';
    metadata.textContent = [place.address, place.type].filter(Boolean).join(' · ');
    const distance = document.createElement('span');
    distance.className = 'nearby-distance';
    distance.textContent = Number.isFinite(place.distance_m) ? place.distance_m + ' 米' : '距离未提供';
    detail.append(name, metadata, distance);
    const actions = document.createElement('div');
    actions.className = 'route-actions';
    for (const [label, handler] of [['加入行程', addStop], ['设为终点', setDestination]]) {
      const action = document.createElement('button');
      action.className = 'outline';
      action.type = 'button';
      action.textContent = label;
      action.onclick = () => {
        if (handler(place)) {
          panel.open = false;
          panel.querySelector('summary').focus();
        }
      };
      actions.append(action);
    }
    item.append(detail, actions);
    results.append(item);
  }

  button.onclick = async () => {
    if (!center || button.disabled) return;
    reset();
    const term = keyword.value.trim();
    if (!term && !category.value) {
      status.textContent = '请输入关键词或选择分类。';
      return;
    }
    const active = revision;
    button.disabled = true;
    status.textContent = '正在搜索站点周边…';
    const { latitude, longitude, coordinate_system } = center;
    try {
      const response = await api.searchPlaces({
        latitude, longitude, coordinate_system,
        keyword: term, category: category.value || null, radius_m: Number(radius.value), limit: 10
      });
      if (active !== revision || !panel.isConnected) return;
      if (response.meta.source !== 'real') {
        status.textContent = '当前周边结果为演示数据，暂无法加入行程。';
        return;
      }
      const places = response.data.places;
      status.textContent = places.length ? '找到 ' + places.length + ' 个地点。'
        : '附近暂未找到符合条件的地点，可以尝试扩大搜索范围。';
      places.forEach(appendPlace);
    } catch (error) {
      if (active !== revision || !panel.isConnected) return;
      const wait = error.details?.retry_after_seconds;
      status.textContent = error.message + (Number.isInteger(wait) && wait >= 0
        ? ' 建议等待 ' + wait + ' 秒后再试。' : '');
    } finally {
      if (active === revision) button.disabled = false;
    }
  };

  return place => {
    center = place;
    reset();
    panel.hidden = !place;
    panel.open = false;
    label.textContent = place ? '以「' + place.name + '」为中心' : '';
  };
}
