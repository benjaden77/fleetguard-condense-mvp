import { createRealMap } from './real-map.js';
import { createOperationsView } from './intelligence.js';
import { createDispatchView } from './dispatch.js';
import { createOptimizationView } from './optimization.js';
import { createFleetMonitor, englishLabel, reading } from './fleet-monitor.js';
import { createSimulationView } from './simulation.js';

const find = id => document.getElementById(id);
const statusLabels = {
  moving: 'Moving',
  idling: 'Idling',
  parked: 'Parked',
  unknown: 'Unknown'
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
  replay: find('replay-inspector'),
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
  preferRoadPosition: false,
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
        ? 'OpenStreetMap · live GPS'
        : 'Offline GPS grid';
    }
  }
});
const timeFormatter = new Intl.DateTimeFormat('en-GB', { timeStyle: 'medium', hour12: false });
const dateFormatter = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'medium', hour12: false });
const operations = createOperationsView(iso => displayTime(iso, true), selectVehicle);
const dispatch = createDispatchView({ locateVehicle: locateDispatchVehicle });
const optimization = createOptimizationView({ onOrderSelected: id => simulation.setSelectedOrder(id) });
const simulation = createSimulationView({ onOrderSelected: id => optimization.setSelectedShipment(id) });
const monitor = createFleetMonitor({ inspector: find('vehicle-inspector'), trends: find('fleet-trends'), onSelect: selectVehicle });
const roadToggle = createNode('button', 'button neutral', 'Use matched road positions');
roadToggle.type = 'button';
roadToggle.hidden = true;
roadToggle.setAttribute('aria-pressed', 'false');
ui.liveBadge.after(roadToggle);
ui.historyDescription.textContent = `Times use device time zone (${Intl.DateTimeFormat().resolvedOptions().timeZone}). Leave the range blank for all available samples.`;

function displayTime(iso, showDate = false) {
  const date = new Date(iso);
  if (!iso || Number.isNaN(date.getTime())) return 'Time unavailable';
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
  return vehicleIsStale(vehicle) ? 'Stale' : statusLabels[vehicle.status] ?? 'Unknown';
}

function lastVehicleStatus(vehicle) {
  return vehicleIsStale(vehicle) ? `Stale (last ${statusLabels[vehicle.status] ?? 'unknown'})` : statusText(vehicle);
}

function speedText(vehicle) {
  return Number.isFinite(vehicle.speedKmh) ? `${vehicle.speedKmh.toFixed(1)} km/h` : 'Speed unavailable';
}

function headingText(vehicle) {
  if (!Number.isFinite(vehicle.headingDeg)) return '';
  const names = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
  return `${names[Math.round(vehicle.headingDeg / 45) % names.length]} ${Math.round(vehicle.headingDeg)}°`;
}

function offlineText(vehicle) {
  if (!vehicleIsStale(vehicle)) return '';
  const now = Date.parse(state.fleet?.serverTime) + (state.failed ? performance.now() - state.fleetReceivedAt : 0);
  const seconds = Math.floor((now - Date.parse(vehicle.timestamp)) / 1000);
  if (!Number.isFinite(seconds) || seconds < 0) return '';
  return seconds >= 60 ? `No report for ${Math.floor(seconds / 60)} min` : `No report for ${seconds} sec`;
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

function roadReady(point) {
  return Number.isFinite(point?.roadPosition?.latitude) && Number.isFinite(point?.roadPosition?.longitude);
}

function mapPoint(point) {
  if (!state.preferRoadPosition || !roadReady(point)) return point;
  return { ...point, latitude: point.roadPosition.latitude, longitude: point.roadPosition.longitude };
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
  let sourceName = 'Connecting to source';
  let sourceCaption = 'Waiting for fleet data';
  let sourceStatus = ' loading';
  let badgeText = '';
  if (fleet) {
    sourceStatus = '';
    sourceCaption = `${fleet.totalRecords} valid samples`;
    sourceName = demo ? 'Simulated telemetry' : 'Condense logs';
    badgeText = demo ? 'Demo mode' : 'Recorded logs';
  }
  if (live) {
    sourceName = hasArrivals ? 'Live telemetry connected' : 'Live Condense telemetry';
    sourceCaption = hasArrivals ? `${received} samples received` : 'Waiting for first live sample';
    if (quiet) sourceCaption += ` · Quiet for ${Math.floor(arrivalGap / 60_000)} min`;
    sourceStatus = hasArrivals ? (quiet ? ' quiet' : '') : ' loading';
    badgeText = hasArrivals ? 'Live connection' : 'Awaiting live data';
  }
  ui.sourceDot.className = `connection-dot${state.failed ? ' error' : sourceStatus}`;
  ui.sourceName.textContent = state.failed ? 'Sync interrupted' : sourceName;
  ui.sourceCaption.textContent = sourceCaption;
  ui.badge.hidden = !fleet;
  ui.badge.classList.toggle('demo', demo);
  ui.badge.classList.toggle('quiet', live && (!hasArrivals || quiet));
  ui.badge.textContent = badgeText;
  ui.updatedAt.textContent = fleet ? `Last synced ${displayRecentTime(fleet.serverTime, new Date())}` : '';
  ui.updatedAt.title = fleet ? displayTime(fleet.serverTime, true) : '';
  ui.lastArrival.hidden = !live;
  const latestSample = live && fleet.vehicles.reduce(
    (latest, vehicle) => vehicle.timestamp > latest ? vehicle.timestamp : latest, ''
  );
  ui.lastSample.hidden = !live || !latestSample;
  if (live) {
    ui.lastArrival.textContent = fleet.lastReceivedAt ? `Last received ${displayRecentTime(fleet.lastReceivedAt, fleet.serverTime)}` : 'Awaiting first report';
    ui.lastArrival.title = fleet.lastReceivedAt ? `Received by server ${displayTime(fleet.lastReceivedAt, true)}` : '';
    if (latestSample) {
      ui.lastSample.textContent = `Last GPS sample ${displayRecentTime(latestSample, fleet.serverTime)}`;
      ui.lastSample.title = `Vehicle GPS sampled ${displayTime(latestSample, true)}`;
    }
  }

  if (state.failed) {
    setNotice(ui.notice, fleet ? 'Sync interrupted. Showing the last readings.' : 'Fleet service unavailable. Use Refresh to retry.', true);
    return;
  }
  const quality = [];
  if (fleet?.rejectedRecords) quality.push(`${fleet.rejectedRecords} invalid`);
  if (fleet?.duplicateRecords) quality.push(`${fleet.duplicateRecords} duplicates`);
  if (fleet?.conflictingRecords) quality.push(`${fleet.conflictingRecords} conflicts`);
  if (fleet?.skippedFiles) quality.push(`${fleet.skippedFiles} skipped files`);
  if (live && !fleet.vehicles.length && !hasArrivals) {
    setNotice(ui.notice, 'Waiting for the first valid GPS sample from the Condense stream.');
  } else {
    setNotice(ui.notice, quality.length ? `${live ? 'Event processing' : 'Log processing'} · ${quality.join(' · ')}` : '');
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
  ui.count.textContent = state.fleet ? `${vehicles.length} of ${total} vehicles` : state.failed ? 'Unavailable' : 'Loading vehicles';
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
    const description = [englishLabel(vehicle.vehicleName), speedText(vehicle), headingText(vehicle), vehicle.quality?.trusted === false ? 'GPS degraded' : ''].filter(Boolean).join(' · ');
    const subline = createNode('small', '', description);
    subline.title = `${description} · GPS sample ${displayTime(vehicle.timestamp, true)}`;
    const label = createNode('strong', '', vehicle.vehicleId);
    label.title = vehicle.vehicleId;
    main.append(label, subline);
    row.append(icon, main, createNode('span', `vehicle-status ${status}`, statusText(vehicle)));
    rows.append(row);
    if (previouslyFocused === vehicle.vehicleId) focusTarget = row;
  }
  if (!vehicles.length) {
    let label = 'Loading…';
    if (state.failed) label = 'Vehicle data unavailable';
    else if (total) label = 'No matching vehicles';
    else if (state.fleet) label = state.fleet.mode === 'live' ? 'Waiting for reports' : 'No vehicle samples';
    rows.append(createNode('p', 'empty', label));
  }
  ui.list.replaceChildren(rows);
  ui.list.scrollTop = scroll;
  focusTarget?.focus({ preventScroll: true });

  const selected = selectedVehicle();
  const positionInfo = selected?.quality?.trusted === false
    ? selected.positionTimestamp ? ` · Last trusted position ${displayTime(selected.positionTimestamp, true)}` : ' · No trusted position'
    : '';
  ui.detail.textContent = selected
    ? [lastVehicleStatus(selected), offlineText(selected), `GPS sample ${displayTime(selected.timestamp, true)}`].filter(Boolean).join(' · ') + positionInfo
    : 'Select a vehicle to inspect its position and route';
  ui.toTrack.hidden = !selected;
}

function updateHistoryOptions() {
  const vehicles = state.fleet?.vehicles ?? [];
  const nextOptions = vehicles.map(vehicle => [vehicle.vehicleId, englishLabel(vehicle.vehicleName)]);
  const previous = ui.historyVehicle.value;
  const signature = JSON.stringify(nextOptions);
  if (ui.historyVehicle.dataset.options !== signature) {
    const options = nextOptions.map(([id, name]) => new Option(name ? `${id} · ${name}` : id, id));
    ui.historyVehicle.replaceChildren(...(options.length ? options : [new Option('No vehicles', '')]));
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
  const point = mapPoint(vehicle);
  ui.playback.hidden = !track;
  ui.goLive.hidden = !track;
  ui.liveBadge.hidden = Boolean(track);
  ui.mapSubtitle.textContent = track
    ? `${track.vehicleId} · ${track.points.length} ${track.trustedOnly ? 'trusted ' : ''}GPS samples`
  : map.mode === 'real'
    ? 'OpenStreetMap · live GPS'
    : 'Offline GPS grid';
  ui.mapEmpty.textContent = state.fleet?.mode === 'live' && !state.fleet.vehicles.length && !state.failed
    ? 'Waiting for GPS samples'
    : 'No GPS positions available';
  const hasPosition = Number.isFinite(vehicle?.latitude) && Number.isFinite(vehicle?.longitude);
  ui.followVehicle.hidden = Boolean(track) || !hasPosition;
  ui.followVehicle.setAttribute('aria-pressed', state.following);
  roadToggle.hidden = track ? !track.matched.length : !vehicles.some(roadReady);
  roadToggle.setAttribute('aria-pressed', state.preferRoadPosition);
  ui.coordinates.hidden = !hasPosition;
  if (hasPosition) {
    const accuracy = Number.isFinite(vehicle.accuracyM) ? ` · accuracy approx. ${Math.round(vehicle.accuracyM)} m` : '';
    const provenance = point !== vehicle ? ` · matched road position${Number.isFinite(vehicle.roadPosition.distanceM) ? ` · offset ${reading(vehicle.roadPosition.distanceM, 'm')}` : ''}` : '';
    ui.coordinates.textContent = `${point.latitude.toFixed(5)}°, ${point.longitude.toFixed(5)}°${accuracy}${provenance}`;
  }
  const positions = state.preferRoadPosition ? vehicles.map(mapPoint) : vehicles;
  map.setFrame({
    vehicles: state.failed ? positions.map(vehicle => ({ ...vehicle, stale: vehicleIsStale(vehicle) })) : positions,
    trail: track ? state.preferRoadPosition ? track.alignedPoints : track.points : [],
    times: track?.times ?? [],
    position: state.position,
    selectedId: state.selectedId
  }, refit);
  if (state.following && !track && hasPosition) map.reveal(point);
}

function renderFleetView(refit = false) {
  const vehicles = filteredVehicles();
  renderStats();
  renderList(vehicles);
  updateHistoryOptions();
  renderMap(vehicles, refit);
  monitor.update(state.fleet, state.selectedId, state.failed);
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
      state.selectedId = state.fleet?.vehicles?.[0]?.vehicleId ?? '';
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
  ui.play.setAttribute('aria-label', 'Play historical route');
  ui.play.title = 'Play';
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
  if (!state.fleet?.vehicles.some(vehicle => vehicle.vehicleId === id)) return;
  const hadTrack = Boolean(state.track);
  exitHistory();
  if (state.selectedId !== id) state.following = false;
  state.selectedId = id;
  ui.historyVehicle.value = id;
  renderFleetView(hadTrack);
  map.reveal(mapPoint(selectedVehicle()));
}

function locateDispatchVehicle(id) {
  state.filter = 'all';
  ui.search.value = '';
  selectVehicle(id);
  if (location.hash !== '#overview') {
    history.pushState(null, '', '#overview');
    highlightNavigation(false);
  }
  ui.mapPanel.scrollIntoView({ block: 'start' });
  find('fit-map').focus({ preventScroll: true });
}

function showPosition(position) {
  state.position = position;
  const point = state.track.points[position];
  ui.trackPosition.value = (state.track.times[position] - state.track.times[0]) / 1000;
  const timestamp = displayTime(point.timestamp, true);
  ui.trackPosition.setAttribute('aria-valuetext', timestamp);
  ui.pointTime.textContent = timestamp;
  ui.pointDetail.textContent = `${position + 1} / ${state.track.points.length} · ${speedText(point)} · ${statusText(point)}`;
  if (ui.replay) {
    const readings = ui.replay.querySelector('.replay-readings');
    readings.replaceChildren(...[
      `Speed ${reading(point.speedKmh, 'km/h')}`, `Fuel ${reading(point.fuelLevelPct, '%')}`,
      `Flow ${reading(point.fuelConsumptionLph, 'L/h')}`, `Status ${statusText(point)}`
    ].map(value => createNode('span', '', value)));
    for (const button of ui.replay.querySelectorAll('button[data-sample]')) {
      button.setAttribute('aria-current', Number(button.dataset.sample) === position ? 'true' : 'false');
    }
  }
  renderMap(filteredVehicles(), false);
}

function nearestSample(times, target) {
  let left = 0;
  let right = times.length - 1;
  while (left < right) {
    const middle = Math.floor((left + right) / 2);
    if (times[middle] < target) left = middle + 1;
    else right = middle;
  }
  return left > 0 && target - times[left - 1] <= times[left] - target ? left - 1 : left;
}

function replayEvents(track, events) {
  if (!ui.replay) return;
  const readings = createNode('div', 'replay-readings');
  const list = createNode('div', 'replay-events');
  list.setAttribute('aria-label', 'Replay event markers');
  const markers = new Map();
  const labels = { harsh_braking: 'Harsh braking', harsh_acceleration: 'Harsh acceleration',
    prolonged_idle: 'Prolonged idle', gps_quality: 'GPS quality anomaly', unexpected_stop: 'Unexpected stop',
    route_deviation: 'Route deviation', overspeed: 'Speeding' };
  const first = track.times[0];
  const last = track.times.at(-1);
  for (const event of events ?? []) {
    const stamp = Date.parse(event.timestamp);
    if (event.vehicleId !== track.vehicleId || event.phase === 'resolved' || !labels[event.type] || stamp < first || stamp > last) continue;
    const index = nearestSample(track.times, stamp);
    markers.set(`${index}:${event.type}`, [index, labels[event.type]]);
  }
  for (const [index, point] of track.points.entries()) {
    const previous = track.points[index - 1];
    if (point.status === 'idling' && previous?.status !== 'idling') markers.set(`${index}:idle`, [index, 'Idling']);
  }
  const sorted = [...markers.values()].sort((a, b) => a[0] - b[0]);
  for (const [index, label] of sorted) {
    const button = createNode('button', '', `${label} · ${displayTime(track.points[index].timestamp)}`);
    button.type = 'button';
    button.dataset.sample = index;
    button.addEventListener('click', () => {
      stopPlayback();
      showPosition(index);
    });
    list.append(button);
  }
  if (!sorted.length) list.append(createNode('span', 'fleet-monitor-note', 'No marked events in this track.'));
  ui.replay.replaceChildren(readings, list);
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
  ui.play.setAttribute('aria-label', 'Pause historical route');
  ui.play.title = 'Pause';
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
      setNotice(ui.trackNotice, 'Enter a valid date and time.', true);
      return;
    }
    params.set(name, date.toISOString());
  }
  if (params.has('start') && params.has('end') && params.get('start') > params.get('end')) {
    setNotice(ui.trackNotice, 'End time must follow start time.', true);
    return;
  }
  const hadTrack = Boolean(state.track);
  exitHistory();
  state.following = false;
  const controller = new AbortController();
  state.trackRequest = controller;
  state.selectedId = id;
  setNotice(ui.trackNotice, 'Loading route…');
  renderFleetView(hadTrack);
  try {
    const query = params.size ? `?${params}` : '';
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]);
    const result = await requestJson(`./api/vehicles/${encodeURIComponent(id)}/track${query}`, signal);
    if (controller.signal.aborted) return;
    const usable = (result.points ?? []).map(point => [point, Date.parse(point.timestamp)])
      .filter(([point, stamp]) => Number.isFinite(stamp) && Number.isFinite(point.latitude) && Number.isFinite(point.longitude))
      .sort((a, b) => a[1] - b[1])
      .filter(([, stamp], index, rows) => index === 0 || stamp !== rows[index - 1][1]);
    if (!usable.length) {
      setNotice(ui.trackNotice, trustedOnly ? 'No trusted GPS samples in this time range.' : 'No GPS samples in this time range.');
      return;
    }
    const points = usable.map(([point]) => point);
    const times = usable.map(([, stamp]) => stamp);
    state.track = {
      ...result, points, trustedOnly, times, matched: points.filter(roadReady),
      alignedPoints: points.map(point => roadReady(point)
        ? { ...point, latitude: point.roadPosition.latitude, longitude: point.roadPosition.longitude } : point)
    };
    ui.trackPosition.step = 'any';
    ui.trackPosition.max = (times.at(-1) - times[0]) / 1000;
    ui.trackPosition.disabled = points.length < 2;
    ui.play.disabled = points.length < 2;
    ui.restart.disabled = points.length < 2;
    setNotice(ui.trackNotice, '');
    replayEvents(state.track, state.intelligence?.events);
    renderMap(filteredVehicles(), true);
    showPosition(0);
    ui.mapPanel.scrollIntoView({ block: 'start' });
    (ui.play.disabled ? ui.goLive : ui.play).focus({ preventScroll: true });
  } catch {
    if (!controller.signal.aborted) setNotice(ui.trackNotice, 'Could not load the vehicle route. Try again.', true);
  } finally {
    if (state.trackRequest === controller) {
      state.trackRequest = null;
      updateHistoryOptions();
    }
  }
}

function highlightNavigation(scroll = true) {
  const active = ['#optimization', '#history', '#operations', '#dispatch', '#overview'].includes(location.hash) ? location.hash : '#simulation';
  const planning = active === '#optimization';
  const simulationActive = active === '#simulation';
  const overview = active === '#overview';
  const replay = active === '#history';
  const primary = document.querySelector('.primary-grid');
  const pageHeader = document.querySelector('.page-header');
  find('optimization').hidden = !planning;
  find('simulation').hidden = !simulationActive;
  find('overview').hidden = planning || simulationActive;
  const visible = {
    '#dispatch': active === '#dispatch',
    '#operations': active === '#operations',
    '#history': replay,
    '#vehicle-inspector': overview,
    '.stats': overview,
    '.primary-grid': overview || replay,
    '.fleet-panel': overview
  };
  for (const [selector, show] of Object.entries(visible)) document.querySelector(selector).hidden = !show;
  primary.classList.toggle('replay-map-layout', replay);
  if (replay && ui.history.nextElementSibling !== primary) primary.before(ui.history);
  const pages = {
    '#overview': ['Fleet overview', 'Inspect reported vehicle positions and current telemetry.'],
    '#dispatch': ['Dispatch', 'Manage freight assignments and exceptions.'],
    '#operations': ['Operations', 'Review telemetry trends, GPS quality, alerts and operating time.'],
    '#history': ['Replay', 'Replay a recorded route and inspect telemetry along the timeline.']
  };
  if (pages[active]) {
    const [title, description] = pages[active];
    pageHeader.querySelector('h1').textContent = title;
    pageHeader.querySelector('p').textContent = description;
  }
  if (overview && (state.track || state.trackRequest)) {
    exitHistory();
    renderFleetView(true);
  } else if (!replay && state.timer !== null) {
    stopPlayback();
  }
  optimization.setVisible(planning);
  simulation.setVisible(simulationActive);
  monitor.setVisible(active === '#operations' ? 'operations' : active === '#overview' ? 'overview' : '');
  if (!planning && !simulationActive && scroll) {
    requestAnimationFrame(() => {
      if (active === location.hash) find('overview').scrollIntoView({ block: 'start' });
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
find('fit-map').addEventListener('click', () => {
  if (state.track) {
    map.fit();
    return;
  }
  state.following = false;
  state.filter = 'all';
  ui.search.value = '';
  renderFleetView(true);
});
roadToggle.addEventListener('click', () => {
  state.preferRoadPosition = !state.preferRoadPosition;
  renderMap(filteredVehicles(), false);
});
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
  if (!state.track) return;
  stopPlayback();
  const target = state.track.times[0] + Number(ui.trackPosition.value) * 1000;
  showPosition(nearestSample(state.track.times, target));
});
document.addEventListener('fleetguard:geography-changed', refreshFleet);
window.addEventListener('hashchange', highlightNavigation);
highlightNavigation();
renderFleetView();
refreshFleet();
