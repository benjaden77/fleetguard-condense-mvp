import { createGpsMap } from './gps-map.js';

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
  coordinates: find('map-coordinates'),
  goLive: find('go-live'),
  history: find('history'),
  historyDescription: find('history-description'),
  filters: find('history-filters'),
  historyVehicle: find('history-vehicle'),
  historyStart: find('history-start'),
  historyEnd: find('history-end'),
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
  fetching: false,
  failed: false,
  filter: 'all',
  selectedId: '',
  track: null,
  position: 0,
  timer: null,
  playbackClock: null,
  trackRequest: null,
  pollTimer: null
};
const map = createGpsMap({
  map: ui.map,
  canvas: find('map-canvas'),
  markers: find('markers'),
  scaleLine: find('scale-line'),
  scaleLabel: find('scale-label'),
  empty: find('map-empty'),
  onSelect: selectVehicle
});
const timeFormatter = new Intl.DateTimeFormat('zh-CN', { timeStyle: 'medium', hour12: false });
const dateFormatter = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'medium', hour12: false });
ui.historyDescription.textContent = `时间范围可留空。时间按当前设备时区（${Intl.DateTimeFormat().resolvedOptions().timeZone}）显示。`;

function displayTime(iso, showDate = false) {
  const date = new Date(iso);
  if (!iso || Number.isNaN(date.getTime())) return '时间未知';
  return (showDate ? dateFormatter : timeFormatter).format(date);
}

function vehicleStatus(vehicle) {
  return vehicle.stale ? 'unknown' : vehicle.status;
}

function statusText(vehicle) {
  return vehicle.stale ? '待更新' : statusLabels[vehicle.status] ?? '未知';
}

function lastVehicleStatus(vehicle) {
  return vehicle.stale ? `待更新（上次${statusLabels[vehicle.status] ?? '状态未知'}）` : statusText(vehicle);
}

function speedText(vehicle) {
  return Number.isFinite(vehicle.speedKmh) ? `${vehicle.speedKmh.toFixed(1)} km/h` : '车速未知';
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
  node.textContent = text;
  node.hidden = !text;
  node.classList.toggle('error', error);
}

function renderSource() {
  const fleet = state.fleet;
  const demo = fleet?.mode === 'demo';
  ui.sourceDot.className = `connection-dot${state.failed ? ' error' : fleet ? '' : ' loading'}`;
  ui.sourceName.textContent = state.failed ? '连接中断' : fleet ? (demo ? '模拟日志' : 'Condense 日志') : '连接数据源';
  ui.sourceCaption.textContent = fleet ? `${fleet.totalRecords} 条有效日志` : '等待车队数据';
  ui.badge.hidden = !fleet;
  ui.badge.classList.toggle('demo', demo);
  ui.badge.textContent = demo ? '模拟演示' : '日志数据';
  ui.updatedAt.textContent = fleet ? `同步于 ${displayTime(fleet.serverTime)}` : '';
  ui.updatedAt.title = fleet ? displayTime(fleet.serverTime, true) : '';

  if (state.failed) {
    setNotice(ui.notice, fleet ? '暂时无法刷新。页面保留上一次同步的车辆数据。' : '暂时无法读取车辆日志，请刷新重试。', true);
    return;
  }
  const quality = [];
  if (fleet?.rejectedRecords) quality.push(`无效记录 ${fleet.rejectedRecords} 条`);
  if (fleet?.duplicateRecords) quality.push(`重复记录 ${fleet.duplicateRecords} 条`);
  if (fleet?.conflictingRecords) quality.push(`冲突记录 ${fleet.conflictingRecords} 条`);
  if (fleet?.skippedFiles) quality.push(`跳过文件 ${fleet.skippedFiles} 个`);
  setNotice(ui.notice, quality.length ? `日志处理 · ${quality.join(' · ')}` : '');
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
    const description = [vehicle.vehicleName, speedText(vehicle)].filter(Boolean).join(' · ');
    const subline = createNode('small', '', description);
    subline.title = `${description} · ${displayTime(vehicle.timestamp, true)}`;
    const label = createNode('strong', '', vehicle.vehicleId);
    label.title = vehicle.vehicleId;
    main.append(label, subline);
    row.append(icon, main, createNode('span', `vehicle-status ${status}`, statusText(vehicle)));
    rows.append(row);
    if (previouslyFocused === vehicle.vehicleId) focusTarget = row;
  }
  if (!vehicles.length) {
    const label = total ? '没有符合条件的车辆' : state.fleet ? '暂无车辆日志' : state.failed ? '暂无可用的车辆数据' : '加载中…';
    rows.append(createNode('p', 'empty', label));
  }
  ui.list.replaceChildren(rows);
  ui.list.scrollTop = scroll;
  focusTarget?.focus({ preventScroll: true });

  const selected = selectedVehicle();
  ui.detail.textContent = selected ? `${lastVehicleStatus(selected)} · 上报于 ${displayTime(selected.timestamp, true)}` : '选择车辆查看位置与轨迹';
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
  ui.mapSubtitle.textContent = track ? `${track.vehicleId} · ${track.points.length} 个 GPS 采样点` : '离线 GPS 坐标网格';
  ui.coordinates.hidden = !vehicle;
  if (vehicle) {
    const accuracy = Number.isFinite(vehicle.accuracyM) ? ` · 精度约 ${Math.round(vehicle.accuracyM)} m` : '';
    ui.coordinates.textContent = `${vehicle.latitude.toFixed(5)}°, ${vehicle.longitude.toFixed(5)}°${accuracy}`;
  }
  map.setFrame({
    vehicles,
    trail: track?.points ?? [],
    times: track?.times ?? [],
    position: state.position,
    selectedId: state.selectedId
  }, refit);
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
  const previousFleet = state.fleet;
  try {
    state.fleet = await requestJson('/api/fleet', AbortSignal.timeout(10_000));
    state.failed = false;
    if (!selectedVehicle()) state.selectedId = '';
  } catch {
    state.failed = true;
  } finally {
    state.fetching = false;
    ui.refresh.disabled = false;
    renderSource();
    renderFleetView(!previousFleet?.vehicles.length);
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
  state.selectedId = id;
  ui.historyVehicle.value = id;
  renderFleetView(hadTrack);
  map.reveal(selectedVehicle());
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
  const controller = new AbortController();
  state.trackRequest = controller;
  state.selectedId = id;
  setNotice(ui.trackNotice, '正在读取轨迹…');
  renderFleetView(hadTrack);
  try {
    const query = params.size ? `?${params}` : '';
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]);
    const result = await requestJson(`/api/vehicles/${encodeURIComponent(id)}/track${query}`, signal);
    if (controller.signal.aborted) return;
    if (!result.points.length) {
      setNotice(ui.trackNotice, '此时间范围内没有 GPS 采样点。');
      return;
    }
    state.track = { ...result, times: result.points.map(point => Date.parse(point.timestamp)) };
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
  const active = location.hash === '#history' ? '#history' : '#overview';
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
