const taskStates = {
  scheduled: 'Scheduled', overdue: 'Overdue', arrived: 'Arrived', departed: 'Departed'
};
const alertStates = {
  open: 'Open', acknowledged: 'Acknowledged', in_progress: 'In progress', closed: 'Closed'
};
const alertTypes = {
  late_arrival: 'Late arrival', dwell_exceeded: 'Excess destination dwell', origin_dwell_exceeded: 'Excess origin dwell'
};
const timeliness = { early: 'Early arrival', on_time: 'On time', late: 'Late arrival' };
const actionLabels = { acknowledge: 'Acknowledge', assign: 'Assign owner', close: 'Close' };
const historyLabels = { ...actionLabels, opened: 'Detected by system', condition_resolved: 'Condition cleared' };
const severityNames = { info: 'Info', warning: 'Warning', high: 'High', critical: 'Critical' };
const timeFormatter = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short', hour12: false });
const numberFormatter = new Intl.NumberFormat('en-US', { maximumFractionDigits: 1 });

function node(tag, text = '', className = '') {
  const result = document.createElement(tag);
  result.textContent = text;
  result.className = className;
  return result;
}

function timeText(iso) {
  const date = new Date(iso);
  return iso && Number.isFinite(date.getTime()) ? timeFormatter.format(date) : 'No observation';
}

function numberText(value, suffix = '') {
  return Number.isFinite(value) ? numberFormatter.format(value) + suffix : '—';
}

function durationText(value) {
  if (!Number.isFinite(value)) return '—';
  const seconds = Math.max(0, Math.round(value));
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${numberText(minutes)} min ${seconds % 60} s` : `${seconds} s`;
}

function defList(rows, className = 'dispatch-facts') {
  const list = node('dl', '', className);
  for (const [label, value, footnote] of rows) {
    const item = node('div');
    item.append(node('dt', label), node('dd', value));
    if (footnote) item.append(node('dd', footnote, 'dispatch-footnote'));
    list.append(item);
  }
  return list;
}

function button(label, className, handler) {
  const control = node('button', label, className);
  control.type = 'button';
  control.addEventListener('click', handler);
  return control;
}

function badge(label, attention = false) {
  return node('span', label, attention ? 'dispatch-badge attention' : 'dispatch-badge');
}

function feedback(target, message = '', error = false) {
  target.textContent = message;
  target.hidden = !message;
  target.classList.toggle('is-error', error);
}

function allowedActions(alert) {
  if (alert.status === 'closed') return [];
  const actions = ['assign', 'close'];
  if (alert.status === 'open') actions.unshift('acknowledge');
  return actions;
}

function setChoices(select, choices, placeholder) {
  const signature = JSON.stringify([placeholder, choices]);
  if (select.dataset.options === signature) return;
  select.dataset.options = signature;
  const current = select.value;
  select.replaceChildren(new Option(placeholder, ''), ...choices.map(([id, label]) => new Option(label, id)));
  if (choices.some(([id]) => id === current)) select.value = current;
}

function failureMessage(error) {
  switch (error.status) {
    case 400:
    case 422: return 'Check the selected options, times, and field values.';
    case 401:
    case 403: return 'Dispatch authorization needed. Check the token and try again.';
    case 404: return 'Item unavailable. Refresh and try again.';
    case 409: return 'The alert or task changed. Review its latest status and try again.';
    case 429: return 'Too many requests. Try again shortly.';
    default: return 'Dispatch request failed. Try again shortly.';
  }
}

function requestIdFor(previous, payload) {
  const signature = JSON.stringify(payload);
  if (previous?.signature === signature) return previous;
  const requestId = crypto.randomUUID?.() ?? [...crypto.getRandomValues(new Uint8Array(16))]
    .map(value => value.toString(16).padStart(2, '0')).join('');
  return { signature, requestId };
}

async function requestDispatch(path = '', { payload, token } = {}) {
  const options = { cache: 'no-store', signal: AbortSignal.timeout(10_000) };
  if (token) options.headers = { Authorization: `Bearer ${token}` };
  if (payload) {
    options.method = 'POST';
    options.headers = { ...options.headers, 'Content-Type': 'application/json' };
    options.body = JSON.stringify(payload);
  }
  const response = await fetch(`./api/dispatch${path}`, options);
  if (!response.ok) throw Object.assign(new Error('Dispatch request failed'), { status: response.status });
  return response.json();
}

export function createDispatchView({ locateVehicle }) {
  const byId = id => document.getElementById(id);
  const ui = {
    status: byId('dispatch-status'),
    freshness: byId('dispatch-freshness'),
    content: byId('dispatch-content'),
    columns: byId('dispatch-columns'),
    metrics: byId('dispatch-metrics'),
    auth: byId('dispatch-auth'),
    token: byId('dispatch-token'),
    clearToken: byId('dispatch-clear-token'),
    create: byId('dispatch-create'),
    createSubmit: byId('dispatch-create-submit'),
    createFeedback: byId('dispatch-create-feedback'),
    availability: byId('dispatch-availability'),
    tasks: byId('dispatch-tasks'),
    tasksEmpty: byId('dispatch-tasks-empty'),
    alerts: byId('dispatch-alerts'),
    alertsEmpty: byId('dispatch-alerts-empty'),
    alertFilter: byId('dispatch-alert-filter'),
    action: byId('dispatch-action'),
    actionTitle: byId('dispatch-action-title'),
    cancelAction: byId('dispatch-cancel-action'),
    actionFeedback: byId('dispatch-action-feedback'),
    assignee: byId('dispatch-assignee-label'),
    noteLabel: byId('dispatch-note-label')
  };
  const taskInputs = ui.create.elements;
  const alertInputs = ui.action.elements;
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  let snapshot = null;
  let fetchedAt = null;
  let fleetVehicles = [];
  let configuredZones = [];
  let selectedAlert = null;
  let activeToken = '';
  let tokenRejected = false;
  let verifyingToken = false;
  let taskRequest;
  let actionRequest;
  let refreshId = 0;
  let inFlight = false;
  let savingTask = false;
  let savingAction = false;
  let failed = false;
  let unavailable = false;
  let signature = '';
  let lastActionTrigger;

  function renderTask(task, zones) {
    const item = node('li', '', 'dispatch-item');
    item.id = `dispatch-task-${task.id}`;
    item.tabIndex = -1;
    const heading = node('div', '', 'dispatch-item-heading');
    heading.append(node('h4', task.title), badge(taskStates[task.status] ?? 'Unknown status', task.status === 'overdue'));
    const zoneName = id => zones.get(id) ?? id;
    const context = task.originZoneId
      ? `${task.vehicleId} · ${zoneName(task.originZoneId)} → ${zoneName(task.zoneId)}`
      : `${task.vehicleId} · ${zoneName(task.zoneId)}`;
    const progress = node('ol', '', 'dispatch-task-progress');
    progress.setAttribute('aria-label', 'Observed transport stages');
    const stage = task.departureAt ? 2 : task.arrivalAt ? 1 : 0;
    for (const [index, label] of ['Scheduled', 'Destination arrival', 'Destination departure'].entries()) {
      const step = node('li', label, index <= stage ? 'observed' : 'pending');
      if (index === stage) step.setAttribute('aria-current', 'step');
      progress.append(step);
    }
    const details = node('details', '', 'dispatch-task-details');
    details.dataset.task = task.id;
    details.append(node('summary', 'Task details'), defList([
      ['Earliest arrival', timeText(task.windowStart)],
      ['Latest arrival', timeText(task.windowEnd)],
      ['Observed arrival', task.arrivalAt && timeliness[task.timeliness] ? `${timeText(task.arrivalAt)} · ${timeliness[task.timeliness]}` : timeText(task.arrivalAt)],
      ['Observed departure', timeText(task.departureAt)],
      ['Maximum dwell', numberText(task.maxDwellMinutes, ' min')]
    ]));
    if (fleetVehicles.some(vehicle => vehicle.vehicleId === task.vehicleId)) {
      details.append(button('Locate assigned vehicle', 'button neutral', () => locateVehicle(task.vehicleId)));
    }
    item.append(heading, node('p', context, 'dispatch-item-context'), progress, details);
    return item;
  }

  function focusTask(id) {
    const target = byId(`dispatch-task-${id}`);
    if (!target) return;
    target.scrollIntoView({ block: 'center' });
    target.focus({ preventScroll: true });
  }

  function showAction(alert, trigger) {
    selectedAlert = alert;
    lastActionTrigger = trigger.dataset.dispatchFocus;
    alertInputs.note.value = '';
    alertInputs.assignee.value = alert.assignee ?? '';
    feedback(ui.actionFeedback);
    syncAction();
    ui.action.scrollIntoView({ block: 'nearest' });
    alertInputs.action.focus({ preventScroll: true });
  }

  function resetAction() {
    selectedAlert = null;
    ui.action.hidden = true;
    alertInputs.assignee.value = '';
    alertInputs.note.value = '';
  }

  function syncAction() {
    if (!selectedAlert) return;
    const choices = allowedActions(selectedAlert).map(action => [action, actionLabels[action]]);
    if (!choices.length) {
      resetAction();
      return;
    }
    ui.action.hidden = false;
    ui.actionTitle.textContent = `${alertTypes[selectedAlert.type] ?? 'Dispatch alert'} · ${selectedAlert.taskTitle ?? selectedAlert.taskId}`;
    setChoices(alertInputs.action, choices, 'Select an action');
    if (!alertInputs.action.value) alertInputs.action.value = choices[0][0];
    const assigning = alertInputs.action.value === 'assign';
    ui.assignee.hidden = !assigning;
    alertInputs.assignee.required = assigning;
    const closing = alertInputs.action.value === 'close';
    alertInputs.note.required = closing;
    ui.noteLabel.textContent = closing ? 'Close reason (required)' : 'Notes';
  }

  function renderAlert(alert, tasks, zones, canWrite) {
    const item = node('li', '', 'dispatch-item');
    const heading = node('div', '', 'dispatch-item-heading');
    heading.append(node('h4', alertTypes[alert.type] ?? 'Dispatch alert'), badge(alertStates[alert.status] ?? 'Unknown status', alert.status === 'open'));
    const task = tasks.get(alert.taskId);
    const vehicleId = alert.vehicleId ?? task?.vehicleId;
    const currentVehicle = fleetVehicles.find(vehicle => vehicle.vehicleId === vehicleId);
    item.append(heading, node('p', [alert.taskTitle ?? task?.title ?? alert.taskId, vehicleId].filter(Boolean).join(' · '), 'dispatch-item-context'));
    const evidenceState = alert.conditionActive === true ? 'Active'
      : alert.conditionActive === false ? 'Cleared' : 'Unconfirmed';
    const facts = [
      ['Detected', timeText(alert.detectedAt)],
      ['Severity', severityNames[alert.severity] ?? '—'],
      ['Condition', evidenceState]
    ];
    if (alert.zoneId) facts.push(['Geofence', zones.get(alert.zoneId) ?? alert.zoneId]);
    if (alert.details?.windowEnd) facts.push(['Latest arrival', timeText(alert.details.windowEnd)]);
    if (Number.isFinite(alert.details?.observedDwellSeconds)) {
      facts.push(['Observed dwell', durationText(alert.details.observedDwellSeconds)]);
      facts.push(['Dwell limit', durationText(alert.details.limitSeconds)]);
    }
    if (alert.assignee) facts.push(['Owner', alert.assignee]);
    if (alert.conditionResolvedAt) facts.push(['Condition cleared', timeText(alert.conditionResolvedAt)]);
    if (alert.resolvedAt) facts.push(['Alert closed', timeText(alert.resolvedAt)]);
    item.append(defList(facts));
    const actions = node('div', '', 'dispatch-actions');
    function addAction(key, label, handler) {
      const control = button(label, 'button neutral', handler);
      control.dataset.dispatchFocus = `${key}:${alert.id}`;
      actions.append(control);
    }
    if (task) addAction('task', 'View task', () => focusTask(task.id));
    if (currentVehicle && Number.isFinite(currentVehicle.latitude) && Number.isFinite(currentVehicle.longitude)) {
      addAction('locate', 'Locate vehicle', () => locateVehicle(vehicleId));
    }
    if (canWrite && allowedActions(alert).length) {
      addAction('action', 'Manage alert', event => showAction(alert, event.currentTarget));
    }
    if (actions.childElementCount) item.append(actions);
    if (alert.history?.length) {
      const details = node('details', '', 'dispatch-history');
      details.dataset.history = alert.id;
      const summary = node('summary', `History (${alert.history.length})`);
      summary.dataset.dispatchFocus = `history:${alert.id}`;
      details.append(summary);
      const history = node('ol', '', 'dispatch-history-list');
      for (const entry of [...alert.history].reverse()) {
        const item = node('li');
        item.append(node('strong', [historyLabels[entry.action] ?? entry.action, entry.actor, timeText(entry.at)].filter(Boolean).join(' · ')));
        if (entry.assignee) item.append(node('p', `Owner ${entry.assignee}`));
        if (entry.note) item.append(node('p', entry.note));
        history.append(item);
      }
      details.append(history);
      item.append(details);
    }
    return item;
  }

  function render() {
    const message = failed
      ? snapshot ? 'Sync failed. Showing the last successful update.' : unavailable ? 'Dispatch is unavailable for this service.' : 'Dispatch could not be loaded. Refresh and try again.'
      : snapshot?.enabled === false ? 'Dispatch is disabled.'
        : snapshot?.locked ? tokenRejected ? 'Token rejected. Paste the dispatch token and try again.'
          : snapshot.requiresToken ? 'Enter a dispatch token to unlock this workspace.' : 'This connection cannot access dispatch.'
          : snapshot ? '' : 'Loading dispatch data';
    if (ui.status.textContent !== message) ui.status.textContent = message;
    ui.status.hidden = !message;
    ui.freshness.hidden = !fetchedAt;
    if (fetchedAt) ui.freshness.textContent = `Last synced ${timeText(fetchedAt)}`;
    ui.content.hidden = !snapshot || snapshot.enabled === false;
    if (!snapshot) return;
    ui.auth.hidden = !snapshot.requiresToken || !snapshot.locked;
    ui.clearToken.hidden = !snapshot.requiresToken || snapshot.locked;
    ui.columns.hidden = Boolean(snapshot.locked);
    ui.metrics.hidden = Boolean(snapshot.locked);
    if (snapshot.locked || snapshot.enabled === false) {
      resetAction();
      ui.create.reset();
      ui.metrics.replaceChildren();
      ui.tasks.replaceChildren();
      ui.alerts.replaceChildren();
      feedback(ui.createFeedback);
      feedback(ui.actionFeedback);
      signature = '';
      taskRequest = null;
      actionRequest = null;
      return;
    }

    const canWrite = snapshot.canWrite === true;
    const apiVehicles = snapshot.vehicles ?? snapshot.choices?.vehicles;
    const apiZones = snapshot.zones ?? snapshot.choices?.zones;
    const vehicles = (apiVehicles ?? fleetVehicles).map(vehicle => {
      const id = vehicle.id ?? vehicle.vehicleId;
      const name = vehicle.name ?? vehicle.vehicleName;
      return [id, name && name !== id ? `${id} · ${name}` : id];
    });
    const zones = (apiZones ?? configuredZones).map(zone => [zone.id, zone.name ?? zone.id]);
    const ready = canWrite && !failed && vehicles.length > 0 && zones.length > 0;
    setChoices(taskInputs.vehicleId, vehicles, vehicles.length ? 'Select a vehicle' : 'No vehicles available');
    setChoices(taskInputs.zoneId, zones, zones.length ? 'Select a destination geofence' : 'No configured geofences');
    setChoices(taskInputs.originZoneId, zones, 'No origin geofence');
    for (const input of taskInputs) input.disabled = savingTask || !ready;
    ui.createSubmit.disabled = savingTask || !ready;
    ui.availability.textContent = !canWrite ? 'This connection has read-only access.'
      : failed ? 'Task creation resumes after a successful sync.'
      : !vehicles.length || !zones.length ? 'Choose a vehicle and configure a destination geofence first.'
      : `Arrival times use your device time zone (${timeZone})。`;

    if (selectedAlert) {
      const latest = snapshot.alerts.find(alert => alert.id === selectedAlert.id);
      if (!latest || !canWrite || latest.status === 'closed') {
        resetAction();
      }
    }
    for (const input of alertInputs) input.disabled = savingAction || failed;
    ui.cancelAction.disabled = savingAction;

    const nextSignature = JSON.stringify([snapshot.tasks, snapshot.alerts, snapshot.metrics, zones, canWrite,
      ui.alertFilter.value, fleetVehicles.map(vehicle => [vehicle.vehicleId, Number.isFinite(vehicle.latitude) && Number.isFinite(vehicle.longitude)])]);
    if (signature === nextSignature) return;
    signature = nextSignature;
    const root = defList([
      ['Dispatch tasks', numberText(snapshot.metrics.totalTasks)],
      ['Observed arrivals', numberText(snapshot.metrics.verifiedArrivals)],
      ['On-time rate', numberText(snapshot.metrics.onTimeRatePct, '%'), `Based on ${numberText(snapshot.metrics.verifiedArrivals)} observed arrivals`],
      ['Overdue', numberText(snapshot.metrics.overdueTasks)],
      ['Open alerts', numberText(snapshot.metrics.openAlerts + snapshot.metrics.acknowledgedAlerts + snapshot.metrics.inProgressAlerts)],
      ['Active conditions', numberText(snapshot.metrics.activeConditions)],
      ['Average excess dwell', durationText(snapshot.metrics.averageExcessDwellSeconds),
        Number.isFinite(snapshot.metrics.excessDwellObservationCount) ? `Samples: ${numberText(snapshot.metrics.excessDwellObservationCount)}` : ''],
      ['Median time to acknowledge', durationText(snapshot.metrics.medianTimeToAckSeconds),
        Number.isFinite(snapshot.metrics.timeToAckObservationCount) ? `Samples: ${numberText(snapshot.metrics.timeToAckObservationCount)}` : '']
    ]);
    ui.metrics.replaceChildren(...root.children);
    const savedTaskFocus = ui.tasks.contains(document.activeElement) ? document.activeElement.id : '';
    const savedAlertFocus = ui.alerts.contains(document.activeElement) ? document.activeElement.dataset.dispatchFocus : '';
    const openHistory = new Set([...ui.alerts.querySelectorAll('details[open]')].map(item => item.dataset.history));
    const openTasks = new Set([...ui.tasks.querySelectorAll('details[open]')].map(item => item.dataset.task));
    const tasks = new Map(snapshot.tasks.map(task => [task.id, task]));
    const zoneNames = new Map(zones);
    ui.tasks.replaceChildren(...snapshot.tasks.map(task => renderTask(task, zoneNames)));
    ui.tasksEmpty.hidden = Boolean(snapshot.tasks.length);
    const filter = ui.alertFilter.value;
    const alerts = snapshot.alerts.filter(alert => filter === 'all' || (filter === 'closed') === (alert.status === 'closed'));
    ui.alerts.replaceChildren(...alerts.map(alert => renderAlert(alert, tasks, zoneNames, canWrite)));
    ui.alertsEmpty.hidden = Boolean(alerts.length);
    ui.alertsEmpty.textContent = filter === 'active' ? 'No open alerts.' : filter === 'closed' ? 'No closed alerts.' : 'No alerts.';
    for (const detail of ui.alerts.querySelectorAll('details')) detail.open = openHistory.has(detail.dataset.history);
    for (const detail of ui.tasks.querySelectorAll('details')) detail.open = openTasks.has(detail.dataset.task);
    if (savedTaskFocus) byId(savedTaskFocus)?.focus({ preventScroll: true });
    if (savedAlertFocus) [...ui.alerts.querySelectorAll('[data-dispatch-focus]')].find(control => control.dataset.dispatchFocus === savedAlertFocus)?.focus({ preventScroll: true });
  }

  async function refresh(force = false) {
    if (inFlight && !force) return;
    inFlight = true;
    const revision = ++refreshId;
    try {
      const next = await requestDispatch('', { token: activeToken });
      if (!Array.isArray(next?.tasks) || !Array.isArray(next?.alerts) || !next.metrics) throw new Error('Invalid dispatch data');
      if (revision !== refreshId) return;
      snapshot = next;
      fetchedAt = next.generatedAt ?? new Date();
      failed = false;
      if (next.locked && activeToken) {
        activeToken = '';
        ui.token.value = '';
        tokenRejected = true;
      }
    } catch (error) {
      if (revision !== refreshId) return;
      if (activeToken && [401, 403].includes(error.status)) {
        activeToken = '';
        tokenRejected = true;
        snapshot = { enabled: true, locked: true, requiresToken: true, canWrite: false, tasks: [], alerts: [], metrics: {} };
        failed = false;
      } else {
        failed = true;
        unavailable = error.status === 404 || error.status === 501;
      }
    } finally {
      if (revision === refreshId) {
        inFlight = false;
        render();
      }
    }
  }

  function tokenFor(target) {
    if (!snapshot.requiresToken) return '';
    if (activeToken) return activeToken;
    feedback(target, 'Enter the dispatch token first.', true);
    ui.token.focus();
    return null;
  }

  ui.auth.addEventListener('submit', async event => {
    event.preventDefault();
    if (verifyingToken) return;
    const token = ui.token.value.trim();
    if (!token) {
      ui.token.focus();
      return;
    }
    activeToken = token;
    tokenRejected = false;
    ui.token.value = '';
    const submit = ui.auth.querySelector('button[type="submit"]');
    verifyingToken = submit.disabled = true;
    submit.textContent = 'Checking access…';
    try {
      await refresh(true);
    } finally {
      verifyingToken = submit.disabled = false;
      submit.textContent = 'Unlock';
    }
    (snapshot?.locked ? ui.token : ui.clearToken).focus({ preventScroll: true });
  });
  ui.clearToken.addEventListener('click', async () => {
    activeToken = '';
    tokenRejected = false;
    snapshot = { ...snapshot, locked: true, canWrite: false, tasks: [], alerts: [], metrics: {}, choices: {} };
    fetchedAt = null;
    failed = false;
    render();
    await refresh(true);
    ui.token.focus({ preventScroll: true });
  });

  ui.create.addEventListener('submit', async event => {
    event.preventDefault();
    if (savingTask || failed || !snapshot?.canWrite) return;
    feedback(ui.createFeedback);
    const values = Object.fromEntries(new FormData(ui.create));
    const start = new Date(values.windowStart);
    const end = new Date(values.windowEnd);
    const title = values.title?.trim();
    if (!title || !Number.isFinite(+start) || !Number.isFinite(+end) || end <= start) {
      feedback(ui.createFeedback, 'Enter a task name and choose a latest arrival after the earliest arrival.', true);
      return;
    }
    if (values.originZoneId && values.zoneId === values.originZoneId) {
      feedback(ui.createFeedback, 'Choose different origin and destination geofences.', true);
      return;
    }
    const token = tokenFor(ui.createFeedback);
    if (token === null) return;
    savingTask = true;
    render();
    try {
      const payload = {
        title, vehicleId: values.vehicleId, zoneId: values.zoneId,
        ...(values.originZoneId && { originZoneId: values.originZoneId }),
        maxDwellMinutes: Number(values.maxDwellMinutes), windowStart: start.toISOString(), windowEnd: end.toISOString()
      };
      taskRequest = requestIdFor(taskRequest, payload);
      await requestDispatch('/tasks', { token, payload: { ...payload, requestId: taskRequest.requestId } });
      taskRequest = null;
      ui.create.reset();
      feedback(ui.createFeedback, 'Task created.');
      await refresh(true);
    } catch (error) {
      feedback(ui.createFeedback, failureMessage(error), true);
      if ([401, 403, 409].includes(error.status)) await refresh(true);
    } finally {
      savingTask = false;
      render();
    }
  });

  ui.action.addEventListener('submit', async event => {
    event.preventDefault();
    if (savingAction || failed || !selectedAlert || !snapshot?.canWrite) return;
    feedback(ui.actionFeedback);
    const { action, actor, assignee, note } = Object.fromEntries(new FormData(ui.action));
    if (!actor?.trim() || (action === 'assign' && !assignee?.trim())) {
      feedback(ui.actionFeedback, 'Enter the operator and, for assignments, an owner.', true);
      return;
    }
    if (action === 'close' && !note?.trim()) {
      feedback(ui.actionFeedback, 'Enter a reason to close the alert.', true);
      alertInputs.note.focus();
      return;
    }
    const token = tokenFor(ui.actionFeedback);
    if (token === null) return;
    const record = selectedAlert;
    savingAction = true;
    render();
    try {
      const payload = {
        action, actor: actor.trim(), ...(action === 'assign' && { assignee: assignee.trim() }),
        ...(note?.trim() && { note: note.trim() }), ...(record.version != null && { version: record.version })
      };
      actionRequest = requestIdFor(actionRequest, { id: record.id, ...payload });
      await requestDispatch(`/alerts/${encodeURIComponent(record.id)}`, { token, payload: { ...payload, requestId: actionRequest.requestId } });
      actionRequest = null;
      resetAction();
      feedback(ui.actionFeedback, 'Alert update saved.');
      await refresh(true);
      ui.alertFilter.focus({ preventScroll: true });
    } catch (error) {
      feedback(ui.actionFeedback, failureMessage(error), true);
      if (error.status === 409) resetAction();
      if ([401, 403, 409].includes(error.status)) await refresh(true);
    } finally {
      savingAction = false;
      render();
    }
  });

  ui.cancelAction.addEventListener('click', () => {
    resetAction();
    feedback(ui.actionFeedback);
    const trigger = [...ui.alerts.querySelectorAll('[data-dispatch-focus]')].find(control => control.dataset.dispatchFocus === lastActionTrigger);
    (trigger ?? ui.alertFilter).focus({ preventScroll: true });
  });
  ui.alertFilter.addEventListener('change', render);
  alertInputs.action.addEventListener('change', syncAction);

  return {
    refresh,
    updateChoices(vehicles, zones) {
      fleetVehicles = vehicles;
      configuredZones = zones;
      render();
    }
  };
}
