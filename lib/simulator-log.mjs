const headerLine = /^\[[^\]\r\n]+\]\s+Telemetry generated for (.+?):\s*\{[ \t]*\r?$/gm;
const numberToken = '(-?\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?)';

function stringField(body, key) {
  return new RegExp(`^\\s*${key}\\s*:\\s*(['"])([^\\r\\n]*?)\\1\\s*,?\\s*$`, 'm').exec(body)?.[2];
}

function numberField(body, key) {
  const token = new RegExp(`(?:^|[,\\r\\n])\\s*${key}\\s*:\\s*${numberToken}(?=\\s*(?:,|$|\\r?\\n))`).exec(body)?.[1];
  return token === undefined ? undefined : Number(token);
}

export function readSimulatorLog(content) {
  const headers = [...content.matchAll(headerLine)];
  if (!headers.length) return null;

  return headers.map((header, index) => {
    const block = content.slice(header.index + header[0].length, headers[index + 1]?.index);
    const close = /^}[ \t]*\r?$/m.exec(block);
    if (!close) return null;
    const body = block.slice(0, close.index);
    const gps = /^\s*gps\s*:\s*\{([^{}]*)\}/m.exec(body)?.[1] ?? '';
    const ignition = /^\s*ignition_on\s*:\s*(true|false)(?=[ \t]*,?[ \t]*\r?$)/m.exec(body)?.[1];
    const assetId = stringField(body, 'asset_id');
    if (assetId !== header[1].trim()) return null;

    return {
      schema_version: stringField(body, 'schema_version'),
      event_type: stringField(body, 'event_type'),
      asset_id: assetId,
      make_model: stringField(body, 'make_model'),
      timestamp: stringField(body, 'timestamp'),
      speed_kmh: numberField(body, 'speed_kmh'),
      heading_deg: numberField(body, 'heading_deg'),
      ignition_on: ignition === undefined ? undefined : ignition === 'true',
      gps: {
        latitude: numberField(gps, 'latitude'),
        longitude: numberField(gps, 'longitude'),
        accuracy_m: numberField(gps, 'accuracy_m'),
      },
    };
  });
}
