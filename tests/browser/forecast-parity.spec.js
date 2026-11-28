import { expect, test } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

// The AWP dashboard runs the same cases against its own forecast card, so a
// change to the rule in one view fails until the other view follows.
const parity = JSON.parse(readFileSync(join(__dirname, '../fixtures/forecast-parity.json'), 'utf8'));
const now = new Date(parity.now);
const stamp = minutesAgo => new Date(+now - minutesAgo * 60000).toISOString().slice(0, 19);
const localOrigin = `http://127.0.0.1:${process.env.PLAYWRIGHT_PORT ?? '18081'}`;
const badges = { watch: 'AURORA WATCH', alert: 'AURORA ALERT', storm: 'STRONG ACTIVITY' };

function stationRows(values = {}, ages = {}) {
  return Object.fromEntries(Object.entries(values).map(([id, value]) => [id, [{ time: stamp(ages[id] ?? 1), value }]]));
}

for (const vector of parity.cases) {
  test(`forecast parity: ${vector.name}`, async ({ page }) => {
    const place = parity.places[vector.place];
    await page.clock.setFixedTime(now);
    await page.addInitScript(({ name, lat, lon }) => {
      window.flatpickr = () => {};
      localStorage.setItem('lat', String(lat));
      localStorage.setItem('lon', String(lon));
      localStorage.setItem('tz', 'Europe/Stockholm');
      localStorage.setItem('placename', name);
    }, place);
    await page.route('**/*', route => {
      const u = new URL(route.request().url());
      if (u.origin !== localOrigin) return route.abort();
      if (u.pathname === '/' || u.pathname.startsWith('/static/') || u.pathname.startsWith('/data/')) return route.continue();
      let json = {};
      if (u.pathname.startsWith('/astro/')) json = { sun_altitude: vector.sun };
      if (u.pathname === '/proxy/weather/forecast') json = { source: 'SMHI', hourly: [{ tid: now.toISOString(), moln: 0, temp: -5 }] };
      if (u.pathname === '/solarwind/timeseries') {
        const value = vector.wind?.[u.searchParams.get('param')];
        json = { data: value === undefined ? [] : Array.from({ length: 15 }, (_, i) => ({ time: stamp(14 - i), value })) };
      }
      if (u.pathname === '/magneto_fmi/timeseries') json = { data: stationRows(vector.fmi, vector.ageMinutes) };
      if (u.pathname === '/magneto/timeseries_multi') json = { data: stationRows(vector.irf, vector.ageMinutes) };
      if (u.pathname === '/magneto_global/timeseries') json = { data: {} };
      if (u.pathname === '/kp/timeseries') json = { data: [{ time: stamp(0), kp: vector.kp ?? 1 }] };
      if (u.pathname === '/hp30/timeseries') json = { data: [{ timestamp: stamp(0), hp30: vector.hp30 ?? 1 }] };
      return route.fulfill({ json });
    });
    await page.goto('/', { waitUntil: 'domcontentloaded' });
    const card = page.locator('#cond-alert');
    await expect(card).toContainText('Nearest station');
    const badge = card.locator('.aurora-level-badge');
    if (vector.expected === 'none') await expect(badge).toHaveCount(0);
    else await expect(badge).toHaveText(badges[vector.expected]);
  });
}
