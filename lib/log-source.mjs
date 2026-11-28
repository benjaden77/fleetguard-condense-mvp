import { readdir, readFile, stat } from 'node:fs/promises';
import { extname, join } from 'node:path';
import { indexEvents, normalizeEvent } from './telemetry.mjs';
import { readSimulatorLog } from './simulator-log.mjs';

const maxFileBytes = 8 * 1024 * 1024;
const logExtensions = new Set(['.json', '.jsonl', '.ndjson', '.log', '.txt']);

function parseFile(content, extension) {
  const events = [];
  let rejectedRecords = 0;

  function addRecord(record) {
    const event = normalizeEvent(record);
    if (event) events.push(event);
    else rejectedRecords += 1;
  }

  if (extension === '.json') {
    let parsed;
    try {
      parsed = JSON.parse(content.replace(/^\uFEFF/, ''));
    } catch {
      return { events, rejectedRecords: 1 };
    }
    for (const record of Array.isArray(parsed) ? parsed : [parsed]) addRecord(record);
  } else {
    const simulatorRecords = extension === '.txt' || extension === '.log' ? readSimulatorLog(content) : null;
    if (simulatorRecords) {
      for (const record of simulatorRecords) addRecord(record);
      return { events, rejectedRecords };
    }
    for (const line of content.split(/\r?\n/)) {
      if (!line.trim()) continue;
      try {
        addRecord(JSON.parse(line.trim()));
      } catch {
        rejectedRecords += 1;
      }
    }
  }

  return { events, rejectedRecords };
}

export function createLogSource(directory, refreshMs) {
  let cache = new Map();
  let snapshot;
  let pending;
  let refreshedAt = 0;

  async function refresh() {
    const files = await readdir(directory, { withFileTypes: true });
    const nextCache = new Map();
    let skippedFiles = 0;

    for (const file of files.sort((a, b) => a.name.localeCompare(b.name, 'en'))) {
      const extension = extname(file.name).toLowerCase();
      if (!file.isFile() || !logExtensions.has(extension)) continue;

      const path = join(directory, file.name);
      let info;
      try {
        info = await stat(path);
        if (info.size > maxFileBytes) {
          skippedFiles += 1;
          continue;
        }
        const fingerprint = `${info.ino}:${info.size}:${info.mtimeMs}:${info.ctimeMs}`;
        const previous = cache.get(file.name);
        const data = previous?.fingerprint === fingerprint
          ? previous
          : { fingerprint, ...parseFile(await readFile(path, 'utf8'), extension) };
        nextCache.set(file.name, data);
      } catch (error) {
        if (error.code !== 'ENOENT') skippedFiles += 1;
      }
    }

    if (!snapshot || skippedFiles !== snapshot.skippedFiles || cache.size !== nextCache.size
        || [...nextCache].some(([name, data]) => cache.get(name) !== data)) {
      const events = [...nextCache.values()].flatMap((file) => file.events);
      snapshot = {
        ...indexEvents(events),
        rejectedRecords: [...nextCache.values()].reduce((total, file) => total + file.rejectedRecords, 0),
        skippedFiles,
      };
    }

    cache = nextCache;
    refreshedAt = Date.now();
    return snapshot;
  }

  return function getSnapshot() {
    if (snapshot && Date.now() - refreshedAt < refreshMs) return Promise.resolve(snapshot);
    pending ??= refresh().finally(() => { pending = undefined; });
    return pending;
  };
}
