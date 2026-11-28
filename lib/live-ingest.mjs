import { createHash, randomUUID, timingSafeEqual } from 'node:crypto';
import { mkdirSync } from 'node:fs';
import { appendFile } from 'node:fs/promises';
import { join } from 'node:path';
import { normalizeEvent } from './telemetry.mjs';

const maxRequestBytes = 256 * 1024;
const maxBatchEvents = 500;
const rotateAtBytes = 4 * 1024 * 1024;

function digest(value) {
  return createHash('sha256').update(value).digest();
}

async function readPayload(request) {
  if (Number(request.headers['content-length']) > maxRequestBytes) return undefined;
  const chunks = [];
  let length = 0;
  for await (const chunk of request.iterator({ destroyOnReturn: false })) {
    length += chunk.length;
    if (length > maxRequestBytes) return undefined;
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks, length).toString('utf8'));
}

export function createLiveIngest(directory, token) {
  if (typeof token !== 'string' || token.length < 24 || /\s/.test(token)) {
    throw new Error('FLEET_INGEST_TOKEN must contain at least 24 characters without whitespace');
  }

  mkdirSync(directory, { recursive: true });
  const authorization = digest(`Bearer ${token}`);
  const runId = `${Date.now()}-${randomUUID().slice(0, 8)}`;
  let bytes = 0;
  let part = 1;
  let pending = Promise.resolve();
  let receivedEvents = 0;
  let lastReceivedAt = null;

  async function persist(events) {
    const content = events.map((event) => JSON.stringify(event)).join('\n') + '\n';
    const length = Buffer.byteLength(content);
    if (bytes + length > rotateAtBytes) {
      bytes = 0;
      part += 1;
    }
    const filename = `stream-${runId}-${String(part).padStart(5, '0')}.ndjson`;
    await appendFile(join(directory, filename), content, { encoding: 'utf8', flush: true });
    bytes += length;
    receivedEvents += events.length;
    lastReceivedAt = new Date().toISOString();
    return { accepted: events.length, receivedAt: lastReceivedAt };
  }

  async function receive(request) {
    if (!timingSafeEqual(digest(request.headers.authorization ?? ''), authorization)) {
      request.resume();
      return { status: 401, body: { error: '实时接入凭据无效' } };
    }

    if (request.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json') {
      request.resume();
      return { status: 415, body: { error: '请使用 application/json' } };
    }

    let payload;
    try {
      payload = await readPayload(request);
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      return { status: 400, body: { error: '请求内容须为有效 JSON' } };
    }
    if (payload === undefined) {
      request.resume();
      return { status: 413, body: { error: '请求体不能超过 256 KiB' } };
    }

    const records = Array.isArray(payload) ? payload : [payload];
    if (records.length === 0 || records.length > maxBatchEvents) {
      return { status: 400, body: { error: `每次请求须包含 1 至 ${maxBatchEvents} 条遥测` } };
    }
    const events = records.map(normalizeEvent);
    const invalidIndex = events.indexOf(null);
    if (invalidIndex !== -1) return { status: 400, body: { error: '遥测字段无效', invalidIndex } };

    const write = pending.then(() => persist(events));
    pending = write.catch(() => {});
    return { status: 202, body: await write };
  }

  return { receive, metadata: () => ({ receivedEvents, lastReceivedAt }) };
}
