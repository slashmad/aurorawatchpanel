import { expect, test } from '@playwright/test';

const localOrigin = `http://127.0.0.1:${process.env.PLAYWRIGHT_PORT ?? '18081'}`;
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==', 'base64');

const iso = (ms) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
const now = Date.now();
const day = 86400000;

function latest({ ageMinutes = 23 } = {}) {
  const ts = now - ageMinutes * 60000;
  return {
    frame: {
      id: 25, timestamp: iso(ts), age_minutes: ageMinutes,
      overlay_url: '/data/images/coronal-holes/211/test_ch.jpg', source_url: null, quality: 'ok',
      region_count: 2, total_area_pct: 3.5, cm_area_pct: 3.6, carrington_rotation: 2318,
      l0_deg: 249.6, b0_deg: 1.3, hmi_timestamp: iso(ts - 3600000),
    },
    regions: [
      { label: 1, track_id: 7, swpc_number: 14, swpc_source: 'auto', area_pct: 1.6, area_1e9_km2: 50.1,
        lat_deg: -2.9, lon_deg: 51.6, x_norm: 0.8, y_norm: 0.52, polarity: '+', b_mean_g: 2.26,
        cm_passage: iso(now - 3.5 * day), hss_start: iso(now - 1.5 * day), hss_end: iso(now + 0.5 * day), geoeffective: true },
      { label: 2, track_id: 10, swpc_number: null, swpc_source: null, area_pct: 1.1, area_1e9_km2: 33.8,
        lat_deg: -22.4, lon_deg: -51.2, x_norm: 0.2, y_norm: 0.6, polarity: '-', b_mean_g: -5.47,
        cm_passage: iso(now + 3.9 * day), hss_start: iso(now + 5.9 * day), hss_end: iso(now + 7.9 * day), geoeffective: true },
      // A second fragment of track 10 must merge into the same entry.
      { label: 3, track_id: 10, swpc_number: null, swpc_source: null, area_pct: 0.4, area_1e9_km2: 11.8,
        lat_deg: -6.0, lon_deg: -44.0, x_norm: 0.25, y_norm: 0.5, polarity: '-', b_mean_g: -1.3,
        cm_passage: iso(now + 3.9 * day), hss_start: iso(now + 5.9 * day), hss_end: iso(now + 7.9 * day), geoeffective: true },
      { label: 4, track_id: 11, swpc_number: null, swpc_source: null, area_pct: 0.3, area_1e9_km2: 8.9,
        lat_deg: -64.7, lon_deg: 25.0, x_norm: 0.55, y_norm: 0.9, polarity: '+', b_mean_g: 5.1,
        cm_passage: iso(now - 2 * day), hss_start: iso(now), hss_end: iso(now + 2 * day), geoeffective: false },
    ],
    prev: iso(ts - 600000), next: null,
    swpc_map: { timestamp: iso(now - day), url: '/data/images/Synoptic/test.jpg', format: 'filled' },
  };
}

function grouped() {
  const cm = iso(now);
  return {
    month: new Date(now).toISOString().slice(0, 7), observed_until: iso(now), hss_delay_days: [2, 4],
    observed: [{ track_id: 7, swpc_number: 14, swpc_source: 'auto', polarity: '+', b_mean_g: 1.8, lat_deg: -2.9,
      max_area_pct: 2.6, cm_passage: cm, hss_start: cm, hss_end: cm,  // same day, so the test never depends on month ends
      geoeffective: true, overlay_url: null }],
    predictions: [],
  };
}

async function openDashboard(page, routes) {
  await page.addInitScript(() => {
    window.Highcharts = { setOptions() {}, chart() { return { destroy() {}, series: [] }; }, charts: [] };
    window.flatpickr = () => {};
  });
  const requests = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.origin === localOrigin) requests.push(url.pathname + url.search);
  });
  await page.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname.startsWith('/data/images/coronal-holes/')) return route.fulfill({ body: PNG, contentType: 'image/png' });
    if (routes[url.pathname]) return route.fulfill({ json: routes[url.pathname](url) });
    const asset = url.origin === localOrigin && (url.pathname === '/' || /^\/(static|svg|data)\//.test(url.pathname)) && !url.pathname.startsWith('/static/vendor/');
    if (request.resourceType() === 'document' || asset) return route.continue();
    if (url.origin === localOrigin) return route.fulfill({ json: {} });
    return route.abort();
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/?browser_test=1', { waitUntil: 'domcontentloaded' });
  return requests;
}

test('coronal hole card shows the latest 211 analysis with SWPC number, polarity and HSS window', async ({ page }) => {
  const requests = await openDashboard(page, { '/api/coronal_holes/latest': () => latest() });
  const card = page.locator('#coronal-hole-card');
  await expect(card.locator('.ch-region')).toHaveCount(3);
  await expect(card.locator('.ch-region').first()).toContainText('CH 14');
  await expect(card.locator('.ch-region').first().locator('.ch-pol')).toHaveText('+2.3 G');
  // Two fragments of track 10: one entry, summed area, area-weighted field, one sign.
  const merged = card.locator('.ch-region[data-track="10"]');
  await expect(merged).toHaveCount(1);
  await expect(merged).toContainText('(2 parts)');
  await expect(merged).toContainText('1.5 %');
  await expect(merged.locator('.ch-pol')).toHaveText('−4.4 G');
  await expect(card.locator('.ch-region[data-track="11"] .ch-flag')).toHaveText('polar');
  await expect(card.locator('.ch-region').first().locator('.ch-item')).toHaveCount(3);
  await expect(card.locator('.ch-region').first()).toContainText('HSS');
  // Every detected part is marked on the image, so both parts of track 10 carry its name.
  await expect(card.locator('.ch-marker')).toHaveCount(4);
  await expect(card.locator('.ch-meta')).toContainText('23 min old');
  await expect(card.locator('.ch-meta')).not.toHaveClass(/is-stale/);
  await expect(card.locator('.ch-foot a')).toHaveAttribute('href', '/data/images/Synoptic/test.jpg');
  await card.locator('#ch-prev').click();
  await expect.poll(() => requests.some(r => r.startsWith('/api/coronal_holes/latest?at='))).toBe(true);
});

test('a long coronal hole in several parts shows one entry with its passage span', async ({ page }) => {
  // CH 15 on 5 Dec 2026: SWPC draws one hole; we detect three parts that cross the
  // central meridian days apart. All carry the SWPC number after a filled map.
  const data = latest();
  const part = (label, trackId, lonDeg, cmDays, area) => ({
    label, track_id: trackId, swpc_number: 15, swpc_source: 'auto', area_pct: area, area_1e9_km2: area * 30,
    lat_deg: -20, lon_deg: lonDeg, x_norm: 0.5 + lonDeg / 200, y_norm: 0.6, polarity: '-', b_mean_g: -5,
    cm_passage: iso(now + 0.3 * day), part_cm_passage: iso(now + cmDays * day),
    hss_start: iso(now + 2.3 * day), hss_end: iso(now + 4.3 * day), geoeffective: true,
  });
  data.regions = [part(1, 33, -4, 0.3, 2.8), part(2, 33, 57, -4.3, 1.4), part(3, 33, 30, -2.2, 0.8)];
  await openDashboard(page, { '/api/coronal_holes/latest': () => data });
  const card = page.locator('#coronal-hole-card');
  await expect(card.locator('.ch-region')).toHaveCount(1);
  const row = card.locator('.ch-region');
  await expect(row).toContainText('CH 15');
  await expect(row).toContainText('(3 parts)');
  await expect(row).toContainText('5.0 %');
  const fmt = (ms) => new Date(ms).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' });
  await expect(row.locator('.ch-item').nth(1)).toHaveText(`CM passage ${fmt(now - 4.3 * day)}–${fmt(now + 0.3 * day)} (now)`);
  await expect(row.locator('.ch-item').nth(2)).toHaveText(`HSS ${fmt(now - 2.3 * day)}–${fmt(now + 4.3 * day)} (now)`);
  await expect(card.locator('.ch-marker')).toHaveText(['CH 15', 'CH 15', 'CH 15']);
});

test('a hole the latest frame missed stays listed with when it was last seen', async ({ page }) => {
  // CH 16 on 12 Dec 2026 fell just below the threshold at 11:48 while still on the disk.
  const data = latest();
  const lastSeen = iso(now - 50 * 60000);
  data.regions.push({ label: 4, track_id: 51, swpc_number: 16, swpc_source: 'auto', area_pct: 0.4, area_1e9_km2: 11,
    lat_deg: 15.6, lon_deg: 46.3, x_norm: 0.78, y_norm: 0.39, polarity: '+', b_mean_g: 3.1,
    cm_passage: iso(now - 3.5 * day), hss_start: iso(now - 1.5 * day), hss_end: iso(now + 0.5 * day),
    geoeffective: true, held: true, last_seen: lastSeen });
  await openDashboard(page, { '/api/coronal_holes/latest': () => data });
  const card = page.locator('#coronal-hole-card');
  const row = card.locator('.ch-region.is-held');
  await expect(row).toHaveCount(1);
  await expect(row).toContainText('CH 16');
  await expect(row.locator('.ch-held')).toContainText('last seen');
  await expect(card.locator('.ch-region:not(.is-held)')).toHaveCount(3);
  await expect(card.locator('.ch-marker.is-held')).toHaveText('CH 16');
});

test('coronal hole card flags an analysis that stopped updating', async ({ page }) => {
  await openDashboard(page, { '/api/coronal_holes/latest': () => latest({ ageMinutes: 300 }) });
  const meta = page.locator('#coronal-hole-card .ch-meta');
  await expect(meta).toHaveClass(/is-stale/);
  await expect(meta).toContainText('not updating');
});

test('coronal hole card survives an empty analysis', async ({ page }) => {
  await openDashboard(page, { '/api/coronal_holes/latest': () => ({ frame: null, regions: [], prev: null, next: null, swpc_map: null }) });
  await expect(page.locator('#coronal-hole-card .ch-empty')).toContainText('No AIA 211 coronal hole analysis yet');
});

test('coronal hole calendar marks passages and expected high-speed streams', async ({ page }) => {
  const requests = await openDashboard(page, {
    '/api/coronal_holes/latest': () => latest(),
    '/api/coronal_holes/grouped': () => grouped(),
  });
  await page.locator('#btn-open-ch-calendar').click();
  const overlay = page.locator('#chcal-overlay');
  await expect(overlay).toHaveAttribute('data-open', '1');
  await expect.poll(() => requests.some(r => r.startsWith('/api/coronal_holes/grouped?month='))).toBe(true);
  await expect(overlay.locator('.chcal-cell.is-today .chcal-tag')).toContainText('CH 14');
  await expect(overlay.locator('.chcal-details')).toContainText('SWPC CH 14');
  await expect(overlay.locator('.chcal-hss').first()).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(overlay).toHaveAttribute('data-open', '0');
});
