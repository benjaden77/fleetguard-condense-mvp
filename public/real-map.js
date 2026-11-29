import { createGpsMap } from './gps-map.js';

const COLORS = {
  moving: '#237b52',
  idling: '#ad711d',
  parked: '#3d6094',
  unknown: '#68756e'
};

const MAX_TRACK_GAP = 5 * 60 * 1000;

function validPoint(point) {
  return point &&
    Number.isFinite(point.latitude) &&
    Number.isFinite(point.longitude) &&
    Math.abs(point.latitude) <= 90 &&
    Math.abs(point.longitude) <= 180;
}

function latLng(point) {
  return [point.latitude, point.longitude];
}

function getColor(vehicle) {
  if (vehicle.stale) return COLORS.unknown;
  return COLORS[vehicle.status] || COLORS.unknown;
}

function safeLabel(text) {
  const span = document.createElement('span');
  span.textContent = String(text);
  return span;
}

function headingIcon(L, heading, color) {
  const arrow = safeLabel('▲');
  arrow.style.setProperty('--heading', `${heading}deg`);
  arrow.style.setProperty('--vehicle-heading-color', color);
  arrow.setAttribute('aria-hidden', 'true');
  return L.divIcon({ html: arrow, className: 'fleet-heading-marker', iconSize: [24, 24], iconAnchor: [12, 12] });
}

function buildSegments(points, times, lastIndex) {
  const segments = [];
  let segment = [];

  function flush() {
    if (segment.length > 1) {
      segments.push(segment);
    }
    segment = [];
  }

  const end = Math.min(lastIndex, points.length - 1);

  for (let i = 0; i <= end; i++) {
    const point = points[i];

    if (!validPoint(point)) {
      flush();
      continue;
    }

    const now = times[i] ?? Date.parse(point.timestamp);

    const previous = i > 0
      ? times[i - 1] ?? Date.parse(points[i - 1]?.timestamp)
      : now;

    if (i > 0 && now - previous > MAX_TRACK_GAP) {
      flush();
    }

    segment.push(latLng(point));
  }

  flush();
  return segments;
}

export function createRealMap(options) {
  const {
    map: host,
    canvas,
    markers,
    scaleLine,
    empty,
    onSelect,
    onModeChange
  } = options;

  const L = window.L;

  let frame = {
    vehicles: [],
    trail: [],
    times: [],
    position: 0,
    selectedId: ''
  };

  let engine = null;
  let mode = 'grid';

  let leafletMap = null;
  let resizeObserver = null;
  let tileTimer = null;

  const stage = document.createElement('div');

  stage.className = 'real-map-stage';
  stage.setAttribute('aria-label', 'Road map');

  function fallback(reason) {
    if (mode === 'grid' && engine) return;

    console.warn('[FleetGuard] GPS grid fallback:', reason);

    clearTimeout(tileTimer);
    resizeObserver?.disconnect();

    if (leafletMap) {
      leafletMap.remove();
      leafletMap = null;
    }

    stage.remove();

    canvas.hidden = false;
    markers.hidden = false;
    scaleLine.parentElement.hidden = false;

    host.classList.remove('has-real-map');

    mode = 'grid';
    engine = createGpsMap(options);

    engine.setFrame(frame, true);

    onModeChange?.(mode);
  }

  const api = {
    get mode() {
      return mode;
    },

    setFrame(next, refit = false) {
      frame = next;
      engine?.setFrame(next, refit);
    },

    zoom(factor) {
      engine?.zoom(factor);
    },

    fit() {
      engine?.fit();
    },

    reveal(point) {
      engine?.reveal(point);
    }
  };

  // Fall back if the Leaflet library is unavailable.
  if (!L) {
    fallback('Leaflet unavailable');
    return api;
  }

  try {
    host.prepend(stage);

    host.classList.add('has-real-map');

    canvas.hidden = true;
    markers.hidden = true;
    scaleLine.parentElement.hidden = true;

    leafletMap = L.map(stage, {
      zoomControl: false,
      attributionControl: true,

      minZoom: 2,
      maxZoom: 19,

      scrollWheelZoom: true,
      doubleClickZoom: true,
      dragging: true,
      touchZoom: true,

      zoomSnap: 1,
      zoomDelta: 1
    });

    // Temporary initial view before GPS data arrives.
    leafletMap.setView([0, 0], 2);

    const tiles = L.tileLayer(
      'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
      {
        maxZoom: 19,
        maxNativeZoom: 19,

        attribution:
          '&copy; <a href="https://www.openstreetmap.org/copyright">' +
          'OpenStreetMap</a> contributors'
      }
    );

    L.control.scale({
      position: 'bottomleft',
      metric: true,
      imperial: false
    }).addTo(leafletMap);

    const vehicleLayer = L.layerGroup().addTo(leafletMap);

    const historyLayer = L.layerGroup().addTo(leafletMap);

    const vehicleMarkers = new Map();

    let routeFull = null;
    let routeCompleted = null;
    let playbackMarker = null;

    let historyRef = null;
    let lastPosition = -1;
    let hasFit = false;

    function fit() {
      const points = (
        frame.trail.length
          ? frame.trail
          : frame.vehicles
      ).filter(validPoint);

      if (
        !points.length ||
        !host.clientWidth ||
        !host.clientHeight
      ) {
        hasFit = false;
        return;
      }

      const positions = points.map(latLng);

      if (positions.length === 1) {
        leafletMap.setView(positions[0], 15, {
          animate: false
        });
      } else {
        leafletMap.fitBounds(
          L.latLngBounds(positions),
          {
            padding: [45, 45],
            maxZoom: 16,
            animate: false
          }
        );
      }

      hasFit = true;
    }

    function clearVehicles() {
      vehicleLayer.clearLayers();
      vehicleMarkers.clear();
    }

    function clearHistory() {
      historyLayer.clearLayers();

      routeFull = null;
      routeCompleted = null;
      playbackMarker = null;

      historyRef = null;
      lastPosition = -1;
    }

    function renderVehicles(vehicles, selectedId) {
      const validVehicles = vehicles.filter(validPoint);

      const visibleIds = new Set();

      const showAllLabels = validVehicles.length <= 8;

      for (const vehicle of validVehicles) {
        const id = vehicle.vehicleId;

        visibleIds.add(id);

        const selected = id === selectedId;
        const color = getColor(vehicle);

        const style = {
          radius: selected ? 11 : 8,

          color: '#ffffff',
          weight: selected ? 4 : 2,

          fillColor: color,
          fillOpacity: 1,
          opacity: 1
        };

        let entry = vehicleMarkers.get(id);

        if (!entry) {
          const marker = L.circleMarker(
            latLng(vehicle),
            style
          );

          marker.on('click', () => {
            onSelect?.(id);
          });

          marker.addTo(vehicleLayer);
          const target = marker.getElement();
          target?.setAttribute('tabindex', '0');
          target?.setAttribute('role', 'button');
          target?.addEventListener('keydown', event => {
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault();
              onSelect?.(id);
            }
          });

          entry = {
            marker,
            labelVisible: false
          };

          vehicleMarkers.set(id, entry);
        } else {
          entry.marker.setLatLng(latLng(vehicle));
          entry.marker.setStyle(style);
          entry.marker.setRadius(style.radius);
        }

        const heading = !vehicle.stale && vehicle.quality?.trusted !== false && Number.isFinite(vehicle.headingDeg)
          ? vehicle.headingDeg : null;
        entry.marker.getElement()?.setAttribute('aria-label',
          `Select vehicle ${id}${heading === null ? '' : `, heading ${Math.round(heading)} degrees`}`);
        if (heading === null && entry.arrow) {
          vehicleLayer.removeLayer(entry.arrow);
          entry.arrow = null;
        }
        if (heading !== null) {
          if (!entry.arrow) {
            entry.arrow = L.marker(latLng(vehicle), { icon: headingIcon(L, heading, color), interactive: false, keyboard: false }).addTo(vehicleLayer);
          } else {
            entry.arrow.setLatLng(latLng(vehicle));
            if (entry.heading !== heading || entry.color !== color) entry.arrow.setIcon(headingIcon(L, heading, color));
          }
        }
        entry.heading = heading;
        entry.color = color;

        const showLabel = selected || showAllLabels;

        if (showLabel !== entry.labelVisible) {
          entry.marker.unbindTooltip();

          if (showLabel) {
            entry.marker.bindTooltip(
              safeLabel(id),
              {
                permanent: true,
                direction: 'top',
                offset: [0, -10],
                className: 'fleet-map-label'
              }
            );
          }

          entry.labelVisible = showLabel;
        }

        if (selected) {
          entry.marker.bringToFront();
        }
      }

      // Remove markers no longer present in the current view.
      for (const [id, entry] of vehicleMarkers) {
        if (!visibleIds.has(id)) {
          vehicleLayer.removeLayer(entry.marker);
          if (entry.arrow) vehicleLayer.removeLayer(entry.arrow);
          vehicleMarkers.delete(id);
        }
      }
    }

    function renderHistory(trail, times, position) {
      if (!trail.length) return;

      // Build the full route only when the track changes.
      if (historyRef !== trail) {
        clearHistory();

        historyRef = trail;

        const segments = buildSegments(
          trail,
          times,
          trail.length - 1
        );

        routeFull = L.polyline(segments, {
          color: '#64748b',
          weight: 4,
          opacity: 0.65,
          dashArray: '7 7',
          interactive: false
        }).addTo(historyLayer);

        routeCompleted = L.polyline([], {
          color: '#16865c',
          weight: 5,
          opacity: 0.95,
          interactive: false
        }).addTo(historyLayer);

        const validTrail = trail.filter(validPoint);

        if (validTrail.length) {
          const first = validTrail[0];
          const last = validTrail[validTrail.length - 1];

          L.circleMarker(latLng(first), {
            radius: 7,
            color: '#ffffff',
            weight: 2,
            fillColor: '#16a34a',
            fillOpacity: 1
          })
            .bindTooltip('Start')
            .addTo(historyLayer);

          L.circleMarker(latLng(last), {
            radius: 7,
            color: '#ffffff',
            weight: 2,
            fillColor: '#dc2626',
            fillOpacity: 1
          })
            .bindTooltip('End')
            .addTo(historyLayer);
        }
      }

      const index = Math.max(
        0,
        Math.min(
          Number.isFinite(position) ? Math.trunc(position) : 0,
          trail.length - 1
        )
      );

      if (index === lastPosition) return;

      lastPosition = index;

      routeCompleted.setLatLngs(
        buildSegments(trail, times, index)
      );

      const point = trail[index];

      if (!validPoint(point)) {
        if (playbackMarker) {
          historyLayer.removeLayer(playbackMarker);
          playbackMarker = null;
        }
        return;
      }

      const style = {
        radius: 10,
        color: '#ffffff',
        weight: 3,
        fillColor: getColor(point),
        fillOpacity: 1,
        interactive: false
      };

      if (!playbackMarker) {
        playbackMarker = L.circleMarker(
          latLng(point),
          style
        ).addTo(historyLayer);
      } else {
        playbackMarker.setLatLng(latLng(point));
        playbackMarker.setStyle(style);
      }

      playbackMarker.bringToFront();
    }

    engine = {
      setFrame(next, refit = false) {
        const historyChanged =
          historyRef !== (next.trail.length ? next.trail : null);

        if (next.trail.length) {
          clearVehicles();

          renderHistory(
            next.trail,
            next.times || [],
            next.position
          );
        } else {
          if (historyRef) clearHistory();

          renderVehicles(
            next.vehicles,
            next.selectedId
          );
        }

        const points = next.trail.length
          ? next.trail
          : next.vehicles;

        const hasPoints = points.some(validPoint);

        empty.hidden = hasPoints;

        if (!hasPoints) {
          hasFit = false;
        } else if (refit || !hasFit || historyChanged) {
          fit();
        }
      },

      zoom(factor) {
        if (factor > 1) {
          leafletMap.zoomIn();
        } else if (factor < 1) {
          leafletMap.zoomOut();
        }
      },

      fit,

      reveal(point) {
        if (!validPoint(point)) return;

        leafletMap.panTo(
          latLng(point),
          { animate: false }
        );
      }
    };

    mode = 'real';

    // Detect unavailable map tiles.
    let loadedTiles = 0;
    let failedTiles = 0;

    tiles.on('loading', () => {
      loadedTiles = 0;
      failedTiles = 0;

      clearTimeout(tileTimer);

      tileTimer = setTimeout(() => {
        if (loadedTiles === 0) {
          fallback('Map tile loading timeout');
        }
      }, 12000);
    });

    tiles.on('tileload', () => {
      loadedTiles++;
    });

    tiles.on('tileerror', () => {
      failedTiles++;
    });

    tiles.on('load', () => {
      clearTimeout(tileTimer);

      if (loadedTiles === 0 && failedTiles > 0) {
        tileTimer = setTimeout(() => {
          fallback('Map tiles unavailable');
        }, 0);
      }
    });

    tiles.addTo(leafletMap);

    // Adapt to browser and dashboard size changes.
    resizeObserver = new ResizeObserver(() => {
      if (!leafletMap) return;

      leafletMap.invalidateSize({
        pan: false,
        debounceMoveend: true
      });

      if (!hasFit) fit();
    });

    resizeObserver.observe(host);

    onModeChange?.(mode);

    console.info('[FleetGuard] Real map initialized');

  } catch (error) {
    fallback(error.message);
  }

  return api;
}
