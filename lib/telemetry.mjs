const timestampPattern = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?(?:Z|[+-]\d{2}:\d{2})$/;

export function parseTimestamp(value) {
  if (typeof value !== 'string' || !timestampPattern.test(value)) return NaN;
  const calendarDay = Date.parse(`${value.slice(0, 10)}T00:00:00Z`);
  if (!Number.isFinite(calendarDay) || new Date(calendarDay).toISOString().slice(0, 10) !== value.slice(0, 10)) return NaN;
  return value.slice(11, 13) === '24' ? NaN : Date.parse(value);
}

export function normalizeEvent(record) {
  if (!record || typeof record !== 'object') return null;

  if (record.event_type !== undefined && record.event_type !== 'fleet_telemetry') return null;
  if (record.schema_version !== undefined && record.schema_version !== '1.0') return null;

  const vehicleId = record.vehicleId ?? record.asset_id;
  const vehicleName = record.vehicleName ?? record.make_model;
  const latitude = record.latitude ?? record.gps?.latitude;
  const longitude = record.longitude ?? record.gps?.longitude;
  const speedKmh = record.speedKmh ?? record.speed_kmh ?? null;
  const ignition = record.ignition ?? record.ignition_on ?? null;
  const accuracy = record.accuracyM ?? record.gps?.accuracy_m;
  const heading = record.headingDeg ?? record.heading_deg;
  const { timestamp } = record;
  const id = typeof vehicleId === 'string' ? vehicleId.trim() : '';
  const time = parseTimestamp(timestamp);
  if (!id || id === '.' || id === '..' || vehicleId.length > 128
      || /[\u0000-\u001f\u007f]/.test(vehicleId)
      || !Number.isFinite(time) || !Number.isFinite(latitude) || Math.abs(latitude) > 90
      || !Number.isFinite(longitude) || Math.abs(longitude) > 180
      || (speedKmh !== null && (!Number.isFinite(speedKmh) || speedKmh < 0))
      || (ignition !== null && typeof ignition !== 'boolean')) return null;

  return {
    vehicleId: id,
    vehicleName: typeof vehicleName === 'string' ? vehicleName.trim().slice(0, 120) || null : null,
    timestamp: new Date(time).toISOString(),
    latitude,
    longitude,
    speedKmh,
    ignition,
    accuracyM: Number.isFinite(accuracy) && accuracy >= 0 ? accuracy : null,
    headingDeg: Number.isFinite(heading) && heading >= 0 && heading <= 360 ? heading % 360 : null,
  };
}

function vehicleStatus({ speedKmh, ignition }) {
  if (speedKmh !== null && speedKmh >= 2) return 'moving';
  if (ignition === false) return 'parked';
  if (ignition === true && speedKmh !== null) return 'idling';
  return 'unknown';
}

export function indexEvents(events) {
  const tracks = new Map();
  let totalRecords = 0;
  let duplicateRecords = 0;
  let conflictingRecords = 0;
  for (const event of events) {
    if (!tracks.has(event.vehicleId)) tracks.set(event.vehicleId, new Map());
    const track = tracks.get(event.vehicleId);
    const previous = track.get(event.timestamp);
    if (previous) {
      duplicateRecords += 1;
      if (Object.keys(event).some((key) => event[key] !== previous[key])) conflictingRecords += 1;
    } else {
      totalRecords += 1;
    }
    track.set(event.timestamp, { ...event, status: vehicleStatus(event) });
  }

  for (const [vehicleId, track] of tracks) {
    tracks.set(vehicleId, [...track.values()].sort((a, b) => Date.parse(a.timestamp) - Date.parse(b.timestamp)));
  }
  return { tracks, totalRecords, duplicateRecords, conflictingRecords };
}

export function latestVehicles(tracks, now, staleMs) {
  return [...tracks.values()].map((track) => {
    const event = track.at(-1);
    return { ...event, stale: now - Date.parse(event.timestamp) >= staleMs };
  }).sort((a, b) => a.vehicleId.localeCompare(b.vehicleId, 'en', { numeric: true }));
}
