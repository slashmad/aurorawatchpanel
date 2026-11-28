import { expect, test } from '@playwright/test';

const origin = 'http://127.0.0.1:' + (process.env.PLAYWRIGHT_PORT ?? '18081');
const now = Date.parse('2026-11-27T22:15:00Z');
const BOUNDS = [-7.981, 53.152, 40.611, 74];

// A network-independent Leaflet double for the tab's data and lifecycle tests.
function stubMaps() {
  const layer = () => ({
    addTo() { return this; },
    setLatLng() { return this; },
    bindTooltip() { return this; },
    bindPopup() { return this; },
    clearLayers() {},
    remove() {},
  });
  const bounds = { pad() { return this; }, overlaps() { return true; }, contains() { return true; } };
  window.L = {
    map(container, options) {
      if (container.id === 'lt-map') window.lightningZoomOptions = {
        scrollWheelZoom: options.scrollWheelZoom, touchZoom: options.touchZoom,
      };
      return {
        getBounds: () => bounds, distance: () => 12000, invalidateSize() {}, on() {}, setView() {},
      };
    },
    tileLayer: layer,
    layerGroup: layer,
    circleMarker: layer,
    latLngBounds: () => bounds,
  };
  window.Highcharts = { setOptions() {}, chart() { return { destroy() {}, series: [] }; }, charts: [] };
  window.flatpickr = () => {};
}

test('Lightning Tracker loads on demand, animates the timeline and retains sightings after an outage', async ({ page }) => {
  await page.setViewportSize({ width: 412, height: 900 });
  await page.clock.install({ time: now });
  await page.addInitScript(stubMaps);
  const requests = [];
  let offline = false;
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname === '/' || url.pathname.startsWith('/static/')) return route.continue();
    if (!url.pathname.startsWith('/api/lightning-tracker/')) return route.fulfill({ json: {} });
    requests.push(url.pathname);
    if (offline) return route.fulfill({ status: 503, json: {} });
    if (url.pathname.endsWith('/radar')) return route.fulfill({ json: {
      frames: [
        { time: now - 5 * 60000, kind: 'observation' },
        { time: now, kind: 'forecast' },
      ], stale: false, missing: [],
    } });
    return route.fulfill({ json: {
      as_of: now, bounds: BOUNDS, window_minutes: 90, stale: false, truncated: false,
      strikes: [{ lat: 64, lon: 21, time: now - 60_000, ka: -11, cloud: false }],
    } });
  });

  await page.goto('/');
  expect(requests).toEqual([]);
  const button = page.getByRole('button', { name: 'Lightning Tracker' });
  await button.click();
  const summary = page.locator('#lt-summary');
  await expect(summary).toContainText('1 strike in view');
  await expect(summary).toContainText('Nearest 12 km from Sävar');
  expect(await page.evaluate(() => window.lightningZoomOptions)).toEqual({
    scrollWheelZoom: true, touchZoom: true,
  });
  await page.locator('.lt-menu > summary').click();
  await expect(page.locator('#lt-frame-label')).toContainText('Observed');
  await expect(page.locator('#lt-timeline')).toHaveValue('0');
  await page.locator('#lt-timeline').fill('1');
  await expect(page.locator('#lt-frame-label')).toContainText('Forecast');
  await page.getByRole('button', { name: 'Latest', exact: true }).click();
  await expect(page.locator('#lt-timeline')).toHaveValue('0');
  await page.getByRole('button', { name: 'Play', exact: true }).click();
  await page.clock.fastForward(1000);
  await expect(page.locator('#lt-frame-label')).toContainText('Forecast');

  offline = true;
  await page.clock.fastForward(60_000);
  await expect(summary).toContainText('Older FMI data');
  await expect(summary).toContainText('1 strike in view');
  await page.getByRole('button', { name: 'Location & overview' }).click();
  const count = requests.length;
  await page.clock.fastForward(120_000);
  expect(requests).toHaveLength(count);
});

test('Lightning Tracker fills the viewport with its map controls open or closed', async ({ page }) => {
  await page.addInitScript(stubMaps);
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname === '/' || url.pathname.startsWith('/static/')) return route.continue();
    if (url.pathname.endsWith('/lightning-tracker/strikes')) return route.fulfill({ json: {
      as_of: now, bounds: BOUNDS, window_minutes: 90, stale: true, truncated: true,
      strikes: [{ lat: 64, lon: 21, time: now - 60_000, ka: -11, cloud: false }],
    } });
    if (url.pathname.endsWith('/lightning-tracker/radar')) return route.fulfill({ status: 503, json: {} });
    return route.fulfill({ json: {} });
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'Lightning Tracker' }).click();
  await expect(page.locator('#lt-summary')).toContainText('Older FMI data');

  const menu = page.locator('.lt-menu');
  const toggle = menu.locator('summary');
  const map = page.locator('#lt-map');
  const readLayout = () => page.evaluate(() => {
    const rect = selector => document.querySelector(selector).getBoundingClientRect();
    const tracker = rect('.lightning-tracker');
    const root = document.scrollingElement;
    return {
      gap: tracker.left - rect('#leftbar').right,
      right: tracker.right,
      bottom: tracker.bottom,
      pageWidth: root.scrollWidth,
      pageHeight: root.scrollHeight,
    };
  });

  await expect(menu).toHaveJSProperty('open', false);
  for (const [width, height] of [[2300, 1500], [1440, 900], [412, 800], [320, 568], [667, 375]]) {
    await page.setViewportSize({ width, height });
    const layout = await readLayout();
    const mapBox = await map.boundingBox();
    expect(layout.gap).toBeLessThanOrEqual(3);
    expect(layout.gap).toBeGreaterThanOrEqual(0);
    expect(layout.right).toBeCloseTo(width, 0);
    expect(layout.bottom).toBeCloseTo(height, 0);
    expect(mapBox.x + mapBox.width).toBeCloseTo(width, 0);
    expect(mapBox.height).toBeGreaterThan(height / 2);
    expect(layout.pageWidth).toBe(width);
    expect(layout.pageHeight).toBe(height);
    await expect(page.getByRole('link', { name: 'MET Norway / Yr' })).toBeInViewport();
    await expect(page.locator('#lt-timeline')).toBeHidden();

    await toggle.press('Enter');
    await expect(menu).toHaveJSProperty('open', true);
    await expect(page.locator('#lt-timeline')).toBeInViewport();
    const menuBox = await menu.boundingBox();
    expect(menuBox.x - mapBox.x).toBeLessThan(65);
    expect(menuBox.x + menuBox.width).toBeLessThanOrEqual(width);
    expect(menuBox.y + menuBox.height).toBeLessThanOrEqual(mapBox.y + mapBox.height);
    expect(await map.boundingBox()).toEqual(mapBox);
    expect(await readLayout()).toEqual(layout);

    await toggle.click();
    await expect(menu).toHaveJSProperty('open', false);
  }
});
