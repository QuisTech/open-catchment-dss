"""
Real PostgreSQL / PostGIS Integration Tests for Open Catchment DSS v2.0.

Runs automatically in GitHub Actions CI against a live postgis/postgis:16-3.4-alpine
service container, or locally whenever DATABASE_URL points to a PostGIS instance.
"""

import os
import pytest

from backend.db import CatchmentStore

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not DATABASE_URL.startswith(("postgres://", "postgresql://")),
    reason="DATABASE_URL not set to PostgreSQL/PostGIS; runs automatically in CI PostGIS container.",
)


def test_postgis_schema_seeding_and_spatial_queries():
    pg_store = CatchmentStore(database_url=DATABASE_URL)
    pg_store.initialize()

    stats = pg_store.get_health_stats()
    assert stats["storage_engine"] == "postgis"
    assert stats["postgis_version"] is not None
    assert stats["basin_polygons_loaded"] == 37
    assert stats["stations_loaded"] == 7
    assert stats["wash_points_loaded"] >= 30

    # Verify ST_AsGeoJSON export of 37 official geoBoundaries polygons
    basins_gj = pg_store.get_basins_geojson()
    assert basins_gj["metadata"]["storage_engine"] == "postgis"
    assert len(basins_gj["features"]) == 37

    # Verify ST_DWithin(geography) & ST_Distance spatial proximity query
    wash_gj = pg_store.get_wash_points_geojson(buffer_km=60.0)
    assert wash_gj["metadata"]["spatial_method"] == "PostGIS ST_DWithin(geography)"
    assert any(f["properties"]["within_gauge_buffer"] for f in wash_gj["features"])

    # Verify ST_Contains(rb.geom, wp.geom) spatial rollup
    scorecard = pg_store.get_basin_wash_scorecard()
    assert sum(row["total_water_points"] for row in scorecard) >= 30

    # Verify transactional calibration persistence & GloFAS telemetry upsert
    saved = pg_store.save_station_calibration(
        station_code="LOK-CON-02",
        stages_m=[3.5, 5.2, 7.0, 8.8],
        discharges_m3s=[2450.0, 5800.0, 11200.0, 18600.0],
        a=160.0,
        b=2.1,
        h0=0.4,
        nse=0.999,
        method="ci_postgis_test",
    )
    assert saved is True
    assert len(pg_store.get_station_measurements("LOK-CON-02")) == 4

    upserted = pg_store.upsert_glofas_telemetry(
        "LOK-CON-02",
        [
            {"date": "2026-12-21", "discharge_m3s": 1040.5, "mean_m3s": 1030.0, "p75_m3s": 1080.0, "rainfall_mm": 0.0, "is_forecast": False},
            {"date": "2026-12-22", "discharge_m3s": 1027.0, "mean_m3s": 1025.0, "p75_m3s": 1075.0, "rainfall_mm": 0.0, "is_forecast": False},
        ],
    )
    assert upserted == 2
