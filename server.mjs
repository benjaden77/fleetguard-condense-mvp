import { readFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createDemoSource } from './lib/demo-source.mjs';
import { createLiveIngest } from './lib/live-ingest.mjs';
import { createLogSource } from './lib/log-source.mjs';
import { latestVehicles, parseTimestamp } from './lib/telemetry.mjs';

const assets = new Map([
  ['/', ['index.html', 'text/html; charset=utf-8']],
  ['/index.html', ['index.html', 'text/html; charset=utf-8']],
  ['/styles.css', ['styles.css', 'text/css; charset=utf-8']],
  ['/app.js', ['app.js', 'text/javascript; charset=utf-8']],
  ['/gps-map.js', ['gps-map.js', 'text/javascript; charset=utf-8']],
]);

function sendJson(response, status, body) {
  response.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  response.end(JSON.stringify(body));
}

export function createFleetServer({ mode = 'demo', logDir = 'logs', refreshMs = 3_000, staleMs = 30_000, ingestToken } = {}) {
  const directory = resolve(logDir);
  const liveIngest = mode === 'live' ? createLiveIngest(directory, ingestToken) : null;
  const getSnapshot = mode === 'demo' ? createDemoSource(Date.now(), staleMs) : createLogSource(directory, refreshMs);

  return createServer(async (request, response) => {
    try {
      const url = new URL(request.url, 'http://localhost');
      if (url.pathname === '/api/telemetry') {
        if (!liveIngest) return sendJson(response, 404, { error: '实时接入未开启' });
        if (request.method !== 'POST') {
          response.setHeader('Allow', 'POST');
          return sendJson(response, 405, { error: '仅支持 POST 请求' });
        }
        const { status, body } = await liveIngest.receive(request);
        return sendJson(response, status, body);
      }

      if (request.method !== 'GET') {
        response.setHeader('Allow', 'GET');
        return sendJson(response, 405, { error: '仅支持 GET 请求' });
      }

      const trackRoute = /^\/api\/vehicles\/([^/]+)\/track$/.exec(url.pathname);

      if (url.pathname === '/api/fleet') {
        const { tracks, ...quality } = await getSnapshot();
        const now = Date.now();
        return sendJson(response, 200, {
          mode,
          serverTime: new Date(now).toISOString(),
          refreshMs,
          staleMs,
          ...quality,
          ...liveIngest?.metadata(),
          vehicles: latestVehicles(tracks, now, staleMs),
        });
      }

      if (trackRoute) {
        let vehicleId;
        try {
          vehicleId = decodeURIComponent(trackRoute[1]);
        } catch {
          return sendJson(response, 400, { error: '车辆编号格式无效' });
        }
        const start = url.searchParams.has('start') ? parseTimestamp(url.searchParams.get('start')) : -Infinity;
        const end = url.searchParams.has('end') ? parseTimestamp(url.searchParams.get('end')) : Infinity;
        if (Number.isNaN(start) || Number.isNaN(end) || start > end) {
          return sendJson(response, 400, { error: '请提供有效且依序排列的 ISO 8601 起止时间' });
        }
        const { tracks } = await getSnapshot();
        const track = tracks.get(vehicleId);
        if (!track) return sendJson(response, 404, { error: '未找到车辆' });
        const points = track.filter(({ timestamp }) => {
          const time = Date.parse(timestamp);
          return time >= start && time <= end;
        });
        return sendJson(response, 200, { vehicleId, points });
      }

      const asset = assets.get(url.pathname);
      if (!asset) return sendJson(response, 404, { error: '找不到页面' });
      const [filename, type] = asset;
      const content = await readFile(new URL(`./public/${filename}`, import.meta.url));
      response.writeHead(200, { 'Content-Type': type, 'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff' });
      return response.end(content);
    } catch (error) {
      console.error('FleetGuard request failed:', error.code || error.name);
      return sendJson(response, 503, { error: '车队数据暂时不可用，请检查日志目录和服务状态' });
    }
  });
}

function integerSetting(name, fallback, min, max) {
  if (process.env[name] === undefined) return fallback;
  const value = Number(process.env[name]);
  if (!process.env[name].trim() || !Number.isInteger(value) || value < min || value > max) {
    throw new Error(`${name} must be an integer from ${min} through ${max}`);
  }
  return value;
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url) {
  const ingestToken = process.env.FLEET_INGEST_TOKEN;
  const defaultMode = ingestToken ? 'live' : process.env.FLEET_LOG_DIR ? 'logs' : 'demo';
  const mode = process.env.FLEET_MODE ?? defaultMode;
  if (!['live', 'demo', 'logs'].includes(mode)) throw new Error('FLEET_MODE must be live, demo or logs');

  const logDir = process.env.FLEET_LOG_DIR || 'logs';
  const port = integerSetting('PORT', 3000, 0, 65_535);
  const refreshMs = integerSetting('FLEET_REFRESH_MS', 3_000, 200, 60_000);
  const staleMs = integerSetting('FLEET_STALE_MS', 30_000, 1_000, 86_400_000);
  const server = createFleetServer({ mode, logDir, refreshMs, staleMs, ingestToken });
  server.listen(port, '127.0.0.1', () => {
    console.log(`FleetGuard (${mode}): http://127.0.0.1:${server.address().port}`);
  });
  if (mode !== 'demo') console.log(`Reading telemetry logs from ${resolve(logDir)}`);
  if (mode === 'live') console.log('Accepting telemetry at POST /api/telemetry');
}
