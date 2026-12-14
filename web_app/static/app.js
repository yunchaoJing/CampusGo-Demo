import { campusApi } from './api-client.mjs?v=3.1-agent';
import { setupRoutePlanner } from './route-planner.mjs?v=3.1-options';
import { setupAgentChat } from './agent-chat.mjs?v=3.1-options';

const $ = id => document.getElementById(id);
let selected = null;
let username = null;
let authMode = 'login';
let plansVersion = 0;
let planToDelete = null;
let deleting = false;

function shenzhenDate() {
  const parts = new Intl.DateTimeFormat('en', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit'
  }).formatToParts();
  return ['year', 'month', 'day'].map(type => parts.find(p => p.type === type).value).join('-');
}

function hourLabel(hour) {
  return String(hour).padStart(2, '0') + ':00';
}

$('date').value = shenzhenDate();
const routes = setupRoutePlanner({
  api: campusApi, openAuth, onLegacySaved: loadPlans,
  onDestination: place => confirmDestination(place, false),
  onPlaceChange: (role, place) => agent.syncPlace(role, place)
});
const agent = setupAgentChat({
  api: campusApi, openAuth,
  onUnauthorized: () => {
    setAccount(null);
    void loadPlans();
    openAuth();
  },
  onPlace: (role, place) => role === 'origin' ? routes.setOrigin(place) : confirmDestination(place, false),
  onWaypoint: place => routes.addSuggestedStop(place),
  getConfirmedStops: () => routes.confirmedStops(),
  onInvalidReferences: () => routes.clearAgentReferences(),
  onResult: (result, confirmed) => routes.applyAgentEvidence(result, confirmed)
});
for (const [id, hour] of [['start', 8], ['end', 20]]) {
  for (let i = 0; i < 24; i++) $(id).add(new Option(hourLabel(i), i));
  $(id).value = hour;
}

function confirmDestination(place, focus = true) {
  selected = place;
  routes.setDestination(place);
  $('destinationName').textContent = place.name;
  $('destinationAddress').textContent = place.address || '';
  $('destination').hidden = false;
  if (focus) $('changeDestination').focus();
  $('searchForm').hidden = true;
  $('voiceStatus').hidden = true;
  $('placeResults').hidden = true;
  $('candidates').replaceChildren();
  $('confirmed').textContent = '选择共用日期与时段，天气结果会显示在各站下方。';
}

$('changeDestination').onclick = () => {
  selected = null;
  routes.setDestination(null);
  $('confirmed').textContent = '请先确认一个目的地。';
  $('searchForm').hidden = false;
  $('voiceStatus').textContent = '';
  $('voiceStatus').hidden = false;
  $('destination').hidden = true;
  $('keyword').focus();
  $('keyword').select();
};

$('searchForm').addEventListener('submit', async event => {
  event.preventDefault();
  if ($('search').disabled || selected) return;
  selected = null;
  $('confirmed').textContent = '请先确认一个目的地。';
  $('candidates').replaceChildren();
  $('placeResults').hidden = false;
  $('candidates').setAttribute('aria-busy', 'true');
  $('placeStatus').textContent = '正在搜索候选地点…';
  $('search').disabled = true;
  try {
    const data = await campusApi.legacySearch({
      keyword: $('keyword').value.trim(), city: $('city').value.trim()
    });
    if (!data.success) throw new Error(data.error || '地点服务暂时不可用。');
    const candidates = [...(data.exact_match || []), ...(data.fuzzy_match || [])];
    $('placeStatus').textContent = candidates.length ? '请点击要前往的地点。' : '没有找到候选，请试试完整名称。';
    for (const place of candidates) {
      const button = document.createElement('button');
      button.className = 'candidate';
      button.type = 'button';
      const name = document.createElement('strong');
      name.textContent = place.name;
      const address = document.createElement('span');
      const type = typeof place.type === 'string' ? place.type.split('|')[0].split(';').filter(Boolean).at(-1) : '';
      address.textContent = [place.address || '地址未提供', type].filter(Boolean).join(' · ');
      button.append(name, address);
      button.onclick = () => confirmDestination(place);
      $('candidates').append(button);
    }
  } catch (error) {
    $('placeStatus').textContent = error.message;
  } finally {
    $('search').disabled = false;
    $('candidates').setAttribute('aria-busy', 'false');
  }
});

function setAccount(name) {
  const changed = name !== username;
  if (changed) {
    $('plansFeedback').textContent = '';
  }
  username = name;
  routes.setAccount(name);
  agent.setAccount(name);
  $('accountName').textContent = name || '游客';
  $('login').hidden = Boolean(name);
  $('logout').hidden = !name;
  if (changed) window.dispatchEvent(new CustomEvent('campusgo:account', { detail: name }));
}

window.addEventListener('campusgo:login-required', () => openAuth());

async function loadPlans() {
  const version = ++plansVersion;
  $('plans').replaceChildren();
  $('plansEmpty').hidden = true;
  $('plansStatus').textContent = username ? '正在读取计划…' : '登录后可以查看和保存出行计划。';
  if (!username) return;
  try {
    const data = await campusApi.listPlans();
    if (version !== plansVersion) return;
    $('plansStatus').textContent = '';
    $('plansEmpty').hidden = data.plans.length > 0;
    for (const entry of data.plans) {
      const li = document.createElement('li');
      li.className = 'plan-row';
      const plan = entry.plan;
      const name = entry.destination_name || entry.title;
      const detail = document.createElement('div');
      detail.className = 'plan-detail';
      const title = document.createElement('strong');
      title.textContent = name;
      const time = document.createElement('div');
      time.className = 'plan-time';
      const hasHours = Number.isInteger(plan?.start_hour) && Number.isInteger(plan?.end_hour);
      time.textContent = [plan?.date || '未记录出行日期',
        hasHours ? hourLabel(plan.start_hour) + '–' + hourLabel(plan.end_hour) : '未记录时段'].join(' · ');
      detail.append(title, time);
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'outline delete-plan';
      remove.textContent = '删除';
      remove.setAttribute('aria-label', '删除计划：' + name);
      remove.onclick = () => {
        planToDelete = entry.id;
        $('plansFeedback').textContent = '';
        $('deleteDestination').textContent = name;
        $('deleteError').textContent = '';
        $('deleteDialog').showModal();
      };
      li.append(detail, remove);
      $('plans').append(li);
    }
  } catch (error) {
    if (version !== plansVersion) return;
    if (error.status === 401) setAccount(null);
    $('plansStatus').textContent = error.message;
  }
}

$('cancelDelete').onclick = () => $('deleteDialog').close();
$('deleteDialog').addEventListener('cancel', event => {
  if (deleting) event.preventDefault();
});
$('deleteForm').addEventListener('submit', async event => {
  event.preventDefault();
  if (deleting || planToDelete === null) return;
  const id = planToDelete;
  deleting = true;
  $('cancelDelete').disabled = $('confirmDelete').disabled = true;
  $('confirmDelete').textContent = '正在删除…';
  $('deleteError').textContent = '';
  try {
    await campusApi.deletePlan(id);
    $('deleteDialog').close();
    $('plansFeedback').textContent = '出行计划已删除。';
    const refresh = loadPlans();
    $('plansFeedback').focus();
    await refresh;
  } catch (error) {
    $('deleteError').textContent = error.message;
  } finally {
    deleting = false;
    $('cancelDelete').disabled = $('confirmDelete').disabled = false;
    $('confirmDelete').textContent = '确认删除';
  }
});

function configureAuth(mode, message = '') {
  authMode = mode;
  const registering = mode === 'register';
  $('authTitle').textContent = registering ? '创建 CampusGo 账号' : '登录 CampusGo';
  $('authSubmit').textContent = registering ? '注册' : '登录';
  $('authSwitch').textContent = registering ? '已有账号，去登录' : '创建账号';
  $('password').autocomplete = registering ? 'new-password' : 'current-password';
  $('authMsg').textContent = message;
}

function openAuth() {
  configureAuth('login');
  $('auth').showModal();
}

$('login').onclick = openAuth;
$('closeAuth').onclick = () => $('auth').close();
$('auth').addEventListener('close', () => { $('password').value = ''; });
$('authSwitch').onclick = () => configureAuth(authMode === 'login' ? 'register' : 'login');
$('authForm').addEventListener('submit', async event => {
  event.preventDefault();
  if ($('authSubmit').disabled) return;
  const mode = authMode;
  const name = $('username').value.trim();
  if ([...name].length < 3) {
    $('authMsg').textContent = '用户名去除首尾空格后至少需要 3 个字符。';
    $('username').focus();
    return;
  }
  $('authSubmit').disabled = $('authSwitch').disabled = true;
  $('authMsg').textContent = '正在提交…';
  try {
    const data = await campusApi.authenticate(mode, { username: name, password: $('password').value });
    $('password').value = '';
    if (mode === 'register') {
      configureAuth('login', '注册成功，请输入密码登录。');
      $('password').focus();
    } else {
      setAccount(data.username);
      $('auth').close();
      await loadPlans();
    }
  } catch (error) {
    $('authMsg').textContent = error.message;
    if (['username', 'password'].includes(error.field)) $(error.field).focus();
  } finally {
    $('authSubmit').disabled = $('authSwitch').disabled = false;
  }
});

$('logout').onclick = async () => {
  $('logout').disabled = true;
  try {
    await campusApi.logout();
    setAccount(null);
    await loadPlans();
  } catch (error) {
    $('plansStatus').textContent = error.message;
  } finally {
    $('logout').disabled = false;
  }
};

$('voice').onclick = () => {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) {
    $('voiceStatus').textContent = '当前浏览器不支持语音输入，请输入地点名称。';
    return;
  }
  const recognition = new Recognition();
  recognition.lang = 'zh-CN';
  recognition.onresult = event => {
    $('keyword').value = event.results[0][0].transcript;
    $('voiceStatus').textContent = '已填入识别结果，可编辑后搜索。';
  };
  recognition.onerror = () => { $('voiceStatus').textContent = '语音识别失败，请改用文字输入。'; };
  recognition.onend = () => {
    $('voice').disabled = false;
    if ($('voiceStatus').textContent === '正在识别…') $('voiceStatus').textContent = '没有识别到文字。';
  };
  try {
    recognition.start();
    $('voice').disabled = true;
    $('voiceStatus').textContent = '正在识别…';
  } catch {
    $('voiceStatus').textContent = '无法开始语音识别。';
  }
};

campusApi.account().then(data => {
  if (!username) setAccount(data.username);
  return loadPlans();
}).catch(error => {
  if (error.status !== 401) $('plansStatus').textContent = error.message;
});

campusApi.capabilities().then(statuses => {
  agent.setAvailability(statuses.agent);
  const names = { location: '地点搜索', weather: '天气', route: '路线规划', nearby: '周边地点',
    recommendation: '综合出行建议', agent: '对话助手' };
  const labels = { unavailable: '暂不可用', not_implemented: '待接入', mock: '演示数据' };
  $('capabilitiesStatus').textContent = Object.entries(names)
    .filter(([module]) => labels[statuses[module]])
    .map(([module, name]) => name + ' ' + labels[statuses[module]])
    .join(' · ');
}).catch(() => {
  $('capabilitiesStatus').textContent = '暂时无法读取扩展功能状态。';
});
