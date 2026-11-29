const strategyNames = {
  fastest_fixed: '最短時間・固定車輛', eco_fixed: '最低油耗・固定車輛',
  fastest_dynamic: '最短時間・動態派車', eco_independent: '最低油耗・分段選路', joint: '路線與資源聯合規劃'
};
const eventNames = {
  shipment_created: '新增訂單', inbound_eta_updated: '調整首程預計抵達',
  vehicle_updated: '更新車輛及油量', dock_updated: '調整月台可用時間',
  inbound_started: '回報首程已發車', cargo_ready: '回報貨物已就緒',
  plan_locked: '鎖定訂單方案', advance_clock: '推進模擬時鐘', telemetry_updated: '遙測觸發重新規劃'
};
const routeColors = { inbound: '#2260a0', outbound: '#267453', reposition: '#a26827' };
const fuelBands = [
  { limit: 30, color: '#286e52', label: '< 30' },
  { limit: 45, color: '#93621f', label: '30–<45' },
  { limit: 60, color: '#ad4b31', label: '45–<60' },
  { limit: Infinity, color: '#78385f', label: '≥ 60' }
];
const unknownFuel = { color: '#717d77', label: '無資料' };
const dateFormatter = new Intl.DateTimeFormat('zh-TW', { dateStyle: 'medium', timeStyle: 'short', hour12: false });
const timeFormatter = new Intl.DateTimeFormat('zh-TW', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const numberFormatter = new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 1 });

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
  return item?.name ?? item?.label ?? item?.id ?? '—';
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
  return route?.name ?? route?.label ?? route?.id ?? '—';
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
  const source = coverage >= 100 ? '遙測校準'
    : coverage > 0 ? `混合估算・遙測覆蓋 ${number(coverage, '%')}` : '車型或情境估算';
  return { ...band, detail: `${number(value, ' L/100 km')} · ${source}` };
}

function buildMap(host, status, legend, fuelLegend, fitButton) {
  let map;
  let layers;
  let fitBounds;
  let mapSignature = '';
  let spatialSignature = '';
  let tilesLoaded = false;
  const L = window.L;
  const fit = () => {
    if (map && fitBounds?.isValid()) {
      map.invalidateSize({ animate: false, pan: false });
      map.fitBounds(fitBounds, { padding: [30, 30], maxZoom: 14, animate: false });
    }
  };
  fitButton.addEventListener('click', fit);
  if (L && typeof ResizeObserver !== 'undefined') {
    new ResizeObserver(() => map?.invalidateSize({ animate: false, pan: false })).observe(host);
  }

  function start() {
    if (!L || map) return;
    map = L.map(host, { zoomControl: true, scrollWheelZoom: false });
    map.setView([22, 79], 5);
    map.attributionControl.setPrefix(false);
    const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    });
    tiles.on('tileload', () => {
      tilesLoaded = true;
      if (fitBounds?.isValid()) note(status, '');
    });
    tiles.on('tileerror', () => {
      if (!tilesLoaded && fitBounds?.isValid()) note(status, '道路底圖暫時無法載入，仍可檢視候選路線及站點。');
    });
    tiles.addTo(map);
    layers = L.layerGroup().addTo(map);
  }

  function coordinate(site) {
    const value = site?.coordinates ?? [site?.latitude ?? site?.lat, site?.longitude ?? site?.lon];
    return Array.isArray(value) && value.length === 2 && value.every(Number.isFinite) ? value : null;
  }

  return {
    show() { if (map) requestAnimationFrame(() => map.invalidateSize({ animate: false, pan: false })); },
    clear() {
      layers?.clearLayers();
      legend.replaceChildren();
      fuelLegend.replaceChildren();
      fitBounds = null;
      if (map) map.setView([22, 79], 5);
      mapSignature = '';
      spatialSignature = '';
    },
    update(shipment, plan, routes, sites, recommended, fuelMode) {
      const northbound = routes.filter(route => route.fromId === shipment?.originId && route.toId === shipment?.hubId);
      const southbound = routes.filter(route => route.fromId === shipment?.hubId && route.toId === shipment?.destinationId);
      const reposition = routes.find(route => route.id === plan?.repositionRouteId);
      const rows = [...northbound.map(route => [route, 'inbound', route.id === plan?.inboundRouteId]),
        ...southbound.map(route => [route, 'outbound', route.id === plan?.outboundRouteId]),
        ...(reposition ? [[reposition, 'reposition', true]] : [])];
      const stops = [['originId','起運'], ['hubId','轉運'], ['destinationId','交付']].map(([key, label]) => {
        const site = sites.get(shipment?.[key]);
        return [label, labelOf(site), coordinate(site)];
      });
      const nextSignature = JSON.stringify([rows, stops, recommended, fuelMode]);
      if (nextSignature === mapSignature) return;
      mapSignature = nextSignature;
      const mappedRoutes = rows.map(([route, kind, selected]) => {
        const points = (route.coordinates ?? []).filter(pair => Array.isArray(pair) && pair.length === 2 && pair.every(Number.isFinite));
        return { route, kind, selected, points, fuel: fuelMode ? fuelRate(route) : null };
      });
      const nextSpatial = JSON.stringify([mappedRoutes.map(item => item.points), stops]);
      const refit = nextSpatial !== spatialSignature;
      spatialSignature = nextSpatial;
      fitButton.disabled = true;
      fuelLegend.hidden = !fuelMode;
      if (fuelMode) {
        const bands = element('div', '', 'planning-map-legend');
        bands.append(element('strong', 'L/100 km'), ...[...fuelBands, unknownFuel].map(band => {
          const chip = element('span', '', 'planning-route-key');
          const line = element('i');
          line.style.setProperty('--route-color', band.color);
          chip.append(line, element('span', band.label));
          return chip;
        }));
        fuelLegend.replaceChildren(bands, element('p', '色彩代表整條候選路線的平均油耗，並標示遙測覆蓋或估算來源。'));
      }
      legend.replaceChildren(...mappedRoutes.map(({ route, kind, selected, fuel }) => {
        const chip = element('span', '', selected ? 'planning-route-key selected' : 'planning-route-key');
        const swatch = element('i');
        swatch.style.setProperty('--route-color', fuel?.color ?? routeColors[kind]);
        swatch.classList.toggle('candidate', !selected);
        const segment = kind === 'inbound' ? '首程' : kind === 'outbound' ? '末程' : '空車調位';
        const evidence = route.roadEvidence?.sampleCount > 0 ? ` · ${route.roadEvidence.sampleCount} 筆樣本` : '';
        const eligibility = route.hgvAllowed === false ? ' · 貨車不適用' : '';
        const chosen = selected ? recommended ? ' · 推薦' : ' · 此策略採用' : '';
        const details = fuel ? fuel.detail : `${number(route.durationMinutes, ' 分')} · ${number(route.fuelLiters, ' L')}${evidence}`;
        chip.append(swatch, element('span', `${segment} · ${routeName(route)} · ${details}${chosen}${eligibility}`));
        return chip;
      }));
      if (!L) {
        note(status, '地圖元件暫時無法載入。');
        return;
      }
      start();
      layers.clearLayers();
      fitBounds = L.latLngBounds([]);
      for (const { route, kind, selected, points, fuel } of [...mappedRoutes].sort((a,b) => Number(a.selected) - Number(b.selected))) {
        if (points.length < 2) continue;
        for (const point of points) fitBounds.extend(point);
        L.polyline(points, {
          color: fuel?.color ?? routeColors[kind], weight: selected ? 6 : 3, opacity: selected ? .93 : .72,
          dashArray: selected && kind !== 'reposition' ? undefined : '7 6'
        }).bindTooltip(element('span', fuel ? `${routeName(route)} · ${fuel.detail}` : routeName(route))).addTo(layers);
      }
      for (const [key, name, point] of stops) {
        if (!point) continue;
        fitBounds.extend(point);
        const marker = L.circleMarker(point, { radius: 7, color: '#fff', weight: 2, fillColor: '#17392f', fillOpacity: 1 });
        marker.bindTooltip(element('span', `${key} · ${name}`), { permanent: true, direction: 'top', offset: [0, -4] }).addTo(layers);
      }
      fitButton.disabled = !fitBounds.isValid();
      note(status, fitBounds.isValid() ? '' : '此訂單尚無可在地圖顯示的站點或路線。');
      if (refit) requestAnimationFrame(fit);
    }
  };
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
    const label = element('th', key === selected ? `${first} · 建議` : first);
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
  if ([401, 403].includes(error.status)) return '無法驗證操作權限，請重新輸入權杖。';
  if (error.status === 409) return '目前狀態已變更，請確認訂單和規劃後再操作。';
  if ([400, 422].includes(error.status)) return '更新未通過檢查。請確認訂單、車輛、站點與時間。';
  return '目前無法儲存更新，請稍後再試。';
}

export function createOptimizationView() {
  const get = id => document.getElementById(`planning-${id}`);
  const ui = Object.fromEntries(['status','clock','mode','refresh','order-start','auth','token','content',
    'recommendation-label','recommendation','reason','metrics','road-source','map','map-mode','map-fit','map-status','map-legend','fuel-legend',
    'shipment','strategy','shipment-path','order-summary','timeline','timeline-empty','strategies','diagnostics','resources','resource-count',
    'last-event','clear-token','event','event-fields','event-submit','event-feedback','event-history','event-empty','changes',
    'order','order-form','order-timezone','order-feedback','order-submit','order-cancel'].map(id => [id, get(id)]));
  const routeMap = buildMap(ui.map, ui['map-status'], ui['map-legend'], ui['fuel-legend'], ui['map-fit']);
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
          ['配車', [vehicleLabel(selected.inboundVehicleId), vehicleLabel(selected.outboundVehicleId)].filter(Boolean).join(' → ')],
          ['預計抵達', time(selected.arrivalAt, true)],
          ['最晚到達', time(selected.deadlineAt, true)],
          ['可用餘裕', number(selected.slackMinutes, ' 分'), selected.slackMinutes < 0 ? 'planning-late' : ''],
          ['估計總油耗', number(selected.metrics?.fuelLiters, ' L')],
          ['方案狀態', selected.locked ? '已鎖定' : selected.switched ? '轉運換車' : '原車續運']
        ]
      : shipment ? [['最晚到達', time(shipment.deadlineAt, true)], ['貨重', number(shipment.cargoKg, ' kg')]] : [];
    const dl = element('dl', '', 'planning-facts');
    description(dl, summary);
    ui['order-summary'].replaceChildren(dl);
    const timings = selected ? [
      ['首程出發', selected.inboundDepartAt, vehicleLabel(selected.inboundVehicleId), selectedRoute(selected.inboundRouteId)],
      ['首程抵達轉運站', selected.hubArriveAt],
      ['卸貨', selected.unloadStartAt, selected.unloadDockId, selected.unloadEndAt != null ? `至 ${time(selected.unloadEndAt)}` : ''],
      ['貨物可接運', selected.cargoReadyAt],
      ['空車調位', selected.repositionDepartAt, vehicleLabel(selected.outboundVehicleId), selectedRoute(selected.repositionRouteId)],
      ['末程車輛抵達轉運站', selected.outboundHubArriveAt],
      ['裝貨', selected.loadStartAt, selected.loadDockId, selected.loadEndAt != null ? `至 ${time(selected.loadEndAt)}` : ''],
      ['末程出發', selected.outboundDepartAt, vehicleLabel(selected.outboundVehicleId), selectedRoute(selected.outboundRouteId)],
      ['抵達目的地', selected.arrivalAt]
    ].filter(([, stamp]) => stamp != null).sort((a, b) => (date(a[1])?.getTime() ?? 0) - (date(b[1])?.getTime() ?? 0)) : [];
    ui.timeline.replaceChildren(...timings.map(([title, stamp, ...details]) => {
      const row = element('li');
      row.append(element('time', time(stamp)), element('strong', title));
      const detail = details.filter(value => value && value !== '—').join(' · ');
      if (detail) row.append(element('small', detail));
      return row;
    }));
    const diagnostics = (currentPlan.diagnostics ?? []).filter(item => !item.shipmentId || item.shipmentId === shipment?.id).map(item => item.message || item.code);
    note(ui['timeline-empty'], timings.length ? '' : diagnostics[0] || (shipment ? '目前尚無此訂單的可行時程。' : '新增聯運訂單即可開始規劃。'));
  }

  function renderComparison(snapshot) {
    const strategies = snapshot.baseline?.strategies ?? snapshot.comparison?.strategies ?? {};
    const selected = snapshot.plan.strategy ?? snapshot.baseline?.recommendedStrategy;
    const rows = Object.entries(strategyNames).filter(([key]) => strategies[key]).map(([key, title]) => {
      const variant = strategies[key];
      const metrics = variant.metrics ?? {};
      const diagnostics = variant.diagnostics?.map(item => item.message || item.code).filter(Boolean).join('；');
      const status = variant.feasible
        ? `${number(metrics.onTimeDeliveries)} / ${number(metrics.shipmentCount)}`
        : diagnostics ? `不可行 · ${diagnostics}` : '不可行';
      return [key, title, status, number(metrics.fuelLiters, ' L'), number(metrics.idleFuelLiters, ' L'),
        number(metrics.waitMinutes, ' 分'), number(metrics.transfers), number(metrics.totalCost)];
    });
    ui.strategies.replaceChildren(rows.length ? table(['策略', '準時訂單', '總油耗', '怠速油耗', '等待', '轉運換車', '規劃成本'], rows, selected)
      : element('p', '目前沒有可供比較的策略。', 'planning-card-note'));
    const diagnostics = (snapshot.plan.diagnostics ?? []).map(item => item.message || item.code).filter(Boolean);
    note(ui.diagnostics, diagnostics.join('；'));
  }

  function renderResources(scenario, sites) {
    const vehicles = scenario.vehicles ?? [];
    const hubs = scenario.hubs ?? [];
    ui['resource-count'].textContent = `${vehicles.length} 輛車 · ${hubs.reduce((sum, hub) => sum + (hub.docks?.length ?? 0), 0)} 個月台`;
    const vehicleRows = vehicles.map(vehicle => {
      const usable = vehicle.available !== false;
      const observed = snapshot.telemetry?.[vehicle.id];
      const coverage = observed?.fuelCoverageSeconds > 0 ? `${number(observed.observedFuelLiters, ' L')}（${number(observed.fuelCoverageSeconds, ' 秒')}）` : '—';
      return [
        vehicle.id, choice(vehicle)[1], usable ? '可供調度' : '不可用', labelOf(sites.get(vehicle.siteId)),
        number(vehicle.fuelPercent, '%'), number(vehicle.payloadKg, ' kg'), time(vehicle.availableAt, true), coverage
      ];
    });
    const dockRows = hubs.flatMap(hub => (hub.docks ?? []).map(dock => [
      dock.id, labelOf(sites.get(hub.id)), labelOf(dock), time(dock.availableAt, true)
    ]));
    ui.resources.replaceChildren(
      vehicleRows.length ? table(['車輛', '狀態', '所在站點', '油量', '載重上限', '可用時間', '觀測燃油'], vehicleRows)
        : element('p', '沒有可顯示的車輛。', 'planning-card-note'),
      dockRows.length ? table(['轉運站', '月台', '可用時間'], dockRows)
        : element('p', '沒有可顯示的轉運月台。', 'planning-card-note')
    );
  }

  function renderEvents(selected, routes) {
    const history = snapshot.eventHistory ?? [];
    const latest = history[0];
    ui['last-event'].textContent = latest ? `最近更新 · ${eventNames[latest.type] ?? '規劃事件'}` : '';
    ui['event-history'].replaceChildren(...history.slice(0, 8).map(entry => {
      const row = element('li');
      const subject = entry.shipmentId ?? entry.vehicleId ?? entry.hubId ?? entry.shipment?.id;
      row.append(element('strong', [eventNames[entry.type] ?? entry.type, subject].filter(Boolean).join(' · ')));
      const stamp = entry.at ?? entry.recordedAt ?? entry.timestamp;
      if (stamp != null) row.append(element('span', time(stamp, true)));
      if (entry.reason) row.append(element('p', entry.reason));
      if (entry.changed === false) row.append(element('span', '已評估，維持原方案'));
      return row;
    }));
    ui['event-empty'].hidden = history.length > 0;
    const earlier = (snapshot.previousPlan?.plans ?? []).find(item => item.shipmentId === selected?.shipmentId);
    const updates = [];
    if (earlier && selected) {
      if (earlier.outboundVehicleId !== selected.outboundVehicleId) updates.push(`末程車輛 ${earlier.outboundVehicleId} → ${selected.outboundVehicleId}`);
      for (const [label, key] of [['首程路線','inboundRouteId'],['末程路線','outboundRouteId']]) {
        if (earlier[key] !== selected[key]) {
          const name = id => routeName(routes.find(item => item.id === id));
          updates.push(`${label} ${name(earlier[key])} → ${name(selected[key])}`);
        }
      }
      for (const [label, key] of [['卸貨月台','unloadDockId'],['裝貨月台','loadDockId']]) {
        if (earlier[key] !== selected[key]) updates.push(`${label} ${earlier[key] ?? '—'} → ${selected[key] ?? '—'}`);
      }
      if (earlier.arrivalAt !== selected.arrivalAt) updates.push(`抵達 ${time(earlier.arrivalAt)} → ${time(selected.arrivalAt)}`);
      if (earlier.locked !== selected.locked && selected.locked) updates.push('訂單方案已鎖定');
    }
    ui.changes.replaceChildren(...(updates.length ? [element('h3', '此訂單與上次方案的差異'),
      element('p', updates.join('；'), 'planning-difference')] : []));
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

  function renderEventFields() {
    if (!snapshot?.scenario) return;
    const { scenario, shipments } = sitesAndOrders();
    const type = eventType.value;
    const current = ui.shipment.value;
    const refreshKey = JSON.stringify([type, current, shipments.map(item => item.id),
      (scenario.vehicles ?? []).map(item => item.id), (scenario.hubs ?? []).map(hub => [hub.id, hub.docks?.map(dock => dock.id)])]);
    if (eventSignature === refreshKey) return;
    eventSignature = refreshKey;
    const fields = [];
    const timeField = (label, name) => inputField(label, name, { type: 'datetime-local', required: '' });
    let shipmentSelect;
    if (['inbound_eta_updated', 'inbound_started', 'cargo_ready', 'plan_locked'].includes(type)) {
      const shipment = inputField('訂單', 'shipmentId', { required: '' }, shipments.map(choice));
      shipmentSelect = shipment.querySelector('select');
      shipmentSelect.value = current || shipments[0]?.id || '';
      fields.push(shipment);
    }
    if (type === 'inbound_eta_updated') fields.push(inputField('預計延後（分鐘）', 'delayMinutes', {type:'number', min:'0', max:'360', step:'any', required:''}));
    if (type === 'inbound_started') {
      const routes = inputField('首程路線', 'routeId', { required:'' }, []);
      const select = routes.querySelector('select');
      const setRoutes = () => {
        const shipment = shipments.find(item => item.id === shipmentSelect.value);
        const activeRoute = snapshot.plan.plans?.find(item => item.shipmentId === shipment?.id)?.inboundRouteId;
        const rows = (scenario.routes ?? []).filter(route =>
          route.fromId === shipment?.originId && route.toId === shipment?.hubId && route.hgvAllowed !== false);
        options(select, rows.map(route => [route.id, routeName(route)]), '選擇已出發的路線');
        if (!select.value && rows.some(route => route.id === activeRoute)) select.value = activeRoute;
      };
      setRoutes();
      shipmentSelect.addEventListener('change', setRoutes);
      fields.push(routes, timeField('實際發車時間', 'at'));
    }
    if (type === 'vehicle_updated') {
      fields.push(inputField('車輛', 'vehicleId', { required: '' }, (scenario.vehicles ?? []).map(choice)),
        inputField('可用狀態', 'available', {}, [['','維持原狀'],['yes','可用'],['no','不可用']]),
        inputField('新油量（%）', 'fuelPercent', { type:'number', min:'0', max:'100', step:'any' }));
    }
    if (type === 'dock_updated') {
      const hubs = scenario.hubs ?? [];
      const hubInput = inputField('轉運站', 'hubId', { required:'' }, hubs.map(choice));
      const dockInput = inputField('月台', 'dockId', { required:'' }, (hubs[0]?.docks ?? []).map(choice));
      hubInput.querySelector('select').addEventListener('change', event => {
        const hub = hubs.find(item => item.id === event.target.value);
        options(dockInput.querySelector('select'), (hub?.docks ?? []).map(choice));
      });
      fields.push(hubInput, dockInput, timeField('新的可用時間', 'availableAt'));
    }
    if (type === 'cargo_ready') fields.push(timeField('貨物就緒時間', 'at'));
    if (type === 'advance_clock') fields.push(inputField('推進分鐘數', 'minutes', { type:'number', min:'1', max:'180', required:'' }));
    ui['event-fields'].replaceChildren(...fields);
    for (const input of ui['event-fields'].querySelectorAll('[type="datetime-local"]')) input.value = localInput(scenario.now);
  }

  function render() {
    const locked = Boolean(snapshot?.locked);
    const ready = snapshot && snapshot.enabled !== false && !locked && snapshot.scenario && snapshot.plan;
    const canWrite = Boolean(ready && snapshot.canWrite && !failed);
    const demo = snapshot?.mode === 'demo';
    note(ui.status, failed ? ready ? '同步失敗，目前顯示上次成功讀取的方案。' : '無法連線至聯運規劃服務。'
      : snapshot?.enabled === false ? '聯運規劃功能未啟用。'
        : snapshot?.waiting ? '正在等待遠端 Condense 的規劃結果。'
        : locked ? denied ? '權杖驗證失敗，請重試。'
          : snapshot.requiresToken ? '請驗證權限以查看聯運方案。' : '此連線無法存取聯運方案。'
          : !snapshot ? '正在讀取規劃資料' : '');
    ui.auth.hidden = !(snapshot?.requiresToken && locked);
    ui.content.hidden = !ready;
    ui['order-start'].hidden = !ready || !snapshot.canWrite;
    ui['order-start'].disabled = !canWrite || saving;
    ui['clear-token'].hidden = !activeToken || !snapshot?.requiresToken;
    ui.mode.hidden = !ready || !snapshot.mode;
    ui.mode.textContent = demo ? '模擬營運' : snapshot?.mode === 'remote' ? '遠端規劃' : '營運情境';
    ui.mode.classList.toggle('demo', demo);
    ui.clock.hidden = !ready;
    ui['order-submit'].disabled = !canWrite || saving;
    ui['event-submit'].disabled = !canWrite || saving;
    if (!ready) {
      if (ui.order.open) ui.order.close();
      for (const key of ['recommendation','reason','metrics','shipment','shipment-path','order-summary','timeline','strategies','diagnostics',
        'resources','last-event','event-fields','event-history','changes']) ui[key].replaceChildren();
      for (const select of [order.originId, order.hubId, order.destinationId, order.inboundVehicleId, ui.shipment, ui.strategy]) {
        select.replaceChildren();
        delete select.dataset.options;
      }
      ui['order-form'].reset();
      routeMap.clear();
      renderSignature = '';
      eventSignature = '';
      return;
    }
    const { scenario, sites, shipments } = sitesAndOrders();
    const plan = snapshot.plan;
    const variants = snapshot.baseline?.strategies ?? {};
    options(ui.strategy, [['', '建議方案'], ...Object.entries(strategyNames)
      .filter(([id]) => id !== plan.strategy && variants[id]).map(([id, label]) => [id, label])]);
    const viewedPlan = variants[ui.strategy.value] ?? plan;
    const rows = shipments.map(item => [item.id, item.name ?? item.id]);
    options(ui.shipment, rows);
    if (nextShipment && shipments.some(item => item.id === nextShipment)) {
      ui.shipment.value = nextShipment;
      nextShipment = null;
    }
    const shipment = shipments.find(item => item.id === ui.shipment.value);
    const selected = (viewedPlan.plans ?? []).find(item => item.shipmentId === shipment?.id);
    ui.clock.textContent = `${demo ? '模擬時鐘' : '規劃時點'} ${time(scenario.now, true)} · ${zoneName}`;
    const hubs = scenario.hubs ?? [];
    const siteChoices = [...sites.values()].map(choice);
    options(order.originId, siteChoices, '選擇起運地');
    options(order.destinationId, siteChoices, '選擇目的地');
    options(order.hubId, hubs.map(hub => [hub.id, labelOf(sites.get(hub.id))]), '選擇轉運站');
    options(order.inboundVehicleId, (scenario.vehicles ?? []).map(choice), '選擇車輛');
    ui['order-timezone'].textContent = `輸入時間採用目前裝置時區（${zoneName}）。`;
    ui.event.hidden = !snapshot.canWrite;
    const actions = ['inbound_eta_updated', 'inbound_started', 'vehicle_updated', 'dock_updated', 'cargo_ready', 'plan_locked', ...(demo ? ['advance_clock'] : [])];
    options(eventType, actions.map(action => [action, eventNames[action]]));
    renderEventFields();
    const signature = JSON.stringify([snapshot.scenario, snapshot.plan, snapshot.baseline, snapshot.previousPlan,
      snapshot.recommendationReason, snapshot.roadStats, snapshot.telemetry, snapshot.eventHistory, shipment?.id, ui.strategy.value, ui['map-mode'].value]);
    if (renderSignature === signature) return;
    renderSignature = signature;
    ui['recommendation-label'].textContent = plan.feasible ? '建議採用' : '目前方案';
    ui.recommendation.textContent = plan.feasible ? strategyNames[plan.strategy] ?? plan.strategy : '尚無可行方案';
    ui.reason.textContent = snapshot.recommendationReason ?? snapshot.baseline?.recommendationReason ?? '';
    const metrics = plan.metrics ?? {};
    description(ui.metrics, [['準時訂單', `${number(metrics.onTimeDeliveries)} / ${number(metrics.shipmentCount)}`],
      ['估計總油耗', number(metrics.fuelLiters, ' L')], ['空車里程', number(metrics.emptyDistanceKm, ' km')],
      ['總等待', number(metrics.waitMinutes, ' 分')], ['計畫成本', number(metrics.totalCost)]]);
    const sourceRoutes = scenario.routes ?? [];
    const assignedVehicles = new Map((scenario.vehicles ?? []).map(item => [item.id, item]));
    const routes = sourceRoutes.map(route => {
      const vehicleId = route.fromId === shipment?.originId && route.toId === shipment?.hubId
        ? selected?.inboundVehicleId : selected?.outboundVehicleId;
      const kind = assignedVehicles.get(vehicleId)?.vehicleType;
      const evidence = snapshot.roadStats?.find(row => row.id === route.id && (!kind || row.roadEvidence?.vehicleType === kind));
      return evidence ? { ...route, roadEvidence: evidence.roadEvidence, fuelLayer: {
        fuelLiters: evidence.fuelLiters, roadEvidence: evidence.roadEvidence
      } } : route;
    });
    const sources = new Set(routes.map(item => item.estimateSource).filter(Boolean));
    if (sources.size && [...sources].some(source => /fallback|demo|fixture|estimate|manual|simulation/i.test(source))) {
      ui['road-source'].textContent = '含估算路線。行車時間及油耗為規劃值。';
    } else {
      ui['road-source'].textContent = '實線為查閱策略採用的路線，虛線為候選路線及空車調位。';
    }
    routeMap.update(shipment, selected, routes, sites, viewedPlan === plan, ui['map-mode'].value === 'fuel');
    renderTimeline(shipment, selected, viewedPlan, routes, sites, scenario.vehicles ?? []);
    renderComparison(snapshot);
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
        note(successFeedback, '已更新，正在讀取重新規劃結果。');
      }
      await refresh(true);
      if (requestToken === activeToken && !failed) note(successFeedback, '已套用更新並重新規劃。');
    } catch (error) {
      note(feedback, failure(error), true);
      if ([401,403,409].includes(error.status)) await refresh(true);
    } finally {
      saving = false;
      render();
    }
  }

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
  ui.shipment.addEventListener('change', render);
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
      cargoKg: Number(values.cargoKg), releaseAt: epoch(values.releaseAt), deadlineAt: epoch(values.deadlineAt)
    };
    if (!shipment.id || !Number.isFinite(shipment.releaseAt) || !Number.isFinite(shipment.deadlineAt)
      || shipment.releaseAt >= shipment.deadlineAt || new Set([shipment.originId, shipment.hubId, shipment.destinationId]).size < 3) {
      note(ui['order-feedback'], '請填寫訂單編號，選擇三個不同站點，並確認截止時間晚於可起運時間。', true);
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
    const { type, shipmentId, routeId, vehicleId, available, fuelPercent, hubId, dockId, availableAt, at, delayMinutes, minutes } =
      Object.fromEntries(new FormData(ui.event));
    const payload = { type };
    if (shipmentId) payload.shipmentId = shipmentId;
    if (type === 'inbound_eta_updated') payload.delayMinutes = Number(delayMinutes);
    if (type === 'inbound_started') Object.assign(payload, { routeId, at:epoch(at) });
    if (type === 'plan_locked' && Number.isInteger(snapshot.revision)) payload.expectedRevision = snapshot.revision;
    if (type === 'vehicle_updated') {
      if (!available && !fuelPercent) {
        note(ui['event-feedback'], '請調整可用狀態或指定新油量。', true);
        return;
      }
      Object.assign(payload, { vehicleId, ...(available && { available:available === 'yes' }),
        ...(fuelPercent !== '' && { fuelPercent:Number(fuelPercent) }) });
    }
    if (type === 'dock_updated') Object.assign(payload, { hubId, dockId, availableAt:epoch(availableAt) });
    if (type === 'cargo_ready') payload.at = epoch(at);
    if (type === 'advance_clock') payload.minutes = Number(minutes);
    void applyEvent(payload, ui['event-feedback']);
  });

  return {
    setVisible(show) {
      if (visible === show) return;
      visible = show;
      clearInterval(timer);
      if (show) {
        routeMap.show();
        void refresh();
        timer = setInterval(refresh, 6000);
      }
    }
  };
}
