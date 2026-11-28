"""Nordic lightning observations and precipitation frames for the map."""

import json
import math
import re
import time
from datetime import datetime, timedelta, timezone
from threading import Lock
from xml.etree import ElementTree as ET

import requests
from fastapi import APIRouter, HTTPException

from routes_weather import HTTP_USER_AGENT

router = APIRouter(prefix="/api/lightning-tracker")

NORDIC_BOUNDS = (-7.981, 53.152, 40.611, 74)
STRIKE_WINDOW_MIN = 90
MAX_STRIKES = 6000
FMI_URL = "https://opendata.fmi.fi/wfs"
YR_BASE = "https://tiles.yr.no/met"
WFS_COLLECTION = "{http://www.opengis.net/wfs/2.0}FeatureCollection"


class FeedCache:
    """Coalesce refreshes and retain the last successful, timestamped response."""

    def __init__(self, load, ttl):
        self.load = load
        self.ttl = ttl
        self.lock = Lock()
        self.data = None
        self.expire = 0.0
        self.stale = False

    def get(self):
        with self.lock:
            if time.monotonic() >= self.expire:
                try:
                    self.data = self.load()
                    self.stale = False
                    self.expire = time.monotonic() + self.ttl
                except (requests.RequestException, ValueError, KeyError, TypeError, OverflowError, ET.ParseError):
                    self.stale = True
                    self.expire = time.monotonic() + 30
            if self.data is None:
                return None
            return {**self.data, "stale": self.stale}


def read_source(url, max_bytes, params=None):
    headers = {"User-Agent": HTTP_USER_AGENT}
    with requests.get(url, params=params, headers=headers, timeout=(3, 5), stream=True,
                      allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError(f"Unexpected upstream status {response.status_code}")
        body = bytearray()
        started = time.monotonic()
        for chunk in response.iter_content(chunk_size=32768):
            body.extend(chunk)
            if len(body) > max_bytes or time.monotonic() - started > 8:
                raise ValueError("Upstream response exceeded its resource budget")
        return body


def parse_strikes(payload, start, end):
    root = ET.fromstring(payload)
    if root.tag != WFS_COLLECTION:
        raise ValueError("Invalid FMI feature collection")
    if root.get("numberReturned") == "0":
        return [], False

    strikes = []
    members = root.findall("{*}member")
    if not members:
        raise ValueError("FMI response lacked observations")
    for member in members:
        positions = member.findtext(".//{*}positions", "").split()
        values = member.findtext(".//{*}doubleOrNilReasonTupleList", "").split()
        fields = [field.attrib["name"] for field in member.findall(".//{*}DataRecord/{*}field")]
        if not positions or not fields or len(positions) % 3 or len(values) != len(fields) * (len(positions) // 3):
            raise ValueError("Unpaired FMI coordinates and values")
        current = fields.index("peak_current")
        cloud_indicator = fields.index("cloud_indicator")
        for index in range(len(positions) // 3):
            lat, lon, stamp = map(float, positions[index * 3:index * 3 + 3])
            if not (NORDIC_BOUNDS[1] <= lat <= NORDIC_BOUNDS[3]
                    and NORDIC_BOUNDS[0] <= lon <= NORDIC_BOUNDS[2] and start <= stamp <= end):
                continue
            offset = index * len(fields)
            ka = float(values[offset + current])
            cloud = values[offset + cloud_indicator]
            strikes.append({
                "lat": lat, "lon": lon, "time": int(stamp * 1000),
                "ka": ka if math.isfinite(ka) else None,
                "cloud": {"0": False, "1": True}.get(cloud),
            })
    strikes.sort(key=lambda strike: strike["time"])
    return strikes[-MAX_STRIKES:], len(strikes) > MAX_STRIKES


def fetch_strikes():
    end = datetime.now(timezone.utc).replace(microsecond=0)
    start = end - timedelta(minutes=STRIKE_WINDOW_MIN)
    params = {
        "service": "WFS", "version": "2.0.0", "request": "GetFeature",
        "storedquery_id": "fmi::observations::lightning::multipointcoverage",
        "bbox": ",".join(map(str, NORDIC_BOUNDS)),
        "starttime": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "endtime": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    strikes, truncated = parse_strikes(read_source(FMI_URL, 4_000_000, params), start.timestamp(), end.timestamp())
    return {"as_of": int(end.timestamp() * 1000), "window_minutes": STRIKE_WINDOW_MIN,
            "bounds": NORDIC_BOUNDS, "strikes": strikes, "truncated": truncated}


def parse_radar(payload, product):
    metadata = json.loads(payload)
    bounds = metadata["bounds"]
    max_zoom = metadata["maxzoom"]
    if (len(bounds) != 4 or not all(math.isfinite(coord) for coord in bounds)
            or not 0 <= max_zoom <= 12 or metadata["scheme"] != "xyz"):
        raise ValueError("Invalid Yr tile metadata")
    path_pattern = re.escape(product) + r"/[0-9a-f-]+/[0-9]+/tiles/\{z\}/\{x\}/\{y\}\.png"
    tile_pattern = r"https://tiles\.yr\.no/(?:api|met)/" + path_pattern
    frames = {}
    for row in metadata["times"]:
        url = row["tiles"].get("png", "")
        if not re.fullmatch(tile_pattern, url):
            continue
        date = datetime.fromisoformat(row["time"].replace("Z", "+00:00"))
        if date.tzinfo is None:
            continue
        stamp = int(date.timestamp() * 1000)
        frames[stamp] = {"time": stamp, "url": url, "max_zoom": max_zoom, "bounds": bounds,
                         "kind": "observation" if product == "precipitation-observations" else "forecast"}
    if not frames:
        raise ValueError("No Yr radar frames")
    return {"frames": [frames[stamp] for stamp in sorted(frames)[-36:]]}


def fetch_radar(product):
    url = f"{YR_BASE}/{product}/available.json"
    return parse_radar(read_source(url, 256_000), product)


strike_feed = FeedCache(fetch_strikes, 60)
observation_feed = FeedCache(lambda: fetch_radar("precipitation-observations"), 120)
nowcast_feed = FeedCache(lambda: fetch_radar("precipitation-nowcast"), 120)


@router.get("/strikes")
def lightning_strikes():
    result = strike_feed.get()
    if result is None:
        raise HTTPException(503, "FMI lightning feed unavailable")
    return result


@router.get("/radar")
def radar_frames():
    observations = observation_feed.get()
    nowcast = nowcast_feed.get()
    if not observations and not nowcast:
        raise HTTPException(503, "Yr radar feeds unavailable")
    feeds = [feed for feed in (nowcast, observations) if feed]
    # At equal valid times, the measured frame takes precedence.
    frames = {frame["time"]: frame for feed in feeds for frame in feed["frames"]}
    return {
        "frames": [frames[stamp] for stamp in sorted(frames)],
        "stale": any(feed["stale"] for feed in feeds),
        "missing": [kind for kind, feed in (("observations", observations), ("forecast", nowcast)) if not feed],
    }
