const preciseTime = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'medium', hourCycle: 'h23' });
const localNumber = new Intl.NumberFormat('en-US', { maximumFractionDigits: 1 });
const lineStyles = {
  candidate: { label: 'Candidate', color: '#83958b', dashArray: '3 7', weight: 3, opacity: .75 },
  reposition: { label: 'Empty repositioning', color: '#a97332', dashArray: '8 6', weight: 4, opacity: .9 },
  remaining: { label: 'Remaining plan', color: '#265d9f', dashArray: '8 6', weight: 4, opacity: .95 },
  actual: { label: 'Observed travel', color: '#237756', weight: 5, opacity: .95 }
};
const milestoneFields = [
  ['inbound_reposition_departed', 'Feeder starts repositioning', 'inboundRepositionDepartAt'],
  ['inbound_reposition_arrived', 'Feeder reaches origin', 'inboundOriginArriveAt'],
  ['inbound_departed', 'Order leaves origin', 'inboundDepartAt'],
  ['inbound_arrived', 'Order reaches transfer hub', 'hubArriveAt'],
  ['unload_started', 'Unloading starts', 'unloadStartAt'],
  ['cargo_ready', 'Cargo ready after unloading', 'cargoReadyAt'],
  ['reposition_departed', 'Outbound truck starts repositioning', 'repositionDepartAt'],
  ['reposition_arrived', 'Outbound truck reaches hub', 'outboundHubArriveAt'],
  ['load_started', 'Loading starts', 'loadStartAt'],
  ['outbound_departed', 'Order leaves for destination', 'outboundDepartAt'],
  ['delivered', 'Order delivered', 'arrivalAt']
];
const statuses = {
  awaiting_dispatch: 'Awaiting dispatch', inbound_moving: 'Moving to hub', waiting_unload: 'Waiting to unload',
  unloading: 'Unloading', cargo_ready: 'Cargo ready', loading: 'Loading', outbound_moving: 'Moving to destination',
  delivered: 'Delivered', cancelled: 'Cancelled', canceled: 'Cancelled', scheduled: 'Scheduled'
};
const eventNames = {
  optimization_result: 'Planning result', vehicle_updated: 'Vehicle state updated', route_updated: 'Route availability updated',
  dock_updated: 'Dock availability updated', shipment_created: 'Order created', shipment_updated: 'Order edited',
  shipment_cancelled: 'Order cancelled', execution_progress: 'Execution milestone', out_of_fuel: 'Vehicle ran out of fuel',
  telemetry: 'Telemetry updated', route_blocked: 'Route blocked', plan_ack: 'Plan acknowledgment'
};

function element(tag, content = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = content;
  node.className = className;
  return node;
}

function english(value, fallback = '') {
  if (typeof value !== 'string' || /\p{Script=Han}/u.test(value)) return fallback;
  return value.trim() || fallback;
}

function human(value) {
  return english(value).replaceAll('_', ' ').replace(/^./, character => character.toUpperCase());
}

function numeric(value, unit = '') {
  return Number.isFinite(value) ? localNumber.format(value) + unit : '—';
}

function epoch(value) {
  if (Number.isFinite(value)) return value;
  if (!value) return NaN;
  return Date.parse(value) / 1000;
}

function stamp(value) {
  const seconds = epoch(value);
  return Number.isFinite(seconds) ? preciseTime.format(seconds * 1000) : '—';
}

function inputTime(value) {
  const seconds = epoch(value);
  if (!Number.isFinite(seconds)) return '';
  const date = new Date(seconds * 1000);
  return new Date(+date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

function description(root, rows) {
  root.replaceChildren(...rows.map(([label, value, severity]) => {
    const row = element('div', '', severity);
    row.append(element('dt', label), element('dd', value));
    return row;
  }));
}

function note(target, text, isError = false) {
  if (target.textContent !== text) target.textContent = text;
  target.hidden = !text;
  target.classList.toggle('is-error', isError);
}

function options(select, entries, placeholder) {
  const signature = JSON.stringify([entries, placeholder]);
  if (select.dataset.options === signature) return;
  select.dataset.options = signature;
  const value = select.value;
  select.replaceChildren();
  if (placeholder) select.append(new Option(placeholder, ''));
  select.append(...entries.map(([key, label]) => new Option(label, key)));
  if (entries.some(([key]) => key === value)) select.value = value;
}

function action(label, callback, className = 'simulation-edit-button') {
  const button = element('button', label, className);
  button.type = 'button';
  button.addEventListener('click', callback);
  return button;
}

function table(headings, rows) {
  const result = element('table', '', 'simulation-table');
  const head = element('thead');
  const headingsRow = element('tr');
  for (const heading of headings) {
    const label = element('th', heading);
    label.scope = 'col';
    headingsRow.append(label);
  }
  head.append(headingsRow);
  const body = element('tbody');
  for (const { fields, selected, risks = [] } of rows) {
    const row = element('tr', '', selected ? 'is-selected' : '');
    for (const [index, field] of fields.entries()) {
      const cell = element(index === 0 ? 'th' : 'td', '', risks.includes(index) ? 'is-risk' : '');
      if (index === 0) cell.scope = 'row';
      if (field instanceof Node) cell.append(field);
      else cell.textContent = field;
      row.append(cell);
    }
    body.append(row);
  }
  result.append(head, body);
  return result;
}

function position(value) {
  const pair = Array.isArray(value) ? value : value?.coordinates ?? [value?.latitude, value?.longitude];
  return Array.isArray(pair) && pair.length === 2 && pair.every(Number.isFinite)
    && Math.abs(pair[0]) <= 90 && Math.abs(pair[1]) <= 180 ? pair : null;
}

function routeCoordinates(route) {
  return (route?.coordinates ?? []).map(position).filter(Boolean);
}

// The simulator samples are generated along its selected route geometry. Use
// the nearest segment only when the point agrees with that route's geometry.
function untraveledPath(coordinates, vehicle) {
  const point = position(vehicle);
  if (!point || coordinates.length < 2) return coordinates;
  const factor = Math.cos(point[0] * Math.PI / 180);
  let closest = null;
  for (let index = 1; index < coordinates.length; index++) {
    const start = coordinates[index - 1];
    const end = coordinates[index];
    const deltaLat = end[0] - start[0];
    const deltaLon = (end[1] - start[1]) * factor;
    const distanceSquared = deltaLat ** 2 + deltaLon ** 2;
    if (!distanceSquared) continue;
    const ratio = Math.max(0, Math.min(1, ((point[0] - start[0]) * deltaLat + (point[1] - start[1]) * factor * deltaLon) / distanceSquared));
    const projection = [start[0] + ratio * deltaLat, start[1] + ratio * (end[1] - start[1])];
    const error = (point[0] - projection[0]) ** 2 + ((point[1] - projection[1]) * factor) ** 2;
    if (!closest || error < closest.error) closest = { projection, index, error };
  }
  if (!closest || closest.error > (0.00025 ** 2)) return null;
  return [closest.projection, ...coordinates.slice(closest.index)];
}

function setupMap(host, legend, message, fitButton) {
  let map;
  let layer;
  let bounds;
  let oldView;
  let rendered;
  let sourceUnavailable = false;
  const L = window.L;
  function fit() {
    if (!bounds?.isValid()) return;
    map.invalidateSize({ animate: false, pan: false });
    map.fitBounds(bounds, { padding: [30, 30], maxZoom: 15, animate: false });
  }
  function show() {
    if (map) requestAnimationFrame(() => map.invalidateSize({ animate: false, pan: false }));
  }
  function start() {
    if (map || !L) return;
    map = L.map(host, { zoomControl: true, scrollWheelZoom: false }).setView([22, 79], 4);
    map.attributionControl.setPrefix(false);
    const tile = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    });
    tile.on('tileerror', () => {
      sourceUnavailable = true;
      if (bounds?.isValid()) note(message, 'Road tiles are unavailable. Execution geometry is still shown.');
    });
    tile.on('tileload', () => {
      sourceUnavailable = false;
      if (bounds?.isValid()) note(message, '');
    });
    tile.addTo(map);
    layer = L.layerGroup().addTo(map);
    if (typeof ResizeObserver !== 'undefined') new ResizeObserver(show).observe(host);
  }
  function render(viewKey, routes, vehicles, sites) {
    const signature = JSON.stringify([viewKey, routes, vehicles, sites]);
    if (signature === rendered) return;
    rendered = signature;
    const kinds = new Set(routes.map(route => route.kind));
    legend.replaceChildren(...[...Object.entries(lineStyles)].filter(([key]) => kinds.has(key)).map(([, style]) => {
      const item = element('li', style.label);
      item.style.setProperty('--line-color', style.color);
      if (style.dashArray) item.style.setProperty('--line-style', 'dashed');
      return item;
    }));
    if (!L) {
      fitButton.disabled = true;
      note(message, 'The map component could not load.');
      return;
    }
    start();
    layer.clearLayers();
    const nextBounds = L.latLngBounds([]);
    for (const route of routes) {
      for (const point of route.points) nextBounds.extend(point);
      L.polyline(route.points, lineStyles[route.kind]).bindTooltip(element('span', route.label)).addTo(layer);
    }
    for (const site of sites) {
      nextBounds.extend(site.coordinates);
      L.circleMarker(site.coordinates, { radius: 6, color: '#fff', weight: 2, fillColor: '#234b39', fillOpacity: 1 })
        .bindTooltip(element('span', site.label), { permanent: true, direction: 'top' }).addTo(layer);
    }
    for (const vehicle of vehicles) {
      nextBounds.extend(vehicle.coordinates);
      const style = { radius: 8, weight: 2, color: '#fff', fillColor: vehicle.offline ? '#9f4e37' : '#237756', fillOpacity: 1 };
      L.circleMarker(vehicle.coordinates, style).bindTooltip(element('span', vehicle.label)).addTo(layer);
    }
    const needsFit = viewKey !== oldView || !bounds?.isValid();
    oldView = viewKey;
    bounds = nextBounds;
    fitButton.disabled = !bounds.isValid();
    note(message, !bounds.isValid() ? 'No observed positions or route geometry for this selection.'
      : sourceUnavailable ? 'Road tiles are unavailable. Execution geometry is still shown.' : '');
    if (needsFit) requestAnimationFrame(fit);
  }
  fitButton.addEventListener('click', fit);
  return { render, show };
}

function fetchSimulation(token, payload = null) {
  const options = { cache: 'no-store', signal: AbortSignal.timeout(10000) };
  if (token) options.headers = { Authorization: `Bearer ${token}` };
  if (payload) {
    options.method = 'POST';
    options.headers = { ...options.headers, 'Content-Type': 'application/json' };
    options.body = JSON.stringify(payload);
  }
  return fetch('./api/simulation', options).then(async response => {
    if (!response.ok) throw Object.assign(new Error('Simulation request failed'), { status: response.status });
    return { status: response.status, body: await response.json() };
  });
}

function identifiers(previous, event) {
  const signature = JSON.stringify(event);
  if (previous?.signature === signature) return previous;
  return { signature, eventId: crypto.randomUUID?.() ?? [...crypto.getRandomValues(new Uint8Array(16))]
    .map(value => value.toString(16).padStart(2, '0')).join('') };
}

function orderStage(order) {
  if (order?.cancelledAt || order?.status === 'cancelled') return 'cancelled';
  if (order?.deliveredAt || order?.status === 'delivered') return 'delivered';
  return order?.stage ?? order?.status ?? 'scheduled';
}

function riskState(order, plan, now) {
  const stage = orderStage(order);
  if (stage === 'delivered' || stage === 'cancelled') return false;
  const deadline = epoch(order.deadlineAt ?? plan?.deadlineAt);
  const arrival = epoch(plan?.arrivalAt);
  if ((Number.isFinite(deadline) && now > deadline) || (Number.isFinite(arrival) && arrival > deadline)) return true;
  return !plan;
}

function stageMilestones(planning, order) {
  const view = planning.execution?.[order.id];
  const milestones = view?.milestones ?? order.milestones ?? {};
  return { ...milestones, ...(order.deliveredAt && !milestones.delivered && { delivered: { at: order.deliveredAt } }) };
}

function mapSelection({ mode, order, plan, planning, execution, vehicles }) {
  const selected = new Map((planning.scenario?.sites ?? []).map(site => [site.id, site]));
  const routes = planning.scenario?.routes ?? [];
  const paths = [];
  const stops = [];
  const visibleVehicles = mode === 'fleet' ? vehicles : order ? vehicles.filter(vehicle =>
    vehicle.shipmentId === order.id || vehicle.id === plan?.inboundVehicleId || vehicle.id === plan?.outboundVehicleId) : [];
  if (mode === 'order' && order) {
    const hub = plan?.hubId ?? order.hubId;
    const origin = plan?.originId ?? order.originId;
    const destination = plan?.destinationId ?? order.destinationId;
    for (const [label, id] of [['Origin', origin], ['Transfer', hub], ['Destination', destination]]) {
      const site = selected.get(id);
      const coordinates = position(site);
      if (coordinates) stops.push({ coordinates, label: `${label} · ${english(site.name, id)}` });
    }
    const stages = stageMilestones(planning, order);
    const legs = [
      ['inboundRepositionRouteId', 'Feeder repositioning', 'reposition', 'inbound_reposition_arrived'],
      ['inboundRouteId', hub ? 'Inbound route' : 'Direct route', 'remaining', hub ? 'inbound_arrived' : 'delivered'],
      ['repositionRouteId', 'Outbound repositioning', 'reposition', 'reposition_arrived'],
      ['outboundRouteId', 'Outbound route', 'remaining', 'delivered']
    ];
    const chosen = new Set(legs.map(([field]) => plan?.[field]).filter(Boolean));
    const allowedPair = route => {
      const from = route.fromId;
      const to = route.toId;
      return (from === origin && (to === (hub ?? destination))) || (hub && from === hub && to === destination);
    };
    const terminal = ['delivered', 'cancelled'].includes(orderStage(order));
    if (!terminal) {
      for (const route of routes.filter(route => !chosen.has(route.id) && allowedPair(route))) {
        const points = routeCoordinates(route);
        if (points.length > 1) paths.push({ kind: 'candidate', points, label: `${route.id}${route.available === false ? ' · blocked' : ''}` });
      }
      const rendered = new Set();
      for (const [field, label, kind, completion] of legs) {
        if (!plan?.[field] || stages[completion] || rendered.has(plan[field])) continue;
        rendered.add(plan[field]);
        const route = routes.find(candidate => candidate.id === plan[field]);
        const follows = visibleVehicles.find(vehicle =>
          vehicle.routeId === route?.id && vehicle.shipmentId === order.id && Number.isFinite(vehicle.routeProgress));
        const coordinates = routeCoordinates(route);
        const points = follows ? untraveledPath(coordinates, follows) : coordinates;
        if (points?.length > 1) paths.push({ kind, points, label: `${label} · ${route.id}` });
      }
    }
  }
  for (const [vehicleId, trace] of Object.entries(execution.tracks ?? {})) {
    const samples = (trace ?? []).filter(item => mode === 'fleet' || (order && (item.currentOrder ?? item.shipmentId) === order.id));
    let currentRoute;
    let currentShipment;
    let line = [];
    let previousTime;
    const flush = () => {
      if (line.length >= 2) paths.push({ kind: 'actual', points: line, label: `${vehicleId} · observed samples` });
      line = [];
    };
    for (const sample of samples) {
      const coordinates = position(sample);
      const when = epoch(sample.timestamp);
      if (!coordinates || !Number.isFinite(when) || !sample.routeId) {
        flush();
        previousTime = undefined;
        continue;
      }
      const shipmentId = sample.currentOrder ?? sample.shipmentId;
      if (currentRoute !== sample.routeId || currentShipment !== shipmentId || when - previousTime > 180) flush();
      currentRoute = sample.routeId;
      currentShipment = shipmentId;
      previousTime = when;
      line.push(coordinates);
    }
    flush();
  }
  const markers = visibleVehicles.flatMap(vehicle => {
    const coordinates = position(vehicle);
    if (!coordinates) return [];
    return [{ coordinates, label: `${vehicle.id} · ${human(vehicle.status) || 'Observed'}${vehicle.shipmentId ? ` · ${vehicle.shipmentId}` : ''}`,
      offline: vehicle.available === false || ['out_of_fuel', 'unavailable'].includes(vehicle.status) }];
  });
  return { paths, markers, stops };
}

function buildField(text, name, attrs = {}, entries) {
  const label = element('label', text);
  const control = element(entries ? 'select' : 'input');
  control.name = name;
  for (const [key, value] of Object.entries(attrs)) control.setAttribute(key, value);
  if (entries) options(control, entries);
  label.append(control);
  return label;
}

function failure(error) {
  if ([401, 403, 405].includes(error.status)) return 'This connection is read-only.';
  if (error.status === 409) return 'The run changed or the order has already started. Refresh and try again.';
  if ([400, 422].includes(error.status)) return 'Review the selected resource, dates and order fields before retrying.';
  return 'The update could not be saved. Try again.';
}

export function createSimulationView({ onOrderSelected } = {}) {
  const get = id => document.getElementById(`simulation-${id}`);
  const ids = ['status','source','refresh','create','lock','auth','token','content','clock','clock-form','pause','step','feedback','kpis',
    'map-title','map-description','map-mode','map-fit','map','map-legend','map-message','order-path','order-selector','order-summary',
    'milestones','order-empty','order-table','revision','events','events-empty','controls','event-form','event-fields','event-submit',
    'order-dialog','order-dialog-title','order-close','order-form','order-fields','cancel-reason','order-error','order-submit'];
  const ui = Object.fromEntries(ids.map(id => [id, get(id)]));
  const map = setupMap(ui.map, ui['map-legend'], ui['map-message'], ui['map-fit']);
  const clockControls = ui['clock-form'].elements;
  const ordersForm = ui['order-form'].elements;
  let snapshot;
  let visible = false;
  let loading = false;
  let saving = false;
  let failed = false;
  let requestIndex = 0;
  let polling;
  let selectedId = '';
  let actionMode;
  let editingId;
  let limitedEdit = false;
  let pendingEvent;
  let tableSignature;
  let orderSignature;
  let eventsSignature;
  let runId;
  let accessToken = '';
  let invalidToken = false;
  let selectedOverride = '';

  function model() {
    const execution = snapshot?.execution ?? snapshot ?? {};
    const planning = snapshot?.planning ?? {};
    const scenario = planning.scenario ?? {};
    const vehicles = (snapshot?.vehicles ?? execution.vehicles ?? []).map(row => ({
      ...row, id: row.vehicleId ?? row.id, status: row.simState ?? row.executionStage ?? row.status,
      shipmentId: row.currentOrder ?? row.shipmentId, fuelPercent: row.fuelPercent ?? row.fuelLevelPct,
      routeProgress: row.routeProgress ?? (Number.isFinite(row.routeProgressPct) ? row.routeProgressPct / 100 : null)
    }));
    const plans = new Map((planning.plan?.plans ?? []).map(plan => [plan.shipmentId, plan]));
    const orders = new Map((scenario.shipments ?? []).map(order => [order.id, order]));
    for (const row of snapshot?.orders ?? execution.orders ?? []) {
      const id = row.shipmentId ?? row.id;
      if (id) {
        const order = { ...orders.get(id), ...row, id };
        order.deliveredAt ??= row.milestones?.delivered?.at;
        orders.set(id, order);
      }
    }
    const until = epoch(snapshot?.simulationTime ?? execution.simulatedAt ?? execution.clock ?? scenario.now);
    return { execution, planning, scenario, vehicles, plans, orders: [...orders.values()], until };
  }

  function selected(model) {
    return model.orders.find(order => order.id === selectedId);
  }

  function select(id) {
    selectedId = id;
    ui['order-selector'].value = id;
    onOrderSelected?.(id);
    render();
  }

  function renderOrder(order, plan, model) {
    const milestones = order ? stageMilestones(model.planning, order) : {};
    const signature = JSON.stringify([order, plan, milestones, model.scenario.sites ?? [], riskState(order, plan, model.until)]);
    if (signature === orderSignature) return;
    orderSignature = signature;
    const sites = new Map((model.scenario.sites ?? []).map(site => [site.id, site]));
    const siteTitle = id => english(sites.get(id)?.name, id);
    if (!order) {
      ui['order-path'].textContent = '';
      ui['order-summary'].replaceChildren();
      ui.milestones.replaceChildren();
      note(ui['order-empty'], 'No order is available in this run.');
      return;
    }
    const stage = orderStage(order);
    const hub = plan?.hubId ?? order.hubId;
    ui['order-path'].textContent = [plan?.originId ?? order.originId, hub, plan?.destinationId ?? order.destinationId]
      .filter(Boolean).map(siteTitle).join(' → ');
    const risk = riskState(order, plan, model.until);
    description(ui['order-summary'], [
      ['Status', statuses[stage] ?? human(stage)], ['Current vehicle', order.vehicleId ?? '—'],
      ['Planned arrival', stamp(plan?.arrivalAt)], ['Actual arrival', stamp(order.deliveredAt ?? milestones.delivered?.at)],
      ['Deadline', stamp(order.deadlineAt ?? plan?.deadlineAt)], ['Delivery risk', risk ? 'At risk' : stage === 'delivered' ? 'Delivered' : stage === 'cancelled' ? 'Cancelled' : 'None flagged', risk ? 'attention' : ''],
      ['Plan fuel', numeric(plan?.metrics?.fuelLiters, ' L')], ['Plan slack', numeric(plan?.slackMinutes, ' min')]
    ]);
    const detailRows = milestoneFields.flatMap(([type, label, field]) => {
      const actual = milestones[type];
      const planned = plan?.[field];
      const when = actual?.at ?? actual?.timestamp;
      if (actual == null && planned == null) return [];
      const late = Number.isFinite(epoch(when)) && epoch(when) > epoch(planned) && type === 'delivered';
      const resource = actual?.vehicleId ?? actual?.dockId
        ?? (['load_started','unload_started'].includes(type) ? plan?.[type === 'load_started' ? 'loadDockId' : 'unloadDockId'] : null);
      return [{ fields: [label, stamp(planned), stamp(when), resource ?? '—'], risks: late ? [2] : [],
        sortTime: Number.isFinite(epoch(when)) ? epoch(when) : epoch(planned) }];
    });
    detailRows.sort((a, b) => a.sortTime - b.sortTime);
    ui.milestones.replaceChildren(...(detailRows.length ? [table(['Milestone', 'Plan', 'Actual', 'Resource'], detailRows)] : []));
    const diagnostics = (model.planning.plan?.diagnostics ?? []).filter(item => item.shipmentId === order.id)
      .map(item => english(item.message, human(item.code))).filter(Boolean);
    note(ui['order-empty'], diagnostics.join(' ') || (detailRows.length ? '' : 'No plan or execution milestones are available for this order.'));
  }

  function editableBeforeDispatch(order) {
    return ['scheduled','awaiting_dispatch'].includes(orderStage(order));
  }

  function openOrder(mode, current = null) {
    if (!snapshot?.canWrite || saving) return;
    actionMode = mode;
    editingId = current?.id;
    const modelData = model();
    limitedEdit = mode === 'edit' && (!editableBeforeDispatch(current) || Object.keys(stageMilestones(modelData.planning, current)).length > 0);
    const entries = (modelData.scenario.sites ?? []).map(site => [site.id, english(site.name, site.id)]);
    const hubs = (modelData.scenario.hubs ?? []).map(hub => [hub.id, english(hub.name, hub.id)]);
    options(ordersForm.originId, entries, 'Choose origin');
    options(ordersForm.destinationId, entries, 'Choose destination');
    options(ordersForm.hubId, hubs, 'Choose automatically');
    options(ordersForm.inboundVehicleId, modelData.vehicles.map(vehicle => [vehicle.id, vehicle.id]), 'Assign automatically');
    ui['order-form'].reset();
    const cancel = mode === 'cancel';
    ui['order-fields'].hidden = cancel;
    ui['cancel-reason'].hidden = !cancel;
    for (const control of ui['order-fields'].querySelectorAll('input,select')) {
      control.disabled = cancel || limitedEdit && !['deadlineAt','priority'].includes(control.name);
    }
    ordersForm.id.readOnly = mode !== 'create';
    ordersForm.inboundVehicleId.disabled = mode !== 'create';
    ordersForm.reason.disabled = !cancel;
    ui['order-dialog-title'].textContent = mode === 'create' ? 'New order'
      : mode === 'edit' ? `${limitedEdit ? 'Adjust deadline or priority' : 'Edit'} · ${editingId}` : `Cancel ${editingId}`;
    ui['order-submit'].textContent = mode === 'create' ? 'Create order' : mode === 'edit' ? 'Save changes' : 'Cancel order';
    if (!cancel) {
      const fields = ['id','originId','destinationId','hubId','inboundVehicleId','cargoKg','priority'];
      for (const field of fields) if (current?.[field] != null) ordersForm[field].value = current[field];
      ordersForm.releaseAt.value = inputTime(current?.releaseAt ?? modelData.until);
      ordersForm.deadlineAt.value = inputTime(current?.deadlineAt ?? modelData.until + 4 * 3600);
      ordersForm.requiresTransfer.checked = current?.requiresTransfer === true;
    }
    note(ui['order-error'], '');
    ui['order-dialog'].showModal();
  }

  function renderOrders(data) {
    const canWrite = snapshot.canWrite === true;
    const shadow = JSON.stringify(data.orders.map(order => {
      const plan = data.plans.get(order.id);
      return [order.id, orderStage(order), order.originId, order.destinationId, order.deliveredAt,
        order.deadlineAt, plan?.arrivalAt, plan?.locked, riskState(order, plan, data.until),
        Object.keys(stageMilestones(data.planning, order)).length];
    }));
    const signature = JSON.stringify([shadow, selectedId, canWrite, saving, failed]);
    if (tableSignature === signature) return;
    tableSignature = signature;
    const focus = document.activeElement?.dataset?.executionFocus;
    const rows = data.orders.map(order => {
      const plan = data.plans.get(order.id);
      const risk = riskState(order, plan, data.until);
      const stage = orderStage(order);
      const name = action(order.id, () => select(order.id), 'simulation-order-link');
      name.dataset.executionFocus = `select-${order.id}`;
      const fields = [name, `${order.originId ?? '—'} → ${order.destinationId ?? '—'}`, statuses[stage] ?? human(stage),
        stamp(order.deadlineAt), stamp(plan?.arrivalAt), stamp(order.deliveredAt), risk ? 'At risk' : '—'];
      if (canWrite) {
        const actions = element('div', '', 'simulation-actions');
        if (!plan?.locked && !['delivered','cancelled'].includes(stage)) {
          const beforeDispatch = editableBeforeDispatch(order) && Object.keys(stageMilestones(data.planning, order)).length === 0;
          const thisOrder = () => model().orders.find(item => item.id === order.id);
          const edit = action(beforeDispatch ? 'Edit' : 'Adjust', () => openOrder('edit', thisOrder()));
          edit.dataset.executionFocus = `edit-${order.id}`;
          edit.disabled = saving || failed;
          actions.append(edit);
          if (beforeDispatch) {
            const cancel = action('Cancel', () => openOrder('cancel', thisOrder()), 'simulation-edit-button cancel');
            cancel.dataset.executionFocus = `cancel-${order.id}`;
            cancel.disabled = saving || failed;
            actions.append(cancel);
          }
        }
        fields.push(actions);
      }
      return { fields, selected: selectedId === order.id, risks: risk ? [6] : [] };
    });
    const headings = ['Order', 'Lane', 'Status', 'Deadline', 'Plan ETA', 'Actual delivery', 'Risk'];
    if (canWrite) headings.push('Actions');
    ui['order-table'].replaceChildren(rows.length ? table(headings, rows) : element('p', 'No orders in this run.', 'simulation-empty'));
    if (focus) [...ui['order-table'].querySelectorAll('[data-execution-focus]')]
      .find(button => button.dataset.executionFocus === focus)?.focus({ preventScroll: true });
  }

  function renderKpis(model) {
    const risk = model.orders.filter(order => riskState(order, model.plans.get(order.id), model.until)).length;
    const delivered = model.orders.filter(order => orderStage(order) === 'delivered');
    const onTime = delivered.filter(order => epoch(order.deliveredAt) <= epoch(order.deadlineAt)).length;
    const comparable = delivered.filter(order => Number.isFinite(epoch(order.deliveredAt)) && Number.isFinite(epoch(order.deadlineAt))).length;
    const moving = model.vehicles.filter(vehicle => Number.isFinite(vehicle.speedKmh) && vehicle.speedKmh > 0).length;
    const alerts = (snapshot.events ?? model.execution.events ?? []).filter(event => isAlert(event)).length;
    description(ui.kpis, [
      ['Active orders', numeric(model.orders.filter(order => !['delivered','cancelled'].includes(orderStage(order))).length)],
      ['Delivered', numeric(delivered.length)],
      ['Actual on-time', comparable ? `${onTime} / ${comparable}` : '—'],
      ['At risk', numeric(risk), risk ? 'attention' : ''],
      ['Moving vehicles', numeric(moving)],
      ['Recent alerts', numeric(alerts), alerts ? 'attention' : '']
    ]);
  }

  function isAlert(event) {
    return ['warning','error','critical','high'].includes(event.severity)
      || ['out_of_fuel','route_blocked','late_delivery','order_at_risk','plan_rejected'].includes(event.type ?? event.kind);
  }

  function renderEvents(model) {
    const owned = model.execution.events;
    const events = Array.isArray(owned) && owned !== model.planning.eventHistory && snapshot.canControlTime !== false ? owned : [];
    const parties = [...events.map(event => [event, 'Execution']),
      ...(model.planning.eventHistory ?? []).map(event => [event, 'Planning'])];
    const keys = new Set();
    const recent = parties.sort((a, b) => (epoch(b[0].at ?? b[0].timestamp ?? b[0].simulatedAt) || 0)
      - (epoch(a[0].at ?? a[0].timestamp ?? a[0].simulatedAt) || 0)).filter(([event]) => {
        if (!event.eventId) return true;
        if (keys.has(event.eventId)) return false;
        keys.add(event.eventId);
        return true;
      }).slice(0, 18);
    const ack = snapshot.planAcknowledgement ?? model.execution.lastAck ?? model.planning.planAcknowledgements?.at(-1);
    const signature = JSON.stringify([recent, model.planning.revision, ack]);
    if (signature === eventsSignature) return;
    eventsSignature = signature;
    ui.revision.textContent = [
      Number.isInteger(model.planning.revision) ? `Planning revision ${model.planning.revision}` : '',
      Number.isInteger(ack?.revision) ? `Execution ${ack.accepted ? 'accepted' : 'rejected'} revision ${ack.revision}` : ''
    ].filter(Boolean).join(' · ');
    ui.events.replaceChildren(...recent.map(([event, source]) => {
      const type = event.type ?? event.kind ?? event.event_type;
      const detail = event.event ?? event;
      const stage = detail.stage;
      const own = detail.shipmentId ?? detail.orderId ?? detail.vehicleId ?? detail.shipment?.id ?? '';
      const title = stage ? human(stage) : eventNames[type] ?? (human(type) || 'Run event');
      const item = element('li', '', isAlert(event) ? 'event-alert' : '');
      item.append(element('strong', [title, own].filter(Boolean).join(' · ')),
        element('span', [source, stamp(event.at ?? event.timestamp ?? event.simulatedAt)].join(' · ')));
      const reason = english(event.reason ?? event.message, '');
      if (reason || event.changed === false) {
        item.append(element('p', reason || 'Evaluated without a plan change.'));
      }
      return item;
    }));
    ui['events-empty'].hidden = recent.length > 0;
  }

  function renderEventFields(data = null) {
    const current = data ?? (snapshot?.enabled ? model() : null);
    if (!current) return;
    const type = ui['event-form'].elements.type.value;
    const entries = current.vehicles.map(vehicle => [vehicle.id, vehicle.id]);
    const routeChoices = (current.scenario.routes ?? []).map(route => [
      route.id, `${route.id}${route.available === false ? ' · blocked' : ''}`
    ]);
    const hubs = current.scenario.hubs ?? [];
    const signature = JSON.stringify([type, entries, routeChoices, hubs.map(hub => [hub.id, hub.docks?.map(dock => dock.id)])]);
    if (ui['event-fields'].dataset.fields === signature) return;
    ui['event-fields'].dataset.fields = signature;
    const fields = [];
    const required = { required: '' };
    if (type === 'fuel' || type === 'availability') fields.push(buildField('Vehicle', 'vehicleId', required, entries));
    if (type === 'fuel') fields.push(buildField('Fuel level (%)', 'fuelPercent', { type:'number', min:'0', max:'100', step:'any', required:'' }));
    if (type === 'availability') fields.push(buildField('Availability', 'available', required, [['false','Unavailable'],['true','Available']]));
    if (type === 'route') {
      const routeField = buildField('Route', 'routeId', required, routeChoices);
      const availability = buildField('Route status', 'routeAvailable', required, [['true','Open'],['false','Blocked']]);
      const routeSelector = routeField.querySelector('select');
      const availabilitySelector = availability.querySelector('select');
      const readAvailability = () => {
        const route = (current.scenario.routes ?? []).find(row => row.id === routeSelector.value);
        availabilitySelector.value = String(route?.available !== false);
      };
      routeSelector.addEventListener('change', readAvailability);
      readAvailability();
      fields.push(routeField, availability, buildField('New travel estimate (min, optional)', 'durationMinutes',
        { type:'number', min:'0.1', max:'10000', step:'any' }));
    }
    if (type === 'dock') {
      const hubField = buildField('Hub', 'hubId', required, hubs.map(hub => [hub.id, english(hub.name, hub.id)]));
      const dockField = buildField('Dock', 'dockId', required, (hubs[0]?.docks ?? []).map(dock => [dock.id, english(dock.name, dock.id)]));
      hubField.querySelector('select').addEventListener('change', event => {
        const hub = hubs.find(item => item.id === event.target.value);
        options(dockField.querySelector('select'), (hub?.docks ?? []).map(dock => [dock.id, english(dock.name, dock.id)]));
      });
      fields.push(hubField, dockField, buildField('Available after (min)', 'delayMinutes', { type:'number', min:'0', max:'1440', required:'' }));
    }
    ui['event-fields'].replaceChildren(...fields);
  }

  function render() {
    const locked = Boolean(snapshot?.locked);
    const waiting = Boolean(snapshot?.waiting);
    const available = snapshot?.enabled === true && !locked && !waiting;
    const canWrite = available && snapshot.canWrite === true;
    const status = failed
      ? available ? 'Could not refresh the run. Showing the last received simulation data.' : 'The simulation service is unavailable.'
      : !snapshot ? 'Loading the simulation.'
        : locked ? invalidToken ? 'Access token was not accepted. Try again.' : 'Unlock to view the simulation.'
          : waiting ? 'Waiting for the first accepted plan from this run.'
            : !available ? 'Simulation data is not enabled on this connection. The optimization view remains available.' : '';
    note(ui.status, status, failed);
    ui.content.hidden = !available;
    ui.create.hidden = !canWrite;
    ui.auth.hidden = !locked || !snapshot.requiresToken;
    ui.lock.hidden = !accessToken;
    ui['clock-form'].hidden = !canWrite || snapshot.canControlTime !== true;
    ui.controls.hidden = !canWrite;
    ui.refresh.disabled = loading && !snapshot;
    if (!available) {
      note(ui.source, '');
      if (locked) {
        if (ui['order-dialog'].open) ui['order-dialog'].close();
        for (const area of [ui['order-table'],ui.kpis,ui['order-summary'],ui.milestones,ui.events,ui['order-selector']]) area.replaceChildren();
        delete ui['order-selector'].dataset.options;
        tableSignature = orderSignature = eventsSignature = undefined;
        if (runId) map.render('locked', [], [], []);
        runId = selectedId = selectedOverride = '';
        pendingEvent = null;
      }
      return;
    }
    const current = model();
    const id = snapshot.runId ?? current.execution.runId;
    if (id !== runId) {
      runId = id;
      selectedId = '';
      orderSignature = undefined;
      tableSignature = undefined;
      eventsSignature = undefined;
    }
    const modeLabel = snapshot.canControlTime === true ? 'Local simulator' : canWrite ? 'Hosted simulator · Kafka commands' : 'Read-only simulation projection';
    note(ui.source, `${modeLabel}${runId ? ` · Run ${runId}` : ''} · Display times use ${Intl.DateTimeFormat().resolvedOptions().timeZone}.`);
    const speed = Number(snapshot.speed ?? current.execution.speed);
    const paused = snapshot.paused ?? current.execution.paused;
    description(ui.clock, [['Simulation time', `${stamp(current.until)}${paused === true ? ' · Paused' : Number.isFinite(speed) ? ` · ${speed}×` : ''}`]]);
    if (Number.isFinite(speed) && [...clockControls.speed.options].some(option => option.value === String(speed))) clockControls.speed.value = String(speed);
    ui.pause.textContent = paused === true ? 'Resume' : 'Pause';
    ui.pause.setAttribute('aria-pressed', paused === true ? 'true' : 'false');
    for (const item of [ui.create, ui.pause, ui.step, ui['event-submit'], ui['order-submit'], clockControls.speed]) {
      item.disabled = saving || failed;
    }
    options(ui['order-selector'], current.orders.map(order => [order.id, order.id]));
    if (selectedOverride && current.orders.some(order => order.id === selectedOverride)) {
      selectedId = selectedOverride;
      selectedOverride = '';
    }
    if (!selected(current)) {
      const next = current.orders.find(order => !['delivered','cancelled'].includes(orderStage(order))) ?? current.orders[0];
      selectedId = next?.id ?? '';
      if (selectedId) onOrderSelected?.(selectedId);
    }
    ui['order-selector'].value = selectedId;
    ui['order-selector'].disabled = !current.orders.length;
    const order = selected(current);
    const plan = current.plans.get(selectedId);
    const mapMode = ui['map-mode'].value;
    const labels = mapMode === 'order'
      ? ['Order route', order ? `Observed travel and plan routes for ${order.id}.` : 'Select an order to inspect its route.']
      : ['Fleet map', 'Observed simulation positions and traveled paths.'];
    ui['map-title'].textContent = labels[0];
    ui['map-description'].textContent = labels[1];
    const geometry = mapSelection({ mode: mapMode, order, plan, planning: current.planning, execution: current.execution, vehicles: current.vehicles });
    map.render(`${runId}:${mapMode}:${mapMode === 'order' ? selectedId : 'all'}`, geometry.paths, geometry.markers, geometry.stops);
    renderKpis(current);
    renderOrder(order, plan, current);
    renderOrders(current);
    renderEvents(current);
    if (canWrite) renderEventFields(current);
  }

  async function refresh(force = false) {
    if (loading && !force) return;
    loading = true;
    const revision = ++requestIndex;
    try {
      const { body:latest } = await fetchSimulation(accessToken);
      if (revision !== requestIndex) return;
      if (typeof latest?.enabled !== 'boolean') throw new Error('Invalid simulation data');
      snapshot = latest;
      failed = false;
      if (latest.locked && accessToken) {
        accessToken = '';
        invalidToken = true;
      }
    } catch {
      if (revision === requestIndex) failed = true;
    } finally {
      if (revision === requestIndex) {
        loading = false;
        render();
      }
    }
  }

  async function apply(payload, target = ui.feedback, onSuccess) {
    if (saving || failed || !snapshot?.canWrite) return;
    saving = true;
    let data = payload;
    if (payload.action === 'event') {
      pendingEvent = identifiers(pendingEvent, payload.event);
      data = { ...payload, event: { ...payload.event, eventId: pendingEvent.eventId } };
    }
    render();
    try {
      const response = await fetchSimulation(accessToken, data);
      pendingEvent = null;
      onSuccess?.();
      note(ui.feedback, response.status === 202 ? 'Command queued. Waiting for the hosted plan update.' : 'Simulation updated.');
      await refresh(true);
    } catch (error) {
      note(target, failure(error), true);
      if ([401,403,409].includes(error.status)) await refresh(true);
    } finally {
      saving = false;
      render();
    }
  }

  ui.refresh.addEventListener('click', () => refresh(true));
  ui.auth.addEventListener('submit', async event => {
    event.preventDefault();
    accessToken = ui.token.value.trim();
    ui.token.value = '';
    invalidToken = false;
    if (!accessToken) return;
    await refresh(true);
    (snapshot?.locked ? ui.token : ui.lock).focus();
  });
  ui.lock.addEventListener('click', async () => {
    accessToken = '';
    invalidToken = false;
    failed = false;
    snapshot = { enabled: true, locked: true, requiresToken: true };
    render();
    await refresh(true);
    ui.token.focus();
  });
  ui['order-selector'].addEventListener('change', () => select(ui['order-selector'].value));
  ui['map-mode'].addEventListener('change', render);
  ui.create.addEventListener('click', () => openOrder('create'));
  ui['order-close'].addEventListener('click', () => ui['order-dialog'].close());
  ui.pause.addEventListener('click', () => apply({ action: 'configure', paused: snapshot.paused !== true }));
  ui.step.addEventListener('click', () => apply({ action: 'advance', seconds: 300 }));
  clockControls.speed.addEventListener('change', () => apply({ action:'configure', speed:Number(clockControls.speed.value) }));
  ui['event-form'].elements.type.addEventListener('change', () => renderEventFields());
  ui['event-form'].addEventListener('submit', event => {
    event.preventDefault();
    const { type, vehicleId, fuelPercent, available, routeId, routeAvailable, durationMinutes, hubId, dockId, delayMinutes } =
      Object.fromEntries(new FormData(ui['event-form']));
    const content = type === 'fuel' ? { type:'vehicle_updated', vehicleId, fuelPercent:Number(fuelPercent) }
      : type === 'availability' ? { type:'vehicle_updated', vehicleId, available:available === 'true' }
        : type === 'route' ? { type:'route_updated', routeId, available:routeAvailable === 'true',
          ...(durationMinutes && { durationMinutes:Number(durationMinutes) }) }
          : { type:'dock_updated', hubId, dockId, availableAt:model().until + Number(delayMinutes) * 60 };
    note(ui.feedback, '');
    void apply({ action:'event', event:content });
  });

  ui['order-form'].addEventListener('submit', event => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(ui['order-form']));
    note(ui['order-error'], '');
    let content;
    if (actionMode === 'cancel') {
      content = { type:'shipment_cancelled', shipmentId:editingId, ...(values.reason?.trim() && { reason:values.reason.trim() }) };
    } else if (limitedEdit) {
      const current = model().orders.find(order => order.id === editingId);
      const deadlineAt = epoch(values.deadlineAt);
      if (!(deadlineAt > epoch(current?.releaseAt))) {
        note(ui['order-error'], 'Delivery deadline must follow release time.', true);
        return;
      }
      const changes = {};
      if (inputTime(current?.deadlineAt) !== values.deadlineAt) changes.deadlineAt = deadlineAt;
      if (current?.priority !== Number(values.priority)) changes.priority = Number(values.priority);
      if (!Object.keys(changes).length) {
        note(ui['order-error'], 'No order fields changed.');
        return;
      }
      content = { type:'shipment_updated', shipmentId:editingId, changes };
    } else {
      const releaseAt = epoch(values.releaseAt);
      const deadlineAt = epoch(values.deadlineAt);
      if (!(deadlineAt > releaseAt) || values.originId === values.destinationId
        || (values.hubId && [values.originId,values.destinationId].includes(values.hubId))) {
        note(ui['order-error'], 'Choose distinct sites and a deadline after release.', true);
        return;
      }
      const shipment = { id:values.id.trim(), originId:values.originId, destinationId:values.destinationId,
        ...(values.hubId && { hubId:values.hubId }), ...(values.inboundVehicleId && { inboundVehicleId:values.inboundVehicleId }),
        cargoKg:Number(values.cargoKg), priority:Number(values.priority), releaseAt, deadlineAt,
        requiresTransfer:ordersForm.requiresTransfer.checked };
      if (actionMode === 'edit') {
        const previous = model().orders.find(order => order.id === editingId);
        const changes = {};
        for (const field of ['originId','destinationId','cargoKg','priority','requiresTransfer']) {
          if (shipment[field] !== (previous?.[field] ?? (field === 'requiresTransfer' ? false : undefined))) changes[field] = shipment[field];
        }
        if (previous?.hubId !== shipment.hubId) changes.hubId = shipment.hubId || null;
        for (const field of ['releaseAt','deadlineAt']) {
          if (inputTime(previous?.[field]) !== values[field]) changes[field] = shipment[field];
        }
        if (!Object.keys(changes).length) {
          note(ui['order-error'], 'No order fields changed.');
          return;
        }
        content = { type:'shipment_updated', shipmentId:editingId, changes };
      } else {
        content = { type:'shipment_created', shipment };
      }
    }
    void apply({ action:'event', event:content }, ui['order-error'], () => {
      if (content.type === 'shipment_created') {
        selectedId = content.shipment.id;
        onOrderSelected?.(selectedId);
      }
      ui['order-dialog'].close();
    });
  });

  return {
    setSelectedOrder(id) {
      selectedOverride = id;
      if (visible) render();
    },
    setVisible(show) {
      if (show === visible) return;
      visible = show;
      clearInterval(polling);
      if (show) {
        map.show();
        void refresh();
        polling = setInterval(() => { if (!saving) void refresh(); }, 1500);
      }
    }
  };
}
