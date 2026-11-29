import { englishLabel } from './fleet-monitor.js';

const qualityLabels = {
  duplicate_timestamp: 'Duplicate sample', conflicting_duplicate: 'Conflicting duplicate sample',
  out_of_order: 'Out-of-order sample', low_gps_accuracy: 'Low GPS accuracy', impossible_gps_jump: 'Implausible GPS jump',
  stationary_travel_conflict: 'Stationary GPS drift', frozen_gps_while_moving: 'Frozen GPS while moving',
  reported_speed_travel_conflict: 'Reported speed and movement disagree', odometer_discontinuity: 'Odometer discontinuity'
};
const eventLabels = {
  gps_quality: 'Degraded GPS', overspeed: 'Speeding', prolonged_idle: 'Prolonged idle',
  unexpected_stop: 'Unexpected stop', prolonged_parking: 'Prolonged parking', offline: 'GPS offline', harsh_acceleration: 'Harsh acceleration',
  harsh_braking: 'Harsh braking', engine_overtemperature: 'High engine temperature',
  coolant_overtemperature: 'High coolant temperature', front_tyre_low_pressure: 'Low front tire pressure',
  rear_tyre_low_pressure: 'Low rear tire pressure', geofence_enter: 'Geofence entry',
  geofence_exit: 'Geofence exit', restricted_zone: 'Restricted zone entry', route_deviation: 'Route deviation',
  trip_started: 'Trip started', trip_ended: 'Trip ended'
};
const phases = { started: 'Started', resolved: 'Resolved', occurred: 'One-time event' };
const levels = { normal: 'Normal', low: 'Low', medium: 'Medium', high: 'High', warning: 'Warning', critical: 'Critical', notice: 'Info', info: 'Info' };
const endReasons = { ignition_off: 'Ignition off', extended_stop: 'Prolonged parking', telemetry_gap: 'Telemetry gap' };
const zoneCategories = { general: 'General zone', stop: 'Planned stop', restricted: 'Restricted zone' };
const numberFormatter = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 });
const listLimit = 5;

function displayNumber(value, unit = '') {
  return Number.isFinite(value) ? numberFormatter.format(value) + unit : '—';
}

function duration(value) {
  if (!Number.isFinite(value)) return '—';
  const seconds = Math.floor(Math.max(0, value));
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds % 3600 / 60);
  if (hours) return `${hours} hr ${minutes} min`;
  if (minutes) return `${minutes} min ${seconds % 60} sec`;
  return `${seconds} sec`;
}

function element(tag, text, className = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function description(rows) {
  const list = element('dl', '', 'operations-metrics');
  for (const [label, value] of rows) {
    const item = element('div', '');
    item.append(element('dt', label), element('dd', value));
    list.append(item);
  }
  return list;
}

function note(text) {
  return element('p', text, 'operations-note');
}

function humanCode(value, fallback = 'Unspecified') {
  return englishLabel(value, fallback).replaceAll('_', ' ').replace(/^./, character => character.toUpperCase());
}

function listing(rows, render, empty) {
  if (!rows.length) return note(empty);
  const list = element('ul', '', 'operations-list');
  for (const row of rows) {
    const [heading, details] = render(row);
    const item = element('li', '');
    item.append(element('strong', heading));
    if (details) item.append(element('span', details));
    list.append(item);
  }
  if (rows.length <= listLimit) return list;
  const container = element('div', '');
  const details = element('details', '', 'operations-more');
  const remainder = element('ul', '', 'operations-list');
  for (const item of [...list.children].slice(listLimit)) remainder.append(item);
  details.append(element('summary', `Show ${rows.length - listLimit} more`), remainder);
  container.append(list, details);
  return container;
}

function renderQuality(node, quality, vehicle, formatTime) {
  if (vehicle) {
    const selected = vehicle.quality;
    if (!selected) {
      node.replaceChildren(note('No GPS quality records for this vehicle.'));
      return;
    }
    node.replaceChildren(description([
      ['Latest GPS quality', selected.trusted === true ? 'Trusted' : selected.trusted === false ? 'Degraded' : 'Not rated'],
      ['Quality score', displayNumber(selected.score, ' / 100')],
      ['Last trusted fix', formatTime(vehicle.positionTimestamp)],
      ['Reasons', (selected.reasons ?? []).map(code => qualityLabels[code] ?? humanCode(code)).join(', ') || 'None']
    ]));
    return;
  }
  const reasonRows = Object.entries(quality?.byReason ?? {}).sort((a, b) => b[1] - a[1]);
  node.replaceChildren(description([
    ['Total samples', displayNumber(quality?.total)],
    ['Trusted samples', displayNumber(quality?.trusted)],
    ['Rejected positions', displayNumber(quality?.rejected)],
    ['Duplicate samples', displayNumber(quality?.duplicate)],
    ['Out-of-order samples', displayNumber(quality?.outOfOrder)]
  ]), listing(reasonRows, ([code, count]) => [qualityLabels[code] ?? humanCode(code), `${displayNumber(count)} samples`], 'No GPS quality anomalies recorded.'));
}

function eventDetail(event, formatTime) {
  const detail = event.details ?? {};
  const values = [formatTime(event.timestamp), levels[event.severity] ?? humanCode(event.severity), phases[event.phase] ?? humanCode(event.phase)];
  if (detail.zoneName) values.push(englishLabel(detail.zoneName, englishLabel(detail.zoneId, 'Configured geofence')));
  if (detail.routeName) values.push(englishLabel(detail.routeName, englishLabel(detail.routeId, 'Monitored route')));
  if (Number.isFinite(detail.speedKmh)) values.push(displayNumber(detail.speedKmh, ' km/h'));
  if (Number.isFinite(detail.temperatureC)) values.push(displayNumber(detail.temperatureC, ' °C'));
  if (Number.isFinite(detail.pressurePsi)) values.push(displayNumber(detail.pressurePsi, ' PSI'));
  if (Number.isFinite(detail.distanceM)) values.push(displayNumber(detail.distanceM, ' m'));
  if (Number.isFinite(detail.accelerationMps2)) values.push(displayNumber(detail.accelerationMps2, ' m/s²'));
  if (Number.isFinite(detail.limitKmh)) values.push(`limit ${displayNumber(detail.limitKmh, ' km/h')}`);
  if (Number.isFinite(detail.dwellSeconds)) values.push(`dwell ${duration(detail.dwellSeconds)}`);
  if (Array.isArray(detail.reasons)) values.push(...detail.reasons.map(code => qualityLabels[code] ?? humanCode(code)));
  return [`${event.vehicleId} · ${eventLabels[event.type] ?? humanCode(event.type, 'Alert')}`, values.filter(Boolean).join(' · ')];
}

function alertTimeline(events, formatTime) {
  if (!events.length) return note('No alerts recorded.');
  const create = rows => {
    const list = element('ol', '', 'operations-alert-timeline');
    for (const event of rows) {
      const [heading, detail] = eventDetail(event, formatTime);
      const row = element('li', '');
      const severe = ['warning', 'high', 'critical'].includes(event.severity);
      const marker = element('span', severe ? '!' : '●', `operations-alert-dot${severe ? ` ${event.severity}` : ''}`);
      marker.setAttribute('aria-hidden', 'true');
      const content = element('div', '');
      content.append(element('strong', heading), element('p', detail));
      row.append(marker, content);
      list.append(row);
    }
    return list;
  };
  const result = element('div', '');
  result.append(create(events.slice(0, 8)));
  if (events.length > 8) {
    const older = element('details', '', 'operations-more');
    older.append(element('summary', `Show ${events.length - 8} earlier events`), create(events.slice(8)));
    result.append(older);
  }
  return result;
}

function renderZones(node, geofences, events, matchesVehicle, formatTime) {
  if (!geofences) {
    node.replaceChildren(note('No geofences or monitored routes configured.'));
    return;
  }
  const zones = geofences.zones ?? [];
  const routes = Array.isArray(geofences.routes) ? geofences.routes : [];
  const occupancy = (geofences.occupancy ?? []).filter(matchesVehicle);
  const deviations = (geofences.deviations ?? []).filter(matchesVehicle);
  const activity = events.filter(event => ['geofence_enter', 'geofence_exit', 'route_deviation'].includes(event.type));
  node.replaceChildren(
    description([
      ['Configured geofences', zones.length ? displayNumber(zones.length) : 'None configured'],
      ['Monitored routes', routes.length ? routes.map(route => englishLabel(route.name, englishLabel(route.id, 'Monitored route'))).join(', ') : 'None configured'],
      ['Zone occupancies', displayNumber(occupancy.length)],
      ['Active deviations', displayNumber(deviations.length)]
    ]),
    listing(zones, zone => [
      englishLabel(zone.name, englishLabel(zone.id, 'Configured geofence')),
      [zoneCategories[zone.category], zone.type === 'circle' ? `Circle · radius ${displayNumber(zone.radiusM, ' m')}` : 'Polygon'].filter(Boolean).join(' · ')
    ], 'No geofences configured. Configure a location and a rule to start tracking entries and exits.'),
    listing(routes, route => [
      englishLabel(route.name, englishLabel(route.id, 'Monitored route')),
      `Allowed corridor ${displayNumber(route.corridorM, ' m')} · ${route.points?.length ?? 0} configured points`
    ], 'No route-deviation rules configured.'),
    listing(occupancy, row => [
      `${row.vehicleId} · ${englishLabel(row.zoneName, englishLabel(row.zoneId, 'Configured geofence'))}`,
      `${row.stale ? 'Position stale' : 'Inside geofence'} · Dwell ${row.estimatedEntry ? 'at least' : ''} ${duration(row.dwellSeconds)}`
    ], 'No active zone occupancies.'),
    listing(deviations, row => [
      `${row.vehicleId} · ${englishLabel(row.routeName, englishLabel(row.routeId, 'Monitored route'))}`,
      `Off route by ${displayNumber(row.distanceM, ' m')} · threshold ${displayNumber(row.corridorM, ' m')}`
    ], 'No active route deviations.'),
    listing(activity, row => eventDetail(row, formatTime), 'No geofence transitions or route deviations yet.')
  );
}

function speedTrend(trip) {
  const samples = [];
  for (const point of trip?.points ?? []) {
    const time = Date.parse(point.timestamp);
    if (Number.isFinite(time) && Number.isFinite(point.speedKmh)) samples.push([time, point.speedKmh]);
  }
  if (samples.length < 2 || samples[0][0] === samples.at(-1)[0]) return null;
  const speeds = samples.map(([, speed]) => speed);
  const max = Math.max(...speeds);
  const min = Math.min(...speeds);
  const figure = element('figure', '', 'operations-speed');
  const chart = element('canvas', '');
  chart.width = 480;
  chart.height = 104;
  chart.setAttribute('aria-hidden', 'true');
  const context = chart.getContext('2d');
  if (context) {
    const padding = 10;
    const baseline = chart.height - padding;
    const elapsed = samples.at(-1)[0] - samples[0][0];
    context.beginPath();
    context.moveTo(padding, baseline);
    context.lineTo(chart.width - padding, baseline);
    context.strokeStyle = '#d6dfd8';
    context.stroke();
    context.beginPath();
    for (let index = 0; index < samples.length; index++) {
      const [time, speed] = samples[index];
      const x = padding + (chart.width - padding * 2) * (time - samples[0][0]) / elapsed;
      const y = baseline - (chart.height - padding * 2) * speed / Math.max(1, max);
      if (index === 0) context.moveTo(x, y);
      else context.lineTo(x, y);
    }
    context.strokeStyle = '#237b52';
    context.lineWidth = 3;
    context.stroke();
  }
  const caption = element('figcaption', `${trip.vehicleId} · Latest trip speed · ${displayNumber(min)}–${displayNumber(max, ' km/h')}`);
  figure.append(caption, chart);
  return figure;
}

function renderTrips(node, trips, metrics, matchesVehicle, formatTime) {
  const active = (trips?.active ?? []).filter(matchesVehicle);
  const completed = (trips?.completed ?? []).filter(matchesVehicle).sort((a, b) => Date.parse(b.endedAt) - Date.parse(a.endedAt));
  node.replaceChildren(
    description([['Active', displayNumber(active.length)], ['Completed', displayNumber(metrics?.completedTrips ?? completed.length)]]),
    listing([...active, ...completed], trip => {
      const stop = trip.currentStop ?? trip.stops?.at(-1);
      const times = trip.endedAt ? `${formatTime(trip.startedAt)} to ${formatTime(trip.endedAt)}` : formatTime(trip.startedAt);
      const stopTime = stop ? ` · ${trip.currentStop ? 'Current stop' : 'Latest stop'} ${formatTime(stop.startedAt)}` : '';
      const stopDuration = Number.isFinite(stop?.durationSeconds) ? `（${duration(stop.durationSeconds)}）` : '';
      const endReason = endReasons[trip.endReason];
      return [
        `${trip.vehicleId} · ${trip.endedAt ? 'Trip complete' : 'Trip active'} · ${displayNumber(trip.distanceKm, ' km')}`,
        `${times}${endReason ? ` · ${endReason}` : ''} · ${displayNumber(trip.stopCount)} stops${stopTime}${stopDuration}`
      ];
    }, 'No trips recorded for this time range.')
  );
  const latest = [...active, ...completed].sort((a, b) => Date.parse(b.lastSampleAt) - Date.parse(a.lastSampleAt))[0];
  const chart = speedTrend(latest);
  if (chart) node.append(chart);
}

function renderEfficiency(node, metrics) {
  if (!metrics || !metrics.observedSeconds) {
    node.replaceChildren(note('Not enough continuous trusted samples for efficiency metrics.'));
    return;
  }
  const average = metrics.movingSeconds > 0 ? metrics.distanceKm / metrics.movingSeconds * 3600 : null;
  const rows = description([
    ['Driving distance', displayNumber(metrics.distanceKm, ' km')],
    ['Driving time', duration(metrics.movingSeconds)],
    ['Idle time', duration(metrics.idleSeconds)],
    ['Stopped time', duration(metrics.stoppedSeconds)],
    ['Driving utilization', displayNumber(metrics.utilizationPct, '%')],
    ['Average moving speed', displayNumber(metrics.averageSpeedKmh ?? average, ' km/h')],
    ['Estimated fuel usage', displayNumber(metrics.fuelLiters, ' L')],
    ['Estimated idle fuel', displayNumber(metrics.idleFuelLiters, ' L')],
    ['Fuel sample coverage', displayNumber(metrics.fuelCoveragePct, '%')]
  ]);
  const values = [['Driving', metrics.movingSeconds, '#297759'], ['Idle', metrics.idleSeconds, '#b57b35'], ['Stopped', metrics.stoppedSeconds, '#647d90']];
  const total = values.every(([, value]) => Number.isFinite(value) && value >= 0)
    ? values.reduce((sum, [, value]) => sum + value, 0) : 0;
  const visual = element('div', '', 'operations-time-layout');
  if (total > 0) {
    const keys = element('div', '', 'operations-time-key');
    for (const [label, value, color] of values) {
      const point = element('span', `${label} ${duration(value)}`);
      point.style.setProperty('--key-color', color);
      keys.append(point);
    }
    const donut = element('div', '', 'operations-time-chart');
    donut.style.setProperty('--moving', `${metrics.movingSeconds / total * 100}%`);
    donut.style.setProperty('--idle', `${(metrics.movingSeconds + metrics.idleSeconds) / total * 100}%`);
    donut.setAttribute('aria-hidden', 'true');
    visual.append(donut, keys);
  }
  node.replaceChildren(rows, visual, note('Fuel usage is estimated from intervals with reported fuel flow.'));
}

function healthDetail(row) {
  const sensorLabels = {
    engineTempC: ['Engine', ' °C'], coolantTempC: ['Coolant', ' °C'], batteryVoltage: ['Battery', ' V'],
    tyrePressureFrontPsi: ['Front tire', ' PSI'], tyrePressureRearPsi: ['Rear tire', ' PSI']
  };
  return Object.entries(sensorLabels).flatMap(([field, [label, unit]]) => {
    const value = row.healthEvidence?.[field];
    return Number.isFinite(value) ? [`${label} ${displayNumber(value, unit)}`] : [];
  }).join(' · ');
}

function renderKpis(target, { current, selected, health, activeIncidents, metrics }) {
  if (!target) return;
  const item = health.reduce((highest, row) => Number.isFinite(row.score) && (!highest || row.score > highest.score) ? row : highest, null);
  const gps = selected ? displayNumber(selected.quality?.score, '/100')
    : displayNumber(current?.quality?.total > 0 ? current.quality.trusted / current.quality.total * 100 : null, '%');
  const rows = [
    ['crosshair', 'GPS quality', gps, selected ? 'Latest sample score' : 'Trusted position share'],
    ['risk', 'Vehicle risk', displayNumber(item?.score, '/100'), item ? `${item.vehicleId} · ${levels[item.level] ?? humanCode(item.level)}` : 'No risk score reported', item?.score >= 50],
    ['alert', 'Unresolved alerts', displayNumber(Array.isArray(current?.alerts) ? activeIncidents.size : null), 'Retained alert timeline', activeIncidents.size > 0],
    ['move', 'Average moving speed', displayNumber(metrics?.averageSpeedKmh, ' km/h'), 'Trusted driving distance and time'],
    ['fuel', 'Estimated fuel used', displayNumber(metrics?.fuelLiters, ' L'), Number.isFinite(metrics?.fuelCoveragePct)
      ? `${displayNumber(metrics.fuelCoveragePct, '%')} time coverage` : 'No fuel coverage reported'],
    ['route', 'Driving utilization', displayNumber(metrics?.utilizationPct, '%'), Number.isFinite(metrics?.distanceKm)
      ? `${displayNumber(metrics.distanceKm, ' km')} driving distance` : 'No classified intervals']
  ];
  const signature = JSON.stringify(rows);
  if (target.dataset.kpis === signature) return;
  target.dataset.kpis = signature;
  target.replaceChildren(...rows.map(([iconName, label, value, detail, attention]) => {
    const card = element('article', '', `operations-kpi${attention ? ' attention' : ''}`);
    const title = element('h3');
    const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    const use = document.createElementNS(icon.namespaceURI, 'use');
    icon.setAttribute('class', 'icon');
    icon.setAttribute('aria-hidden', 'true');
    use.setAttribute('href', `#i-${iconName}`);
    icon.append(use);
    title.append(icon, label);
    card.append(title, element('strong', value), element('span', detail));
    return card;
  }));
}

export function createOperationsView(formatTime, onSelect) {
  const byId = id => document.getElementById(id);
  const status = byId('operations-status');
  const filter = byId('operations-vehicle');
  const grid = byId('operations-grid');
  const kpis = byId('operations-kpis');
  const quality = byId('operations-quality');
  const alerts = byId('operations-alerts');
  const zones = byId('operations-zones');
  const trips = byId('operations-trips');
  const efficiency = byId('operations-efficiency');
  const period = byId('operations-period');
  const periodLabel = byId('operations-period-label');
  const risk = byId('operations-risk');
  let current = null;
  let vehicles = [];
  let failed = false;
  let signature = '';

  function render() {
    const selected = vehicles.find(vehicle => vehicle.vehicleId === filter.value);
    const message = failed
      ? current ? `Operations sync interrupted. Last update ${formatTime(current.generatedAt)}.` : 'Operations data is unavailable from this source. Try refreshing the page.'
      : current ? `Last synced ${formatTime(current.generatedAt)}` : 'Loading operations data';
    if (status.textContent !== message) status.textContent = message;
    filter.disabled = !vehicles.length;
    grid.hidden = !current;
    if (!current) {
      renderKpis(kpis, { current, selected, health: [], activeIncidents: new Map() });
      return;
    }

    const dailyRows = current.operations?.daily ?? [];
    const today = current.operations?.today;
    const dates = [...new Set([today?.date, ...dailyRows.map(row => row.date)].filter(Boolean))];
    const previousPeriod = period.value;
    const dateSignature = JSON.stringify([current.operations?.timeZone, dates]);
    if (period.dataset.dates !== dateSignature) {
      period.replaceChildren(new Option('All available dates', ''), ...dates.map(date => {
        const zone = current.operations.timeZone;
        return new Option(`${date === today?.date ? 'Today · ' : ''}${date}${zone ? ` · ${zone}` : ''}`, date);
      }));
      if (dates.includes(previousPeriod)) period.value = previousPeriod;
      period.dataset.dates = dateSignature;
    }
    periodLabel.hidden = !dates.length;
    const currentPeriod = period.value;
    const matchesVehicle = row => !selected || row.vehicleId === selected.vehicleId;
    const getMetrics = rollup => selected ? rollup?.vehicles?.find(matchesVehicle) : rollup?.fleet;
    const metrics = getMetrics(current.operations);
    const daily = currentPeriod === today?.date ? today : dailyRows.find(row => row.date === currentPeriod);
    const recentAlerts = (current.alerts ?? []).filter(matchesVehicle);
    const activeIncidents = new Map();
    for (const event of [...recentAlerts].reverse()) {
      if (event.phase === 'started') activeIncidents.set(event.id, event);
      if (event.phase === 'resolved') {
        if (event.details?.incidentId) activeIncidents.delete(event.details.incidentId);
        else {
          for (const [id, prior] of activeIncidents) {
            if (prior.vehicleId === event.vehicleId && prior.type === event.type
              && prior.details?.routeId === event.details?.routeId && prior.details?.zoneId === event.details?.zoneId) activeIncidents.delete(id);
          }
        }
      }
    }
    const health = (current.risk ?? []).filter(matchesVehicle);
    renderKpis(kpis, { current, selected, health, activeIncidents, metrics: currentPeriod ? getMetrics(daily) : metrics });
    const nextSignature = JSON.stringify([selected?.vehicleId, selected?.quality, selected?.positionTimestamp, currentPeriod,
      current.quality, current.alerts, current.events, current.geofences, current.trips, current.operations, current.risk]);
    if (signature === nextSignature) return;
    signature = nextSignature;
    const detailsPanels = [...grid.querySelectorAll('section')];
    const openDetails = detailsPanels.map(panel => [...panel.querySelectorAll('.operations-more')].map(item => item.open));
    renderQuality(quality, current.quality, selected, formatTime);
    alerts.replaceChildren(
      description([['Unresolved alerts in retained history', displayNumber(activeIncidents.size)]]),
      alertTimeline(recentAlerts, formatTime),
      listing(health.filter(healthDetail), row => [`${row.vehicleId} · Latest health readings`, healthDetail(row)], 'No health readings reported.')
    );
    renderZones(zones, current.geofences, (current.events ?? []).filter(matchesVehicle), matchesVehicle, formatTime);
    renderTrips(trips, current.trips, metrics, matchesVehicle, formatTime);
    renderEfficiency(efficiency, currentPeriod ? getMetrics(daily) : metrics);
    risk.replaceChildren(listing((current.risk ?? []).filter(matchesVehicle), row => [
      `${row.vehicleId} · ${displayNumber(row.score, ' points')} · ${levels[row.level] ?? humanCode(row.level)}`,
      (row.contributions ?? []).map(factor => `${eventLabels[factor.code] ?? humanCode(factor.code)} +${displayNumber(factor.points)}`).join(' · ') || 'No scoring risk factors'
    ], 'No risk scores reported.'));
    detailsPanels.forEach((panel, panelIndex) => panel.querySelectorAll('.operations-more').forEach((details, index) => {
      details.open = Boolean(openDetails[panelIndex][index]);
    }));
  }

  filter.addEventListener('change', () => {
    if (filter.value) onSelect?.(filter.value);
    render();
  });
  period.addEventListener('change', render);
  return {
    update(snapshot, fleetVehicles, fetchFailed) {
      current = snapshot;
      failed = fetchFailed;
      const ids = fleetVehicles.map(vehicle => vehicle.vehicleId);
      const selectedId = filter.value;
      if (JSON.stringify(ids) !== filter.dataset.vehicleIds) {
        filter.replaceChildren(new Option('All vehicles', ''), ...ids.map(id => new Option(id, id)));
        filter.dataset.vehicleIds = JSON.stringify(ids);
        if (ids.includes(selectedId)) filter.value = selectedId;
      }
      vehicles = fleetVehicles;
      render();
    }
  };
}
