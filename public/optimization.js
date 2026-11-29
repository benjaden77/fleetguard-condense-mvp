const strategyNames = {
  fastest_fixed: 'Fastest · fixed assignment', eco_fixed: 'Eco · fixed assignment',
  fastest_dynamic: 'Fastest · dynamic dispatch', eco_independent: 'Eco · independent dispatch', joint: 'Joint optimization'
};
const eventNames = {
  shipment_created: 'Create shipment', inbound_eta_updated: 'Update inbound ETA',
  vehicle_updated: 'Update vehicle or fuel', dock_updated: 'Update dock availability',
  inbound_started: 'Start inbound leg', cargo_ready: 'Mark cargo ready',
  site_configured: 'Configure site', plan_locked: 'Lock shipment plan', advance_clock: 'Advance simulation clock', telemetry_updated: 'Telemetry replan'
};
const routeColors = { inbound: '#2260a0', outbound: '#267453', reposition: '#a26827' };
const fuelBands = [
  { limit: 30, color: '#286e52', label: '< 30' },
  { limit: 45, color: '#93621f', label: '30–<45' },
  { limit: 60, color: '#ad4b31', label: '45–<60' },
  { limit: Infinity, color: '#78385f', label: '≥ 60' }
];
const unknownFuel = { color: '#717d77', label: 'Unavailable' };
const dateFormatter = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'short', hour12: false });
const timeFormatter = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const numberFormatter = new Intl.NumberFormat('en-GB', { maximumFractionDigits: 1 });

function element(tag, text = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function number(value, suffix = '') {
  return Number.isFinite(value) ? numberFormatter.format(value) + suffix : '—';
}

function date(value) {
  if (Number.isFinite(value)) return new Date(value * 1000);
  if (typeof value === 'string' && value) return new Date(value);
  return null;
}

function time(value, includeDay = false) {
  const stamp = date(value);
  return stamp && Number.isFinite(+stamp) ? (includeDay ? dateFormatter : timeFormatter).format(stamp) : '—';
}

function localInput(value) {
  const stamp = date(value);
  if (!stamp || !Number.isFinite(+stamp)) return '';
  return new Date(+stamp - stamp.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

function epoch(value) {
  return value ? new Date(value).getTime() / 1000 : NaN;
}

function description(container, rows) {
  const nodes = rows.map(([label, value, className]) => {
    const row = element('div', '', className);
    row.append(element('dt', label), element('dd', value));
    return row;
  });
  container.replaceChildren(...nodes);
}

function note(target, text, error = false) {
  if (target.textContent !== text) target.textContent = text;
  target.hidden = !text;
  target.classList.toggle('is-error', error);
}

function labelOf(item) {
  const value = item?.name ?? item?.label ?? item?.id;
  if (typeof value !== 'string') return '—';
  if (!/^(?:\u51fa\u53d1\u4ed3|\u4e2d\u8f6c\u7ad9|\u4ea4\u4ed8\u7ad9|\u5f85\u547d\u70b9|\u51fa\u767c\u5009|\u4e2d\u8f49\u7ad9|\u4ea4\u4ed8\u7ad9|\u5f85\u547d\u9ede)\s/u.test(value)) return value;
  const type = item.kind;
  const kind = { warehouse: 'Warehouse', hub: 'Hub', customer: 'Delivery site', staging: 'Staging site' }[type];
  return (kind ? kind + ' ' : '') + (item?.id ?? value);
}

function choice(item) {
  const label = labelOf(item);
  return [item.id, label === item.id ? item.id : `${item.id} · ${label}`];
}

function options(select, rows, placeholder) {
  const signature = JSON.stringify([rows, placeholder]);
  if (select.dataset.options === signature) return;
  select.dataset.options = signature;
  const oldId = select.value;
  if (placeholder) select.replaceChildren(new Option(placeholder, ''));
  else select.replaceChildren();
  select.append(...rows.map(([id, label]) => new Option(label, id)));
  if (rows.some(([id]) => id === oldId)) select.value = oldId;
}

function routeName(route) {
  return labelOf(route);
}

async function fetchPlan(token, payload = null) {
  const options = { cache: 'no-store', signal: AbortSignal.timeout(12000) };
  if (token) options.headers = { Authorization: `Bearer ${token}` };
  if (payload) {
    options.method = 'POST';
    options.headers = { ...options.headers, 'Content-Type': 'application/json' };
    options.body = JSON.stringify(payload);
  }
  const response = await fetch(payload ? './api/optimization/events' : './api/optimization', options);
  if (!response.ok) throw Object.assign(new Error('Planning request failed'), { status: response.status });
  return response.json();
}

function fuelRate(route) {
  const model = route.fuelLayer ?? route;
  if (!Number.isFinite(model.fuelLiters) || model.fuelLiters < 0 || !(route.distanceKm > 0)) {
    return { ...unknownFuel, detail: unknownFuel.label };
  }
  const value = model.fuelLiters / route.distanceKm * 100;
  if (!Number.isFinite(value)) return { ...unknownFuel, detail: unknownFuel.label };
  const band = fuelBands.find(item => value < item.limit);
  const coverage = model.roadEvidence?.fuelCoveragePct ?? 0;
  const source = coverage >= 100 ? 'Telemetry calibrated'
    : coverage > 0 ? `Blended estimate · telemetry coverage ${number(coverage, '%')}` : 'Vehicle or scenario estimate';
  return { ...band, detail: `${number(value, ' L/100 km')} · ${source}` };
}

const legNames = { inbound: 'Inbound', outbound: 'Outbound', reposition: 'Empty move' };
const baselineLabels = {
  fastest_fixed: 'Fastest · fixed assignment', fastest_dynamic: 'Fastest · dynamic dispatch',
  eco_fixed: 'Eco · fixed assignment', eco_independent: 'Eco · independent dispatch'
};

function coordinates(item) {
  const pair = item?.coordinates ?? [item?.latitude ?? item?.lat, item?.longitude ?? item?.lon];
  return Array.isArray(pair) && pair.length === 2 && pair.every(Number.isFinite)
    && Math.abs(pair[0]) <= 90 && Math.abs(pair[1]) <= 180 ? pair : null;
}

function routePointList(route) {
  return (route?.coordinates ?? []).map(coordinatesFromPair).filter(Boolean);
}

function coordinatesFromPair(pair) {
  return coordinates({ coordinates: pair });
}

function mapRoutes(shipment, plan, allRoutes) {
  if (!shipment) return [];
  const routes = allRoutes.filter(route =>
    (route.fromId === shipment.originId && route.toId === shipment.hubId)
    || (route.fromId === shipment.hubId && route.toId === shipment.destinationId)
    || route.id === plan?.repositionRouteId);
  return routes.map(route => {
    const leg = route.id === plan?.repositionRouteId ? 'reposition' : route.fromId === shipment.originId ? 'inbound' : 'outbound';
    const key = leg + 'RouteId';
    return { route, leg, selected: route.id === plan?.[key], plan, points: routePointList(route) };
  }).sort((a, b) => Number(a.selected) - Number(b.selected));
}

function mapMarkers(shipment, plan, sites, vehicles, telemetry) {
  if (!shipment) return [];
  const stops = [['originId', 'Origin', 'A'], ['hubId', 'Transfer hub', 'B'], ['destinationId', 'Delivery', 'C']];
  const points = stops.map(([field, phase, mark]) => {
    const site = sites.get(shipment[field]);
    return { point: coordinates(site), label: phase + ' · ' + labelOf(site), mark };
  }).filter(item => item.point);
  const crew = [[plan?.inboundVehicleId ?? shipment.inboundVehicleId, 'Inbound truck'], [plan?.outboundVehicleId, 'Outbound truck']];
  for (const [id, phase] of crew) {
    if (!id || points.some(item => item.vehicleId === id)) continue;
    const vehicle = vehicles.find(item => item.id === id);
    const fix = telemetry?.[id];
    const trust = fix && epochNumber(fix.observedAt ?? fix.timestamp) !== null
      && fix.trusted !== false && fix.quality?.trusted !== false;
    const reported = trust ? coordinates(fix) : null;
    const station = sites.get(vehicle?.siteId);
    const location = reported ?? coordinates(station);
    if (!location) continue;
    if (station && !reported && !points.some(item => item.point.join() === location.join())) {
      points.push({ point: location, label: 'Staging · ' + labelOf(station), mark: 'S' });
    }
    points.push({
      point: location, vehicleId: id, mark: id,
      label: phase + ' ' + id + ' · ' + (reported ? 'Trusted GPS at ' + time(fix.observedAt ?? fix.timestamp) : 'Configured staging location')
    });
  }
  return points;
}

function sectionPoints(points, fromKm, toKm, L) {
  if (!Number.isFinite(fromKm) || !Number.isFinite(toKm) || toKm <= fromKm) return [];
  const result = [];
  let covered = 0;
  for (let i = 1; i < points.length; i += 1) {
    const start = points[i - 1];
    const end = points[i];
    const length = L.latLng(start).distanceTo(L.latLng(end)) / 1000;
    const next = covered + length;
    if (length > 0 && next > fromKm && covered < toKm) {
      const at = ratio => [start[0] + (end[0] - start[0]) * ratio, start[1] + (end[1] - start[1]) * ratio];
      if (!result.length) result.push(at(Math.max(0, (fromKm - covered) / length)));
      result.push(at(Math.min(1, (toKm - covered) / length)));
    }
    if (next >= toKm) break;
    covered = next;
  }
  return result;
}

function arrowPositions(points, map) {
  const screen = points.map(point => map.project(point, 10));
  const cumulative = [0];
  for (let i = 1; i < screen.length; i += 1) cumulative.push(cumulative.at(-1) + screen[i - 1].distanceTo(screen[i]));
  const total = cumulative.at(-1);
  if (total <= 0) return [];
  return [0.35, 0.7].map(fraction => {
    const target = total * fraction;
    const end = cumulative.findIndex(value => value >= target);
    const from = screen[end - 1];
    const to = screen[end];
    const ratio = (target - cumulative[end - 1]) / (cumulative[end] - cumulative[end - 1]);
    const point = map.unproject([from.x + (to.x - from.x) * ratio, from.y + (to.y - from.y) * ratio], 10);
    return { point, rotation: Math.atan2(to.y - from.y, to.x - from.x) * 180 / Math.PI };
  });
}

function sourceLabel(value) {
  if (!value) return 'Unspecified';
  const labels = {
    simulation_model: 'Simulation fuel model', demo_fixture: 'Demo route', configured_fixture: 'Configured route',
    model_fallback: 'Vehicle fuel model', openrouteservice_hgv: 'OpenRouteService HGV', telemetry: 'Telemetry'
  };
  return labels[value] ?? String(value).replaceAll('_', ' ');
}

function showRouteDetail(target, item, side) {
  if (!target) return;
  const signature = JSON.stringify([side, item]);
  if (target.dataset.detail === signature) return;
  target.dataset.detail = signature;
  if (!item) {
    target.replaceChildren(element('p', 'Select a route on the map or in the legend to inspect its estimate.', 'planning-card-note'));
    return;
  }
  const { route, plan, leg, selected } = item;
  const combined = route.fuelLayer ?? route;
  const evidence = combined.roadEvidence ?? route.roadEvidence;
  const plannedKey = { inbound: 'inboundFuelLiters', outbound: 'outboundFuelLiters', reposition: 'repositionFuelLiters' }[leg];
  const plannedFuel = selected ? plan?.metrics?.[plannedKey] : null;
  const eligible = route.hgvAllowed === true;
  const assigned = leg === 'inbound' ? plan?.inboundVehicleId : plan?.outboundVehicleId;
  const title = element('h3', routeName(route));
  const facts = element('dl', '', 'planning-facts');
  description(facts, [
    ['Distance', number(route.distanceKm, ' km')],
    ['Travel estimate', number(route.durationMinutes, ' min')],
    ['Fuel estimate', number(plannedFuel ?? combined.fuelLiters, ' L')],
    ['Fuel intensity', fuelRate(route).detail],
    ['Route source', sourceLabel(route.estimateSource)],
    ['Travel source', sourceLabel(route.travelEstimateSource ?? route.estimateSource)],
    ['Fuel source', sourceLabel(combined.fuelEstimateSource ?? route.fuelEstimateSource ?? route.estimateSource)],
    ['Evidence', evidence?.sampleCount > 0 ? number(evidence.sampleCount) + ' samples' : 'Planning model'],
    ['Truck eligibility', eligible ? 'HGV eligible' : route.hgvAllowed === false ? 'HGV restricted' : 'HGV unverified'],
    ...(assigned && selected ? [['Assigned truck', assigned]] : [])
  ]);
  let reason = 'Eligible candidate for this leg.';
  if (!eligible) reason = 'A feasible plan requires verified heavy-truck access.';
  else if (selected && leg === 'inbound' && plan.slackProtected) {
    reason = number(plan.slackUsedMinutes, ' min') + ' of transfer slack protects the onward ETA while using a lower-fuel inbound route.';
  } else if (selected && leg === 'reposition') {
    reason = 'The empty move positions ' + (assigned ?? 'the outbound truck') + ' for loading. Its fuel and distance count in the plan.';
  } else if (selected) {
    reason = 'The displayed schedule assigns this leg to ' + (assigned ?? 'the planned truck') + ' within its dock, reserve and delivery constraints.';
  }
  if (evidence?.fuelCoveragePct > 0) reason += ' Telemetry fuel coverage: ' + number(evidence.fuelCoveragePct, '%') + '.';
  const sections = Array.isArray(evidence?.sampledSections) ? evidence.sampledSections : [];
  const details = element('details', '', 'planning-road-sections');
  if (sections.length) details.append(
    element('summary', 'Road fuel evidence by sampled section'),
    table(['Route section (km)', 'Fuel intensity', 'Coverage', 'Source'], sections.map((item, index) => [
      index, number(item.fromKm) + '–' + number(item.toKm), number(item.fuelLitersPer100Km, ' L/100 km'),
      number(item.fuelCoveragePct, '%'), sourceLabel(item.source)
    ]))
  );
  target.replaceChildren(
    element('p', side + ' · ' + legNames[leg] + (selected ? ' · Selected' : ' · Candidate'), 'planning-route-eyebrow'),
    title, facts, element('p', reason, 'planning-card-note'), ...(sections.length ? [details] : [])
  );
}

function buildMap(host, status, legend, fuelLegend, fitButton, inspect) {
  if (!host) return null;
  const L = window.L;
  let map;
  let layers;
  let fitBounds;
  let signature = '';
  let spatialSignature = '';
  let tilesLoaded = false;
  let tileError = false;
  const fit = () => {
    if (!map || !fitBounds?.isValid()) return;
    map.invalidateSize({ animate: false, pan: false });
    map.fitBounds(fitBounds, { padding: [24, 30], maxZoom: 14, animate: false });
  };
  fitButton?.addEventListener('click', fit);
  if (typeof ResizeObserver !== 'undefined') {
    new ResizeObserver(() => map?.invalidateSize({ animate: false, pan: false })).observe(host);
  }

  function mapStatus() {
    note(status, !fitBounds?.isValid() ? 'No geometry is available for this shipment.'
      : tileError && !tilesLoaded ? 'Map tiles are unavailable. Route and site geometry is visible.' : '');
  }

  function start() {
    if (!L || map) return;
    map = L.map(host, { zoomControl: true, scrollWheelZoom: false });
    map.setView([22, 79], 5);
    map.attributionControl.setPrefix(false);
    const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    });
    tiles.on('tileload', () => { tilesLoaded = true; mapStatus(); });
    tiles.on('tileerror', () => { tileError = true; mapStatus(); });
    tiles.addTo(map);
    layers = L.layerGroup().addTo(map);
  }

  function renderLegend(items, fuelMode, side) {
    if (fuelLegend) {
      fuelLegend.hidden = !fuelMode;
      if (fuelMode) {
        const bands = element('div', '', 'planning-map-legend');
        bands.append(element('strong', 'Estimated L/100 km'), ...[...fuelBands, unknownFuel].map(band => {
          const chip = element('span', '', 'planning-route-key');
          const line = element('i');
          line.style.setProperty('--route-color', band.color);
          chip.append(line, element('span', band.label));
          return chip;
        }));
        fuelLegend.replaceChildren(bands, element('p', 'Sampled road sections use their observed intensity when available. Other sections use the route estimate.'));
      }
    }
    if (!legend) return;
    legend.replaceChildren(...[...items].reverse().map(item => {
      const { route, leg, selected } = item;
      const chip = element('button', '', 'planning-route-key planning-route-control' + (selected ? ' selected' : ''));
      chip.type = 'button';
      chip.dataset.routeId = route.id;
      chip.dataset.mapSide = side;
      chip.setAttribute('aria-pressed', 'false');
      const line = element('i');
      line.style.setProperty('--route-color', fuelMode ? fuelRate(route).color : routeColors[leg]);
      line.classList.toggle('candidate', !selected || leg === 'reposition');
      chip.append(line, element('span', legNames[leg] + ' · ' + routeName(route) + (selected ? ' · Selected' : '')));
      chip.addEventListener('click', () => inspect(item, side));
      return chip;
    }));
  }

  return {
    show() { if (map) requestAnimationFrame(() => map.invalidateSize({ animate: false, pan: false })); },
    clear() {
      layers?.clearLayers();
      legend?.replaceChildren();
      fuelLegend?.replaceChildren();
      fitBounds = null;
      signature = '';
      spatialSignature = '';
    },
    update(items, markers, bounds, fuelMode, side, recenter = false) {
      const next = JSON.stringify([items, markers, bounds, fuelMode, side]);
      if (next === signature && !recenter) return;
      signature = next;
      const nextSpatial = JSON.stringify(bounds);
      const refit = nextSpatial !== spatialSignature || recenter;
      spatialSignature = nextSpatial;
      renderLegend(items, fuelMode, side);
      if (!L) {
        note(status, 'The map is temporarily unavailable.');
        return;
      }
      start();
      layers.clearLayers();
      fitBounds = L.latLngBounds(bounds);
      for (const item of items) {
        const { route, leg, selected, points } = item;
        if (points.length < 2) continue;
        const color = fuelMode ? fuelRate(route).color : routeColors[leg];
        const dashArray = selected ? leg === 'reposition' ? '9 4 2 4' : undefined : '5 7';
        const line = L.polyline(points, {
          color, weight: selected ? 6 : 4, opacity: selected ? .96 : .52, dashArray,
        }).bindTooltip(element('span', routeName(route) + ' · ' + legNames[leg])).addTo(layers);
        line.on('click', () => inspect(item, side));
        const sections = (route.fuelLayer?.roadEvidence ?? route.roadEvidence)?.sampledSections ?? [];
        if (fuelMode) for (const section of sections) {
          const intensity = section.fuelLitersPer100Km;
          if (!Number.isFinite(intensity)) continue;
          const coordinates = sectionPoints(points, section.fromKm, section.toKm, L);
          if (coordinates.length < 2) continue;
          const band = fuelBands.find(item => intensity < item.limit);
          const path = L.polyline(coordinates, { color: band.color, weight: selected ? 7 : 5, opacity: selected ? 1 : .77, dashArray })
            .bindTooltip(element('span', number(section.fromKm) + '–' + number(section.toKm, ' km')
              + ' · ' + number(intensity, ' L/100 km') + ' · ' + number(section.fuelCoveragePct, '% observed')))
            .addTo(layers);
          path.on('click', () => inspect(item, side));
        }
        if (selected) for (const { point, rotation } of arrowPositions(points, map)) {
          const arrow = element('span', '›', 'planning-map-arrow-glyph');
          arrow.style.color = color;
          arrow.style.transform = 'rotate(' + rotation + 'deg)';
          L.marker(point, {
            interactive: false, keyboard: false, icon: L.divIcon({ className: 'planning-map-arrow', html: arrow, iconSize: [16, 16], iconAnchor: [8, 8] })
          }).addTo(layers);
        }
      }
      for (const marker of markers) {
        const badge = element('span', marker.mark, marker.vehicleId ? 'planning-vehicle-pin' : 'planning-stage-pin');
        const vehicle = Boolean(marker.vehicleId);
        L.marker(marker.point, {
          interactive: true, keyboard: true, title: marker.label, zIndexOffset: vehicle ? 250 : 150,
          icon: L.divIcon({ className: 'planning-map-pin', html: badge, iconSize: vehicle ? [76, 22] : [24, 24],
            iconAnchor: vehicle ? [-12, 11] : [12, 12] })
        }).bindTooltip(element('span', marker.label), { direction: 'top', offset: vehicle ? [28, -5] : [0, -9] }).addTo(layers);
      }
      if (fitButton) fitButton.disabled = !fitBounds.isValid();
      mapStatus();
      if (refit) requestAnimationFrame(fit);
    }
  };
}

const comparisonMetrics = {
  fuelLiters: ['Estimated fuel', ' L'],
  totalCost: ['Operating cost', ''],
  vehicleWaitMinutes: ['Vehicle wait', ' min'],
  cargoWaitMinutes: ['Cargo wait', ' min'],
  waitMinutes: ['Total wait', ' min'],
  emptyDistanceKm: ['Empty distance', ' km'],
  onTimeRatePct: ['On-time coverage', '%']
};

function formatCoverage(metrics) {
  const { onTimeDeliveries, shipmentCount } = metrics ?? {};
  if (!Number.isFinite(onTimeDeliveries) || !(shipmentCount > 0)) return '—';
  return number(onTimeDeliveries / shipmentCount * 100, '%') + ' · '
    + number(onTimeDeliveries) + '/' + number(shipmentCount);
}

function renderKPIs(host, plan, baseline) {
  const metrics = plan.metrics ?? {};
  const shipmentIds = item => (item?.plans ?? []).map(row => row.shipmentId).sort().join('|');
  const comparable = plan.feasible && baseline?.feasible && metrics.shipmentCount === baseline.metrics?.shipmentCount
    && shipmentIds(plan) === shipmentIds(baseline);
  const rows = [
    ['On-time coverage', formatCoverage(metrics), 'Delivery plans meeting the deadline'],
    ...[['fuelLiters', 'Estimated fuel', ' L'], ['totalCost', 'Operating cost', ''], ['waitMinutes', 'Total wait', ' min']]
      .map(([key, label, unit]) => {
        const other = baseline?.metrics?.[key];
        let delta = 'Comparison unavailable';
        let direction = '';
        if (comparable
          && Number.isFinite(metrics[key]) && Number.isFinite(other) && other > 0) {
          const percent = (other - metrics[key]) / other * 100;
          direction = percent > 0.05 ? 'is-lower' : percent < -0.05 ? 'is-higher' : '';
          delta = (Math.abs(percent) <= 0.05 ? '0% change' : number(Math.abs(percent), '%') + (percent > 0 ? ' lower' : ' higher'))
            + ' vs ' + (baselineLabels[baseline.strategy] ?? strategyNames[baseline.strategy] ?? 'baseline');
        }
        return [label, number(metrics[key], unit), delta, direction];
      })
  ];
  host.replaceChildren(...rows.map(([label, value, context, direction]) => {
    const tile = element('div', '', 'planning-kpi');
    tile.append(element('dt', label), element('dd', value), element('small', context, direction));
    return tile;
  }));
}

function chart(host, variants, key, recommended, selected, select) {
  if (!host) return;
  const [caption, units] = comparisonMetrics[key] ?? comparisonMetrics.fuelLiters;
  const present = Object.entries(strategyNames).filter(([id]) => variants[id]);
  const values = present.map(([id]) => variants[id].metrics?.[key]);
  const scale = Math.max(key === 'onTimeRatePct' ? 100 : 1, ...values.filter(Number.isFinite));
  const list = element('ul', '', 'planning-bar-list');
  list.setAttribute('aria-label', caption + ' by strategy');
  present.forEach(([id, label], index) => {
    const row = element('li');
    const button = element('button', '', 'planning-bar-row' + (id === recommended ? ' is-recommended' : ''));
    button.type = 'button';
    button.setAttribute('aria-pressed', String(id === selected));
    button.addEventListener('click', () => select(id));
    const name = element('span', label);
    const track = element('span', '', 'planning-bar-track');
    const fill = element('span', '', 'planning-bar-fill');
    const value = values[index];
    fill.style.setProperty('--bar-width', Number.isFinite(value) ? Math.max(0, value * 100 / scale) + '%' : '0%');
    fill.hidden = !Number.isFinite(value);
    track.setAttribute('aria-hidden', 'true');
    track.append(fill);
    const result = Number.isFinite(value) ? number(value, units) : variants[id].feasible ? 'Unavailable' : 'Infeasible';
    button.append(name, track, element('strong', result));
    row.append(button);
    list.append(row);
  });
  host.replaceChildren(list);
}

function englishCopy(value, fallback = '') {
  return typeof value === 'string' && value && !/\p{Script=Han}/u.test(value) ? value : fallback;
}

const epochNumber = value => {
  const stamp = date(value);
  return stamp && Number.isFinite(+stamp) ? +stamp / 1000 : null;
};

function resourceGantt(host, result, selected, scenario, chooseShipment) {
  if (!host) return;
  const rows = new Map();
  const put = (group, id, shipment, activity, color, start, end, milestone = false) => {
    const from = epochNumber(start);
    const to = milestone ? from : epochNumber(end);
    if (!id || from === null || to === null || (!milestone && to <= from)) return;
    const key = group + '|' + id;
    if (!rows.has(key)) rows.set(key, { group, id, blocks: [] });
    rows.get(key).blocks.push({ shipment, activity, color, from, to, milestone });
  };
  for (const plan of result.plans ?? []) {
    const { shipmentId: id, inboundVehicleId: inbound, outboundVehicleId: onward } = plan;
    const truck = (vehicle, activity, color, start, end) => put('Vehicles', vehicle, id, activity, color, start, end);
    const cargo = (activity, color, start, end) => put('Cargo', id, id, activity, color, start, end);
    truck(inbound, 'Inbound drive', 'inbound', plan.inboundDepartAt, plan.hubArriveAt);
    truck(inbound, 'Unload queue', 'queue', plan.hubArriveAt, plan.unloadStartAt);
    truck(inbound, 'Unload', 'handling', plan.unloadStartAt, plan.unloadEndAt);
    truck(onward, 'Empty repositioning', 'empty', plan.repositionDepartAt, plan.outboundHubArriveAt);
    truck(onward, 'Vehicle wait', 'queue', plan.outboundHubArriveAt, plan.loadStartAt);
    truck(onward, 'Load', 'handling', plan.loadStartAt, plan.loadEndAt);
    truck(onward, 'Outbound drive', 'outbound', plan.outboundDepartAt, plan.arrivalAt);
    cargo('Inbound transit', 'inbound', plan.inboundDepartAt, plan.hubArriveAt);
    cargo('Unload queue', 'queue', plan.hubArriveAt, plan.unloadStartAt);
    cargo('Unload', 'handling', plan.unloadStartAt, plan.unloadEndAt);
    cargo('Cargo wait', 'queue', plan.cargoReadyAt, plan.loadStartAt);
    cargo('Load', 'handling', plan.loadStartAt, plan.loadEndAt);
    cargo('Outbound transit', 'outbound', plan.outboundDepartAt, plan.arrivalAt);
    put('Cargo', id, id, 'Delivery deadline', 'deadline', plan.deadlineAt, null, true);
    const bookings = plan.dockReservations ?? [
      { hubId: scenario.shipments?.find(item => item.id === id)?.hubId,
        dockId: plan.unloadDockId, activity: 'unload', startAt: plan.unloadStartAt, endAt: plan.unloadEndAt },
      { hubId: scenario.shipments?.find(item => item.id === id)?.hubId,
        dockId: plan.loadDockId, activity: 'load', startAt: plan.loadStartAt, endAt: plan.loadEndAt }
    ];
    for (const booking of bookings) {
      const activity = booking.activity === 'unload' ? 'Unload' : 'Load';
      if (!booking.dockId) continue;
      const dock = booking.hubId && !booking.dockId.startsWith(booking.hubId + '-')
        ? booking.hubId + ' / ' + booking.dockId : booking.dockId;
      put('Docks', dock, id, activity, 'handling', booking.startAt, booking.endAt);
    }
  }

  const usable = [...rows.values()].flatMap(row => row.blocks);
  if (!usable.length) {
    host.replaceChildren(element('p', 'No planned resource intervals are available.', 'planning-card-note'));
    return;
  }
  const first = Math.min(...usable.map(block => block.from));
  const last = Math.max(...usable.map(block => block.to));
  const desired = (last - first) / 5;
  const steps = [300, 600, 900, 1200, 1800, 3600, 7200, 14400, 28800, 43200, 86400];
  const interval = steps.find(step => step >= desired) ?? Math.ceil(desired / 86400) * 86400;
  const start = Math.floor(first / interval) * interval;
  const end = Math.max(start + interval, Math.ceil(last / interval) * interval);
  const progress = stamp => (stamp - start) * 100 / (end - start);
  const legend = element('div', '', 'planning-gantt-legend');
  for (const [label, color] of [
    ['Inbound', 'inbound'], ['Empty move', 'empty'], ['Wait', 'queue'], ['Handling', 'handling'],
    ['Outbound', 'outbound'], ['Deadline', 'deadline']
  ]) {
    const item = element('span', label, 'planning-gantt-key ' + color);
    legend.append(item);
  }
  const scrollOffset = host.querySelector('.planning-gantt-scroll')?.scrollLeft ?? 0;
  const viewport = element('div', '', 'planning-gantt-scroll');
  viewport.tabIndex = 0;
  viewport.setAttribute('aria-label', 'Scrollable resource schedule');
  const scale = element('div', '', 'planning-gantt-board');
  const axisRow = element('div', '', 'planning-gantt-row planning-gantt-axis');
  const axis = element('div', '', 'planning-gantt-track');
  const grid = [];
  for (let tick = start; tick <= end; tick += interval) {
    const label = element('span', time(tick), 'planning-gantt-tick');
    label.style.setProperty('--position', progress(tick) + '%');
    axis.append(label);
    grid.push(progress(tick));
  }
  axisRow.append(element('strong', 'Resource'), axis);
  scale.append(axisRow);
  const clock = epochNumber(scenario.now);
  for (const group of ['Vehicles', 'Cargo', 'Docks']) {
    const lanes = [...rows.values()].filter(row => row.group === group).sort((a, b) => a.id.localeCompare(b.id));
    if (!lanes.length) continue;
    scale.append(element('div', group, 'planning-gantt-group'));
    for (const lane of lanes) {
      const row = element('div', '', 'planning-gantt-row');
      const track = element('div', '', 'planning-gantt-track');
      for (const position of grid) {
        const line = element('span', '', 'planning-gantt-grid');
        line.style.setProperty('--position', position + '%');
        track.append(line);
      }
      for (const block of lane.blocks) {
        const text = block.shipment + ' · ' + block.activity + ' · ' + time(block.from)
          + (block.milestone ? '' : '–' + time(block.to));
        const select = element('button', block.milestone ? '◆' : block.activity,
          'planning-gantt-block ' + block.color + (block.shipment === selected ? ' is-active' : ''));
        select.type = 'button';
        select.title = text;
        select.setAttribute('aria-label', text);
        select.style.setProperty('--position', progress(block.from) + '%');
        select.style.setProperty('--width', (progress(block.to) - progress(block.from)) + '%');
        select.addEventListener('click', () => chooseShipment(block.shipment));
        track.append(select);
      }
      if (clock !== null && clock >= start && clock <= end) {
        const now = element('span', '', 'planning-gantt-now');
        now.title = 'Planning time · ' + time(clock);
        now.style.setProperty('--position', progress(clock) + '%');
        track.append(now);
      }
      const name = element('strong', lane.id);
      name.title = lane.id;
      row.append(name, track);
      scale.append(row);
    }
  }
  viewport.append(scale);
  host.replaceChildren(legend, element('p', time(start, true) + ' – ' + time(end, true), 'planning-card-note'), viewport);
  viewport.scrollLeft = scrollOffset;
}

function table(columns, rows, selected) {
  const result = element('table', '', 'planning-table');
  const header = element('thead');
  const headerRow = element('tr');
  for (const label of columns) {
    const item = element('th', label);
    item.scope = 'col';
    headerRow.append(item);
  }
  header.append(headerRow);
  const body = element('tbody');
  for (const [key, first, ...cells] of rows) {
    const row = element('tr', '', key === selected ? 'planning-selected-row' : '');
    const label = element('th', key === selected ? `${first} · Recommended` : first);
    label.scope = 'row';
    row.append(label, ...cells.map(value => element('td', value)));
    body.append(row);
  }
  result.append(header, body);
  return result;
}

function eventId(previous, payload) {
  const signature = JSON.stringify(payload);
  if (signature === previous?.signature) return previous;
  const value = crypto.randomUUID?.() ?? [...crypto.getRandomValues(new Uint8Array(16))]
    .map(byte => byte.toString(16).padStart(2, '0')).join('');
  return { signature, value };
}

function failure(error) {
  if ([401, 403].includes(error.status)) return 'The access token could not be verified. Enter it again.';
  if (error.status === 409) return 'The plan changed. Review the shipment and retry.';
  if ([400, 422].includes(error.status)) return 'Check the shipment, vehicles, sites, and times.';
  return 'The update could not be saved. Try again.';
}

export function createOptimizationView({ onOrderSelected } = {}) {
  const get = id => document.getElementById(`planning-${id}`);
  const ui = Object.fromEntries(['status','clock','mode','refresh','order-start','auth','token','content',
    'recommendation-label','recommendation','reason','metrics','road-source','map','map-mode','map-fit','map-status','map-legend','fuel-legend',
    'shipment','strategy','shipment-path','order-summary','timeline','timeline-empty','strategies','diagnostics','resources','resource-count',
    'last-event','clear-token','event','event-fields','event-submit','event-feedback','event-history','event-empty','changes',
    'order','order-form','order-timezone','order-feedback','order-submit','order-cancel',
    'compare-mode','map-grid','reference-panel','reference-map','reference-title','reference-status','reference-fit',
    'route-detail','map-delta','gantt','metric-select','bars','revision','live-state','site-start'].map(id => [id, get(id)]));
  const mapHeading = element('strong', '', 'planning-main-map-heading');
  mapHeading.hidden = true;
  ui.map.before(mapHeading);
  const inspect = (item, side) => {
    inspection = item ? { routeId: item.route.id, side } : null;
    showRouteDetail(ui['route-detail'], item, side);
    for (const control of ui['map-legend'].querySelectorAll('button')) {
      control.setAttribute('aria-pressed', String(control.dataset.routeId === item?.route.id && control.dataset.mapSide === side));
    }
  };
  const routeMap = buildMap(ui.map, ui['map-status'], ui['map-legend'], ui['fuel-legend'], ui['map-fit'], inspect);
  const referenceMap = buildMap(ui['reference-map'], ui['reference-status'], null, null, ui['reference-fit'], inspect);
  if (ui['metric-select']) options(ui['metric-select'], Object.entries(comparisonMetrics).map(([id, [label]]) => [id, label]));
  const order = ui['order-form'].elements;
  const zoneName = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const eventType = ui.event.elements.type;
  let snapshot;
  let activeToken = '';
  let denied = false;
  let failed = false;
  let pending = false;
  let saving = false;
  let revision = 0;
  let renderSignature = '';
  let eventSignature = '';
  let lastEventRequest;
  let nextShipment;
  let inspection;
  let lastComparisonVisibility = false;
  let visible = false;
  let timer;

  function sitesAndOrders() {
    const scenario = snapshot.scenario;
    const sites = new Map((scenario.sites ?? []).map(site => [site.id, site]));
    for (const hub of scenario.hubs ?? []) {
      if (!sites.has(hub.id)) sites.set(hub.id, hub);
    }
    const shipments = scenario.shipments ?? [];
    return { scenario, sites, shipments };
  }

  function renderTimeline(shipment, selected, currentPlan, routes, sites, vehicles) {
    const selectedRoute = id => routeName(routes.find(route => route.id === id));
    const vehicleLabel = id => {
      const vehicle = vehicles.find(item => item.id === id);
      return vehicle ? labelOf(vehicle) : id;
    };
    const path = shipment ? ['originId', 'hubId', 'destinationId'].map(key => labelOf(sites.get(shipment[key]))).join(' → ') : '';
    ui['shipment-path'].textContent = path;
    const summary = selected
      ? [
          ['Truck assignment', [vehicleLabel(selected.inboundVehicleId), vehicleLabel(selected.outboundVehicleId)].filter(Boolean).join(' → ')],
          ['Delivery ETA', time(selected.arrivalAt, true)],
          ['Delivery deadline', time(selected.deadlineAt, true)],
          ['Transfer slack', number(selected.slackMinutes, ' min'), selected.slackMinutes < 0 ? 'planning-late' : ''],
          ['Estimated fuel', number(selected.metrics?.fuelLiters, ' L')],
          ['Plan status', selected.locked ? 'Locked' : selected.switched ? 'Truck transfer' : 'Same truck']
        ]
      : shipment ? [['Delivery deadline', time(shipment.deadlineAt, true)], ['Cargo weight', number(shipment.cargoKg, ' kg')]] : [];
    const dl = element('dl', '', 'planning-facts');
    description(dl, summary);
    ui['order-summary'].replaceChildren(dl);
    const timings = selected ? [
      ['Inbound departure', selected.inboundDepartAt, vehicleLabel(selected.inboundVehicleId), selectedRoute(selected.inboundRouteId)],
      ['Inbound arrives at hub', selected.hubArriveAt],
      ['Unload', selected.unloadStartAt, selected.unloadDockId, selected.unloadEndAt != null ? `to ${time(selected.unloadEndAt)}` : ''],
      ['Cargo ready', selected.cargoReadyAt],
      ['Empty repositioning', selected.repositionDepartAt, vehicleLabel(selected.outboundVehicleId), selectedRoute(selected.repositionRouteId)],
      ['Outbound truck reaches hub', selected.outboundHubArriveAt],
      ['Load', selected.loadStartAt, selected.loadDockId, selected.loadEndAt != null ? `to ${time(selected.loadEndAt)}` : ''],
      ['Outbound departure', selected.outboundDepartAt, vehicleLabel(selected.outboundVehicleId), selectedRoute(selected.outboundRouteId)],
      ['Delivery', selected.arrivalAt]
    ].filter(([, stamp]) => stamp != null).sort((a, b) => (date(a[1])?.getTime() ?? 0) - (date(b[1])?.getTime() ?? 0)) : [];
    ui.timeline.replaceChildren(...timings.map(([title, stamp, ...details]) => {
      const row = element('li');
      row.append(element('time', time(stamp)), element('strong', title));
      const detail = details.filter(value => value && value !== '—').join(' · ');
      if (detail) row.append(element('small', detail));
      return row;
    }));
    const diagnostics = (currentPlan.diagnostics ?? []).filter(item => !item.shipmentId || item.shipmentId === shipment?.id).map(item => item.message || item.code);
    note(ui['timeline-empty'], timings.length ? '' : diagnostics[0] || (shipment ? 'No feasible schedule exists for this shipment.' : 'Create a shipment to start planning.'));
  }

  function renderComparison(snapshot, selectedPlan, activePlan) {
    const strategies = snapshot.baseline?.strategies ?? snapshot.comparison?.strategies ?? {};
    const selected = snapshot.baseline?.recommendedStrategy ?? activePlan.strategy;
    chart(ui.bars, strategies, ui['metric-select']?.value ?? 'fuelLiters', selected, selectedPlan.strategy, id => {
      ui.strategy.value = id === activePlan.strategy ? '' : id;
      render();
    });
    const rows = Object.entries(strategyNames).filter(([key]) => strategies[key]).map(([key, title]) => {
      const variant = strategies[key];
      const metrics = variant.metrics ?? {};
      const status = variant.feasible ? formatCoverage(metrics)
        : variant.status === 'undetermined' ? 'Search limit' : 'Infeasible';
      return [key, title, status, number(metrics.fuelLiters, ' L'), number(metrics.idleFuelLiters, ' L'),
        number(metrics.vehicleWaitMinutes, ' min'), number(metrics.cargoWaitMinutes, ' min'),
        number(metrics.emptyDistanceKm, ' km'), number(metrics.totalCost)];
    });
    ui.strategies.replaceChildren(rows.length ? table(
      ['Strategy', 'On-time coverage', 'Total fuel', 'Idle fuel', 'Vehicle wait', 'Cargo wait', 'Empty distance', 'Operating cost'], rows, selected,
    ) : element('p', 'No strategy comparison is available.', 'planning-card-note'));
    const messages = (selectedPlan.diagnostics ?? []).map(item => item.message || item.code).filter(Boolean);
    note(ui.diagnostics, messages.join(' · '));
  }

  function renderResources(scenario, sites) {
    const vehicles = scenario.vehicles ?? [];
    const hubs = scenario.hubs ?? [];
    ui['resource-count'].textContent = `${vehicles.length} vehicles · ${hubs.reduce((sum, hub) => sum + (hub.docks?.length ?? 0), 0)} docks`;
    const vehicleRows = vehicles.map(vehicle => {
      const available = vehicle.available !== false;
      const observed = snapshot.telemetry?.[vehicle.id];
      const coverage = observed?.fuelCoverageSeconds > 0
        ? number(observed.observedFuelLiters, ' L') + ' / ' + number(observed.fuelCoverageSeconds, ' s') : '—';
      const status = { moving: 'Moving', idling: 'Idling', parked: 'Parked', offline: 'Offline', unknown: 'Unknown' }[observed?.status];
      return [
        vehicle.id, choice(vehicle)[1], available ? 'Available' : 'Unavailable', labelOf(sites.get(vehicle.siteId)),
        number(vehicle.fuelPercent, '%'), number(vehicle.payloadKg, ' kg'), time(vehicle.availableAt, true),
        status ? status + ' · ' + time(observed.observedAt) : observed ? time(observed.observedAt) : '—',
        number(observed?.fuelPercent, '%'), coverage
      ];
    });
    const dockRows = hubs.flatMap(hub => (hub.docks ?? []).map(dock => [
      dock.id, labelOf(sites.get(hub.id)), labelOf(dock), time(dock.availableAt, true)
    ]));
    ui.resources.replaceChildren(
      vehicleRows.length ? table(['Vehicle', 'Dispatch availability', 'Configured site', 'Planning fuel', 'Payload limit', 'Available from', 'Last observation', 'Observed fuel level', 'Observed fuel use'], vehicleRows)
        : element('p', 'No vehicles are available.', 'planning-card-note'),
      dockRows.length ? table(['Hub', 'Dock', 'Available from'], dockRows)
        : element('p', 'No loading docks are configured.', 'planning-card-note')
    );
  }

  function renderEvents(selected, routes) {
    const history = snapshot.eventHistory ?? [];
    const latest = history[0];
    ui['last-event'].textContent = latest ? `Latest update · ${eventNames[latest.type] ?? 'Planning event'}` : '';
    ui['event-history'].replaceChildren(...history.slice(0, 8).map(entry => {
      const row = element('li');
      const subject = entry.shipmentId ?? entry.vehicleId ?? entry.hubId ?? entry.shipment?.id;
      row.append(element('strong', [eventNames[entry.type] ?? entry.type, subject].filter(Boolean).join(' · ')));
      const stamp = entry.at ?? entry.recordedAt ?? entry.timestamp;
      if (stamp != null) row.append(element('span', time(stamp, true)));
      if (entry.reason) row.append(element('p', englishCopy(entry.reason, eventNames[entry.type] ?? 'Planning inputs changed.')));
      if (entry.changed === false) row.append(element('span', 'Review complete'));
      return row;
    }));
    ui['event-empty'].hidden = history.length > 0;
    const earlier = (snapshot.previousPlan?.plans ?? []).find(item => item.shipmentId === selected?.shipmentId);
    const updates = [];
    if (earlier && selected) {
      if (earlier.outboundVehicleId !== selected.outboundVehicleId) updates.push(`Outbound vehicle ${earlier.outboundVehicleId} → ${selected.outboundVehicleId}`);
      for (const [label, key] of [['Inbound route','inboundRouteId'],['Outbound route','outboundRouteId']]) {
        if (earlier[key] !== selected[key]) {
          const name = id => routeName(routes.find(item => item.id === id));
          updates.push(`${label} ${name(earlier[key])} → ${name(selected[key])}`);
        }
      }
      for (const [label, key] of [['Unload dock','unloadDockId'],['Load dock','loadDockId']]) {
        if (earlier[key] !== selected[key]) updates.push(`${label} ${earlier[key] ?? '—'} → ${selected[key] ?? '—'}`);
      }
      if (earlier.arrivalAt !== selected.arrivalAt) updates.push(`Delivery ${time(earlier.arrivalAt)} → ${time(selected.arrivalAt)}`);
      if (earlier.locked !== selected.locked && selected.locked) updates.push('Shipment plan locked');
    }
    ui.changes.replaceChildren(...(updates.length ? [element('h3', 'Changes from last plan'),
      element('p', updates.join(' · '), 'planning-difference')] : []));
  }

  function inputField(label, name, attributes, items) {
    const parent = element('label', label);
    const input = element(items ? 'select' : 'input');
    input.name = name;
    for (const [key, value] of Object.entries(attributes ?? {})) input.setAttribute(key, value);
    if (items) options(input, items);
    parent.append(input);
    return parent;
  }

  function configureSiteDialog() {
    if (!ui['site-start']) return null;
    const dialog = element('dialog', '', 'planning-dialog planning-site-dialog');
    const header = element('div', '', 'planning-dialog-heading');
    const title = element('h2', 'Configure a site');
    title.id = 'planning-configure-site-title';
    dialog.setAttribute('aria-labelledby', title.id);
    const dismiss = element('button', 'Close', 'button neutral');
    dismiss.type = 'button';
    dismiss.addEventListener('click', () => dialog.close());
    header.append(title, dismiss);
    const form = element('form');
    const baseFields = element('div', '', 'planning-fields');
    baseFields.append(
      inputField('Site ID', 'id', { maxlength: '80', required: '', autocomplete: 'off' }),
      inputField('Site name', 'name', { maxlength: '80', required: '', autocomplete: 'off' }),
      inputField('Site type', 'kind', { required: '' }, [
        ['warehouse', 'Warehouse'], ['hub', 'Transfer hub'], ['customer', 'Delivery site'], ['staging', 'Vehicle staging']
      ]),
      inputField('Latitude', 'latitude', { type: 'number', min: '-90', max: '90', step: 'any', required: '' }),
      inputField('Longitude', 'longitude', { type: 'number', min: '-180', max: '180', step: 'any', required: '' })
    );
    const metrics = element('div', '', 'planning-fields');
    const dockList = element('div', '', 'planning-site-docks');
    const hubFields = element('fieldset', '', 'planning-site-hub');
    hubFields.append(element('legend', 'Transfer resources'), metrics, dockList);
    metrics.append(
      inputField('Dock count', 'dockCount', {}, ['1','2','3','4','5','6','7','8'].map(value => [value, value])),
      inputField('Default unload time (min)', 'unloadMinutes', { type: 'number', min: '1', max: '240', value: '15' }),
      inputField('Default load time (min)', 'loadMinutes', { type: 'number', min: '1', max: '240', value: '10' })
    );
    const feedback = element('p', '', 'dispatch-feedback');
    feedback.hidden = true;
    feedback.setAttribute('role', 'status');
    const submit = element('button', 'Save site', 'button primary');
    submit.type = 'submit';
    form.append(baseFields, hubFields, feedback, submit);
    dialog.append(header, form);
    ui.content.append(dialog);
    function renderDocks() {
      const isHub = form.elements.kind.value === 'hub';
      hubFields.hidden = !isHub;
      hubFields.disabled = !isHub;
      if (!isHub) return;
      const count = Number(form.elements.dockCount.value);
      const rows = Array.from(dockList.querySelectorAll('.planning-site-dock'));
      rows.slice(count).forEach(row => row.remove());
      for (let index = rows.length; index < count; index += 1) {
        const row = element('div', '', 'planning-fields planning-site-dock');
        const label = 'Dock ' + (index + 1);
        row.append(
          inputField(label + ' ID', 'dockId' + index, { maxlength: '80', required: '', value: 'DOCK-' + (index + 1) }),
          inputField(label + ' role', 'dockRole' + index, {}, [
            ['both', 'Load and unload'], ['load', 'Load only'], ['unload', 'Unload only']
          ]),
          inputField(label + ' handling override (min)', 'dockMinutes' + index, { type: 'number', min: '1', max: '240' })
        );
        dockList.append(row);
      }
    }
    form.elements.kind.addEventListener('change', renderDocks);
    form.elements.dockCount.addEventListener('change', renderDocks);
    ui['site-start'].addEventListener('click', () => {
      note(feedback, '');
      renderDocks();
      dialog.showModal();
    });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const fields = Object.fromEntries(new FormData(form));
      const site = {
        id: fields.id.trim(), name: fields.name.trim(), kind: fields.kind,
        latitude: Number(fields.latitude), longitude: Number(fields.longitude),
      };
      if (!site.id || !site.name) {
        note(feedback, 'Enter a site ID and name.', true);
        return;
      }
      if (site.kind === 'hub') {
        site.unloadMinutes = Number(fields.unloadMinutes || 15);
        site.loadMinutes = Number(fields.loadMinutes || 10);
        site.docks = Array.from({ length: Number(fields.dockCount) }, (_, index) => {
          const id = fields['dockId' + index].trim();
          const minutes = fields['dockMinutes' + index];
          return { id, name: id, role: fields['dockRole' + index], ...(minutes && { handlingMinutes: Number(minutes) }) };
        });
        if (site.docks.some(dock => !dock.id) || new Set(site.docks.map(dock => dock.id)).size !== site.docks.length) {
          note(feedback, 'Use a unique ID for each dock.', true);
          return;
        }
      }
      submit.disabled = true;
      try {
        await applyEvent({ type: 'site_configured', site }, feedback, () => {
          form.reset();
          dockList.replaceChildren();
          dialog.close();
        }, ui['event-feedback']);
      } finally {
        submit.disabled = false;
      }
    });
    return dialog;
  }

  function renderEventFields() {
    if (!snapshot?.scenario) return;
    const { scenario, shipments, sites } = sitesAndOrders();
    const type = eventType.value;
    const current = ui.shipment.value;
    const refreshKey = JSON.stringify([type, current, shipments.map(item => item.id),
      [...sites.keys()], (scenario.vehicles ?? []).map(item => item.id), (scenario.hubs ?? []).map(hub => [hub.id, hub.docks?.map(dock => dock.id)])]);
    if (eventSignature === refreshKey) return;
    eventSignature = refreshKey;
    const fields = [];
    const timeField = (label, name) => inputField(label, name, { type: 'datetime-local', required: '' });
    let shipmentSelect;
    if (['inbound_eta_updated', 'inbound_started', 'cargo_ready', 'plan_locked'].includes(type)) {
      const shipment = inputField('Shipment', 'shipmentId', { required: '' }, shipments.map(choice));
      shipmentSelect = shipment.querySelector('select');
      shipmentSelect.value = current || shipments[0]?.id || '';
      fields.push(shipment);
    }
    if (type === 'inbound_eta_updated') fields.push(inputField('ETA delay (min)', 'delayMinutes', {type:'number', min:'0', max:'360', step:'any', required:''}));
    if (type === 'inbound_started') {
      const routes = inputField('Inbound route', 'routeId', { required:'' }, []);
      const select = routes.querySelector('select');
      const setRoutes = () => {
        const shipment = shipments.find(item => item.id === shipmentSelect.value);
        const activeRoute = snapshot.plan.plans?.find(item => item.shipmentId === shipment?.id)?.inboundRouteId;
        const rows = (scenario.routes ?? []).filter(route =>
          route.fromId === shipment?.originId && route.toId === shipment?.hubId && route.hgvAllowed === true);
        options(select, rows.map(route => [route.id, routeName(route)]), 'Choose the active route');
        if (!select.value && rows.some(route => route.id === activeRoute)) select.value = activeRoute;
      };
      setRoutes();
      shipmentSelect.addEventListener('change', setRoutes);
      fields.push(routes, timeField('Actual departure', 'at'));
    }
    if (type === 'vehicle_updated') {
      fields.push(inputField('Vehicle', 'vehicleId', { required: '' }, (scenario.vehicles ?? []).map(choice)),
        inputField('Availability', 'available', {}, [['','Keep current availability'],['yes','Available'],['no','Unavailable']]),
        inputField('New fuel level (%)', 'fuelPercent', { type:'number', min:'0', max:'100', step:'any' }),
        inputField('Configured site', 'siteId', {}, [['', 'Keep current site'], ...[...sites.values()].map(choice)]));
    }
    if (type === 'dock_updated') {
      const hubs = scenario.hubs ?? [];
      const hubInput = inputField('Hub', 'hubId', { required:'' }, hubs.map(choice));
      const dockInput = inputField('Dock', 'dockId', { required:'' }, (hubs[0]?.docks ?? []).map(choice));
      hubInput.querySelector('select').addEventListener('change', event => {
        const hub = hubs.find(item => item.id === event.target.value);
        options(dockInput.querySelector('select'), (hub?.docks ?? []).map(choice));
      });
      fields.push(hubInput, dockInput, timeField('New availability time', 'availableAt'));
    }
    if (type === 'cargo_ready') fields.push(timeField('Cargo ready time', 'at'));
    if (type === 'advance_clock') fields.push(inputField('Advance by (min)', 'minutes', { type:'number', min:'1', max:'180', required:'' }));
    ui['event-fields'].replaceChildren(...fields);
    for (const input of ui['event-fields'].querySelectorAll('[type="datetime-local"]')) input.value = localInput(scenario.now);
  }

  function showMap(shipment, selected, viewedPlan, recommended, routes, sites, scenario) {
    const referenceKey = ui['compare-mode']?.value;
    const variants = snapshot.baseline?.strategies ?? snapshot.comparison?.strategies ?? {};
    const variant = referenceKey === 'previous' ? snapshot.previousPlan : variants[referenceKey];
    const referencePlan = variant?.plans?.find(item => item.shipmentId === shipment?.id);
    const referenceLabel = referenceKey === 'previous' ? 'Previous plan' : strategyNames[referenceKey] ?? 'Baseline';
    const comparing = Boolean(referenceMap && referenceKey && ui['reference-panel']);
    const recenter = lastComparisonVisibility !== comparing;
    lastComparisonVisibility = comparing;
    ui['map-grid']?.classList.toggle('is-comparing', comparing);
    if (ui['reference-panel']) ui['reference-panel'].hidden = !comparing;
    const main = mapRoutes(shipment, selected, routes);
    const candidates = comparing ? mapRoutes(shipment, referencePlan, routes) : [];
    const vehicles = scenario.vehicles ?? [];
    const oldVehicles = vehicles.map(vehicle => {
      const first = referencePlan?.vehicleReservations?.find(item => item.vehicleId === vehicle.id);
      return first ? { ...vehicle, siteId: first.startSiteId } : vehicle;
    });
    const markers = mapMarkers(shipment, selected, sites, vehicles, snapshot.mode === 'demo' ? null : snapshot.telemetry);
    const oldMarkers = comparing ? mapMarkers(shipment, referencePlan, sites, oldVehicles, null) : [];
    const bounds = [...main, ...candidates].flatMap(item => item.points);
    bounds.push(...[...markers, ...oldMarkers].map(item => item.point));
    const side = viewedPlan === recommended ? 'Recommended plan' : strategyNames[viewedPlan.strategy] ?? 'Selected plan';
    const fuel = ui['map-mode'].value === 'fuel';
    mapHeading.hidden = !comparing;
    mapHeading.textContent = side;
    routeMap?.update(main, markers, bounds, fuel, side, recenter);
    if (comparing) {
      if (ui['reference-title']) ui['reference-title'].textContent = referenceLabel;
      referenceMap.update(candidates, oldMarkers, bounds, fuel, referenceLabel, recenter);
      if (!referencePlan) note(ui['reference-status'], 'This strategy has no feasible schedule for the selected shipment.');
    }
    const inspected = inspection?.side === referenceLabel && comparing ? candidates : main;
    let detail = inspected.find(item => item.route.id === inspection?.routeId);
    if (!detail) detail = main.find(item => item.selected && item.leg === 'inbound') ?? main.find(item => item.selected);
    const detailSide = inspected === candidates && candidates.includes(detail) ? referenceLabel : side;
    if (detail) inspect(detail, detailSide);
    else showRouteDetail(ui['route-detail'], null, side);
    if (ui['map-delta']) {
      const summary = element('dl', '', 'planning-facts planning-before-after');
      if (comparing && referencePlan && selected) {
        const context = item => [
          item.outboundVehicleId ?? '—', 'ETA ' + time(item.arrivalAt),
          'Fuel ' + number(item.metrics?.fuelLiters, ' L'), 'Cost ' + number(item.metrics?.totalCost)
        ].join(' · ');
        description(summary, [[side, context(selected)], [referenceLabel, context(referencePlan)]]);
      }
      ui['map-delta'].hidden = !summary.childNodes.length;
      ui['map-delta'].replaceChildren(...(summary.childNodes.length ? [summary] : []));
    }
  }

  function render() {
    const locked = Boolean(snapshot?.locked);
    const ready = snapshot && snapshot.enabled !== false && !locked && snapshot.scenario && snapshot.plan;
    const canWrite = Boolean(ready && snapshot.canWrite && !failed);
    const demo = snapshot?.mode === 'demo';
    note(ui.status, failed ? ready ? 'Refresh failed. Showing the last successful plan.' : 'The planning service is unavailable.'
      : snapshot?.enabled === false ? 'Optimization is disabled.'
        : snapshot?.waiting ? 'Waiting for a Condense planning result.'
        : locked ? denied ? 'Access token verification failed. Try again.'
          : snapshot.requiresToken ? 'Enter an access token to view the plan.' : 'Planning access is restricted for this connection.'
          : !snapshot ? 'Loading the plan…' : '');
    ui.auth.hidden = !(snapshot?.requiresToken && locked);
    ui.content.hidden = !ready;
    ui['order-start'].hidden = !ready || !snapshot.canWrite;
    ui['order-start'].disabled = !canWrite || saving;
    if (ui['site-start']) {
      ui['site-start'].hidden = !ready || !snapshot.canWrite;
      ui['site-start'].disabled = !canWrite || saving;
    }
    ui['clear-token'].hidden = !activeToken || !snapshot?.requiresToken;
    ui.mode.hidden = !ready || !snapshot.mode;
    ui.mode.textContent = demo ? 'Simulation' : snapshot?.mode === 'remote' ? 'Condense' : 'Live planning';
    ui.mode.classList.toggle('demo', demo);
    ui.clock.hidden = !ready;
    if (ui.revision) ui.revision.textContent = ready && Number.isInteger(snapshot.revision) ? 'Revision ' + snapshot.revision : '';
    if (ui['live-state']) {
      const observed = Math.max(...Object.values(snapshot?.telemetry ?? {}).map(item => epochNumber(item.observedAt) ?? -Infinity));
      ui['live-state'].textContent = ready
        ? Number.isFinite(observed) ? 'Latest vehicle observation ' + time(observed, true)
          : demo ? 'Simulation inputs' : 'Waiting for vehicle observations'
        : '';
    }
    ui['order-submit'].disabled = !canWrite || saving;
    ui['event-submit'].disabled = !canWrite || saving;
    if (!ready) {
      if (siteDialog?.open) siteDialog.close();
      if (ui.order.open) ui.order.close();
      for (const key of ['recommendation','reason','metrics','shipment','shipment-path','order-summary','timeline','strategies','diagnostics',
        'resources','last-event','event-fields','event-history','changes']) ui[key].replaceChildren();
      for (const select of [order.originId, order.hubId, order.destinationId, order.inboundVehicleId, ui.shipment, ui.strategy]) {
        select.replaceChildren();
        delete select.dataset.options;
      }
      ui['order-form'].reset();
      routeMap?.clear();
      referenceMap?.clear();
      inspection = null;
      if (ui['route-detail']) delete ui['route-detail'].dataset.detail;
      if (ui['reference-panel']) ui['reference-panel'].hidden = true;
      mapHeading.hidden = true;
      for (const key of ['route-detail', 'map-delta', 'gantt', 'bars', 'revision', 'live-state']) ui[key]?.replaceChildren();
      renderSignature = '';
      eventSignature = '';
      return;
    }
    const { scenario, sites, shipments } = sitesAndOrders();
    const variants = snapshot.baseline?.strategies ?? snapshot.comparison?.strategies ?? {};
    const recommendedId = snapshot.baseline?.recommendedStrategy;
    const plan = variants[recommendedId]?.feasible ? variants[recommendedId] : snapshot.plan;
    if (ui['compare-mode']) options(ui['compare-mode'], [
      ['', 'Single map'],
      ...(snapshot.previousPlan?.plans?.length ? [['previous', 'Previous plan']] : []),
      ...Object.entries(baselineLabels).filter(([id]) => variants[id]).map(([id, label]) => [id, label])
    ]);    options(ui.strategy, [['', 'Recommended plan'], ...Object.entries(strategyNames)
      .filter(([id]) => id !== plan.strategy && variants[id]).map(([id, label]) => [id, label])]);
    const viewedPlan = variants[ui.strategy.value] ?? plan;
    const rows = shipments.map(item => [item.id, labelOf(item)]);
    options(ui.shipment, rows);
    if (nextShipment && shipments.some(item => item.id === nextShipment)) {
      ui.shipment.value = nextShipment;
      nextShipment = null;
    }
    const shipment = shipments.find(item => item.id === ui.shipment.value);
    const selected = (viewedPlan.plans ?? []).find(item => item.shipmentId === shipment?.id);
    const eventAt = snapshot.eventHistory?.[0]?.at;
    ui.clock.textContent = (demo ? 'Simulation time ' : 'Planning time ') + time(scenario.now, true)
      + ' · ' + zoneName + (eventAt == null ? '' : ' · Latest event ' + time(eventAt, true))
      + (ui.revision || !Number.isInteger(snapshot.revision) ? '' : ' · Revision ' + snapshot.revision);
    const hubs = scenario.hubs ?? [];
    const siteChoices = [...sites.values()].map(choice);
    options(order.originId, siteChoices, 'Choose an origin');
    options(order.destinationId, siteChoices, 'Choose a destination');
    options(order.hubId, hubs.map(hub => [hub.id, labelOf(sites.get(hub.id))]), 'Choose a hub');
    options(order.inboundVehicleId, (scenario.vehicles ?? []).map(choice), 'Choose a vehicle');
    ui['order-timezone'].textContent = `Times use your device time zone (${zoneName}).`;
    ui.event.hidden = !snapshot.canWrite;
    const actions = ['inbound_eta_updated', 'inbound_started', 'vehicle_updated', 'dock_updated', 'cargo_ready', 'plan_locked', ...(demo ? ['advance_clock'] : [])];
    options(eventType, actions.map(action => [action, eventNames[action]]));
    renderEventFields();
    const signature = JSON.stringify([snapshot.scenario, snapshot.plan, snapshot.baseline, snapshot.previousPlan,
      snapshot.recommendationReason, snapshot.roadStats, snapshot.telemetry, snapshot.eventHistory,
      shipment?.id, ui.strategy.value, ui['map-mode'].value, ui['compare-mode']?.value, ui['metric-select']?.value]);
    if (renderSignature === signature) return;
    renderSignature = signature;
    ui['recommendation-label'].textContent = plan.feasible ? 'Recommended strategy' : 'Current plan';
    ui.recommendation.textContent = plan.feasible ? strategyNames[plan.strategy] ?? plan.strategy : 'No feasible plan';
    ui.reason.textContent = englishCopy(snapshot.baseline?.recommendationReason ?? snapshot.recommendationReason,
      plan.feasible ? 'Recommended from the feasible strategies using estimated operating cost.' : 'Review the current constraints.');
    renderKPIs(ui.metrics, plan, variants[snapshot.comparison?.baselineStrategy ?? 'fastest_fixed']);
    const sourceRoutes = scenario.routes ?? [];
    const assignedVehicles = new Map((scenario.vehicles ?? []).map(item => [item.id, item]));
    const routes = sourceRoutes.map(route => {
      const vehicleId = route.fromId === shipment?.originId && route.toId === shipment?.hubId
        ? selected?.inboundVehicleId : selected?.outboundVehicleId;
      const kind = assignedVehicles.get(vehicleId)?.vehicleType;
      const evidence = snapshot.roadStats?.find(row => row.id === route.id && (!kind || row.roadEvidence?.vehicleType === kind));
      return evidence ? { ...route, roadEvidence: evidence.roadEvidence, fuelLayer: {
        fuelLiters: evidence.fuelLiters, fuelEstimateSource: evidence.fuelEstimateSource, roadEvidence: evidence.roadEvidence
      } } : route;
    });
    const estimates = routes.some(route => /fallback|demo|fixture|estimate|manual|simulation/i.test(route.estimateSource ?? ''));
    ui['road-source'].textContent = (estimates ? 'Travel and fuel estimates. ' : '')
      + 'Solid shows selected loaded routes. Dashed shows alternatives. '
      + (ui['map-mode'].value === 'fuel' ? 'Dash-dot shows an empty move.' : 'Orange dash-dot shows an empty move.');
    showMap(shipment, selected, viewedPlan, plan, routes, sites, scenario);
    renderTimeline(shipment, selected, viewedPlan, routes, sites, scenario.vehicles ?? []);
    resourceGantt(ui.gantt, viewedPlan, shipment?.id, scenario, id => {
      if (id !== ui.shipment.value) {
        ui.shipment.value = id;
        inspection = null;
        render();
      }
    });
    renderComparison(snapshot, viewedPlan, plan);
    renderResources(scenario, sites);
    renderEvents((plan.plans ?? []).find(item => item.shipmentId === shipment?.id), routes);
  }

  async function refresh(force = false) {
    if (pending && !force) return;
    pending = true;
    const request = ++revision;
    try {
      const data = await fetchPlan(activeToken);
      if (request !== revision) return;
      if (!data || (!data.plan && !data.waiting && !data.locked && data.enabled !== false)) throw new Error('Missing plan');
      snapshot = data;
      failed = false;
      if (data.locked && activeToken) {
        activeToken = '';
        denied = true;
      }
    } catch {
      if (request !== revision) return;
      failed = true;
    } finally {
      if (request === revision) {
        pending = false;
        render();
      }
    }
  }

  async function applyEvent(payload, feedback, onSuccess, successFeedback = feedback) {
    if (saving || failed || !snapshot?.canWrite) return;
    saving = true;
    lastEventRequest = eventId(lastEventRequest, payload);
    const requestToken = activeToken;
    render();
    try {
      await fetchPlan(requestToken, { ...payload, eventId: lastEventRequest.value });
      lastEventRequest = null;
      if (requestToken === activeToken) {
        onSuccess?.();
        note(successFeedback, 'Update saved. Checking the revised plan.');
      }
      await refresh(true);
      if (requestToken === activeToken && !failed) note(successFeedback, 'Plan updated.');
    } catch (error) {
      note(feedback, failure(error), true);
      if ([401,403,409].includes(error.status)) await refresh(true);
    } finally {
      saving = false;
      render();
    }
  }

  const siteDialog = configureSiteDialog();
  ui.refresh.addEventListener('click', () => refresh(true));
  ui.auth.addEventListener('submit', async event => {
    event.preventDefault();
    activeToken = ui.token.value.trim();
    ui.token.value = '';
    denied = false;
    if (!activeToken) return;
    await refresh(true);
    if (snapshot?.locked) ui.token.focus();
    else ui['clear-token'].focus();
  });
  ui['clear-token'].addEventListener('click', async () => {
    activeToken = '';
    denied = false;
    failed = false;
    snapshot = { enabled:true, locked:true, requiresToken:true };
    render();
    await refresh(true);
    ui.token.focus();
  });
  ui.shipment.addEventListener('change', () => {
    inspection = null;
    onOrderSelected?.(ui.shipment.value);
    render();
  });
  ui['compare-mode']?.addEventListener('change', render);
  ui['metric-select']?.addEventListener('change', render);
  ui.strategy.addEventListener('change', render);
  ui['map-mode'].addEventListener('change', render);
  eventType.addEventListener('change', renderEventFields);
  ui['order-start'].addEventListener('click', () => {
    const now = Number(snapshot.scenario.now);
    if (!order.releaseAt.value) order.releaseAt.value = localInput(now);
    if (!order.deadlineAt.value) order.deadlineAt.value = localInput(now + 4 * 3600);
    note(ui['order-feedback'], '');
    ui.order.showModal();
  });
  ui['order-cancel'].addEventListener('click', () => ui.order.close());
  ui['order-form'].addEventListener('submit', event => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(ui['order-form']));
    const shipment = {
      id: values.id.trim(), originId: values.originId, hubId: values.hubId,
      destinationId: values.destinationId, inboundVehicleId: values.inboundVehicleId,
      cargoKg: Number(values.cargoKg), releaseAt: epoch(values.releaseAt), deadlineAt: epoch(values.deadlineAt),
      ...(order.priority && { priority: Number(values.priority) }),
      ...(order.requiresTransfer && { requiresTransfer: Boolean(values.requiresTransfer) })
    };
    if (!shipment.id || !Number.isFinite(shipment.releaseAt) || !Number.isFinite(shipment.deadlineAt)
      || shipment.releaseAt >= shipment.deadlineAt || new Set([shipment.originId, shipment.hubId, shipment.destinationId]).size < 3) {
      note(ui['order-feedback'], 'Enter a shipment ID, three different sites, and a deadline after the release time.', true);
      return;
    }
    note(ui['order-feedback'], '');
    void applyEvent({ type:'shipment_created', shipment }, ui['order-feedback'], () => {
      nextShipment = shipment.id;
      ui.strategy.value = '';
      ui['order-form'].reset();
      ui.order.close();
    }, ui['event-feedback']);
  });
  ui.event.addEventListener('submit', event => {
    event.preventDefault();
    note(ui['event-feedback'], '');
    const { type, shipmentId, routeId, vehicleId, available, fuelPercent, siteId, hubId, dockId, availableAt, at, delayMinutes, minutes } =
      Object.fromEntries(new FormData(ui.event));
    const payload = { type };
    if (shipmentId) payload.shipmentId = shipmentId;
    if (type === 'inbound_eta_updated') payload.delayMinutes = Number(delayMinutes);
    if (type === 'inbound_started') Object.assign(payload, { routeId, at:epoch(at) });
    if (type === 'plan_locked' && Number.isInteger(snapshot.revision)) payload.expectedRevision = snapshot.revision;
    if (type === 'vehicle_updated') {
      if (!available && fuelPercent === '' && !siteId) {
        note(ui['event-feedback'], 'Update availability, fuel, or configured site.', true);
        return;
      }
      Object.assign(payload, { vehicleId, ...(available && { available:available === 'yes' }),
        ...(fuelPercent !== '' && { fuelPercent:Number(fuelPercent) }), ...(siteId && { siteId }) });
    }
    if (type === 'dock_updated') Object.assign(payload, { hubId, dockId, availableAt:epoch(availableAt) });
    if (type === 'cargo_ready') payload.at = epoch(at);
    if (type === 'advance_clock') payload.minutes = Number(minutes);
    void applyEvent(payload, ui['event-feedback']);
  });

  return {
    setSelectedShipment(id) {
      if (!id) return;
      nextShipment = id;
      if (visible) render();
    },
    setVisible(show) {
      if (visible === show) return;
      visible = show;
      clearInterval(timer);
      if (show) {
        routeMap?.show();
        referenceMap?.show();
        void refresh();
        timer = setInterval(refresh, 6000);
      }
    }
  };
}
