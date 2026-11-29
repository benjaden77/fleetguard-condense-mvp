const taskStates = {
  scheduled: '已排程', overdue: '逾期未抵達', arrived: '已抵達', departed: '已離開'
};
const alertStates = {
  open: '待確認', acknowledged: '已確認', in_progress: '處理中', closed: '已結案'
};
const alertTypes = {
  late_arrival: '延遲抵達', dwell_exceeded: '目的地超時停留', origin_dwell_exceeded: '前一站超時停留'
};
const timeliness = { early: '提早抵達', on_time: '準時抵達', late: '延遲抵達' };
const actionLabels = { acknowledge: '確認收到', assign: '指派負責人', close: '結案' };
const historyLabels = { ...actionLabels, opened: '系統觸發', condition_resolved: '異常解除' };
const severityNames = { info: '提示', warning: '警告', high: '高', critical: '緊急' };
const timeFormatter = new Intl.DateTimeFormat('zh-TW', { dateStyle: 'medium', timeStyle: 'short', hour12: false });
const numberFormatter = new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 1 });

function node(tag, text = '', className = '') {
  const result = document.createElement(tag);
  result.textContent = text;
  result.className = className;
  return result;
}

function timeText(iso) {
  const date = new Date(iso);
  return iso && Number.isFinite(date.getTime()) ? timeFormatter.format(date) : '尚未觀測到';
}

function numberText(value, suffix = '') {
  return Number.isFinite(value) ? numberFormatter.format(value) + suffix : '—';
}

function durationText(value) {
  if (!Number.isFinite(value)) return '—';
  const seconds = Math.max(0, Math.round(value));
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${numberText(minutes)} 分 ${seconds % 60} 秒` : `${seconds} 秒`;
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
    case 422: return '請檢查選取的項目、時間與欄位內容。';
    case 401:
    case 403: return '無法驗證調度操作權限，請檢查權杖和存取設定。';
    case 404: return '找不到所選項目，請重新整理後再試。';
    case 409: return '告警或任務狀態已變更，請確認最新狀態再操作。';
    case 429: return '操作太頻繁，請稍後再試。';
    default: return '暫時無法完成操作，請稍後再試。';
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
    heading.append(node('h4', task.title), badge(taskStates[task.status] ?? '狀態待確認', task.status === 'overdue'));
    const zoneName = id => zones.get(id) ?? id;
    const context = task.originZoneId
      ? `${task.vehicleId} · ${zoneName(task.originZoneId)} → ${zoneName(task.zoneId)}`
      : `${task.vehicleId} · ${zoneName(task.zoneId)}`;
    item.append(heading, node('p', context, 'dispatch-item-context'), defList([
      ['最早抵達', timeText(task.windowStart)],
      ['最晚抵達', timeText(task.windowEnd)],
      ['觀測抵達', task.arrivalAt && timeliness[task.timeliness] ? `${timeText(task.arrivalAt)} · ${timeliness[task.timeliness]}` : timeText(task.arrivalAt)],
      ['觀測離開', timeText(task.departureAt)],
      ['最長停留', numberText(task.maxDwellMinutes, ' 分鐘')]
    ]));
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
    ui.actionTitle.textContent = `${alertTypes[selectedAlert.type] ?? '調度告警'} · ${selectedAlert.taskTitle ?? selectedAlert.taskId}`;
    setChoices(alertInputs.action, choices, '選擇處理動作');
    if (!alertInputs.action.value) alertInputs.action.value = choices[0][0];
    const assigning = alertInputs.action.value === 'assign';
    ui.assignee.hidden = !assigning;
    alertInputs.assignee.required = assigning;
    const closing = alertInputs.action.value === 'close';
    alertInputs.note.required = closing;
    ui.noteLabel.textContent = closing ? '結案原因（必填）' : '處理備註';
  }

  function renderAlert(alert, tasks, zones, canWrite) {
    const item = node('li', '', 'dispatch-item');
    const heading = node('div', '', 'dispatch-item-heading');
    heading.append(node('h4', alertTypes[alert.type] ?? '調度告警'), badge(alertStates[alert.status] ?? '狀態待確認', alert.status === 'open'));
    const task = tasks.get(alert.taskId);
    const vehicleId = alert.vehicleId ?? task?.vehicleId;
    const currentVehicle = fleetVehicles.find(vehicle => vehicle.vehicleId === vehicleId);
    item.append(heading, node('p', [alert.taskTitle ?? task?.title ?? alert.taskId, vehicleId].filter(Boolean).join(' · '), 'dispatch-item-context'));
    const evidenceState = alert.conditionActive === true ? '仍在發生'
      : alert.conditionActive === false ? '已解除' : '尚未確認';
    const facts = [
      ['發現時間', timeText(alert.detectedAt)],
      ['嚴重程度', severityNames[alert.severity] ?? '—'],
      ['異常情況', evidenceState]
    ];
    if (alert.zoneId) facts.push(['事件圍欄', zones.get(alert.zoneId) ?? alert.zoneId]);
    if (alert.details?.windowEnd) facts.push(['最晚抵達', timeText(alert.details.windowEnd)]);
    if (Number.isFinite(alert.details?.observedDwellSeconds)) {
      facts.push(['觀測停留', durationText(alert.details.observedDwellSeconds)]);
      facts.push(['停留上限', durationText(alert.details.limitSeconds)]);
    }
    if (alert.assignee) facts.push(['負責人', alert.assignee]);
    if (alert.conditionResolvedAt) facts.push(['異常解除', timeText(alert.conditionResolvedAt)]);
    if (alert.resolvedAt) facts.push(['告警結案', timeText(alert.resolvedAt)]);
    item.append(defList(facts));
    const actions = node('div', '', 'dispatch-actions');
    function addAction(key, label, handler) {
      const control = button(label, 'button neutral', handler);
      control.dataset.dispatchFocus = `${key}:${alert.id}`;
      actions.append(control);
    }
    if (task) addAction('task', '查看任務', () => focusTask(task.id));
    if (currentVehicle && Number.isFinite(currentVehicle.latitude) && Number.isFinite(currentVehicle.longitude)) {
      addAction('locate', '在地圖定位', () => locateVehicle(vehicleId));
    }
    if (canWrite && allowedActions(alert).length) {
      addAction('action', '處理告警', event => showAction(alert, event.currentTarget));
    }
    if (actions.childElementCount) item.append(actions);
    if (alert.history?.length) {
      const details = node('details', '', 'dispatch-history');
      details.dataset.history = alert.id;
      const summary = node('summary', `處理紀錄（${alert.history.length}）`);
      summary.dataset.dispatchFocus = `history:${alert.id}`;
      details.append(summary);
      const history = node('ol', '', 'dispatch-history-list');
      for (const entry of [...alert.history].reverse()) {
        const item = node('li');
        item.append(node('strong', [historyLabels[entry.action] ?? entry.action, entry.actor, timeText(entry.at)].filter(Boolean).join(' · ')));
        if (entry.assignee) item.append(node('p', `負責人 ${entry.assignee}`));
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
      ? snapshot ? '本次同步失敗，以下為上次讀取的資料。' : unavailable ? '目前的服務未提供調度功能。' : '暫時無法讀取調度資料，可使用頁面頂端的重新整理按鈕。'
      : snapshot?.enabled === false ? '調度功能未啟用。'
        : snapshot?.locked ? tokenRejected ? '無法驗證權杖，請再試一次。'
          : snapshot.requiresToken ? '請輸入權杖以查看調度資料。' : '目前的連線無法存取調度資料。'
          : snapshot ? '' : '正在讀取調度資料';
    if (ui.status.textContent !== message) ui.status.textContent = message;
    ui.status.hidden = !message;
    ui.freshness.hidden = !fetchedAt;
    if (fetchedAt) ui.freshness.textContent = `最近讀取 ${timeText(fetchedAt)}`;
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
    setChoices(taskInputs.vehicleId, vehicles, vehicles.length ? '選擇車輛' : '尚無可選車輛');
    setChoices(taskInputs.zoneId, zones, zones.length ? '選擇目的地圍欄' : '尚無已設定圍欄');
    setChoices(taskInputs.originZoneId, zones, '不指定前一站');
    for (const input of taskInputs) input.disabled = savingTask || !ready;
    ui.createSubmit.disabled = savingTask || !ready;
    ui.availability.textContent = !canWrite ? '此連線僅開放查詢。'
      : failed ? '同步恢復後即可建立任務。'
      : !vehicles.length || !zones.length ? '需先有車輛和已設定的目的地圍欄。'
      : `到達時間使用此裝置時區（${timeZone}）。`;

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
      ['調度任務', numberText(snapshot.metrics.totalTasks)],
      ['已驗證抵達', numberText(snapshot.metrics.verifiedArrivals)],
      ['準時率', numberText(snapshot.metrics.onTimeRatePct, '%'), `依 ${numberText(snapshot.metrics.verifiedArrivals)} 筆已驗證抵達`],
      ['逾期未抵達', numberText(snapshot.metrics.overdueTasks)],
      ['未結案告警', numberText(snapshot.metrics.openAlerts + snapshot.metrics.acknowledgedAlerts + snapshot.metrics.inProgressAlerts)],
      ['仍在發生的異常', numberText(snapshot.metrics.activeConditions)],
      ['平均超時停留', durationText(snapshot.metrics.averageExcessDwellSeconds),
        Number.isFinite(snapshot.metrics.excessDwellObservationCount) ? `樣本 ${numberText(snapshot.metrics.excessDwellObservationCount)} 筆` : ''],
      ['確認耗時中位數', durationText(snapshot.metrics.medianTimeToAckSeconds),
        Number.isFinite(snapshot.metrics.timeToAckObservationCount) ? `樣本 ${numberText(snapshot.metrics.timeToAckObservationCount)} 筆` : '']
    ]);
    ui.metrics.replaceChildren(...root.children);
    const savedTaskFocus = ui.tasks.contains(document.activeElement) ? document.activeElement.id : '';
    const savedAlertFocus = ui.alerts.contains(document.activeElement) ? document.activeElement.dataset.dispatchFocus : '';
    const openHistory = new Set([...ui.alerts.querySelectorAll('details[open]')].map(item => item.dataset.history));
    const tasks = new Map(snapshot.tasks.map(task => [task.id, task]));
    const zoneNames = new Map(zones);
    ui.tasks.replaceChildren(...snapshot.tasks.map(task => renderTask(task, zoneNames)));
    ui.tasksEmpty.hidden = Boolean(snapshot.tasks.length);
    const filter = ui.alertFilter.value;
    const alerts = snapshot.alerts.filter(alert => filter === 'all' || (filter === 'closed') === (alert.status === 'closed'));
    ui.alerts.replaceChildren(...alerts.map(alert => renderAlert(alert, tasks, zoneNames, canWrite)));
    ui.alertsEmpty.hidden = Boolean(alerts.length);
    ui.alertsEmpty.textContent = filter === 'active' ? '目前沒有未結案告警。' : filter === 'closed' ? '目前沒有已結案告警。' : '目前沒有告警。';
    for (const detail of ui.alerts.querySelectorAll('details')) detail.open = openHistory.has(detail.dataset.history);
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
      failed = true;
      unavailable = error.status === 404 || error.status === 501;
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
    feedback(target, '請先輸入調度操作權杖。', true);
    ui.token.focus();
    return null;
  }

  ui.auth.addEventListener('submit', async event => {
    event.preventDefault();
    const token = ui.token.value.trim();
    if (!token) {
      ui.token.focus();
      return;
    }
    activeToken = token;
    tokenRejected = false;
    ui.token.value = '';
    await refresh(true);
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
      feedback(ui.createFeedback, '請輸入任務名稱，並確認最晚到達時間晚於最早到達時間。', true);
      return;
    }
    if (values.originZoneId && values.zoneId === values.originZoneId) {
      feedback(ui.createFeedback, '前一站和目的地須使用不同的圍欄。', true);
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
      feedback(ui.createFeedback, '任務已建立。');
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
      feedback(ui.actionFeedback, '請填寫操作人。指派時也須填寫負責人。', true);
      return;
    }
    if (action === 'close' && !note?.trim()) {
      feedback(ui.actionFeedback, '結案時須填寫結案原因。', true);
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
      feedback(ui.actionFeedback, '已儲存告警處理結果。');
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
