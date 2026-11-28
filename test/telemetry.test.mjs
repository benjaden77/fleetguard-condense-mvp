import assert from 'node:assert/strict';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { createDemoSource } from '../lib/demo-source.mjs';
import { createLogSource } from '../lib/log-source.mjs';
import { latestVehicles, normalizeEvent } from '../lib/telemetry.mjs';

const textEvent = `[2026-01-01 12:00:01] Telemetry generated for DEMO_01: {
  schema_version: '1.0',
  event_type: 'fleet_telemetry',
  asset_id: 'DEMO_01',
  make_model: 'Demo 42',
  timestamp: '2026-01-01T12:00:01.123Z',
  speed_kmh: 12,
  heading_deg: 77,
  ignition_on: true,
  gps: { latitude: 11.88, longitude: 75.75, accuracy_m: 3 }
}
`;

test('reads simulator text and JSONL, orders by event time and resolves conflicting duplicates', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'fleetguard-'));
  try {
    const json = {
      asset_id: 'DEMO_01',
      timestamp: '2026-01-01T12:00:00.000Z',
      ignition_on: false,
      speed_kmh: 0,
      gps: { latitude: 11.88, longitude: 75.74 },
    };
    await writeFile(join(dir, '01-simulator.txt'), `${textEvent}${textEvent.replace('speed_kmh: 12', 'speed_kmh: 13')}`);
    await writeFile(join(dir, '02-stream.jsonl'), `${JSON.stringify(json)}\n{incomplete`);

    const getSnapshot = createLogSource(dir, 0);
    const original = await getSnapshot();
    assert.equal(original.totalRecords, 2);
    assert.equal(original.duplicateRecords, 1);
    assert.equal(original.conflictingRecords, 1);
    assert.equal(original.rejectedRecords, 1);
    assert.deepEqual(original.tracks.get('DEMO_01').map((point) => point.status), ['parked', 'moving']);
    const [latest] = latestVehicles(original.tracks, Date.parse('2026-01-01T12:01:00Z'), 30_000);
    assert.equal(latest.speedKmh, 13);
    assert.equal(latest.accuracyM, 3);
    assert.equal(latest.stale, true);

    await writeFile(join(dir, '02-stream.jsonl'), `${JSON.stringify(json)}\n${JSON.stringify({
      ...json, timestamp: '2026-01-01T12:01:01Z', ignition_on: true,
    })}\n`);
    const refreshed = await getSnapshot();
    const [update] = latestVehicles(refreshed.tracks, Date.parse('2026-01-01T12:01:01Z'), 30_000);
    assert.equal(update.status, 'idling');
    assert.equal(update.stale, false);
    assert.equal(refreshed.totalRecords, 3);
    assert.equal(refreshed.rejectedRecords, 0);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test('normalizes true zeroes and rejects invalid positions and calendar dates', () => {
  const record = { vehicleId: 'DEMO_01', timestamp: '2026-01-01T20:00:00+08:00', latitude: 0, longitude: 0, speedKmh: 0, ignition: false };
  const normalized = normalizeEvent(record);
  assert.equal(normalized.timestamp, '2026-01-01T12:00:00.000Z');
  assert.equal(normalized.ignition, false);
  assert.equal(normalizeEvent({ ...record, latitude: 91 }), null);
  assert.equal(normalizeEvent({ ...record, timestamp: '2026-02-30T12:00:00Z' }), null);
});

test('demo contains all three states, a stale vehicle and replay points', () => {
  const now = Date.parse('2026-01-01T12:00:00Z');
  const { tracks } = createDemoSource(now, 30_000, () => now)();
  const vehicles = latestVehicles(tracks, now, 30_000);
  assert.equal(vehicles.length, 5);
  assert.deepEqual(new Set(vehicles.map((vehicle) => vehicle.status)), new Set(['moving', 'idling', 'parked']));
  assert.equal(vehicles.filter((vehicle) => vehicle.stale).length, 1);
  assert.ok(tracks.get('TRUCK_001').length > 20);
});
