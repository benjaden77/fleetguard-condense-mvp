import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { createDemoSource } from '../lib/demo-source.mjs';

const retryDelays = [500, 1_000, 2_000, 4_000, 8_000];

function connection() {
  const token = process.env.FLEET_INGEST_TOKEN;
  if (!token || token.length < 24 || /\s/.test(token)) throw new Error('Set FLEET_INGEST_TOKEN to match the server.');
  const url = new URL(process.env.FLEET_INGEST_URL || 'http://127.0.0.1:3000/api/telemetry');
  const loopback = ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname);
  if ((url.protocol !== 'https:' && !(url.protocol === 'http:' && loopback)) || url.username || url.password) {
    throw new Error('Use HTTPS or a local HTTP endpoint without credentials in the URL.');
  }
  return { url, headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' } };
}

async function deliver({ url, headers }, payload) {
  const body = JSON.stringify(payload);
  for (let attempt = 0; attempt <= retryDelays.length; attempt += 1) {
    let response;
    try {
      response = await fetch(url, { method: 'POST', headers, body, signal: AbortSignal.timeout(8_000), redirect: 'error' });
    } catch {
      // Retry a timed-out or interrupted delivery with the same event timestamp.
    }
    if (response) {
      await response.body?.cancel();
      if (response.status === 202) return true;
      if ([400, 413].includes(response.status)) return false;
      if (response.status !== 429 && response.status < 500) throw new Error(`Receiver returned HTTP ${response.status}.`);
    }
    if (attempt < retryDelays.length) await delay(retryDelays[attempt]);
  }
  throw new Error('Receiver is unavailable after retries.');
}

async function forwardStdin(config) {
  const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
  let lineNumber = 0;
  let accepted = 0;
  let rejected = 0;
  for await (const line of lines) {
    lineNumber += 1;
    if (!line.trim()) continue;
    let payload;
    try {
      payload = JSON.parse(line.trim());
    } catch {
      console.error(`Line ${lineNumber}: invalid JSON.`);
      rejected += 1;
      continue;
    }
    if (await deliver(config, payload)) accepted += 1;
    else {
      rejected += 1;
      console.error(`Line ${lineNumber}: the receiver rejected this event.`);
    }
  }
  console.log(`Delivery finished: ${accepted} accepted lines, ${rejected} rejected lines.`);
  if (rejected) process.exitCode = 1;
}

async function forwardDemo(config) {
  const getSnapshot = createDemoSource();
  const delivered = new Map();
  console.log('Streaming synthetic GPS events over HTTP. Press Ctrl+C to stop.');

  while (true) {
    const latest = [...getSnapshot().tracks.values()].map((track) => track.at(-1));
    const events = latest.filter((event) => delivered.get(event.vehicleId) !== event.timestamp);
    if (events.length) {
      if (!await deliver(config, events)) throw new Error('Receiver rejected synthetic telemetry.');
      for (const event of events) delivered.set(event.vehicleId, event.timestamp);
      console.log(`Delivered ${events.length} GPS events.`);
    }
    await delay(2_000);
  }
}

try {
  const args = process.argv.slice(2);
  if (args.length && (args.length !== 1 || args[0] !== '--demo')) throw new Error('Usage: node scripts/stream-to-fleet.mjs [--demo]');
  const config = connection();
  await (args.length ? forwardDemo(config) : forwardStdin(config));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
