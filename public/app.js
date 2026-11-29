import { createRealMap } from './real-map.js';
import { createOperationsView } from './intelligence.js';
import { createDispatchView } from './dispatch.js';
import { createOptimizationView } from './optimization.js';

const find = id => document.getElementById(id);
const statusLabels = {
  moving: '行驶中',
  idling: '怠速中',
  parked: '已停车',
  unknown: '未知'
};
const ui = {
  sourceDot: find('source-dot'),
  sourceName: find('source-name'),
  sourceCaption: find('source-caption'),
  badge: find('mode-badge'),
  updatedAt: find('updated-at'),
  lastArrival: find('last-arrival'),
  lastSample: find('last-sample'),
  refresh: find('refresh'),
  notice: find('notice'),
  search: find('search'),
  list: find('vehicle-list'),
  count: find('vehicle-count'),
  detail: find('vehicle-detail'),
  toTrack: find('to-track'),
  map: find('map'),
  mapPanel: document.querySelector('.map-panel'),
  mapSubtitle: find('map-subtitle'),
  liveBadge: find('map-mode'),
  mapEmpty: find('map-empty'),
  coordinates: find('map-coordinates'),
  followVehicle: find('follow-vehicle'),
  goLive: find('go-live'),
  history: find('history'),
  historyDescription: find('history-description'),
  filters: find('history-filters'),
  historyVehicle: find('history-vehicle'),
  historyStart: find('history-start'),
  historyEnd: find('history-end'),
  historyTrusted: find('history-trusted'),
  loadTrack: find('load-track'),
  trackNotice: find('track-notice'),
  playback: find('playback'),
  play: find('play'),
  restart: find('restart'),
  trackPosition: find('track-position'),
  pointTime: find('point-time'),
  pointDetail: find('point-detail'),
  playbackSpeed: find('playback-speed')
};
const statCards = [...document.querySelectorAll('.stat-card')];
const state = {
  fleet: null,
  intelligence: null,
  intelligenceFailed: false,
  fleetReceivedAt: 0,
  fetching: false,
  failed: false,
  filter: 'all',
  selectedId: '',
  following: false,
  track: null,
  position: 0,
  timer: null,
  playbackClock: null,
  trackRequest: null,
  pollTimer: null
};
const map = createRealMap({
  map: ui.map,
  canvas: find('map-canvas'),
  markers: find('markers'),
  scaleLine: find('scale-line'),
  scaleLabel: find('scale-label'),
  empty: find('map-empty'),
  onSelect: selectVehicle,

  onModeChange: mode => {
    if (!state.track) {
      ui.mapSubtitle.textContent = mode === 'real'
        ? 'OpenStreetMap · 实时 GPS 定位'
        : '离线 GPS 坐标网格';
    }
  }
});
const timeFormatter = new Intl.DateTimeFormat('zh-CN', { timeStyle: 'medium', hour12: false });
const dateFormatter = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'medium', hour12: false });
const operations = createOperationsView(iso => displayTime(iso, true));
const dispatch = createDispatchView({ locateVehicle: locateDispatchVehicle });
const optimization = createOptimizationView();
ui.historyDescription.textContent = `时间范围可留空。时间按当前设备时区（${Intl.DateTimeFormat().resolvedOptions().timeZone}）显示。`;

function displayTime(iso, showDate = false) {
  const date = new Date(iso);
  if (!iso || Number.isNaN(date.getTime())) return '时间未知';
  return (showDate ? dateFormatter : timeFormatter).format(date);
}

function displayRecentTime(iso, serverTime) {
  const includeDate = new Date(iso).toDateString() !== new Date(serverTime).toDateString();
  return displayTime(iso, includeDate);
}

function vehicleIsStale(vehicle) {
  if (vehicle.stale) return true;
  if (!state.failed || !Number.isFinite(state.fleet?.staleMs)) return false;
  const estimatedTime = Date.parse(state.fleet.serverTime) + performance.now() - state.fleetReceivedAt;
  return estimatedTime - Date.parse(vehicle.timestamp) >= state.fleet.staleMs;
}

function vehicleStatus(vehicle) {
  return vehicleIsStale(vehicle) ? 'unknown' : vehicle.status;
}

function statusText(vehicle) {
  return vehicleIsStale(vehicle) ? '待更新' : statusLabels[vehicle.status] ?? '未知';
}

function lastVehicleStatus(vehicle) {
  return vehicleIsStale(vehicle) ? `待更新（上次${statusLabels[vehicle.status] ?? '状态未知'}）` : statusText(vehicle);
}

function speedText(vehicle) {
  return Number.isFinite(vehicle.speedKmh) ? `${vehicle.speedKmh.toFixed(1)} km/h` : '车速未知';
}

function headingText(vehicle) {
  if (!Number.isFinite(vehicle.headingDeg)) return '';
  const names = ['北', '东北', '东', '东南', '南', '西南', '西', '西北'];
  return `${names[Math.round(vehicle.headingDeg / 45) % names.length]} ${Math.round(vehicle.headingDeg)}°`;
}

function offlineText(vehicle) {
  if (!vehicleIsStale(vehicle)) return '';
  const now = Date.parse(state.fleet?.serverTime) + (state.failed ? performance.now() - state.fleetReceivedAt : 0);
  const seconds = Math.floor((now - Date.parse(vehicle.timestamp)) / 1000);
  if (!Number.isFinite(seconds) || seconds < 0) return '';
  return seconds >= 60 ? `已 ${Math.floor(seconds / 60)} 分钟未更新` : `已 ${seconds} 秒未更新`;
}

function selectedVehicle() {
  return state.fleet?.vehicles.find(vehicle => vehicle.vehicleId === state.selectedId);
}

function filteredVehicles() {
  const query = ui.search.value.trim().toLocaleLowerCase();
  return (state.fleet?.vehicles ?? []).filter(vehicle => {
    const text = `${vehicle.vehicleId} ${vehicle.vehicleName ?? ''}`.toLocaleLowerCase();
    return (state.filter === 'all' || vehicleStatus(vehicle) === state.filter) && text.includes(query);
  });
}

function createIcon(name) {
  const namespace = 'http://www.w3.org/2000/svg';
  const icon = document.createElementNS(namespace, 'svg');
  icon.setAttribute('class', 'icon');
  icon.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(namespace, 'use');
  use.setAttribute('href', `#i-${name}`);
  icon.append(use);
  return icon;
}

function createNode(tag, className, text = '') {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

function setNotice(node, text, error = false) {
  if (node.textContent !== text) node.textContent = text;
  node.hidden = !text;
  node.classList.toggle('error', error);
}

function renderSource() {
  const fleet = state.fleet;
  const demo = fleet?.mode === 'demo';
  const live = fleet?.mode === 'live';
  const received = fleet?.receivedEvents ?? 0;
  const hasArrivals = live && Boolean(received || fleet.lastReceivedAt);
  const arrivalGap = hasArrivals && fleet.lastReceivedAt
    ? Date.parse(fleet.serverTime) - Date.parse(fleet.lastReceivedAt)
    : 0;
  const quiet = hasArrivals && arrivalGap >= 60_000;
  let sourceName = '连接数据源';
  let sourceCaption = '等待车队数据';
  let sourceStatus = ' loading';
  let badgeText = '';
  if (fleet) {
    sourceStatus = '';
    sourceCaption = `${fleet.totalRecords} 条有效日志`;
    sourceName = demo ? '模拟日志' : 'Condense 日志';
    badgeText = demo ? '模拟演示' : '日志数据';
  }
  if (live) {
    sourceName = hasArrivals ? '已接入实时数据' : 'Condense 实时接入';
    sourceCaption = hasArrivals ? `本次接收 ${received} 条` : '等待本次实时上报';
    if (quiet) sourceCaption += ` · 已间隔 ${Math.floor(arrivalGap / 60_000)} 分钟`;
    sourceStatus = hasArrivals ? (quiet ? ' quiet' : '') : ' loading';
    badgeText = hasArrivals ? '实时接入' : '等待实时数据';
  }
  ui.sourceDot.className = `connection-dot${state.failed ? ' error' : sourceStatus}`;
  ui.sourceName.textContent = state.failed ? '暂时无法同步' : sourceName;
  ui.sourceCaption.textContent = sourceCaption;
  ui.badge.hidden = !fleet;
  ui.badge.classList.toggle('demo', demo);
  ui.badge.classList.toggle('quiet', live && (!hasArrivals || quiet));
  ui.badge.textContent = badgeText;
  ui.updatedAt.textContent = fleet ? `看板同步 ${displayRecentTime(fleet.serverTime, new Date())}` : '';
  ui.updatedAt.title = fleet ? displayTime(fleet.serverTime, true) : '';
  ui.lastArrival.hidden = !live;
  const latestSample = live && fleet.vehicles.reduce(
    (latest, vehicle) => vehicle.timestamp > latest ? vehicle.timestamp : latest, ''
  );
  ui.lastSample.hidden = !live || !latestSample;
  if (live) {
    ui.lastArrival.textContent = fleet.lastReceivedAt ? `最近接收 ${displayRecentTime(fleet.lastReceivedAt, fleet.serverTime)}` : '最近接收 · 等待上报';
    ui.lastArrival.title = fleet.lastReceivedAt ? `服务端接收时间 ${displayTime(fleet.lastReceivedAt, true)}` : '';
    if (latestSample) {
      ui.lastSample.textContent = `最近 GPS 采样 ${displayRecentTime(latestSample, fleet.serverTime)}`;
      ui.lastSample.title = `车端 GPS 采样时间 ${displayTime(latestSample, true)}`;
    }
  }

  if (state.failed) {
    setNotice(ui.notice, fleet ? '暂时无法同步，当前显示上一次读取的车队数据。' : '暂时无法连接车队服务，请刷新重试。', true);
    return;
  }
  const quality = [];
  if (fleet?.rejectedRecords) quality.push(`无效记录 ${fleet.rejectedRecords} 条`);
  if (fleet?.duplicateRecords) quality.push(`重复记录 ${fleet.duplicateRecords} 条`);
  if (fleet?.conflictingRecords) quality.push(`冲突记录 ${fleet.conflictingRecords} 条`);
  if (fleet?.skippedFiles) quality.push(`跳过文件 ${fleet.skippedFiles} 个`);
  if (live && !fleet.vehicles.length && !hasArrivals) {
    setNotice(ui.notice, '实时接入已启动。请启动 Condense 工作流，将车队遥测发送到已配置的接入端点。收到首条有效 GPS 事件后，车辆会自动显示。');
  } else {
    setNotice(ui.notice, quality.length ? `${live ? '事件处理' : '日志处理'} · ${quality.join(' · ')}` : '');
  }
}

function renderStats() {
  const vehicles = state.fleet?.vehicles ?? [];
  const counts = { all: vehicles.length, moving: 0, idling: 0, parked: 0, unknown: 0 };
  for (const vehicle of vehicles) {
    const status = vehicleStatus(vehicle);
    counts[Object.hasOwn(statusLabels, status) ? status : 'unknown']++;
  }
  for (const card of statCards) {
    const type = card.dataset.filter;
    find(`stat-${type}`).textContent = state.fleet ? counts[type] : '—';
    card.setAttribute('aria-pressed', type === state.filter);
  }
}

function renderList(vehicles) {
  const previouslyFocused = ui.list.contains(document.activeElement) ? document.activeElement.dataset.vehicleId : '';
  const scroll = ui.list.scrollTop;
  const total = state.fleet?.vehicles.length ?? 0;
  ui.count.textContent = state.fleet ? `显示 ${vehicles.length} / ${total} 辆` : state.failed ? '读取失败' : '正在读取车辆';
  const rows = document.createDocumentFragment();
  let focusTarget;
  for (const vehicle of vehicles) {
    const active = state.selectedId === vehicle.vehicleId;
    const status = vehicleStatus(vehicle);
    const row = createNode('button', 'vehicle');
    row.type = 'button';
    row.dataset.vehicleId = vehicle.vehicleId;
    row.setAttribute('aria-pressed', active);
    const icon = createNode('span', 'vehicle-icon');
    icon.append(createIcon('car'));
    const main = createNode('span', 'vehicle-main');
    const description = [vehicle.vehicleName, speedText(vehicle), headingText(vehicle), vehicle.quality?.trusted === false ? '定位存疑' : ''].filter(Boolean).join(' · ');
    const subline = createNode('small', '', description);
    subline.title = `${description} · GPS 采样 ${displayTime(vehicle.timestamp, true)}`;
    const label = createNode('strong', '', vehicle.vehicleId);
    label.title = vehicle.vehicleId;
    main.append(label, subline);
    row.append(icon, main, createNode('span', `vehicle-status ${status}`, statusText(vehicle)));
    rows.append(row);
    if (previouslyFocused === vehicle.vehicleId) focusTarget = row;
  }
  if (!vehicles.length) {
    let label = '加载中…';
    if (state.failed) label = '暂无可用的车辆数据';
    else if (total) label = '没有符合条件的车辆';
    else if (state.fleet) label = state.fleet.mode === 'live' ? '等待车端上报' : '暂无车辆日志';
    rows.append(createNode('p', 'empty', label));
  }
  ui.list.replaceChildren(rows);
  ui.list.scrollTop = scroll;
  focusTarget?.focus({ preventScroll: true });

  const selected = selectedVehicle();
  const positionInfo = selected?.quality?.trusted === false
    ? selected.positionTimestamp ? ` · 最近可信定位 ${displayTime(selected.positionTimestamp, true)}` : ' · 暂无可信定位'
    : '';
  ui.detail.textContent = selected
    ? [lastVehicleStatus(selected), offlineText(selected), `GPS 采样 ${displayTime(selected.timestamp, true)}`].filter(Boolean).join(' · ') + positionInfo
    : '选择车辆查看位置与轨迹';
  ui.toTrack.hidden = !selected;
}

function updateHistoryOptions() {
  const vehicles = state.fleet?.vehicles ?? [];
  const nextOptions = vehicles.map(vehicle => [vehicle.vehicleId, vehicle.vehicleName ?? '']);
  const previous = ui.historyVehicle.value;
  const signature = JSON.stringify(nextOptions);
  if (ui.historyVehicle.dataset.options !== signature) {
    const options = nextOptions.map(([id, name]) => new Option(name ? `${id} · ${name}` : id, id));
    ui.historyVehicle.replaceChildren(...(options.length ? options : [new Option('暂无车辆', '')]));
    ui.historyVehicle.dataset.options = signature;
  }
  if (vehicles.some(vehicle => vehicle.vehicleId === previous)) ui.historyVehicle.value = previous;
  else if (state.selectedId) ui.historyVehicle.value = state.selectedId;
  ui.historyVehicle.disabled = !vehicles.length;
  ui.loadTrack.disabled = !vehicles.length || Boolean(state.trackRequest);
}

function renderMap(vehicles, refit) {
  const track = state.track;
  const vehicle = track ? track.points[state.position] : selectedVehicle();
  ui.playback.hidden = !track;
  ui.goLive.hidden = !track;
  ui.liveBadge.hidden = Boolean(track);
  ui.mapSubtitle.textContent = track
    ? `${track.vehicleId} · ${track.points.length} 个${track.trustedOnly ? '可信' : ''} GPS 采样点`
  : map.mode === 'real'
    ? 'OpenStreetMap · 实时 GPS 定位'
    : '离线 GPS 坐标网格';
  ui.mapEmpty.textContent = state.fleet?.mode === 'live' && !state.fleet.vehicles.length && !state.failed
    ? '等待车辆 GPS 事件'
    : '暂无可用的 GPS 位置';
  const hasPosition = Number.isFinite(vehicle?.latitude) && Number.isFinite(vehicle?.longitude);
  ui.followVehicle.hidden = Boolean(track) || !hasPosition;
  ui.followVehicle.setAttribute('aria-pressed', state.following);
  ui.coordinates.hidden = !hasPosition;
  if (hasPosition) {
    const accuracy = Number.isFinite(vehicle.accuracyM) ? ` · 精度约 ${Math.round(vehicle.accuracyM)} m` : '';
    ui.coordinates.textContent = `${vehicle.latitude.toFixed(5)}°, ${vehicle.longitude.toFixed(5)}°${accuracy}`;
  }
  map.setFrame({
    vehicles: state.failed ? vehicles.map(vehicle => ({ ...vehicle, stale: vehicleIsStale(vehicle) })) : vehicles,
    trail: track?.points ?? [],
    times: track?.times ?? [],
    position: state.position,
    selectedId: state.selectedId
  }, refit);
  if (state.following && !track && hasPosition) map.reveal(vehicle);
}

function renderFleetView(refit = false) {
  const vehicles = filteredVehicles();
  renderStats();
  renderList(vehicles);
  updateHistoryOptions();
  renderMap(vehicles, refit);
}

async function requestJson(url, signal) {
  const response = await fetch(url, { signal, cache: 'no-store' });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

async function refreshFleet() {
  if (state.fetching) return;
  clearTimeout(state.pollTimer);
  state.fetching = true;
  ui.refresh.disabled = true;
  void dispatch.refresh();
  const previousFleet = state.fleet;
  const refreshIntelligence = requestJson('./api/intelligence', AbortSignal.timeout(8_000)).then(
    snapshot => {
      if (!snapshot?.quality) {
        state.intelligenceFailed = true;
        return;
      }
      state.intelligence = snapshot;
      state.intelligenceFailed = false;
    },
    () => { state.intelligenceFailed = true; }
  );
  try {
    state.fleet = await requestJson('./api/fleet', AbortSignal.timeout(10_000));
    state.fleetReceivedAt = performance.now();
    state.failed = false;
    if (!selectedVehicle()) {
      state.selectedId = '';
      state.following = false;
    }
  } catch {
    state.failed = true;
  } finally {
    renderSource();
    renderFleetView(!previousFleet?.vehicles.length);
    await refreshIntelligence;
    operations.update(state.intelligence, state.fleet?.vehicles ?? [], state.intelligenceFailed);
    dispatch.updateChoices(state.fleet?.vehicles ?? [], state.intelligence?.geofences?.zones ?? []);
    state.fetching = false;
    ui.refresh.disabled = false;
    const refreshMs = state.fleet?.refreshMs;
    state.pollTimer = setTimeout(refreshFleet, Number.isFinite(refreshMs) ? Math.max(1_000, refreshMs) : 5_000);
  }
}

function stopPlayback() {
  clearInterval(state.timer);
  state.timer = null;
  state.playbackClock = null;
  ui.play.replaceChildren(createIcon('play'));
  ui.play.setAttribute('aria-label', '播放历史轨迹');
  ui.play.title = '播放';
}

function exitHistory() {
  state.trackRequest?.abort();
  state.trackRequest = null;
  state.track = null;
  state.position = 0;
  stopPlayback();
  setNotice(ui.trackNotice, '');
}

function selectVehicle(id) {
  const hadTrack = Boolean(state.track);
  exitHistory();
  if (state.selectedId !== id) state.following = false;
  state.selectedId = id;
  ui.historyVehicle.value = id;
  renderFleetView(hadTrack);
  map.reveal(selectedVehicle());
}

function locateDispatchVehicle(id) {
  state.filter = 'all';
  ui.search.value = '';
  selectVehicle(id);
  if (location.hash !== '#overview') {
    history.pushState(null, '', '#overview');
    highlightNavigation();
  }
  ui.mapPanel.scrollIntoView({ block: 'start' });
  find('fit-map').focus({ preventScroll: true });
}

function showPosition(position) {
  state.position = position;
  const point = state.track.points[position];
  ui.trackPosition.value = position;
  const timestamp = displayTime(point.timestamp, true);
  ui.trackPosition.setAttribute('aria-valuetext', timestamp);
  ui.pointTime.textContent = timestamp;
  ui.pointDetail.textContent = `${position + 1} / ${state.track.points.length} · ${speedText(point)} · ${statusText(point)}`;
  renderMap(filteredVehicles(), false);
}

function playbackTick() {
  const now = performance.now();
  const clock = state.playbackClock;
  clock.timestamp += (now - clock.wallTime) * Number(ui.playbackSpeed.value);
  clock.wallTime = now;
  const times = state.track.times;
  let next = state.position;
  while (next + 1 < times.length && times[next + 1] <= clock.timestamp) next++;
  if (next !== state.position) showPosition(next);
  if (next === times.length - 1) stopPlayback();
}

function togglePlayback() {
  if (!state.track || state.track.points.length < 2) return;
  if (state.timer !== null) {
    stopPlayback();
    return;
  }
  if (state.position === state.track.points.length - 1) showPosition(0);
  state.playbackClock = { timestamp: state.track.times[state.position], wallTime: performance.now() };
  state.timer = setInterval(playbackTick, 60);
  ui.play.replaceChildren(createIcon('pause'));
  ui.play.setAttribute('aria-label', '暂停历史轨迹');
  ui.play.title = '暂停';
}

async function loadTrack(event) {
  event.preventDefault();
  const id = ui.historyVehicle.value;
  if (!id) return;
  const params = new URLSearchParams();
  const trustedOnly = ui.historyTrusted.checked;
  if (trustedOnly) params.set('trusted', '1');
  for (const [name, input] of [['start', ui.historyStart], ['end', ui.historyEnd]]) {
    if (!input.value) continue;
    const date = new Date(input.value);
    if (Number.isNaN(date.getTime())) {
      setNotice(ui.trackNotice, '请输入有效的时间。', true);
      return;
    }
    params.set(name, date.toISOString());
  }
  if (params.has('start') && params.has('end') && params.get('start') > params.get('end')) {
    setNotice(ui.trackNotice, '结束时间不能早于开始时间。', true);
    return;
  }
  const hadTrack = Boolean(state.track);
  exitHistory();
  state.following = false;
  const controller = new AbortController();
  state.trackRequest = controller;
  state.selectedId = id;
  setNotice(ui.trackNotice, '正在读取轨迹…');
  renderFleetView(hadTrack);
  try {
    const query = params.size ? `?${params}` : '';
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]);
    const result = await requestJson(`./api/vehicles/${encodeURIComponent(id)}/track${query}`, signal);
    if (controller.signal.aborted) return;
    if (!result.points.length) {
      setNotice(ui.trackNotice, trustedOnly ? '此时间范围内没有可信 GPS 采样点。' : '此时间范围内没有 GPS 采样点。');
      return;
    }
    state.track = { ...result, trustedOnly, times: result.points.map(point => Date.parse(point.timestamp)) };
    ui.trackPosition.max = result.points.length - 1;
    ui.trackPosition.disabled = result.points.length < 2;
    ui.play.disabled = result.points.length < 2;
    ui.restart.disabled = result.points.length < 2;
    setNotice(ui.trackNotice, '');
    renderMap(filteredVehicles(), true);
    showPosition(0);
    ui.mapPanel.scrollIntoView({ block: 'start' });
    (ui.play.disabled ? ui.goLive : ui.play).focus({ preventScroll: true });
  } catch {
    if (!controller.signal.aborted) setNotice(ui.trackNotice, '暂时无法读取此车辆的轨迹，请重试。', true);
  } finally {
    if (state.trackRequest === controller) {
      state.trackRequest = null;
      updateHistoryOptions();
    }
  }
}

function highlightNavigation() {
  const active = ['#history', '#operations', '#dispatch', '#overview'].includes(location.hash) ? location.hash : '#optimization';
  const planning = active === '#optimization';
  find('optimization').hidden = !planning;
  find('overview').hidden = planning;
  optimization.setVisible(planning);
  if (!planning) {
    requestAnimationFrame(() => {
      if (active === location.hash) document.querySelector(active)?.scrollIntoView({ block: 'start' });
    });
  }
  for (const link of document.querySelectorAll('.nav-link')) {
    const current = link.getAttribute('href') === active;
    link.classList.toggle('active', current);
    if (current) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  }
}

ui.refresh.addEventListener('click', refreshFleet);
ui.search.addEventListener('input', () => renderFleetView(!state.track));
ui.list.addEventListener('click', event => {
  const row = event.target.closest('[data-vehicle-id]');
  if (row) selectVehicle(row.dataset.vehicleId);
});
for (const card of statCards) {
  card.addEventListener('click', () => {
    if (state.track || state.trackRequest) exitHistory();
    state.filter = card.dataset.filter;
    renderFleetView(true);
  });
}
find('zoom-in').addEventListener('click', () => map.zoom(1.4));
find('zoom-out').addEventListener('click', () => map.zoom(1 / 1.4));
find('fit-map').addEventListener('click', () => map.fit());
ui.followVehicle.addEventListener('click', () => {
  state.following = !state.following;
  renderMap(filteredVehicles(), false);
});
ui.goLive.addEventListener('click', () => {
  exitHistory();
  renderFleetView(true);
  find('fit-map').focus({ preventScroll: true });
});
ui.toTrack.addEventListener('click', () => {
  if (state.selectedId) ui.historyVehicle.value = state.selectedId;
});
ui.filters.addEventListener('submit', loadTrack);
ui.play.addEventListener('click', togglePlayback);
ui.restart.addEventListener('click', () => {
  stopPlayback();
  showPosition(0);
});
ui.trackPosition.addEventListener('input', () => {
  stopPlayback();
  showPosition(Number(ui.trackPosition.value));
});
window.addEventListener('hashchange', highlightNavigation);
highlightNavigation();
renderFleetView();
refreshFleet();
