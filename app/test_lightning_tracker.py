import json
from unittest.mock import Mock, patch

import pytest
import requests

import routes_lightning_tracker as tracker


def fmi_payload(positions="63.90 20.55 1700000080", values="2 -29 0 0.2"):
    return f"""<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs/2.0"
        xmlns:gml="http://www.opengis.net/gml/3.2" xmlns:swe="http://www.opengis.net/swe/2.0"
        numberReturned="1"><wfs:member>
      <gml:positions>{positions}</gml:positions>
      <gml:doubleOrNilReasonTupleList>{values}</gml:doubleOrNilReasonTupleList>
      <swe:DataRecord>
        <swe:field name="multiplicity"/><swe:field name="peak_current"/>
        <swe:field name="cloud_indicator"/><swe:field name="ellipse_major"/>
      </swe:DataRecord></wfs:member></wfs:FeatureCollection>"""


def test_fmi_pairs_values_with_coordinates_and_excludes_outside_window():
    xml = fmi_payload("63.90 20.55 1700000080 63.91 20.54 1700000090 66 21 1699990000",
                      "2 -29 0 0.2 1 NaN 1 1.7 0 15 0 0.5")
    strikes, truncated = tracker.parse_strikes(xml, 1700000000, 1700000190)
    assert not truncated
    assert strikes == [
        {"lat": 63.9, "lon": 20.55, "time": 1700000080000, "ka": -29.0, "cloud": False},
        {"lat": 63.91, "lon": 20.54, "time": 1700000090000, "ka": None, "cloud": True},
    ]


def test_empty_collection_differs_from_upstream_error():
    xml = '<FeatureCollection xmlns="http://www.opengis.net/wfs/2.0" numberReturned="0"/>'
    assert tracker.parse_strikes(xml, 1700000000, 1700000100) == ([], False)
    with pytest.raises(ValueError):
        tracker.parse_strikes(fmi_payload(values="2 -29 0"), 1700000000, 1700000100)
    with pytest.raises(ValueError):
        tracker.parse_strikes('<ExceptionReport/>', 1700000000, 1700000100)


def test_cache_keeps_last_success_and_retries_after_backoff():
    good = {"as_of": 1700000100000, "strikes": []}
    load = Mock(side_effect=[good, requests.Timeout(), {**good, "as_of": 1700000200000}])
    cache = tracker.FeedCache(load, 60)
    with patch.object(tracker.time, "monotonic", return_value=100) as clock:
        assert cache.get() == {**good, "stale": False}
        clock.return_value = 161
        assert cache.get() == {**good, "stale": True}
        clock.return_value = 180
        assert cache.get() == {**good, "stale": True}
        clock.return_value = 192
        assert cache.get() == {"as_of": 1700000200000, "strikes": [], "stale": False}
    assert load.call_count == 3


def radar_payload(product, times, prefix="api"):
    return json.dumps({
        "bounds": tracker.NORDIC_BOUNDS,
        "scheme": "xyz",
        "maxzoom": 6,
        "times": [
            {"time": time, "tiles": {
                "png": f"https://tiles.yr.no/{prefix}/{product}/0123-abc/202611272300/tiles/{{z}}/{{x}}/{{y}}.png"
            }} for time in times
        ],
    })


def test_radar_joins_timeline_and_prefers_observation_at_the_join():
    product = "precipitation-observations"
    obs = tracker.parse_radar(radar_payload(product, ["2026-11-27T23:00:00Z"], prefix="api"), product)
    product = "precipitation-nowcast"
    forecast = tracker.parse_radar(radar_payload(product, ["2026-11-27T23:05:00Z", "2026-11-27T23:00:00Z"],
                                                  prefix="met"), product)
    with (
        patch.object(tracker.observation_feed, "get", return_value={**obs, "stale": False}),
        patch.object(tracker.nowcast_feed, "get", return_value={**forecast, "stale": False}),
    ):
        result = tracker.radar_frames()
    assert [frame["kind"] for frame in result["frames"]] == ["observation", "forecast"]
    assert result["missing"] == []
    with pytest.raises(ValueError):
        tracker.parse_radar(radar_payload(product, ["2026-11-27T23:05:00Z"]).replace("tiles.yr.no", "example.org"),
                            product)
