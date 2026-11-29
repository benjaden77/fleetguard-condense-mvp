const editor = document.getElementById('geography-config');
const form = document.getElementById('geography-form');
const feedback = document.getElementById('geography-feedback');
const auth = document.getElementById('geography-auth');
const zone = document.getElementById('geography-zone');
const route = document.getElementById('geography-route');
const submit = form.querySelector('button[type="submit"]');
let checking = false;

function show(message, failed = false) {
  feedback.textContent = message;
  feedback.hidden = !message;
  feedback.classList.toggle('error', failed);
}

function updateFields() {
  const useRoute = form.elements.kind.value === 'route';
  zone.hidden = zone.disabled = useRoute;
  route.hidden = route.disabled = !useRoute;
}

async function getCapabilities() {
  if (checking || !editor.open || !form.hidden) return;
  checking = true;
  try {
    show('Checking configuration access…');
    const response = await fetch('./api/geography', { cache: 'no-store', signal: AbortSignal.timeout(5000) });
    const capability = response.ok ? await response.json() : null;
    if (!capability?.enabled || (!capability.canWrite && !capability.requiresToken)) {
      show('This connection is read-only. Configure geofences and corridors on the FleetGuard backend.');
      return;
    }
    form.hidden = false;
    auth.hidden = !capability.requiresToken;
    form.elements.token.required = capability.requiresToken;
    show('');
  } catch {
    show('Configuration status is unavailable. Reopen this section to retry.', true);
  } finally {
    checking = false;
  }
}

editor.addEventListener('toggle', getCapabilities);
form.elements.kind.addEventListener('change', updateFields);
form.addEventListener('submit', async event => {
  event.preventDefault();
  const input = Object.fromEntries(new FormData(form));
  const base = { id: input.id.trim(), name: input.name.trim() };
  const headers = { 'Content-Type': 'application/json' };
  if (input.token) headers.Authorization = `Bearer ${input.token.trim()}`;
  form.elements.token.value = '';
  let payload;
  if (input.kind === 'zone') {
    payload = { zones: [{
      ...base, category: input.category, latitude: Number(input.latitude),
      longitude: Number(input.longitude), radiusM: Number(input.radiusM)
    }] };
  } else {
    try {
      payload = { routes: [{
        ...base, corridorM: Number(input.corridorM), points: JSON.parse(input.points),
        vehicleIds: input.vehicleIds.split(',').map(value => value.trim()).filter(Boolean)
      }] };
    } catch {
      show('Enter route coordinates as a JSON array of latitude and longitude pairs.', true);
      return;
    }
  }
  submit.disabled = true;
  show('Adding rule…');
  try {
    const response = await fetch('./api/geography', {
      method: 'POST', headers, body: JSON.stringify(payload), signal: AbortSignal.timeout(5000)
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error ?? 'The rule could not be added.');
    form.reset();
    updateFields();
    show(`Rule added. Configured: ${result.zoneCount} geofences and ${result.routeCount} route corridors.`);
    document.dispatchEvent(new Event('fleetguard:geography-changed'));
  } catch (error) {
    show(error.message, true);
  } finally {
    submit.disabled = false;
  }
});
