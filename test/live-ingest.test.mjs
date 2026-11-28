import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { once } from 'node:events';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { createFleetServer } from '../server.mjs';

async function listen(options) {
  const server = createFleetServer(options);
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  return {
    url: `http://127.0.0.1:${server.address().port}`,
    close: () => new Promise((resolve) => server.close(resolve)),
  };
}

test('authenticates and persists incoming telemetry for fresh GPS, status and history after restart', async () => {
  const logDir = await mkdtemp(join(tmpdir(), 'fleetguard-live-'));
  const ingestToken = randomBytes(32).toString('hex');
  const options = { logDir, ingestToken, mode: 'live', refreshMs: 0 };
  let app;

  try {
    app = await listen(options);
    const { url } = app;
    const post = (body, token = ingestToken) => fetch(`${url}/api/telemetry`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: JSON.stringify(body),
    });
    const event = {
      schema_version: '1.0', event_type: 'fleet_telemetry', asset_id: 'TRUCK_TEST',
      timestamp: new Date(Date.now() - 1_000).toISOString(), speed_kmh: 18, ignition_on: true,
      gps: { latitude: 11.889, longitude: 75.75, accuracy_m: 2.8 },
    };
    const later = {
      ...event, timestamp: new Date().toISOString(), speed_kmh: 0, ignition_on: false,
    };
    assert.deepEqual((await fetch(`${url}/api/fleet`).then((response) => response.json())).vehicles, []);
    assert.equal((await post(event, 'incorrect')).status, 401);
    assert.equal((await post([event, {}])).status, 400);
    assert.equal((await post(null)).status, 400);
    assert.equal((await post('x'.repeat(270_000))).status, 413);
    assert.equal((await post([later, event])).status, 202);

    const fleet = await fetch(`${url}/api/fleet`).then((response) => response.json());
    assert.equal(fleet.mode, 'live');
    assert.equal(fleet.receivedEvents, 2);
    assert.ok(Date.parse(fleet.lastReceivedAt) >= Date.parse(later.timestamp));
    assert.equal(fleet.vehicles[0].status, 'parked');
    assert.equal(fleet.vehicles[0].stale, false);

    await app.close();
    app = await listen(options);
    const history = await fetch(`${app.url}/api/vehicles/TRUCK_TEST/track`).then((response) => response.json());
    assert.deepEqual(history.points.map(({ status }) => status), ['moving', 'parked']);
    const reopened = await fetch(`${app.url}/api/fleet`).then((response) => response.json());
    assert.equal(reopened.receivedEvents, 0);
    assert.equal(reopened.lastReceivedAt, null);
    assert.equal(reopened.totalRecords, 2);
  } finally {
    await app?.close();
    await rm(logDir, { recursive: true, force: true });
  }
});
