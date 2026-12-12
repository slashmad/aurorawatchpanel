// /app/static/js/coronal_hole.js
// "Current Coronal Hole" card: SDO/AIA 211 analysis with HMI polarity and SWPC numbers.

const REFRESH_MS = 5 * 60 * 1000;
const STALE_MINUTES = 60;
const state = { at: null, frame: null, timer: null, playTimer: null, requestId: 0 };

const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function fmtUtc(iso, withDate = true) {
  if (!iso) return '–';
  const d = new Date(iso);
  if (isNaN(d)) return '–';
  const date = d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' });
  const time = d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: 'UTC' });
  return withDate ? `${date} ${time} UTC` : `${time} UTC`;
}

function fmtDay(iso) {
  const d = new Date(iso);
  return isNaN(d) ? '–' : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' });
}

function relDays(iso, now = Date.now()) {
  const d = (new Date(iso).getTime() - now) / 86400000;
  if (!isFinite(d)) return '';
  if (Math.abs(d) < 0.5) return 'now';
  const n = Math.round(Math.abs(d));
  return d > 0 ? `in ${n} d` : `${n} d ago`;
}

function fmtAge(minutes) {
  if (minutes == null) return '';
  if (minutes < 90) return `${Math.round(minutes)} min old`;
  if (minutes < 48 * 60) return `${Math.round(minutes / 60)} h old`;
  return `${Math.round(minutes / 1440)} d old`;
}

function position(r) {
  if (r.lat_deg == null || r.lon_deg == null) return '';
  const ns = r.lat_deg >= 0 ? 'N' : 'S';
  const ew = r.lon_deg >= 0 ? 'W' : 'E';
  return `${ns}${String(Math.round(Math.abs(r.lat_deg))).padStart(2, '0')}${ew}${String(Math.round(Math.abs(r.lon_deg))).padStart(2, '0')}`;
}

function holeName(r) {
  if (r.swpc_number != null) return `CH ${r.swpc_number}`;
  if (r.track_id != null) return `#${r.track_id}`;
  return `Hole ${r.label}`;
}

function fmtGauss(b) {
  // One sign only, with a real minus: "+1.5 G", "−4.7 G".
  const v = b.toFixed(1);
  return `${b > 0 ? '+' : b < 0 ? '−' : ''}${v.replace('-', '')} G`;
}

function polarityChip(r) {
  const pol = r.polarity === '+' || r.polarity === '-' ? r.polarity : null;
  if (!pol) {
    return '<span class="ch-pol ch-pol-mixed" title="No dominant polarity in the HMI magnetogram">mixed</span>';
  }
  const label = pol === '+' ? 'positive' : 'negative';
  const text = r.b_mean_g != null ? fmtGauss(r.b_mean_g) : (pol === '+' ? '+' : '−');
  return `<span class="ch-pol ch-pol-${pol === '+' ? 'pos' : 'neg'}" title="Mean radial field from SDO/HMI (${label} polarity)">${esc(text)}</span>`;
}

function latitudeFlag(r) {
  const lat = Math.abs(r.lat_deg ?? 0);
  if (lat >= 60) {
    return '<span class="ch-flag" title="Polar coronal hole: far from the solar equator, so its stream usually passes above or below Earth">polar</span>';
  }
  if (!r.geoeffective) {
    return '<span class="ch-flag" title="High latitude (far from the solar equator): a stream from here usually misses Earth">high lat</span>';
  }
  return '';
}

const DAY_MS = 86400000;
const HSS_DAYS = [2, 4];

// Fragments of one hole share a track (or at least its SWPC number); show them as one entry.
function groupByTrack(regions) {
  const groups = new Map();
  for (const r of regions) {
    const key = r.swpc_number != null ? `s${r.swpc_number}` : r.track_id != null ? `t${r.track_id}` : `l${r.label}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(r);
  }
  return [...groups.values()].map(parts => {
    if (parts.length === 1) return parts[0];
    const main = parts.reduce((a, b) => ((b.area_pct ?? 0) > (a.area_pct ?? 0) ? b : a));
    const area = parts.reduce((s, p) => s + (p.area_pct ?? 0), 0);
    const w = (key) => {
      const with_ = parts.filter(p => p[key] != null && p.area_pct);
      const ws = with_.reduce((s, p) => s + p.area_pct, 0);
      return ws ? with_.reduce((s, p) => s + p[key] * p.area_pct, 0) / ws : main[key];
    };
    const b = w('b_mean_g');
    const signed = parts.filter(p => p.polarity === '+' || p.polarity === '-');
    const pos = signed.filter(p => p.polarity === '+').reduce((s, p) => s + p.area_pct, 0);
    const neg = signed.filter(p => p.polarity === '-').reduce((s, p) => s + p.area_pct, 0);
    // A long hole crosses the central meridian over several days: show the span of its parts.
    const cms = parts.map(p => Date.parse(p.part_cm_passage ?? p.cm_passage)).filter(Number.isFinite);
    const span = cms.length ? { from: Math.min(...cms), to: Math.max(...cms) } : null;
    const range = span && span.to - span.from > DAY_MS / 2 ? {
      cm_from: new Date(span.from).toISOString(),
      cm_to: new Date(span.to).toISOString(),
      hss_start: new Date(span.from + HSS_DAYS[0] * DAY_MS).toISOString(),
      hss_end: new Date(span.to + HSS_DAYS[1] * DAY_MS).toISOString(),
    } : {};
    return {
      ...main,
      ...range,
      fragments: parts.length,
      area_pct: area,
      area_1e9_km2: Math.round(parts.reduce((s, p) => s + (p.area_1e9_km2 ?? 0), 0) * 10) / 10,
      lat_deg: w('lat_deg'),
      lon_deg: w('lon_deg'),
      b_mean_g: b,
      polarity: pos === neg ? main.polarity : (pos > neg ? '+' : '-'),
      geoeffective: Math.abs(w('lat_deg') ?? 0) <= 35,
    };
  }).sort((a, b) => (b.area_pct ?? 0) - (a.area_pct ?? 0));
}

// "now" while `now` lies inside the span, otherwise the distance to its nearer end.
function relSpan(from, to, now) {
  const a = Date.parse(from);
  const b = Date.parse(to);
  if (now >= a && now <= b) return 'now';
  return relDays(now < a ? from : to, now);
}

function regionRow(r, now) {
  const swpc = r.swpc_number != null
    ? `<span class="ch-src" title="SWPC number, ${r.swpc_source === 'manual' ? 'entered manually' : 'read from the synoptic map'}">SWPC${r.swpc_source === 'manual' ? '·m' : ''}</span>`
    : '';
  const parts = r.fragments > 1 ? ` <span class="ch-rel" title="Detected as ${r.fragments} separate dark areas">(${r.fragments} parts)</span>` : '';
  const items = [
    `${esc(r.area_pct != null ? r.area_pct.toFixed(1) : '–')} % · ${esc(r.area_1e9_km2 ?? '–')}×10⁹ km² · ${esc(position(r))}`,
    r.cm_from
      ? `CM passage ${esc(fmtDay(r.cm_from))}–${esc(fmtDay(r.cm_to))} <span class="ch-rel">(${esc(relSpan(r.cm_from, r.cm_to, now))})</span>`
      : `CM passage ${esc(fmtUtc(r.cm_passage))} <span class="ch-rel">(${esc(relDays(r.cm_passage, now))})</span>`,
  ];
  if (r.hss_start) {
    const rel = r.cm_from ? relSpan(r.hss_start, r.hss_end, now) : relDays(r.hss_start, now);
    items.push(`HSS ${esc(fmtDay(r.hss_start))}–${esc(fmtDay(r.hss_end))} <span class="ch-rel">(${esc(rel)})</span>`);
  }
  const held = r.held
    ? ` <span class="ch-flag ch-held" title="Below the detection threshold in the latest images; kept from its last detection while it is on the visible disk">last seen ${esc(fmtUtc(r.last_seen))}</span>`
    : '';
  return `
    <li class="ch-region${r.held ? ' is-held' : ''}" data-track="${esc(r.track_id ?? '')}">
      <div class="ch-region-head">
        <b>${esc(holeName(r))}</b>${parts} ${swpc} ${polarityChip(r)} ${latitudeFlag(r)}${held}
      </div>
      <div class="ch-region-body">${items.map(i => `<span class="ch-item">${i}</span>`).join('')}</div>
    </li>`;
}

function markers(holes) {
  return holes.filter(r => r.x_norm != null && r.y_norm != null).map(r => {
    const pol = r.polarity === '+' ? 'pos' : r.polarity === '-' ? 'neg' : 'mixed';
    return `<span class="ch-marker ch-marker-${pol}${r.held ? ' is-held' : ''}" style="left:${(r.x_norm * 100).toFixed(2)}%;top:${(r.y_norm * 100).toFixed(2)}%">${esc(holeName(r))}</span>`;
  }).join('');
}

function render(data) {
  const content = document.getElementById('coronal-hole-content');
  if (!content) return;
  const f = data.frame;
  if (!f) {
    content.innerHTML = '<div class="ch-empty">No AIA 211 coronal hole analysis yet.</div>';
    return;
  }
  const now = Date.now();
  const stale = f.age_minutes != null && f.age_minutes > STALE_MINUTES && !state.at;
  const regions = groupByTrack(data.regions || []);
  const qualityNote = f.quality === 'dark'
    ? '<div class="ch-warn">This frame is unusable (dark or missing data, e.g. an SDO eclipse); no holes were measured.</div>'
    : f.quality === 'suspect' ? '<div class="ch-warn">Unusually large dark area; check the image.</div>' : '';
  const swpc = data.swpc_map
    ? `<a href="${esc(data.swpc_map.url)}" target="_blank" rel="noopener">SWPC synoptic map</a> (${esc(fmtUtc(data.swpc_map.timestamp))}${data.swpc_map.format === 'handdrawn' ? ', hand-drawn' : ''})`
    : '';
  content.innerHTML = `
    <div class="ch-image-box">
      <img id="ch-img" src="${esc(f.overlay_url || '')}" alt="SDO/AIA 211 with detected coronal holes" loading="lazy">
      ${markers(data.regions || [])}
    </div>
    <div class="ch-meta ${stale ? 'is-stale' : ''}">
      SDO/AIA 211 · <span id="ch-img-info">${esc(fmtUtc(f.timestamp))}</span>
      ${f.age_minutes != null ? `· <span class="ch-age">${esc(fmtAge(f.age_minutes))}</span>` : ''}
      ${stale ? '· <b>not updating</b>' : ''}
    </div>
    ${qualityNote}
    <div class="ch-summary" id="ch-img-area">
      Coronal holes cover <b>${esc(f.total_area_pct != null ? f.total_area_pct.toFixed(1) : '–')} %</b> of the visible hemisphere ·
      Earth-facing strip <b>${esc(f.cm_area_pct != null ? f.cm_area_pct.toFixed(1) : '–')} %</b> ·
      Carrington ${esc(f.carrington_rotation ?? '–')}
    </div>
    ${regions.length ? `<ul class="ch-regions">${regions.map(r => regionRow(r, now)).join('')}</ul>` : '<div class="ch-empty">Quiet period: no coronal hole detected.</div>'}
    <div class="ch-foot">
      Polarity and field: SDO/HMI${f.hmi_timestamp ? ` ${esc(fmtUtc(f.hmi_timestamp, false))}` : ' (not available)'}.
      HSS = high-speed stream, usually 2–4 days after central-meridian passage (estimate).
      ${swpc ? `<br>${swpc}` : ''}
    </div>`;
}

function renderControls(data) {
  const controls = document.getElementById('coronal-hole-controls');
  if (!controls) return;
  const f = data.frame;
  const day = (f?.timestamp || new Date().toISOString()).slice(0, 10);
  controls.innerHTML = `
    <div class="solar-timelapse-select-row ch-controls-row">
      <button id="ch-prev" class="astro-btn" ${data.prev ? '' : 'disabled'} title="Previous analysed frame"><i class="fa fa-chevron-left"></i> Prev</button>
      <button id="ch-today" class="astro-btn" ${state.at ? '' : 'disabled'}>Latest</button>
      <button id="ch-next" class="astro-btn" ${data.next ? '' : 'disabled'} title="Next analysed frame">Next <i class="fa fa-chevron-right"></i></button>
      <input type="date" id="ch-date-picker" class="sunspot-date" value="${esc(day)}" max="${new Date().toISOString().slice(0, 10)}" aria-label="Coronal hole date (UTC)">
      <button id="ch-play-day" class="astro-btn" title="Play all analysed frames of this UTC day"><i class="fa fa-play"></i> Play</button>
    </div>`;
  controls.querySelector('#ch-prev').onclick = () => data.prev && updateCoronalHoleCard(data.prev);
  controls.querySelector('#ch-next').onclick = () => data.next && updateCoronalHoleCard(data.next);
  controls.querySelector('#ch-today').onclick = () => updateCoronalHoleCard();
  controls.querySelector('#ch-date-picker').onchange = (e) => {
    if (e.target.value) updateCoronalHoleCard(`${e.target.value}T23:59:59Z`);
  };
  controls.querySelector('#ch-play-day').onclick = () => playCoronalHoleDay(controls.querySelector('#ch-date-picker').value);
}

function cardIsActive() {
  const card = document.getElementById('coronal-hole-card');
  return !!card && !card.classList.contains('is-collapsed') && card.offsetParent !== null && !document.hidden;
}

function scheduleRefresh() {
  if (state.timer) return;
  state.timer = setInterval(() => {
    if (!state.at && !state.playTimer && cardIsActive()) updateCoronalHoleCard();
  }, REFRESH_MS);
}

// `at` (ISO) shows the newest frame at or before that time; no argument means live.
export async function updateCoronalHoleCard(at = null) {
  const content = document.getElementById('coronal-hole-content');
  const controls = document.getElementById('coronal-hole-controls');
  if (!content || !controls) return;
  stopPlay();
  // Legacy callers passed a plain date; treat it as the end of that UTC day.
  if (at && /^\d{4}-\d{2}-\d{2}$/.test(at)) at = `${at}T23:59:59Z`;
  state.at = at;
  const requestId = ++state.requestId;
  if (!state.frame) content.innerHTML = '<div class="ch-loading">Loading…</div>';
  const url = at ? `/api/coronal_holes/latest?at=${encodeURIComponent(at)}` : '/api/coronal_holes/latest';
  const res = await fetch(url);
  if (!res.ok) throw new Error(`coronal holes HTTP ${res.status}`);
  const data = await res.json();
  if (requestId !== state.requestId) return;
  state.frame = data.frame;
  render(data);
  renderControls(data);
  scheduleRefresh();
}

function stopPlay() {
  if (state.playTimer) clearInterval(state.playTimer);
  state.playTimer = null;
}

async function playCoronalHoleDay(day) {
  if (!day) return;
  stopPlay();
  const res = await fetch(`/api/coronal_holes?from=${day}&to=${day}&limit=300`);
  if (!res.ok) return;
  const frames = (await res.json()).filter(f => f.processed_filename).reverse();
  if (!frames.length) return;
  const img = document.getElementById('ch-img');
  const info = document.getElementById('ch-img-info');
  document.querySelectorAll('#coronal-hole-card .ch-marker').forEach(m => { m.hidden = true; });
  let i = 0;
  const show = () => {
    const f = frames[i];
    if (img) img.src = `/data/images/coronal-holes/${f.processed_filename}`;
    if (info) info.textContent = fmtUtc(f.timestamp);
  };
  show();
  state.playTimer = setInterval(() => {
    i += 1;
    if (i >= frames.length) {
      stopPlay();
      updateCoronalHoleCard(frames[frames.length - 1].timestamp);
      return;
    }
    show();
  }, 350);
}
