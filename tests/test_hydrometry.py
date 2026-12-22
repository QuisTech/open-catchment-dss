import io
import math
import pytest
from fastapi.testclient import TestClient

from backend.hydrometry import (
    analyze_hydrograph,
    classify_flood_alert,
    compute_midsection_discharge,
    evaluate_rating_curve,
    fit_rating_curve,
    haversine_km,
    parse_midsection_csv,
    parse_rating_curve_csv,
)
from backend.live_feeds import classify_glofas_flow_status, parse_glofas_and_weather_series
from backend.main import app
from backend.osm_overpass import overpass_to_geojson

client = TestClient(app)


def test_rating_curve_exact_recovery():
    """Verify exact recovery of Q = 18.5 * (h - 0.35)^2.15."""
    true_a, true_b, true_h0 = 18.5, 2.15, 0.35
    stages = [0.8, 1.2, 1.8, 2.5, 3.3, 4.2, 5.0]
    discharges = [true_a * ((h - true_h0) ** true_b) for h in stages]

    res = fit_rating_curve(stages, discharges)
    assert res.nse > 0.999
    assert res.r_squared > 0.999
    assert abs(res.h0 - true_h0) < 0.03
    assert abs(evaluate_rating_curve(3.0, res.a, res.b, res.h0) - true_a * ((3.0 - true_h0) ** true_b)) < 1.5


def test_rating_curve_validation_errors():
    with pytest.raises(ValueError):
        fit_rating_curve([1.0, 2.0], [10.0, 20.0])
    with pytest.raises(ValueError):
        fit_rating_curve([1.0, 2.0, 3.0], [10.0, -5.0, 30.0])
    with pytest.raises(ValueError):
        fit_rating_curve([1.0, 2.0, 3.0], [10.0, 20.0, 30.0], fixed_h0_m=1.5)


def test_iso748_midsection_current_meter():
    """Verify ISO 748 mid-section channel discharge calculation."""
    distances = [0.0, 2.0, 5.0, 8.0, 10.0]
    depths = [0.0, 1.2, 2.0, 1.2, 0.0]
    velocities = [0.0, 0.6, 0.9, 0.6, 0.0]
    res = compute_midsection_discharge(distances, depths, velocities)
    assert math.isclose(res["total_area_m2"], 12.0, rel_tol=1e-4)
    assert math.isclose(res["total_discharge_m3s"], 9.0, rel_tol=1e-4)
    assert math.isclose(res["mean_velocity_ms"], 0.75, rel_tol=1e-4)


def test_csv_parsers_with_headers_and_comments():
    rc_csv = "\ufeff# Field calibration sheet\nstage_m,discharge_m3s\n1.0,14.5\n2.0,61.0\n3.0,140.0\n4.0,255.0\n"
    stages, qs = parse_rating_curve_csv(rc_csv)
    assert stages == [1.0, 2.0, 3.0, 4.0]
    assert qs == [14.5, 61.0, 140.0, 255.0]

    mid_csv = "distance_m,depth_m,velocity_ms\n0,0,0\n2,1.2,0.6\n5,2.0,0.9\n8,1.2,0.6\n10,0,0\n"
    d, z, v = parse_midsection_csv(mid_csv)
    assert len(d) == 5 and z[2] == 2.0 and v[2] == 0.9


def test_glofas_series_parser_and_alert_classification():
    mock_glofas = {
        "latitude": 7.75,
        "longitude": 8.55,
        "daily": {
            "time": ["2026-12-20", "2026-12-21", "2026-12-22", "2026-12-23"],
            "river_discharge": [210.0, 225.0, 240.0, 350.0],
            "river_discharge_mean": [200.0, 200.0, 200.0, 205.0],
            "river_discharge_p75": [230.0, 230.0, 235.0, 240.0],
            "river_discharge_max": [400.0, 400.0, 400.0, 420.0],
        },
    }
    mock_weather = {
        "daily": {
            "time": ["2026-12-20", "2026-12-21", "2026-12-22", "2026-12-23"],
            "precipitation_sum": [0.0, 12.5, 4.0, 18.0],
        }
    }
    parsed = parse_glofas_and_weather_series(mock_glofas, mock_weather, today_iso="2026-12-22")
    assert parsed["latest_discharge_m3s"] == 240.0
    assert parsed["forecast_peak_m3s"] == 350.0
    assert parsed["observed_rainfall_mm"] == 16.5
    assert parsed["forecast_rainfall_7d_mm"] == 18.0
    assert parsed["alert_level"] in ("WARNING", "CRITICAL")
    assert classify_glofas_flow_status(1027.0, 1010.0, 3200.0, 6853.0) == "NORMAL"
    assert classify_glofas_flow_status(4100.0, 4200.0, 3200.0, 6853.0) == "WARNING"
    assert classify_glofas_flow_status(6400.0, 6700.0, 3200.0, 6853.0) == "CRITICAL"


def test_hydrograph_and_flood_alert():
    readings = [
        {"recorded_at": "2026-09-14T00:00:00Z", "stage_m": 2.0, "rainfall_mm": 5.0},
        {"recorded_at": "2026-09-14T01:00:00Z", "stage_m": 4.5, "rainfall_mm": 25.0},
        {"recorded_at": "2026-09-14T02:00:00Z", "stage_m": 3.5, "rainfall_mm": 2.0},
    ]
    res = analyze_hydrograph(
        readings, a=10.0, b=2.0, h0=0.0,
        watch_stage_m=3.0, warning_stage_m=4.0, critical_stage_m=5.0,
    )
    assert res["peak_stage_m"] == 4.5
    assert res["peak_discharge_m3s"] == 202.5
    assert res["current_alert_level"] == "WATCH"
    assert classify_flood_alert(5.2, 3.0, 4.0, 5.0) == "CRITICAL"


def test_overpass_to_geojson_conversion():
    sample = {
        "elements": [
            {
                "type": "way",
                "id": 12345,
                "tags": {"waterway": "stream", "name": "Rima Tributary"},
                "geometry": [{"lat": 13.05, "lon": 5.22}, {"lat": 13.06, "lon": 5.23}],
            },
            {
                "type": "node",
                "id": 67890,
                "lat": 13.055,
                "lon": 5.225,
                "tags": {"man_made": "water_well", "name": "Community Well"},
            },
        ]
    }
    gj = overpass_to_geojson(sample)
    assert gj["type"] == "FeatureCollection"
    assert len(gj["features"]) == 2
    assert gj["features"][0]["geometry"]["type"] == "LineString"
    assert gj["features"][1]["properties"]["osm_url"] == "https://www.openstreetmap.org/node/67890"


def test_haversine_abuja_to_lokoja():
    dist = haversine_km(9.0765, 7.3986, 7.8023, 6.7333)
    assert 150.0 < dist < 170.0


def test_fastapi_v2_endpoints_and_csv_persistence():
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    h = r_health.json()
    assert h["status"] == "ok"
    assert h["version"] == "2.0.0"
    assert h["basin_polygons_loaded"] == 37
    assert h["stations_loaded"] == 7
    assert h["wash_points_loaded"] >= 30

    r_basins = client.get("/api/basins")
    assert r_basins.status_code == 200
    assert len(r_basins.json()["features"]) == 37

    # Offline-safe stations call (does not require external internet in unit test)
    r_stations = client.get("/api/stations?include_live=false")
    assert r_stations.status_code == 200
    assert len(r_stations.json()["features"]) == 7

    # Upload real CSV rating curve and persist to MAK-BEN-04 in DB
    csv_payload = b"stage_m,discharge_m3s\n1.0,15.0\n2.0,62.0\n3.0,145.0\n4.0,265.0\n"
    r_up = client.post(
        "/api/upload/rating-curve-csv",
        files={"file": ("makurdi_field.csv", io.BytesIO(csv_payload), "text/csv")},
        data={"station_code": "MAK-BEN-04"},
    )
    assert r_up.status_code == 200
    up_data = r_up.json()
    assert up_data["rows_parsed"] == 4
    assert up_data["persisted"] is True
    assert up_data["nse"] > 0.99

    # Confirm persisted calibration comes back on /api/stations
    r_st_after = client.get("/api/stations?include_live=false")
    mak = [f for f in r_st_after.json()["features"] if f["properties"]["station_code"] == "MAK-BEN-04"][0]
    assert mak["properties"]["rating_curve"] is not None
    assert len(mak["properties"]["saved_measurements"]) == 4

    # Upload ISO 748 cross-section CSV
    mid_payload = b"distance_m,depth_m,velocity_ms\n0,0,0\n2,1.2,0.6\n5,2.0,0.9\n8,1.2,0.6\n10,0,0\n"
    r_mid = client.post(
        "/api/upload/midsection-csv",
        files={"file": ("ogun_section.csv", io.BytesIO(mid_payload), "text/csv")},
    )
    assert r_mid.status_code == 200
    assert r_mid.json()["total_discharge_m3s"] == 9.0

    # Real OSM WASH proximity & RBDA scorecard
    r_wash = client.get("/api/wash-points?buffer_km=60&include_live_alerts=false")
    assert r_wash.status_code == 200
    assert len(r_wash.json()["features"]) >= 30
    assert all("openstreetmap.org/node/" in f["properties"]["osm_url"] for f in r_wash.json()["features"])

    r_score = client.get("/api/analytics/basin-scorecard")
    assert r_score.status_code == 200
    assert len(r_score.json()["basins"]) >= 6
