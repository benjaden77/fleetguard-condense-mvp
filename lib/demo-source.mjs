import { indexEvents, normalizeEvent } from './telemetry.mjs';

const step = 10_000;
const duration = 22 * 60_000;
const vehicles = [
  { id: 'TRUCK_001', name: 'Tata Signa 4825', latitude: 11.886, longitude: 75.738, phase: 0.28, speed: 29 },
  { id: 'TRUCK_002', name: 'Ashok Leyland 4825', latitude: 11.899, longitude: 75.750, phase: 0.21, speed: 24 },
  { id: 'TRUCK_003', name: 'BharatBenz 3523R', latitude: 11.891, longitude: 75.758, phase: 0.12, speed: 18, stopAfter: 3, ignition: true },
  { id: 'TRUCK_004', name: 'Eicher Pro 6028', latitude: 11.881, longitude: 75.752, phase: 0.34, speed: 21, stopAfter: 7, ignition: false },
  { id: 'TRUCK_005', name: 'Tata Signa 4825', latitude: 11.898, longitude: 75.736, phase: 0.71, speed: 26, stale: true },
];

export function createDemoSource(startedAt = Date.now(), staleMs = 30_000, now = Date.now) {
  const origin = Math.floor((startedAt - duration) / step) * step;
  const staleEnd = Math.floor((startedAt - staleMs - step) / step) * step;

  return function getSnapshot() {
    const latest = Math.floor(now() / step) * step;
    const events = [];

    for (const vehicle of vehicles) {
      const end = vehicle.stale ? staleEnd : latest;
      const start = vehicle.stale ? Math.min(origin, end) : Math.max(origin, end - duration);
      const parkedAt = vehicle.stopAfter === undefined ? Infinity : startedAt - vehicle.stopAfter * 60_000;
      for (let time = start; time <= end; time += step) {
        const stopped = time >= parkedAt;
        const angle = (Math.min(time, parkedAt) - origin) / 340_000 + vehicle.phase * 2 * Math.PI;
        const latitude = vehicle.latitude + 0.007 * Math.sin(angle) + 0.0015 * Math.sin(angle * 2);
        const longitude = vehicle.longitude + 0.011 * Math.cos(angle) + 0.0012 * Math.cos(angle * 3);
        events.push(normalizeEvent({
          vehicleId: vehicle.id,
          vehicleName: vehicle.name,
          timestamp: new Date(time).toISOString(),
          latitude: Number(latitude.toFixed(6)),
          longitude: Number(longitude.toFixed(6)),
          speedKmh: stopped ? 0 : Number((vehicle.speed + 4 * Math.sin(angle * 3)).toFixed(1)),
          ignition: stopped ? vehicle.ignition : true,
          accuracyM: Number((4 + 1.5 * Math.sin(angle * 4)).toFixed(1)),
          headingDeg: (Math.atan2(-Math.sin(angle) * 0.011 - Math.sin(angle * 3) * 0.0036,
            Math.cos(angle) * 0.007 + Math.cos(angle * 2) * 0.003) * 180 / Math.PI + 360) % 360,
        }));
      }
    }

    return { ...indexEvents(events), rejectedRecords: 0, skippedFiles: 0 };
  };
}
