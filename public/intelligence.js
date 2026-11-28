const qualityLabels = {
  duplicate_timestamp: '重复采样', conflicting_duplicate: '重复采样内容冲突',
  out_of_order: '乱序采样', low_gps_accuracy: '定位精度不足', impossible_gps_jump: '位置异常跳变',
  stationary_travel_conflict: '静止时定位漂移', frozen_gps_while_moving: '行驶时定位冻结',
  reported_speed_travel_conflict: '车速与位移不一致', odometer_discontinuity: '累计里程不连续'
};
const eventLabels = {
  gps_quality: '定位质量异常', overspeed: '超速', prolonged_idle: '长时间怠速',
  unexpected_stop: '异常停车', prolonged_parking: '长时间停车', offline: 'GPS 离线', harsh_acceleration: '急加速',
  harsh_braking: '急刹车', engine_overtemperature: '发动机温度异常',
  coolant_overtemperature: '冷却液温度异常', front_tyre_low_pressure: '前轮胎压过低',
  rear_tyre_low_pressure: '后轮胎压过低', geofence_enter: '进入围栏',
  geofence_exit: '离开围栏', restricted_zone: '进入限制区域', route_deviation: '路线偏离',
  trip_started: '开始行程', trip_ended: '结束行程'
};
const phases = { started: '触发', resolved: '恢复', occurred: '单次事件' };
const levels = { normal: '正常', low: '低', medium: '中', high: '高', warning: '警告', critical: '紧急', notice: '提示', info: '提示' };
const endReasons = { ignition_off: '熄火', extended_stop: '长时间停车', telemetry_gap: '数据中断' };
const zoneCategories = { general: '常规区域', stop: '计划停车区', restricted: '限制区域' };
const numberFormatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
const listLimit = 5;

function displayNumber(value, unit = '') {
  return Number.isFinite(value) ? numberFormatter.format(value) + unit : '—';
}

function duration(value) {
  if (!Number.isFinite(value)) return '—';
  const seconds = Math.floor(Math.max(0, value));
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds % 3600 / 60);
  if (hours) return `${hours} 小时 ${minutes} 分钟`;
  if (minutes) return `${minutes} 分钟 ${seconds % 60} 秒`;
  return `${seconds} 秒`;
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
  details.append(element('summary', `其余 ${rows.length - listLimit} 项`), remainder);
  container.append(list, details);
  return container;
}

function renderQuality(node, quality, vehicle, formatTime) {
  if (vehicle) {
    const selected = vehicle.quality;
    if (!selected) {
      node.replaceChildren(note('该车辆暂无定位质量记录。'));
      return;
    }
    node.replaceChildren(description([
      ['最新定位质量', selected.trusted ? '可信' : '存疑'],
      ['质量评分', displayNumber(selected.score, ' / 100')],
      ['最近可信定位', formatTime(vehicle.positionTimestamp)],
      ['原因', (selected.reasons ?? []).map(code => qualityLabels[code] ?? code).join('、') || '无']
    ]));
    return;
  }
  const reasonRows = Object.entries(quality.byReason ?? {}).sort((a, b) => b[1] - a[1]);
  node.replaceChildren(description([
    ['采样总数', displayNumber(quality.total)],
    ['可信采样', displayNumber(quality.trusted)],
    ['未采纳定位', displayNumber(quality.rejected)],
    ['重复采样', displayNumber(quality.duplicate)],
    ['乱序采样', displayNumber(quality.outOfOrder)]
  ]), listing(reasonRows, ([code, count]) => [qualityLabels[code] ?? code, `${displayNumber(count)} 条`], '暂无质量异常。'));
}

function eventDetail(event, formatTime) {
  const detail = event.details ?? {};
  const values = [formatTime(event.timestamp), levels[event.severity] ?? event.severity, phases[event.phase] ?? event.phase];
  if (detail.zoneName) values.push(detail.zoneName);
  if (detail.routeName) values.push(detail.routeName);
  if (Number.isFinite(detail.speedKmh)) values.push(displayNumber(detail.speedKmh, ' km/h'));
  if (Number.isFinite(detail.temperatureC)) values.push(displayNumber(detail.temperatureC, ' °C'));
  if (Number.isFinite(detail.pressurePsi)) values.push(displayNumber(detail.pressurePsi, ' PSI'));
  if (Number.isFinite(detail.distanceM)) values.push(displayNumber(detail.distanceM, ' m'));
  if (Number.isFinite(detail.dwellSeconds)) values.push(`停留 ${duration(detail.dwellSeconds)}`);
  if (Array.isArray(detail.reasons)) values.push(...detail.reasons.map(code => qualityLabels[code] ?? code));
  return [`${event.vehicleId} · ${eventLabels[event.type] ?? event.type}`, values.filter(Boolean).join(' · ')];
}

function renderZones(node, geofences, events, matchesVehicle, formatTime) {
  if (!geofences) {
    node.replaceChildren(note('暂无围栏或路线数据。'));
    return;
  }
  const zones = geofences.zones ?? [];
  const routes = geofences.routes ?? [];
  const occupancy = (geofences.occupancy ?? []).filter(matchesVehicle);
  const deviations = (geofences.deviations ?? []).filter(matchesVehicle);
  const activity = events.filter(event => ['geofence_enter', 'geofence_exit', 'route_deviation'].includes(event.type));
  node.replaceChildren(
    description([
      ['已配置围栏', zones.length ? displayNumber(zones.length) : '未配置'],
      ['监控路线', routes.length ? routes.map(route => route.name ?? route.id).join('、') : '未配置'],
      ['当前区域记录', displayNumber(occupancy.length)],
      ['当前路线偏离', displayNumber(deviations.length)]
    ]),
    listing(zones, zone => [
      zone.name ?? zone.id,
      [zoneCategories[zone.category], zone.type === 'circle' ? `圆形 · 半径 ${displayNumber(zone.radiusM, ' m')}` : '多边形'].filter(Boolean).join(' · ')
    ], '暂无已配置围栏。'),
    listing(occupancy, row => [
      `${row.vehicleId} · ${row.zoneName}`,
      `${row.stale ? '位置已过期' : '位于围栏内'} · 停留${row.estimatedEntry ? '至少' : ''} ${duration(row.dwellSeconds)}`
    ], '暂无车辆区域记录。'),
    listing(deviations, row => [
      `${row.vehicleId} · ${row.routeName}`,
      `距路线 ${displayNumber(row.distanceM, ' m')} · 容许范围 ${displayNumber(row.corridorM, ' m')}`
    ], '暂无进行中的路线偏离。'),
    listing(activity, row => eventDetail(row, formatTime), '暂无围栏进出或路线偏离事件。')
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
  const caption = element('figcaption', `${trip.vehicleId} · 最近行程速度趋势 · ${displayNumber(min)}–${displayNumber(max, ' km/h')}`);
  figure.append(caption, chart);
  return figure;
}

function renderTrips(node, trips, metrics, matchesVehicle, formatTime) {
  const active = (trips?.active ?? []).filter(matchesVehicle);
  const completed = (trips?.completed ?? []).filter(matchesVehicle).sort((a, b) => Date.parse(b.endedAt) - Date.parse(a.endedAt));
  node.replaceChildren(
    description([['进行中', displayNumber(active.length)], ['已完成', displayNumber(metrics?.completedTrips ?? completed.length)]]),
    listing([...active, ...completed], trip => {
      const stop = trip.currentStop ?? trip.stops?.at(-1);
      const times = trip.endedAt ? `${formatTime(trip.startedAt)} 至 ${formatTime(trip.endedAt)}` : formatTime(trip.startedAt);
      const stopTime = stop ? ` · ${trip.currentStop ? '当前停车' : '最近停车'} ${formatTime(stop.startedAt)}` : '';
      const stopDuration = Number.isFinite(stop?.durationSeconds) ? `（${duration(stop.durationSeconds)}）` : '';
      const endReason = endReasons[trip.endReason];
      return [
        `${trip.vehicleId} · ${trip.endedAt ? '行程完成' : '行程中'} · ${displayNumber(trip.distanceKm, ' km')}`,
        `${times}${endReason ? ` · ${endReason}` : ''} · ${displayNumber(trip.stopCount)} 次停车${stopTime}${stopDuration}`
      ];
    }, '暂无可显示的行程。')
  );
  const latest = [...active, ...completed].sort((a, b) => Date.parse(b.lastSampleAt) - Date.parse(a.lastSampleAt))[0];
  const chart = speedTrend(latest);
  if (chart) node.append(chart);
}

function renderEfficiency(node, metrics) {
  if (!metrics || !metrics.observedSeconds) {
    node.replaceChildren(note('等待足够的连续可信采样。'));
    return;
  }
  const average = metrics.movingSeconds > 0 ? metrics.distanceKm / metrics.movingSeconds * 3600 : null;
  node.replaceChildren(description([
    ['行驶里程', displayNumber(metrics.distanceKm, ' km')],
    ['行驶时长', duration(metrics.movingSeconds)],
    ['怠速时长', duration(metrics.idleSeconds)],
    ['停车时长', duration(metrics.stoppedSeconds)],
    ['车辆利用率', displayNumber(metrics.utilizationPct, '%')],
    ['平均行驶速度', displayNumber(metrics.averageSpeedKmh ?? average, ' km/h')],
    ['估计燃油消耗', displayNumber(metrics.fuelLiters, ' L')],
    ['估计怠速耗油', displayNumber(metrics.idleFuelLiters, ' L')],
    ['燃油采样覆盖率', displayNumber(metrics.fuelCoveragePct, '%')]
  ]), note('燃油用量依据已覆盖的采样区间估计。'));
}

function healthDetail(row) {
  const sensorLabels = {
    engineTempC: ['发动机', ' °C'], coolantTempC: ['冷却液', ' °C'], batteryVoltage: ['电池', ' V'],
    tyrePressureFrontPsi: ['前轮', ' PSI'], tyrePressureRearPsi: ['后轮', ' PSI']
  };
  return Object.entries(sensorLabels).flatMap(([field, [label, unit]]) => {
    const value = row.healthEvidence?.[field];
    return Number.isFinite(value) ? [`${label} ${displayNumber(value, unit)}`] : [];
  }).join(' · ');
}

export function createOperationsView(formatTime) {
  const byId = id => document.getElementById(id);
  const status = byId('operations-status');
  const filter = byId('operations-vehicle');
  const grid = byId('operations-grid');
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
      ? current ? `运营数据暂未更新，仍显示 ${formatTime(current.generatedAt)} 的记录。` : '暂时无法读取运营数据，可使用页面顶部的刷新按钮重试。'
      : current ? `最近同步 ${formatTime(current.generatedAt)}` : '正在读取运营数据';
    if (status.textContent !== message) status.textContent = message;
    filter.disabled = !current || !vehicles.length;
    grid.hidden = !current;
    if (!current) return;

    const dailyRows = current.operations?.daily ?? [];
    const today = current.operations?.today;
    const dates = [...new Set([today?.date, ...dailyRows.map(row => row.date)].filter(Boolean))];
    const previousPeriod = period.value;
    const dateSignature = JSON.stringify([current.operations?.timeZone, dates]);
    if (period.dataset.dates !== dateSignature) {
      period.replaceChildren(new Option('全部可用日期', ''), ...dates.map(date => {
        const zone = current.operations.timeZone;
        return new Option(`${date === today?.date ? '今日 · ' : ''}${date}${zone ? ` · ${zone}` : ''}`, date);
      }));
      if (dates.includes(previousPeriod)) period.value = previousPeriod;
      period.dataset.dates = dateSignature;
    }
    periodLabel.hidden = !dates.length;
    const currentPeriod = period.value;
    const nextSignature = JSON.stringify([selected?.vehicleId, selected?.quality, selected?.positionTimestamp, currentPeriod,
      current.quality, current.alerts, current.events, current.geofences, current.trips, current.operations, current.risk]);
    if (signature === nextSignature) return;
    signature = nextSignature;
    const detailsPanels = [...grid.querySelectorAll('section')];
    const openDetails = detailsPanels.map(panel => [...panel.querySelectorAll('.operations-more')].map(item => item.open));
    const matchesVehicle = row => !selected || row.vehicleId === selected.vehicleId;
    const getMetrics = rollup => selected ? rollup?.vehicles?.find(matchesVehicle) : rollup?.fleet;
    const metrics = getMetrics(current.operations);
    const daily = currentPeriod === today?.date ? today : dailyRows.find(row => row.date === currentPeriod);
    renderQuality(quality, current.quality, selected, formatTime);
    const recentAlerts = (current.alerts ?? []).filter(matchesVehicle);
    const activeIncidents = new Map();
    for (const event of [...recentAlerts].reverse()) {
      if (event.phase === 'started') activeIncidents.set(event.id, event);
      if (event.phase === 'resolved') {
        if (event.details?.incidentId) activeIncidents.delete(event.details.incidentId);
        else {
          for (const [id, prior] of activeIncidents) {
            if (prior.vehicleId === event.vehicleId && prior.type === event.type && prior.details?.routeId === event.details?.routeId) activeIncidents.delete(id);
          }
        }
      }
    }
    const health = (current.risk ?? []).filter(matchesVehicle);
    alerts.replaceChildren(
      description([['近期未恢复告警', displayNumber(activeIncidents.size)]]),
      listing(recentAlerts, row => eventDetail(row, formatTime), '暂无告警记录。'),
      listing(health.filter(healthDetail), row => [`${row.vehicleId} · 最近健康传感器读数`, healthDetail(row)], '暂无可显示的健康传感器读数。')
    );
    renderZones(zones, current.geofences, (current.events ?? []).filter(matchesVehicle), matchesVehicle, formatTime);
    renderTrips(trips, current.trips, metrics, matchesVehicle, formatTime);
    renderEfficiency(efficiency, currentPeriod ? getMetrics(daily) : metrics);
    risk.replaceChildren(listing((current.risk ?? []).filter(matchesVehicle), row => [
      `${row.vehicleId} · ${displayNumber(row.score, ' 分')} · ${levels[row.level] ?? row.level}`,
      (row.contributions ?? []).map(factor => `${eventLabels[factor.code] ?? factor.code} +${displayNumber(factor.points)}`).join(' · ') || '当前无计分风险因素'
    ], '暂无风险评分。'));
    detailsPanels.forEach((panel, panelIndex) => panel.querySelectorAll('.operations-more').forEach((details, index) => {
      details.open = Boolean(openDetails[panelIndex][index]);
    }));
  }

  filter.addEventListener('change', render);
  period.addEventListener('change', render);
  return {
    update(snapshot, fleetVehicles, fetchFailed) {
      current = snapshot;
      failed = fetchFailed;
      const ids = fleetVehicles.map(vehicle => vehicle.vehicleId);
      const selectedId = filter.value;
      if (JSON.stringify(ids) !== filter.dataset.vehicleIds) {
        filter.replaceChildren(new Option('全部车辆', ''), ...ids.map(id => new Option(id, id)));
        filter.dataset.vehicleIds = JSON.stringify(ids);
        if (ids.includes(selectedId)) filter.value = selectedId;
      }
      vehicles = fleetVehicles;
      render();
    }
  };
}
