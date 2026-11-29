const metersPerDegree = 111_320;
const colors = { moving: '#237b52', idling: '#ad711d', parked: '#3d6094', unknown: '#68756e' };
const svgNamespace = 'http://www.w3.org/2000/svg';

function validLocation(point) {
  return Number.isFinite(point?.latitude) && Number.isFinite(point?.longitude);
}

function longitudeDifference(longitude, origin) {
  const shifted = (longitude - origin + 180) % 360;
  return (shifted < 0 ? shifted + 360 : shifted) - 180;
}

function gridStep(meters) {
  const power = 10 ** Math.floor(Math.log10(meters));
  return ([1, 2, 5, 10].find(value => value * power >= meters) ?? 10) * power;
}

function angleText(value, positive, negative, precision) {
  return `${Math.abs(value).toFixed(precision)}°${value < 0 ? negative : positive}`;
}

function makeMarker(id, onSelect) {
  const marker = document.createElement('button');
  marker.type = 'button';
  marker.className = 'marker';
  const dot = document.createElement('span');
  dot.className = 'marker-dot';
  const icon = document.createElementNS(svgNamespace, 'svg');
  icon.setAttribute('class', 'icon');
  icon.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(svgNamespace, 'use');
  use.setAttribute('href', '#i-car');
  icon.append(use);
  dot.append(icon);
  const heading = document.createElement('span');
  heading.className = 'grid-marker-heading';
  heading.textContent = '▲';
  heading.setAttribute('aria-hidden', 'true');
  dot.append(heading);
  const label = document.createElement('span');
  label.className = 'marker-label';
  label.textContent = id;
  marker.append(dot, label);
  marker.addEventListener('click', () => onSelect(id));
  return { marker, label, heading };
}

export function createGpsMap({ map, canvas, markers, scaleLine, scaleLabel, empty, onSelect }) {
  const context = canvas.getContext('2d');
  const size = { width: 0, height: 0 };
  const view = { x: 0, y: 0, scale: 0.1, latitude: 0, longitude: 0, longitudeFactor: 1 };
  const markerElements = new Map();
  let frame = { vehicles: [], trail: [], position: null, selectedId: '' };
  let hasFit = false;
  let autoFit = true;
  let drag;

  function project(point) {
    return {
      x: longitudeDifference(point.longitude, view.longitude) * view.longitudeFactor,
      y: (point.latitude - view.latitude) * metersPerDegree
    };
  }

  function screen(point) {
    const position = project(point);
    return {
      x: size.width / 2 + (position.x - view.x) * view.scale,
      y: size.height / 2 - (position.y - view.y) * view.scale
    };
  }

  function fit() {
    const points = (frame.trail.length ? frame.trail : frame.vehicles).filter(validLocation);
    if (!points.length || !size.width || !size.height) {
      hasFit = false;
      return;
    }
    view.latitude = points[0].latitude;
    view.longitude = points[0].longitude;
    view.longitudeFactor = metersPerDegree * Math.max(0.01, Math.cos(view.latitude * Math.PI / 180));

    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const point of points) {
      const position = project(point);
      minX = Math.min(minX, position.x);
      maxX = Math.max(maxX, position.x);
      minY = Math.min(minY, position.y);
      maxY = Math.max(maxY, position.y);
    }
    view.x = (minX + maxX) / 2;
    view.y = (minY + maxY) / 2;
    view.scale = Math.min((size.width - 105) / Math.max(450, maxX - minX), (size.height - 100) / Math.max(350, maxY - minY));
    view.scale = Math.max(0.000001, view.scale);
    hasFit = true;
  }

  function needsFit() {
    if (!hasFit) return true;
    if (!autoFit || frame.trail.length) return false;

    return frame.vehicles.filter(validLocation).some(vehicle => {
      const { x, y } = screen(vehicle);
      return x < 28 || x > size.width - 28 || y < 24 || y > size.height - 35;
    });
  }

  function drawGrid() {
    const { width, height } = size;
    const background = context.createLinearGradient(0, 0, width, height);
    background.addColorStop(0, '#eff4eb');
    background.addColorStop(1, '#e3ede3');
    context.fillStyle = background;
    context.fillRect(0, 0, width, height);
    const major = gridStep(82 / view.scale);
    const minor = major / 4;
    const left = view.x - width / (2 * view.scale);
    const bottom = view.y - height / (2 * view.scale);
    const firstX = Math.floor(left / minor) * minor;
    const firstY = Math.floor(bottom / minor) * minor;
    const distancePixels = minor * view.scale;
    const tickCountX = Math.ceil(width / distancePixels) + 1;
    const tickCountY = Math.ceil(height / distancePixels) + 1;
    context.font = '10px Consolas, monospace';
    context.textBaseline = 'top';
    const precision = Math.max(0, Math.min(6, Math.ceil(Math.log10(metersPerDegree / major))));

    for (let tick = 0; tick < tickCountX; tick++) {
      const offset = firstX + minor * tick;
      const x = (offset - left) * view.scale;
      const primary = Math.abs(offset / major - Math.round(offset / major)) < 0.001;
      context.strokeStyle = primary ? '#ceddd0' : '#dce8dc';
      context.beginPath();
      context.moveTo(x, 0);
      context.lineTo(x, height);
      context.stroke();

      if (primary && hasFit && x > 55 && x < width - 68) {
        const longitude = longitudeDifference(view.longitude + offset / view.longitudeFactor, 0);
        context.fillStyle = '#5e7665';
        context.fillText(angleText(longitude, 'E', 'W', precision), x + 5, 9);
      }
    }
    for (let tick = 0; tick < tickCountY; tick++) {
      const offset = firstY + minor * tick;
      const y = height - (offset - bottom) * view.scale;
      const primary = Math.abs(offset / major - Math.round(offset / major)) < 0.001;
      context.strokeStyle = primary ? '#ceddd0' : '#dce8dc';
      context.beginPath();
      context.moveTo(0, y);
      context.lineTo(width, y);
      context.stroke();

      const latitude = view.latitude + offset / metersPerDegree;
      if (primary && hasFit && Math.abs(latitude) <= 90 && y > 43 && y < height - 32) {
        context.fillStyle = '#5e7665';
        context.fillText(angleText(latitude, 'N', 'S', precision), 9, y + 4);
      }
    }
    const target = gridStep(45 / view.scale);
    scaleLine.style.width = `${target * view.scale}px`;
    scaleLabel.textContent = target >= 1000 ? `${target / 1000} km` : `${target} m`;
  }

  function drawTrail() {
    const { trail, position, times } = frame;
    if (!trail.length) return;
    context.lineJoin = 'round';
    context.lineCap = 'round';
    context.beginPath();
    trail.forEach((point, index) => {
      const pixel = screen(point);
      const previous = trail[index - 1];
      const gap = previous && times[index] - times[index - 1] > 5 * 60_000;
      if (previous && !gap) context.lineTo(pixel.x, pixel.y);
      else context.moveTo(pixel.x, pixel.y);
    });
    context.setLineDash([4, 4]);
    context.lineWidth = 3;
    context.strokeStyle = '#7c9c8a';
    context.stroke();
    context.setLineDash([]);

    context.beginPath();
    for (let index = 0; index <= position; index++) {
      const point = trail[index];
      const pixel = screen(point);
      const previous = trail[index - 1];
      const gap = previous && times[index] - times[index - 1] > 5 * 60_000;
      if (previous && !gap) context.lineTo(pixel.x, pixel.y);
      else context.moveTo(pixel.x, pixel.y);
    }
    context.lineWidth = 5;
    context.strokeStyle = '#fff';
    context.stroke();
    context.lineWidth = 3;
    context.strokeStyle = '#2a694b';
    context.stroke();

    if (trail.length > 1) {
      const start = screen(trail[0]);
      const end = screen(trail.at(-1));
      context.fillStyle = '#fff';
      context.strokeStyle = '#638371';
      context.lineWidth = 2;
      for (const point of [start, end]) {
        context.beginPath();
        context.arc(point.x, point.y, 4, 0, Math.PI * 2);
        context.fill();
        context.stroke();
      }
    }

    const currentPoint = trail[position];
    const current = screen(currentPoint);
    context.beginPath();
    context.arc(current.x, current.y, 7, 0, Math.PI * 2);
    context.fillStyle = colors[currentPoint.status] ?? colors.unknown;
    context.fill();
    context.strokeStyle = '#fff';
    context.stroke();
  }

  function drawMarkers() {
    const visibleIds = new Set();
    if (!frame.trail.length) {
      const showLabels = frame.vehicles.length <= 8;
      for (const vehicle of frame.vehicles) {
        if (!validLocation(vehicle)) continue;
        const { x, y } = screen(vehicle);
        if (x < 0 || x > size.width || y < 0 || y > size.height) continue;
        const id = vehicle.vehicleId;
        const selected = id === frame.selectedId;
        const status = vehicle.stale ? 'unknown' : vehicle.status;
        if (!markerElements.has(id)) {
          const element = makeMarker(id, onSelect);
          markers.append(element.marker);
          markerElements.set(id, element);
        }
        const { marker, label, heading } = markerElements.get(id);
        marker.className = `marker ${colors[status] ? status : 'unknown'}${selected ? ' selected' : ''}`;
        marker.style.left = `${x}px`;
        marker.style.top = `${y}px`;
        heading.hidden = vehicle.stale || vehicle.quality?.trusted === false || !Number.isFinite(vehicle.headingDeg);
        if (!heading.hidden) heading.style.setProperty('--heading', `${vehicle.headingDeg}deg`);
        marker.setAttribute('aria-label', `Select vehicle ${id}${heading.hidden ? '' : `, heading ${Math.round(vehicle.headingDeg)} degrees`}`);
        marker.setAttribute('aria-pressed', selected);
        label.hidden = !showLabels && !selected;
        visibleIds.add(id);
      }
    }
    for (const [id, element] of markerElements) {
      if (!visibleIds.has(id)) {
        element.marker.remove();
        markerElements.delete(id);
      }
    }
  }

  function draw() {
    if (!size.width || !size.height) return;
    const ratio = window.devicePixelRatio || 1;
    const pixelWidth = Math.round(size.width * ratio);
    const pixelHeight = Math.round(size.height * ratio);
    if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
      canvas.width = pixelWidth;
      canvas.height = pixelHeight;
    }
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    drawGrid();
    drawTrail();
    drawMarkers();
    empty.hidden = Boolean(frame.trail.length || frame.vehicles.length);
    scaleLine.parentElement.hidden = !hasFit;
  }

  new ResizeObserver(() => {
    size.width = map.clientWidth;
    size.height = map.clientHeight;
    if (autoFit) fit();
    draw();
  }).observe(map);

  map.addEventListener('pointerdown', event => {
    if (event.button !== 0 || event.target.closest('button')) return;
    drag = { clientX: event.clientX, clientY: event.clientY, x: view.x, y: view.y };
    map.setPointerCapture(event.pointerId);
    map.classList.add('dragging');
  });
  map.addEventListener('pointermove', event => {
    if (!drag) return;
    autoFit = false;
    view.x = drag.x - (event.clientX - drag.clientX) / view.scale;
    view.y = drag.y + (event.clientY - drag.clientY) / view.scale;
    draw();
  });
  map.addEventListener('lostpointercapture', () => {
    drag = null;
    map.classList.remove('dragging');
  });

  return {
    setFrame(next, refit = false) {
      frame = next;
      if (refit) autoFit = true;
      if (refit || needsFit()) fit();
      draw();
    },
    zoom(factor) {
      if (!hasFit) return;
      autoFit = false;
      view.scale = Math.max(0.000001, Math.min(8, view.scale * factor));
      draw();
    },
    fit() {
      autoFit = true;
      fit();
      draw();
    },
    reveal(point) {
      if (!validLocation(point) || !hasFit) return;
      const { x, y } = screen(point);
      if (x >= 28 && x <= size.width - 28 && y >= 24 && y <= size.height - 35) return;
      const position = project(point);
      view.x = position.x;
      view.y = position.y;
      draw();
    }
  };
}
