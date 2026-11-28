import { getLocation } from './state.js';

const MINUTE = 60_000;
const STRIKE_AGE = [
  { minutes: 5, color: '#fff27b' },
  { minutes: 15, color: '#ffb554' },
  { minutes: 30, color: '#ff7362' },
  { minutes: 60, color: '#c88dfc' },
];
const ESRI_TILES = 'https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}';

let tracker;

export function setLightningTrackerActive(active) {
  if (!active) {
    tracker?.deactivate();
    return;
  }
  const panel = document.querySelector('[data-section="radar-lightning"].tab-panel');
  if (!window.L) {
    panel.querySelector('#lt-summary').textContent = 'The map library could not be loaded.';
    return;
  }
  tracker ??= new LightningTracker(panel);
  tracker.activate();
}

function radarLayer(frame) {
  const [west, south, east, north] = frame.bounds;
  const layer = L.gridLayer({
    bounds: [[south, west], [north, east]], maxNativeZoom: frame.max_zoom,
    minNativeZoom: 0, noWrap: true, opacity: 0,
  });
  layer.createTile = ({ x, y, z }, done) => {
    const tile = document.createElement('canvas');
    const { x: width, y: height } = layer.getTileSize();
    tile.width = width;
    tile.height = height;
    const image = new Image();
    image.crossOrigin = 'anonymous';
    image.onload = () => {
      try {
        const ctx = tile.getContext('2d', { willReadFrequently: true });
        ctx.drawImage(image, 0, 0, width, height);
        const raster = ctx.getImageData(0, 0, width, height);
        const pixels = raster.data;
        for (let i = 0; i < pixels.length; i += 4) {
          const r = pixels[i], g = pixels[i + 1], b = pixels[i + 2];
          if (r === 0 && g === 0 && b === 0) pixels[i + 3] = 0;
          if (r === 255 && g === 255 && b === 255) {
            pixels.set([110, 129, 150, 85], i);
          }
        }
        ctx.putImageData(raster, 0, 0);
        done(null, tile);
      } catch (error) {
        done(error, tile);
      }
    };
    image.onerror = () => done(new Error('Yr tile unavailable'), tile);
    image.src = frame.url.replace('{z}', z).replace('{x}', x).replace('{y}', y);
    return tile;
  };
  return layer;
}

class LightningTracker {
  constructor(panel) {
    const element = id => panel.querySelector('#' + id);
    this.summary = element('lt-summary');
    this.radarStatus = element('lt-radar-status');
    this.timeline = element('lt-timeline');
    this.frameLabel = element('lt-frame-label');
    this.playButton = element('lt-play');
    this.liveButton = element('lt-live');
    this.radarToggle = element('lt-radar');
    this.strikesToggle = element('lt-strikes');
    this.frames = [];
    this.live = true;
    this.lastRequest = 0;
    const mapElement = element('lt-map');
    this.location = getLocation();
    this.map = L.map(mapElement, {
      center: [this.location.lat, this.location.lon], zoom: 6, minZoom: 3, maxZoom: 12,
      preferCanvas: true, scrollWheelZoom: true, touchZoom: true,
    });
    L.tileLayer(ESRI_TILES, {
      maxNativeZoom: 8, noWrap: true,
      attribution: 'Tiles &copy; Esri, HERE, Garmin, FAO, NOAA, USGS',
    }).addTo(this.map);
    this.markers = L.layerGroup().addTo(this.map);
    this.place = L.circleMarker([this.location.lat, this.location.lon], {
      radius: 6, color: '#d8f4fd', fillColor: '#38e1ff', fillOpacity: 1, weight: 2,
    }).addTo(this.map);
    this.map.on('moveend', () => {
      if (!this.popupOpen) this.drawStrikes();
    });
    this.map.on('popupopen', () => { this.popupOpen = true; });
    this.map.on('popupclose', () => { this.popupOpen = false; });
    new ResizeObserver(() => {
      if (this.active) this.map.invalidateSize();
    }).observe(mapElement);

    element('lt-center').addEventListener('click', () => this.updateLocation(true));
    this.radarToggle.addEventListener('change', () => this.render());
    this.strikesToggle.addEventListener('change', () => this.drawStrikes());
    this.timeline.addEventListener('input', () => {
      this.pause();
      this.live = false;
      this.drawFrame();
    });
    this.liveButton.addEventListener('click', () => {
      this.pause();
      this.live = true;
      this.render();
    });
    this.playButton.addEventListener('click', () => this.play());
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        this.pause();
        this.abortRefresh();
      } else if (this.active) {
        this.map.invalidateSize();
        this.refresh();
      }
    });
  }

  activate() {
    const alreadyActive = this.active;
    this.active = true;
    this.map.invalidateSize();
    if (alreadyActive) return;
    this.updateLocation();
    this.render();
    this.refresh();
    this.poll = setInterval(() => this.refresh(), MINUTE);
  }

  deactivate() {
    this.active = false;
    clearInterval(this.poll);
    this.abortRefresh();
    this.pendingTiles?.remove();
    this.pendingTiles = null;
    this.pause();
  }

  abortRefresh() {
    if (this.request) {
      this.lastRequest = 0;
      this.request.abort();
      this.request = null;
    }
  }

  updateLocation(recenter = false) {
    const loc = getLocation();
    const moved = loc.lat !== this.location.lat || loc.lon !== this.location.lon;
    this.location = loc;
    const position = [loc.lat, loc.lon];
    const label = document.createElement('span');
    label.textContent = loc.name;
    this.place.setLatLng(position).bindTooltip(label);
    if (recenter || moved) this.map.setView(position, 6);
  }

  async refresh() {
    if (!this.active || document.hidden || this.request || Date.now() - this.lastRequest < 15_000) return;
    this.lastRequest = Date.now();
    const request = new AbortController();
    this.request = request;
    await Promise.all([
      this.loadFeed('strikes', 'lightning', 'strikes', request.signal),
      this.loadFeed('radar', 'radar', 'frames', request.signal),
    ]);
    if (this.request === request) this.request = null;
  }

  async loadFeed(name, field, list, signal) {
    try {
      const response = await fetch('/api/lightning-tracker/' + name, { signal });
      if (!response.ok) throw new Error('Provider data unavailable');
      const data = await response.json();
      if (!Array.isArray(data[list])) throw new Error('Invalid provider payload');
      if (signal.aborted) return;
      this[field] = data;
      this[field + 'Failed'] = false;
    } catch {
      if (signal.aborted) return;
      this[field + 'Failed'] = true;
    }
    this.render();
  }

  formatTime(time) {
    return new Intl.DateTimeFormat(undefined, {
      timeZone: this.location.tz, hour: '2-digit', minute: '2-digit', month: 'short', day: 'numeric',
    }).format(time);
  }

  render() {
    const previous = this.frames[Number(this.timeline.value)]?.time;
    this.frames = this.radarToggle.checked ? this.radar?.frames ?? [] : [];
    if (!this.frames.length && this.lightning) {
      const step = 5 * MINUTE;
      const end = Math.floor(this.lightning.as_of / step) * step;
      const start = this.lightning.as_of - this.lightning.window_minutes * MINUTE;
      const frames = [];
      for (let time = end; time >= start; time -= step) frames.push({ time });
      this.frames = frames.reverse();
    }
    this.timeline.disabled = this.playButton.disabled = this.liveButton.disabled = !this.frames.length;
    this.timeline.max = Math.max(0, this.frames.length - 1);
    const observed = this.frames.findLastIndex(frame => frame.kind !== 'forecast');
    const restored = this.frames.findIndex(frame => frame.time >= previous);
    this.timeline.value = this.live ? Math.max(0, observed) : restored < 0 ? this.timeline.max : restored;
    this.drawFrame();
  }

  play() {
    if (this.playback) {
      this.pause();
      return;
    }
    if (this.frames.length < 2) return;
    this.live = false;
    if (Number(this.timeline.value) >= this.frames.length - 1) this.timeline.value = 0;
    this.drawFrame();
    this.playButton.textContent = 'Pause';
    this.playback = setInterval(() => {
      if (Number(this.timeline.value) >= this.frames.length - 1) {
        this.pause();
        return;
      }
      this.timeline.value = Number(this.timeline.value) + 1;
      this.drawFrame();
    }, 900);
  }

  pause() {
    clearInterval(this.playback);
    this.playback = null;
    this.playButton.textContent = 'Play';
  }

  drawFrame() {
    const frame = this.frames[Number(this.timeline.value)];
    const kind = frame?.kind === 'forecast' ? 'Forecast' : 'Observed';
    this.frameLabel.textContent = frame ? kind + ' · ' + this.formatTime(frame.time) : 'Waiting for data';
    this.timeline.setAttribute('aria-valuetext', this.frameLabel.textContent);
    this.liveButton.setAttribute('aria-pressed', String(this.live));
    this.drawStrikes();
    this.drawRadar(frame);
  }

  drawStrikes() {
    this.markers.clearLayers();
    if (!this.strikesToggle.checked) {
      this.summary.textContent = 'Lightning layer hidden.';
      return;
    }
    const snapshot = this.lightning;
    if (!snapshot) {
      this.summary.textContent = this.lightningFailed ? 'FMI lightning data unavailable.' : 'Loading FMI lightning observations…';
      return;
    }
    const { lat, lon, name } = this.location;
    const [west, south, east, north] = snapshot.bounds;
    const inArea = lat >= south && lat <= north && lon >= west && lon <= east;
    const frame = this.frames[Number(this.timeline.value)];
    const cursor = this.live ? snapshot.as_of : Math.min(frame?.time ?? snapshot.as_of, snapshot.as_of);
    const windowStart = snapshot.as_of - snapshot.window_minutes * MINUTE;
    if (cursor < windowStart) {
      this.summary.textContent = 'This time is outside the available FMI lightning history.';
      return;
    }
    const from = Math.max(windowStart, cursor - 60 * MINUTE);
    const visible = this.map.getBounds().pad(0.1);
    const coveredView = visible.overlaps(L.latLngBounds([south, west], [north, east]));
    let shown = 0;
    let nearest = Infinity;
    // The feed is chronological. Draw the newest marker on top.
    for (const strike of snapshot.strikes) {
      const age = (cursor - strike.time) / MINUTE;
      if (age < 0 || age >= 60 || strike.time < from) continue;
      const position = [strike.lat, strike.lon];
      const distance = this.map.distance([lat, lon], position) / 1000;
      nearest = Math.min(nearest, distance);
      if (!visible.contains(position)) continue;
      shown++;
      const color = STRIKE_AGE.find(band => age < band.minutes).color;
      const marker = L.circleMarker(position, {
        radius: age < 5 ? 5 : 3.5, color: '#172130', fillColor: color, fillOpacity: 0.94, weight: 1,
      });
      const details = document.createElement('div');
      const type = strike.cloud === true ? 'In-cloud lightning' : strike.cloud === false ? 'Cloud-to-ground strike' : 'Lightning detection';
      details.textContent = [type, this.formatTime(strike.time), Math.round(distance) + ' km from ' + name].join(' · ');
      if (Number.isFinite(strike.ka)) details.textContent += ' · ' + strike.ka + ' kA';
      marker.bindPopup(details).addTo(this.markers);
    }
    const old = snapshot.stale || this.lightningFailed || Date.now() - snapshot.as_of > 3 * MINUTE;
    const count = shown === 1 ? '1 strike in view' : shown + ' strikes in view';
    const fields = [
      !coveredView ? 'Map view outside the Nordic data area' : shown ? count : 'No strikes recorded in view',
      this.formatTime(from) + ' → ' + this.formatTime(cursor),
      inArea && Number.isFinite(nearest) ? 'Nearest ' + Math.round(nearest) + ' km from ' + name : '',
      inArea ? '' : name + ' is outside the Nordic data area',
      (old ? 'Older FMI data' : 'FMI checked') + ' ' + this.formatTime(snapshot.as_of),
      snapshot.truncated ? 'Latest detections only' : '',
    ];
    const summary = fields.filter(Boolean).join(' · ');
    if (this.summary.textContent !== summary) this.summary.textContent = summary;
  }

  drawRadar(frame) {
    if (!this.radarToggle.checked || !frame?.url) {
      this.pendingTiles?.remove();
      this.radarTiles?.remove();
      this.pendingTiles = this.radarTiles = null;
      this.radarStatus.textContent = !this.radarToggle.checked ? 'Radar hidden.'
        : this.radarFailed ? 'Yr radar data unavailable.' : 'Loading Yr radar…';
      return;
    }
    const feeds = this.radar?.stale || this.radarFailed ? ' · Older Yr frames'
      : this.radar?.missing?.length ? ' · Unavailable: ' + this.radar.missing.join(', ') : '';
    if (this.pendingTiles?.frame.url === frame.url) return;
    this.pendingTiles?.remove();
    this.pendingTiles = null;
    if (this.radarTiles?.frame.url === frame.url) {
      this.radarStatus.textContent = 'Yr / MET Norway' + feeds;
      return;
    }
    const tiles = radarLayer(frame);
    tiles.frame = frame;
    this.pendingTiles = tiles;
    this.radarStatus.textContent = 'Loading Yr radar frame…';
    let failed = false;
    tiles.on('tileerror', () => {
      failed = true;
      if (tiles === this.radarTiles) this.radarStatus.textContent = 'Some Yr radar tiles are unavailable.';
    });
    tiles.once('load', () => {
      if (this.pendingTiles !== tiles) return;
      this.pendingTiles = null;
      if (failed) {
        tiles.remove();
        this.radarStatus.textContent = this.radarTiles
          ? 'Yr frame unavailable · Map shows ' + this.formatTime(this.radarTiles.frame.time)
          : 'Yr radar tiles unavailable.';
        return;
      }
      this.radarTiles?.remove();
      this.radarTiles = tiles;
      tiles.setOpacity(0.85);
      this.radarStatus.textContent = 'Yr / MET Norway' + feeds;
    });
    tiles.addTo(this.map);
    if (!tiles.isLoading() && this.pendingTiles === tiles) {
      this.radarStatus.textContent = 'Yr radar is outside the visible map area.';
    }
  }
}
