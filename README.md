<p align="center">
  <img src="app/static/icons/favicon-256x256.png" width="128" alt="Aurora Watch Panel icon">
</p>

<h1 align="center">Aurora Watch Panel</h1>

<p align="center">
  A self-hosted dashboard for aurora watching: space weather, solar imagery, local weather, astronomy and all-sky cameras.
</p>

<p align="center">
  <a href="https://aurora.slashmad.com">Live site</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="https://github.com/slashmad/aurorawatchpanel/issues">Report a problem</a>
</p>

[![aurora.slashmad.com](https://img.shields.io/website?url=https%3A%2F%2Faurora.slashmad.com&style=flat-square&label=aurora.slashmad.com)](https://aurora.slashmad.com)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg?style=flat-square)](LICENSE)

Aurora Watch Panel is a self-hosted dashboard for aurora observations, space weather, solar imagery, local weather, astronomy, and all-sky cameras. It combines a FastAPI backend, a browser-based dashboard, MariaDB, NGINX, and independent collectors for external data feeds.

**Live view:** see it running at [aurora.slashmad.com](https://aurora.slashmad.com).

The project is created and maintained by [slashmad](https://github.com/slashmad).

## Features

- Solar-wind speed, density, magnetic-field components, and derived aurora indicators
- Kp and HP30 geomagnetic indices
- IRF, FMI, and global magnetometer series
- Location-aware weather with SMHI, FMI, MET Norway, and Open-Meteo fallback paths
- Sunrise, sunset, twilight, moon phase, astronomical objects, and ISS data
- NOAA/SWPC aurora oval, solar events, sunspots, ENLIL, LASCO, and CCOR imagery
- NASA/Helioviewer SDO imagery and local timelapse generation
- Coronal-hole analysis on SDO/AIA 211: deprojected area, SDO/HMI polarity and mean field, central-meridian passage, expected high-speed-stream window, tracking across rotations, SWPC coronal-hole numbers, and a recurrence calendar
- Local and remote all-sky camera views
- Day replay combining imagery and time-series observations

## Architecture

```text
Browser
  -> NGINX
       -> static UI and generated media
       -> FastAPI API
            -> MariaDB

Collector containers
  -> external scientific and weather services
  -> MariaDB and local data directories
```

The browser application is plain HTML, CSS, and JavaScript modules. Charts use Highcharts and maps use Leaflet. Docker Compose runs the web tier, database, collectors, and renderers.

## Data sources

The application integrates public services and products from organizations including:

- NOAA Space Weather Prediction Center
- NASA/Helioviewer
- Stanford JSOC (SDO/HMI near-real-time magnetograms)
- Swedish Institute of Space Physics (IRF)
- Finnish Meteorological Institute (FMI)
- Swedish Meteorological and Hydrological Institute (SMHI)
- MET Norway
- GFZ German Research Centre for Geosciences
- USGS geomagnetic services
- Open-Meteo

Availability, licensing, schemas, and usage conditions of external data remain the responsibility of their respective providers. This repository does not redistribute the fetched scientific datasets.

Bundled visual-asset attribution is recorded in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Requirements

- Docker Engine with Docker Compose v2
- Internet access for the selected collectors
- Sufficient persistent storage for MariaDB and generated imagery
- Optional local all-sky image directory

The SDO collectors can generate very large datasets. Define and monitor a retention policy before enabling long-running high-resolution backfills.

## Quick start

1. Clone the repository:

   ```bash
   git clone https://github.com/slashmad/aurorawatchpanel.git
   cd aurorawatchpanel
   ```

2. Create the private environment file:

   ```bash
   cp .env.example .env
   ```

3. Replace every `change-me` value in `.env`. Use strong, unique database passwords and set `WEATHER_USER_AGENT` to an identifiable value accepted by upstream weather services.

4. Create the local data directories if they do not already exist:

   ```bash
   mkdir -p app/data/images app/data/noaa_anim app/data/suvi-timelapse app/data/huxt app/data/tmp mariadb_data
   ```

5. Validate and start the stack:

   ```bash
   docker compose config
   docker compose up --build -d
   ```

6. Install the self-hosted front-end libraries. Highcharts and a Font Awesome subset with the icons in use (versions pinned in `package.json`) are served from `app/static/vendor/`, which is not tracked by Git. Run this once after every checkout and after a Highcharts version change; it only needs Docker:

   ```bash
   docker run --rm -v "$PWD":/w -w /w node:22-alpine sh -c "npm ci --omit=dev && npm run vendor"
   ```

7. Build the frontend bundle. `app/static/js/main.min.js` is generated and not tracked by Git, so this is required after every checkout or frontend change:

   ```bash
   docker exec aurora-watch-backend esbuild static/js/main.js --bundle --format=esm --minify --outfile=static/js/main.min.js
   ```

8. Open `http://localhost:32230/`.

The FastAPI service is exposed on port `32231`; MariaDB is exposed on `3306`. Restrict or remove those host bindings when they should not be reachable outside the Docker host.

## Configuration

Configuration belongs in `.env`, which is intentionally ignored by Git. See [.env.example](.env.example) for the supported baseline variables.

Important values include:

| Variable | Purpose |
|---|---|
| `MARIADB_*` | Database initialization values |
| `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASS`, `DB_NAME` | Backend and collector database connection |
| `TZ` | Container timezone |
| `WEATHER_USER_AGENT` | Contact-capable user agent for upstream weather APIs |
| `ALLSKY_IMAGES_PATH` | Host directory mounted read-only at `/allsky-images` |

Use `docker-compose.override.yml` for machine-specific mounts or service overrides. It is ignored by Git.

### SDO timelapse archive

`fetch_images` keeps each SDO/AIA channel as single frames in `app/data/images/SDO_<channel>`. Its daily backfill (from `SDO_DAILY_BACKFILL_HHMM`, default 02:00 UTC) fills the previous day and then records that it ran. From then on the day is complete, and the `sdo_timelapse` service turns it into one video per channel at `app/data/suvi-timelapse/SDO_<channel>/YYYY/MM/SDO_<channel>_YYYYMMDD.mp4`. Days older than `SDO_TIMELAPSE_FALLBACK_DAYS` (default 3) are archived even without that record. Each new video is counted with ffprobe and must hold every frame before the frames are deleted. A failed day keeps its frames and is retried after `SDO_TIMELAPSE_RETRY_HOURS` (default 24). Backfills never download an archived day again.

The Lyckebo webcam frames carry a burned-in date and time in Swedish time, taken from the web server's upload time (`Last-Modified`). The file names keep the camera's own clock.

### Coronal hole analysis

`fetch_images` analyses a new SDO/AIA 211 frame every `CH_INTERVAL_MINUTES` (default 10; `CH_ENABLE=0` turns it off) and reads coronal hole numbers from each new SWPC synoptic map. The tables are created automatically. SDO/HMI magnetograms are cached in `app/data/hmi` (about 1 MB per analysed hour) and are not deleted automatically. SDO backfills run in a background thread and never pause the realtime fetch.

Run the tools inside the container (prefix with `sudo` if your user is not in the `docker` group):

```bash
# Analyse the newest AIA 211 frame now
docker compose exec fetch_images python detect_coronal_hole.py --latest
# Rebuild history from local AIA 211 files, one frame per hour (--no-hmi skips the HMI downloads)
docker compose exec fetch_images python detect_coronal_hole.py --backfill --since 2026-11-01 --every 60
# Read SWPC numbers from stored synoptic maps
docker compose exec fetch_images python coronal_hole_swpc.py ingest-dir --since 2026-11-01
# List tracked holes, then set an SWPC number from a hand-drawn map by hand
docker compose exec fetch_images python coronal_hole_swpc.py tracks --days 5
docker compose exec fetch_images python coronal_hole_swpc.py link --track 123 --number 14 --polarity +
```

SWPC publishes its synoptic map only as a drawing. Machine-filled maps are read with tesseract; hand-drawn maps cannot be read reliably, so their numbers are entered with `link`. Each number records whether it came from the map or by hand. Polarity and field values always come from SDO/HMI.

Each detected area and each filled SWPC area is stored as a footprint on a 2° Carrington grid. A hole keeps its track while its footprint overlaps the previous one, so it stays one hole when it grows, shrinks or splits. Every track inside one filled SWPC area gets that number and is merged into one track, because SWPC draws them as one hole. Frames analysed before footprints existed use a disc of the same area. After an upgrade, rerun `ingest-dir` and a `--backfill --force` over the affected days to store footprints. A hole the latest frames miss, because it fell just below the detection threshold, stays on the card for up to 48 hours while it is still on the visible disk; it is marked with the time it was last seen. Detection thresholds and the 2–4 day delay of the high-speed stream are heuristics.

## Repository data policy

The repository contains source code and small static UI assets only. The following stay local and must not be committed:

- MariaDB data and database files
- Downloaded SDO, NOAA, all-sky, HUXt, and timelapse media
- Exports, temporary files, logs, and generated aurora-oval history
- `.env`, keys, certificates, credentials, and secret files
- Files matching `*.bak`, numbered `.bak` variants, and backup directories
- Editor state and historical local experiments

Backup and runtime files are not deleted by the project; Git and Docker simply exclude them.

## Development

The backend source and browser assets are mounted into the containers by Compose, so local changes are visible after the relevant process or container reload.

Useful checks:

```bash
docker compose config --services
.venv/bin/python -m pytest
.venv/bin/python -m coverage run -m pytest
.venv/bin/python -m coverage report
.venv/bin/python -m ruff check app
.venv/bin/python -m mypy app/test_images_list.py
npm run check:js
npm run test:browser
git diff --check
```

Install the reproducible development dependencies separately from production:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r app/requirements.lock.txt -r app/requirements-dev.txt
npm ci
npx playwright install chromium
```

When a compatible system Chromium is already installed, the browser test can use it without downloading another browser:

```bash
PLAYWRIGHT_CHROMIUM_EXECUTABLE=/usr/bin/chromium-browser npm run test:browser
```

The magnetometer downsampling runs in SQL. Its integration tests need a disposable MariaDB and are skipped otherwise; the database name must end in `_test`, so they cannot run against a real database by accident:

```bash
docker run -d --rm --name aurora-test-db -e MARIADB_ROOT_PASSWORD=test -e MARIADB_DATABASE=aurora_test \
  -e MARIADB_USER=aurora -e MARIADB_PASSWORD=test -p 127.0.0.1:33099:3306 --tmpfs /var/lib/mysql mariadb:11
AURORA_TEST_DB_HOST=127.0.0.1 AURORA_TEST_DB_PORT=33099 AURORA_TEST_DB_USER=aurora AURORA_TEST_DB_PASS=test \
  AURORA_TEST_DB_NAME=aurora_test .venv/bin/python -m pytest app/test_magnetometer_sql.py
docker stop aurora-test-db
```

The default Ruff gate checks fatal parser and compiler-error classes across the existing application. Broader legacy lint and undefined-name cleanup is intentionally handled as separate, narrowly reviewed work. The similarly named `app/test_coronal_hole_mask.py` is an operational image-analysis script and is deliberately excluded from automatic pytest collection because importing it creates output directories.

The page loads `/static/js/main.min.js`, an esbuild bundle of `app/static/js/main.js` and its imports, and Highcharts from `/static/vendor/highcharts/`. Both are build artifacts and are not committed. Outside Docker, `npm run build` copies the pinned Highcharts files (`npm run vendor`) and builds the bundle with the pinned esbuild version (`npm run test:browser` does this automatically):

```bash
npm run build
```

## Security

Never commit `.env`, credentials, private keys, database contents, internal host paths, or production exports. If a secret is exposed, rotate it before removing it from Git history. Please report security issues privately to the maintainer instead of opening a public issue containing sensitive details.

## Contributing and forks

Issues, changes, and forks are welcome. Keep external-source integrations defensive: validate responses, preserve last-known-good data, and expose freshness or failure rather than silently replacing valid observations with empty state.

## Support

Like Aurora Watch Panel? Buy me a beer 🍺

[![GitHub Sponsors](https://img.shields.io/badge/GitHub-Sponsors-EA4AAA?logo=githubsponsors&logoColor=white&style=flat-square)](https://github.com/sponsors/slashmad)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-buy%20me%20a%20beer-FF5E5B?logo=ko-fi&logoColor=white&style=flat-square)](https://ko-fi.com/slashmad)
[![Liberapay](https://img.shields.io/badge/Liberapay-donate-F6C915?logo=liberapay&logoColor=black&style=flat-square)](https://liberapay.com/slashmad/)

## License and attribution

This project is released under the [MIT License](LICENSE). You may use, fork, modify, merge, publish, and redistribute it. Copies and substantial portions must retain the copyright and license notice crediting [slashmad](https://github.com/slashmad).
