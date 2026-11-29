const timeAxis = new Intl.DateTimeFormat('en-GB', {
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
});
const preciseTime = new Intl.DateTimeFormat('en-GB', {
  dateStyle: 'medium', timeStyle: 'medium', hourCycle: 'h23'
});
const numeric = new Intl.NumberFormat('en-US', { maximumFractionDigits: 1 });
const intervalLabels = { 60: '60 seconds', 300: '5 minutes', 900: '15 minutes', 1800: '30 minutes', 3600: '60 minutes' };
const historyMs = 3600000;
const baseCharts = [
  { title: 'Speed', unit: 'km/h', fields: [['speedKmh', 'Speed']], min: 0 },
  { title: 'Fuel level', unit: '%', fields: [['fuelLevelPct', 'Fuel level']], min: 0, max: 100 },
  { title: 'Fuel flow', unit: 'L/h', fields: [['fuelConsumptionLph', 'Fuel flow']], min: 0 }
];
const healthCharts = [
  { title: 'Engine speed', unit: 'RPM', fields: [['engineRpm', 'Engine speed']], min: 0 },
  { title: 'Engine and coolant temperature', unit: '°C', fields: [['engineTempC', 'Engine'], ['coolantTempC', 'Coolant']] },
  { title: 'Battery voltage', unit: 'V', fields: [['batteryVoltage', 'Battery']] },
  { title: 'Tire pressure', unit: 'PSI', fields: [['tyrePressureFrontPsi', 'Front'], ['tyrePressureRearPsi', 'Rear']] }
];
const seriesColors = ['#19674e', '#2764a7'];
export const motionLabels = { moving: 'Moving', idling: 'Idling', parked: 'Parked', unknown: 'Unknown' };

export function englishLabel(value, fallback = '') {
  if (typeof value !== 'string') return fallback;
  const text = value.trim();
  return text && !/\p{Script=Han}/u.test(text) ? text : fallback;
}

export function sourceLabel(mode) {
  return ({ demo: 'Simulated vehicle telemetry', live: 'Live Condense telemetry', logs: 'Recorded telemetry logs' })[mode]
    ?? 'Vehicle telemetry';
}

function element(tag, text = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

export function reading(value, unit = '') {
  if (!Number.isFinite(value)) return 'Not reported';
  return numeric.format(value) + (unit === '%' ? '%' : unit ? ` ${unit}` : '');
}

function timeText(value) {
  return Number.isFinite(value) ? preciseTime.format(value) : 'Not reported';
}

function sampledAt(value) {
  const epoch = Date.parse(value);
  return Number.isFinite(epoch) ? timeText(epoch) : 'Not reported';
}

function setOptions(select, vehicles) {
  const selected = select.value;
  const options = vehicles.map(vehicle => {
    const name = englishLabel(vehicle.vehicleName);
    return [vehicle.vehicleId, name && name !== vehicle.vehicleId ? `${vehicle.vehicleId} · ${name}` : vehicle.vehicleId];
  });
  const signature = JSON.stringify(options);
  if (signature !== select.dataset.vehicles) {
    select.dataset.vehicles = signature;
    select.replaceChildren(...(options.length ? options.map(([id, label]) => new Option(label, id)) : [new Option('No vehicles', '')]));
    if (options.some(([id]) => id === selected)) select.value = selected;
  }
  select.disabled = options.length === 0;
}

function detailsList(entries) {
  const list = element('dl', '', 'fleet-monitor-facts');
  for (const [label, value] of entries) {
    const group = element('div');
    group.append(element('dt', label), element('dd', value));
    list.append(group);
  }
  return list;
}

function gauge(title, value, unit, maximum) {
  const item = element('div', '', 'fleet-gauge');
  const label = element('div');
  label.append(element('span', title), element('strong', reading(value, unit)));
  item.append(label);
  if (Number.isFinite(value)) {
    const meter = element('meter');
    meter.max = maximum;
    meter.value = Math.min(maximum, Math.max(0, value));
    meter.setAttribute('aria-label', title);
    item.append(meter);
  }
  return item;
}

function renderInspector(target, vehicle, mode, failed) {
  if (!vehicle) {
    target.replaceChildren(element('p', 'Vehicle telemetry will appear when the first sample is available.', 'fleet-monitor-note'));
    return;
  }
  const coordinates = Number.isFinite(vehicle.latitude) && Number.isFinite(vehicle.longitude)
    ? `${vehicle.latitude.toFixed(5)}°, ${vehicle.longitude.toFixed(5)}°` : 'Not reported';
  const gps = vehicle.quality?.trusted === true ? 'Trusted' : vehicle.quality?.trusted === false ? 'Degraded' : 'Not rated';
  const age = vehicle.stale ? 'Stale · last reported readings' : failed ? 'Connection interrupted · last reported readings' : 'Latest reported readings';
  const gauges = element('div', '', 'fleet-gauges');
  gauges.append(gauge('Speed', vehicle.speedKmh, 'km/h', Math.max(120, vehicle.speedKmh || 0)), gauge('Fuel level', vehicle.fuelLevelPct, '%', 100));
  const matched = vehicle.roadPosition;
  const road = Number.isFinite(matched?.latitude) && Number.isFinite(matched?.longitude)
    ? `${matched.latitude.toFixed(5)}°, ${matched.longitude.toFixed(5)}° · offset ${reading(matched.distanceM, 'm')}` : 'No confident match';
  target.replaceChildren(
    element('p', `${age} · ${sourceLabel(mode)}`, 'fleet-monitor-note'),
    gauges,
    detailsList([
      ['Motion', vehicle.stale ? 'Stale' : motionLabels[vehicle.status] ?? 'Unknown'],
      ['Speed', reading(vehicle.speedKmh, 'km/h')], ['Heading', reading(vehicle.headingDeg, '°')],
      ['Ignition', vehicle.ignition === true ? 'On' : vehicle.ignition === false ? 'Off' : 'Not reported'],
      ['Fuel level', reading(vehicle.fuelLevelPct, '%')], ['Fuel flow', reading(vehicle.fuelConsumptionLph, 'L/h')],
      ['Engine speed', reading(vehicle.engineRpm, 'RPM')], ['Engine temperature', reading(vehicle.engineTempC, '°C')],
      ['Coolant temperature', reading(vehicle.coolantTempC, '°C')], ['Battery voltage', reading(vehicle.batteryVoltage, 'V')],
      ['Front tire pressure', reading(vehicle.tyrePressureFrontPsi, 'PSI')], ['Rear tire pressure', reading(vehicle.tyrePressureRearPsi, 'PSI')],
      ['Odometer', reading(vehicle.odometerKm, 'km')], ['Trip distance', reading(vehicle.tripDistanceKm, 'km')],
      ['GPS quality', gps], ['GPS accuracy', reading(vehicle.accuracyM, 'm')],
      [vehicle.quality ? 'Last trusted coordinates' : 'Reported coordinates', coordinates], ['Matched road position', road],
      ['Position timestamp', sampledAt(vehicle.positionTimestamp ?? (vehicle.quality ? null : vehicle.timestamp))],
      ['Telemetry timestamp', sampledAt(vehicle.timestamp)]
    ])
  );
}

function chartRange(points, definition) {
  const values = points.flatMap(point => point.values.filter(Number.isFinite));
  if (!values.length) return null;
  const low = Math.min(...values);
  const high = Math.max(...values);
  const padding = Math.max(1, (high - low) * .15);
  return [definition.min ?? Math.floor(low - padding), definition.max ?? Math.ceil(high + padding)];
}

function maximumGap(points) {
  const intervals = points.slice(1).map((point, index) => point.time - points[index].time).filter(delta => delta > 0).sort((a, b) => a - b);
  const middle = intervals[Math.floor(intervals.length / 2)] ?? 10000;
  return Math.min(30000, Math.max(3000, middle * 3));
}

function chartPoints(observations, definition, start, end) {
  return observations
    .filter(point => point.time >= start && point.time <= end)
    .map(point => ({ time: point.time, values: definition.fields.map(([key]) => point[key]) }));
}

function createChart(definition) {
  const card = element('article', '', 'fleet-chart');
  const header = element('header', '', 'fleet-chart-heading');
  header.append(element('h3', definition.title), element('span', definition.unit));
  const stats = element('p', '', 'fleet-chart-stats');
  stats.hidden = true;
  const keys = element('div', '', 'fleet-chart-keys');
  for (const [index, [, label]] of definition.fields.entries()) {
    const item = element('span', label);
    item.style.setProperty('--series-color', seriesColors[index]);
    keys.append(item);
  }
  const plot = element('div', '', 'fleet-chart-plot');
  const canvas = element('canvas');
  canvas.tabIndex = 0;
  canvas.setAttribute('aria-label', `${definition.title} by time in ${definition.unit}. Use arrow keys to explore samples.`);
  const missing = element('p', 'This source did not report samples in this window.', 'fleet-chart-empty');
  plot.append(canvas, missing);
  const cursorText = element('p', '', 'fleet-chart-cursor');
  card.append(header, keys, plot, stats, cursorText);
  let data = [];
  let bounds;
  let focusIndex = -1;
  let intervalStart = 0;
  let intervalEnd = 1;
  const margin = { left: 43, right: 14, top: 12, bottom: 35 };

  function draw() {
    const width = Math.round(canvas.clientWidth);
    const height = Math.round(canvas.clientHeight);
    const context = canvas.getContext('2d');
    if (!context || width <= margin.left + margin.right || height <= margin.top + margin.bottom) return;
    const scale = Math.min(2, window.devicePixelRatio || 1);
    if (canvas.width !== Math.round(width * scale) || canvas.height !== Math.round(height * scale)) {
      canvas.width = Math.round(width * scale);
      canvas.height = Math.round(height * scale);
    }
    context.setTransform(scale, 0, 0, scale, 0, 0);
    context.clearRect(0, 0, width, height);
    const left = margin.left;
    const bottom = height - margin.bottom;
    const x = value => left + (width - left - margin.right) * (value - intervalStart) / (intervalEnd - intervalStart);
    const y = value => bottom - (bottom - margin.top) * (value - bounds[0]) / (bounds[1] - bounds[0]);
    context.font = '11px system-ui, sans-serif';
    context.textBaseline = 'middle';
    context.fillStyle = '#53695f';
    context.strokeStyle = '#dce7e1';
    context.lineWidth = 1;
    if (bounds) {
      for (let index = 0; index <= 3; index++) {
        const value = bounds[0] + (bounds[1] - bounds[0]) * index / 3;
        const pixel = y(value);
        context.textAlign = 'right';
        context.fillText(numeric.format(value), left - 6, pixel);
        context.beginPath();
        context.moveTo(left, pixel);
        context.lineTo(width - margin.right, pixel);
        context.stroke();
      }
    }
    context.strokeStyle = '#a8b9af';
    context.beginPath();
    context.moveTo(left, margin.top);
    context.lineTo(left, bottom);
    context.lineTo(width - margin.right, bottom);
    context.stroke();
    context.textBaseline = 'top';
    for (const [index, ratio] of [0, .5, 1].entries()) {
      context.textAlign = ['left', 'center', 'right'][index];
      const stamp = intervalStart + (intervalEnd - intervalStart) * ratio;
      context.fillText(timeAxis.format(stamp), x(stamp), bottom + 6);
    }
    context.textAlign = 'center';
    context.fillText('Time (local)', x((intervalStart + intervalEnd) / 2), bottom + 21);
    if (!bounds) return;
    const gap = maximumGap(data);
    for (const [index] of definition.fields.entries()) {
      context.strokeStyle = seriesColors[index];
      context.lineWidth = 2;
      context.beginPath();
      let previous;
      for (const point of data) {
        const value = point.values[index];
        if (!Number.isFinite(value)) {
          previous = null;
          continue;
        }
        if (!previous || point.time - previous.time > gap) context.moveTo(x(point.time), y(value));
        else context.lineTo(x(point.time), y(value));
        previous = point;
      }
      context.stroke();
      context.fillStyle = seriesColors[index];
      for (const [pointIndex, point] of data.entries()) {
        const value = point.values[index];
        if (!Number.isFinite(value)) continue;
        const connected = [data[pointIndex - 1], data[pointIndex + 1]]
          .some(neighbor => Number.isFinite(neighbor?.values[index]) && Math.abs(neighbor.time - point.time) <= gap);
        if (connected && data.length > 80) continue;
        context.beginPath();
        context.arc(x(point.time), y(value), connected ? 1.5 : 2.5, 0, Math.PI * 2);
        context.fill();
      }
    }
    const focused = data[focusIndex];
    if (focused) {
      context.beginPath();
      context.moveTo(x(focused.time), margin.top);
      context.lineTo(x(focused.time), bottom);
      context.lineWidth = 1;
      context.strokeStyle = '#50695c';
      context.stroke();
    }
  }

  function focus(index) {
    focusIndex = index;
    const point = data[index];
    cursorText.textContent = point
      ? `${timeText(point.time)} · ${definition.fields.map(([, label], fieldIndex) => `${label}: ${reading(point.values[fieldIndex], definition.unit)}`).join(' · ')}`
      : data.length && bounds ? 'Hover or use the arrow keys to inspect a sample.' : 'No numeric readings in this window.';
    draw();
  }

  canvas.addEventListener('pointermove', event => {
    const rect = canvas.getBoundingClientRect();
    const ratio = (event.clientX - rect.left - margin.left) / Math.max(1, rect.width - margin.left - margin.right);
    const target = intervalStart + (intervalEnd - intervalStart) * Math.min(1, Math.max(0, ratio));
    let index = data.findIndex(point => point.time >= target);
    if (index === -1) index = data.length - 1;
    else if (index > 0 && Math.abs(data[index - 1].time - target) < Math.abs(data[index].time - target)) index--;
    if (index !== focusIndex) focus(index);
  });
  canvas.addEventListener('pointerleave', () => focus(-1));
  canvas.addEventListener('blur', () => focus(-1));
  canvas.addEventListener('keydown', event => {
    if (!data.length || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const index = event.key === 'Home' ? 0 : event.key === 'End' ? data.length - 1
      : event.key === 'ArrowLeft' ? Math.max(0, focusIndex - 1) : Math.min(data.length - 1, focusIndex + 1);
    focus(index);
  });
  if (typeof ResizeObserver !== 'undefined') new ResizeObserver(draw).observe(canvas);
  return {
    card,
    health: healthCharts.includes(definition),
    update(observations, start, end) {
      const timestamp = data[focusIndex]?.time;
      data = chartPoints(observations, definition, start, end);
      intervalStart = start;
      intervalEnd = end;
      bounds = chartRange(data, definition);
      missing.hidden = Boolean(bounds);
      canvas.tabIndex = bounds ? 0 : -1;
      if (definition.fields[0][0] === 'speedKmh') {
        const values = data.map(point => point.values[0]).filter(Number.isFinite);
        const { min, max, sum } = values.reduce((summary, value) => ({
          min: Math.min(summary.min, value), max: Math.max(summary.max, value), sum: summary.sum + value
        }), { min: Infinity, max: -Infinity, sum: 0 });
        stats.hidden = !values.length;
        stats.textContent = values.length ? [
          ['Latest', values.at(-1)], ['Min', min], ['Max', max], ['Sample mean', sum / values.length]
        ].map(([label, value]) => `${label} ${reading(value, definition.unit)}`).join(' · ') : '';
      }
      focus(timestamp !== undefined ? data.findIndex(point => point.time === timestamp) : -1);
    }
  };
}

export function createFleetMonitor({ inspector, trends, onSelect }) {
  if (!inspector || !trends) return { update() {}, setVisible() {} };
  const form = element('label', 'Vehicle', 'fleet-monitor-select');
  const detailsSelect = element('select');
  form.append(detailsSelect);
  const body = element('div');
  const inspectorHeader = element('header', '', 'fleet-monitor-toolbar');
  inspectorHeader.append(element('h2', 'Vehicle details'), form);
  inspector.append(inspectorHeader, body);
  const glance = element('details', '', 'fleet-monitor-glance');
  glance.append(element('summary', 'Last 60 seconds'));
  const overviewCharts = [baseCharts[0], baseCharts[1], healthCharts[1]].map(createChart);
  const glanceGrid = element('div', '', 'fleet-chart-grid');
  glanceGrid.append(...overviewCharts.map(chart => chart.card));
  const more = element('a', 'Open detailed telemetry trends', 'fleet-monitor-link');
  more.href = '#operations';
  glance.append(glanceGrid, more);
  inspector.append(glance);
  const charts = [...baseCharts, ...healthCharts].map(createChart);
  const chartGrid = element('div', '', 'fleet-chart-grid');
  chartGrid.append(...charts.map(chart => chart.card));
  const header = element('header', '', 'fleet-monitor-toolbar');
  const heading = element('div');
  const source = element('p', '', 'fleet-monitor-note');
  heading.append(element('h2', 'Telemetry trends'), source);
  const controls = element('div', '', 'fleet-monitor-controls');
  const trendVehicle = element('label', 'Vehicle', 'fleet-monitor-select');
  const trendSelect = element('select');
  trendVehicle.append(trendSelect);
  const trendWindow = element('label', 'Time window', 'fleet-monitor-select');
  const windowSelect = element('select');
  windowSelect.append(...Object.entries(intervalLabels).map(([seconds, label]) => new Option(label, seconds)));
  windowSelect.value = '300';
  trendWindow.append(windowSelect);
  const health = element('button', 'Show health charts', 'button neutral');
  health.type = 'button';
  health.setAttribute('aria-pressed', 'false');
  controls.append(trendVehicle, trendWindow, health);
  header.append(heading, controls);
  const status = element('p', '', 'fleet-monitor-note');
  status.setAttribute('role', 'status');
  trends.append(header, status, chartGrid);

  let fleet;
  let observations = [];
  let controller;
  let activeVehicle = '';
  let sampleStamp = '';
  let stopTime = 0;
  let detailSignature = '';
  let failed = false;
  let view = '';
  let showHealth = false;
  let nextFetch = 0;
  let lastLoadedThrough = 0;

  function renderCharts() {
    if (!stopTime) return;
    for (const chart of charts) {
      chart.card.hidden = !activeVehicle || (chart.health && !showHealth);
      if (!chart.card.hidden) chart.update(observations, stopTime - Number(windowSelect.value) * 1000, stopTime);
    }
    glance.hidden = !activeVehicle;
    if (view === 'overview' && glance.open) {
      for (const chart of overviewCharts) chart.update(observations, stopTime - 60000, stopTime);
    }
  }

  async function loadCharts(reset = false) {
    if (!(view === 'operations' || (view === 'overview' && glance.open)) || !activeVehicle || !stopTime) return;
    const serverTime = Date.parse(fleet?.simulationTime ?? fleet?.serverTime);
    if (!Number.isFinite(serverTime)) return;
    if (!reset && (controller || performance.now() < nextFetch)) return;
    if (reset && controller) controller.abort();
    const request = new AbortController();
    controller = request;
    const start = lastLoadedThrough ? Math.max(serverTime - historyMs, lastLoadedThrough - 30000) : serverTime - historyMs;
    const criteria = new URLSearchParams({ trusted: '1',
      start: new Date(start).toISOString(), end: new Date(serverTime).toISOString() });
    if (!observations.length) status.textContent = 'Loading trusted telemetry…';
    try {
      const response = await fetch(`./api/vehicles/${encodeURIComponent(activeVehicle)}/track?${criteria}`, {
        cache: 'no-store', signal: AbortSignal.any([request.signal, AbortSignal.timeout(10000)])
      });
      if (!response.ok) throw new Error('Track unavailable');
      const body = await response.json();
      if (request.signal.aborted) return;
      if (!Array.isArray(body.points)) throw new Error('Track unavailable');
      const latest = new Map(observations.filter(point => point.time >= serverTime - historyMs).map(point => [point.time, point]));
      for (const point of body.points) {
        const timestamp = Date.parse(point.timestamp);
        if (Number.isFinite(timestamp)) latest.set(timestamp, { ...point, time: timestamp });
      }
      lastLoadedThrough = serverTime;
      observations = [...latest.values()].sort((a, b) => a.time - b.time);
      status.textContent = observations.length
        ? `Trusted location samples · Device time zone: ${Intl.DateTimeFormat().resolvedOptions().timeZone}`
        : 'There are no trusted samples in the available 60-minute history.';
    } catch {
      if (!request.signal.aborted) status.textContent = observations.length
        ? 'Trends could not refresh. The last loaded samples remain visible.'
        : 'Vehicle trends are unavailable from this source.';
    } finally {
      if (controller === request) {
        controller = null;
        nextFetch = performance.now() + 10000;
        renderCharts();
      }
    }
  }

  function select(id) {
    if (!fleet) return;
    if (id === activeVehicle) return;
    activeVehicle = id;
    sampleStamp = '';
    observations = [];
    lastLoadedThrough = 0;
    if (controller) {
      controller.abort();
      controller = null;
    }
    renderCharts();
    if (id) void loadCharts(true);
    else status.textContent = 'Select an available vehicle to inspect its history.';
  }

  detailsSelect.addEventListener('change', () => onSelect(detailsSelect.value));
  trendSelect.addEventListener('change', () => onSelect(trendSelect.value));
  glance.addEventListener('toggle', () => {
    if (glance.open) {
      renderCharts();
      void loadCharts(true);
    }
  });
  windowSelect.addEventListener('change', renderCharts);
  health.addEventListener('click', () => {
    showHealth = !showHealth;
    health.textContent = showHealth ? 'Hide health charts' : 'Show health charts';
    health.setAttribute('aria-pressed', showHealth);
    renderCharts();
  });

  return {
    update(snapshot, selectedId, fetchFailed) {
      fleet = snapshot;
      failed = fetchFailed;
      const vehicles = fleet?.vehicles ?? [];
      const serverTime = Date.parse(fleet?.simulationTime ?? fleet?.serverTime);
      if (Number.isFinite(serverTime)) stopTime = serverTime;
      setOptions(detailsSelect, vehicles);
      setOptions(trendSelect, vehicles);
      const vehicle = vehicles.find(item => item.vehicleId === selectedId);
      if (vehicle) detailsSelect.value = trendSelect.value = vehicle.vehicleId;
      source.textContent = sourceLabel(fleet?.mode);
      const signature = JSON.stringify([vehicle, fleet?.mode, failed]);
      if (signature !== detailSignature) {
        detailSignature = signature;
        renderInspector(body, vehicle, fleet?.mode, failed);
      }
      if (!vehicle && vehicles.length) {
        detailsSelect.selectedIndex = trendSelect.selectedIndex = -1;
        status.textContent = 'Select a vehicle to inspect its history.';
      }
      select(vehicle?.vehicleId ?? '');
      if (vehicle && vehicle.timestamp !== sampleStamp) {
        sampleStamp = vehicle.timestamp;
        void loadCharts();
      }
      if (view) renderCharts();
    },
    setVisible(next) {
      if (next === view) return;
      view = next;
      if (view) {
        renderCharts();
        void loadCharts(true);
      } else if (controller) {
        controller.abort();
        controller = null;
      }
    }
  };
}
