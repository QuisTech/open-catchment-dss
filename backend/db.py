"""
Open Catchment DSS v2.0 — Real Dual-Engine Spatial Persistence Layer.

- When DATABASE_URL is configured (PostgreSQL/PostGIS, e.g. Docker Compose, Neon,
  Supabase, or GitHub Actions PostGIS CI), executes native PostGIS SQL via psycopg3:
  ST_DWithin(geography), ST_Distance(geography), ST_Contains, ST_AsGeoJSON, and
  transactional INSERT ... ON CONFLICT persistence.
- When DATABASE_URL is not set (stateless serverless preview), uses an embedded
  SQLite database transparently and explicitly reports storage_engine="sqlite".
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from backend.hydrometry import haversine_km

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(__file__).resolve().parent / "data"
SCHEMA_SQL_PATH = BASE_DIR / "sql" / "001_postgis_schema.sql"
GEOJSON_BASINS_PATH = DATA_DIR / "nigeria_states_rbda.geojson"
STATIONS_JSON_PATH = DATA_DIR / "stations_registry.json"
OSM_WASH_JSON_PATH = DATA_DIR / "osm_wash_seed.json"


def _load_seed_assets() -> tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]]]:
    basins_gj = json.loads(GEOJSON_BASINS_PATH.read_text(encoding="utf-8"))
    stations = json.loads(STATIONS_JSON_PATH.read_text(encoding="utf-8"))
    wash_payload = json.loads(OSM_WASH_JSON_PATH.read_text(encoding="utf-8"))
    return basins_gj, stations, wash_payload.get("points", [])


class CatchmentStore:
    """Unified spatial repository supporting real PostgreSQL/PostGIS and transparent SQLite."""

    def __init__(self, database_url: Optional[str] = None) -> None:
        self.database_url = (database_url if database_url is not None else os.environ.get("DATABASE_URL", "")).strip()
        self.is_postgis = self.database_url.startswith(("postgres://", "postgresql://"))
        self.engine = "postgis" if self.is_postgis else "sqlite"
        self.postgis_version: Optional[str] = None
        self._sqlite_path = os.environ.get(
            "SQLITE_DB_PATH",
            os.path.join(tempfile.gettempdir(), "open_catchment_dss_v2.db"),
        )
        self._initialized = False

    def _pg_connect(self):
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(self.database_url, row_factory=dict_row, connect_timeout=10)

    def _sqlite_connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._sqlite_path)
        conn.row_factory = sqlite3.Row
        return conn

    def initialize(self) -> None:
        if self._initialized:
            return
        if self.is_postgis:
            self._init_postgis()
        else:
            self._init_sqlite()
        self._initialized = True

    def _init_postgis(self) -> None:
        basins_gj, stations, wash_points = _load_seed_assets()
        schema_sql = SCHEMA_SQL_PATH.read_text(encoding="utf-8")

        with self._pg_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(schema_sql)
                cur.execute("SELECT PostGIS_Version() AS v")
                row = cur.fetchone()
                self.postgis_version = row["v"] if row else None

                # Seed 37 official geoBoundaries Nigeria state/RBDA MultiPolygons
                for feat in basins_gj.get("features", []):
                    props = feat["properties"]
                    cur.execute(
                        """
                        INSERT INTO river_basins (state_name, shape_iso, basin_code, authority, color, source, geom)
                        VALUES (%s, %s, %s, %s, %s, %s, ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)))
                        ON CONFLICT (state_name) DO NOTHING
                        """,
                        (
                            props["state_name"],
                            props.get("shape_iso", ""),
                            props["basin_code"],
                            props["authority"],
                            props.get("color", "#0ea5e9"),
                            props.get("source", "geoBoundaries gbOpen NGA ADM1 (CC-BY 4.0)"),
                            json.dumps(feat["geometry"]),
                        ),
                    )

                # Seed 7 Nigerian river gauging corridors
                for st in stations:
                    cur.execute(
                        """
                        INSERT INTO gauging_stations (
                            station_code, basin_code, authority, name, river_name, state_name,
                            elevation_m, watch_stage_m, warning_stage_m, critical_stage_m, geom
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
                        ON CONFLICT (station_code) DO NOTHING
                        """,
                        (
                            st["station_code"],
                            st["basin_code"],
                            st.get("authority"),
                            st["name"],
                            st["river_name"],
                            st["state_name"],
                            st.get("elevation_m"),
                            st["watch_stage_m"],
                            st["warning_stage_m"],
                            st["critical_stage_m"],
                            st["lon"],
                            st["lat"],
                        ),
                    )

                # Seed real OpenStreetMap WASH nodes (with real osm_node_id)
                for wp in wash_points:
                    cur.execute(
                        """
                        INSERT INTO wash_water_points (
                            point_code, osm_node_id, osm_url, basin_code, community_name,
                            state_name, source_type, status, operator, geom
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
                        ON CONFLICT (point_code) DO NOTHING
                        """,
                        (
                            wp["point_code"],
                            wp["osm_node_id"],
                            wp["osm_url"],
                            wp["basin_code"],
                            wp["community_name"],
                            wp["state_name"],
                            wp["source_type"],
                            wp["status"],
                            wp.get("operator", "OpenStreetMap Survey"),
                            wp["lon"],
                            wp["lat"],
                        ),
                    )
            conn.commit()

    def _init_sqlite(self) -> None:
        basins_gj, stations, wash_points = _load_seed_assets()
        with self._sqlite_connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS river_basins (
                    state_name TEXT PRIMARY KEY,
                    shape_iso TEXT,
                    basin_code TEXT NOT NULL,
                    authority TEXT NOT NULL,
                    color TEXT NOT NULL,
                    source TEXT NOT NULL,
                    geometry_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gauging_stations (
                    station_code TEXT PRIMARY KEY,
                    basin_code TEXT NOT NULL,
                    authority TEXT,
                    name TEXT NOT NULL,
                    river_name TEXT NOT NULL,
                    state_name TEXT NOT NULL,
                    elevation_m REAL,
                    zero_flow_datum_h0_m REAL,
                    rating_coeff_a REAL,
                    rating_exponent_b REAL,
                    rating_nse REAL,
                    watch_stage_m REAL NOT NULL,
                    warning_stage_m REAL NOT NULL,
                    critical_stage_m REAL NOT NULL,
                    lat REAL NOT NULL,
                    lon REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS stage_discharge_measurements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    station_code TEXT NOT NULL,
                    measured_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    stage_m REAL NOT NULL,
                    discharge_m3s REAL NOT NULL,
                    method TEXT NOT NULL DEFAULT 'csv_field_upload',
                    observer TEXT
                );
                CREATE TABLE IF NOT EXISTS telemetry_readings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    station_code TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    computed_q_m3s REAL,
                    climatology_mean_q REAL,
                    climatology_p75_q REAL,
                    rainfall_mm REAL DEFAULT 0.0,
                    is_forecast INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL DEFAULT 'copernicus_glofas_v4',
                    UNIQUE(station_code, recorded_at, source)
                );
                CREATE TABLE IF NOT EXISTS wash_water_points (
                    point_code TEXT PRIMARY KEY,
                    osm_node_id INTEGER UNIQUE,
                    osm_url TEXT,
                    basin_code TEXT NOT NULL,
                    community_name TEXT NOT NULL,
                    state_name TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    operator TEXT,
                    lat REAL NOT NULL,
                    lon REAL NOT NULL
                );
                """
            )
            for feat in basins_gj.get("features", []):
                p = feat["properties"]
                conn.execute(
                    """
                    INSERT OR IGNORE INTO river_basins
                    (state_name, shape_iso, basin_code, authority, color, source, geometry_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        p["state_name"],
                        p.get("shape_iso", ""),
                        p["basin_code"],
                        p["authority"],
                        p.get("color", "#0ea5e9"),
                        p.get("source", "geoBoundaries gbOpen NGA ADM1 (CC-BY 4.0)"),
                        json.dumps(feat["geometry"]),
                    ),
                )
            for st in stations:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO gauging_stations (
                        station_code, basin_code, authority, name, river_name, state_name,
                        elevation_m, watch_stage_m, warning_stage_m, critical_stage_m, lat, lon
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        st["station_code"],
                        st["basin_code"],
                        st.get("authority"),
                        st["name"],
                        st["river_name"],
                        st["state_name"],
                        st.get("elevation_m"),
                        st["watch_stage_m"],
                        st["warning_stage_m"],
                        st["critical_stage_m"],
                        st["lat"],
                        st["lon"],
                    ),
                )
            for wp in wash_points:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO wash_water_points (
                        point_code, osm_node_id, osm_url, basin_code, community_name,
                        state_name, source_type, status, operator, lat, lon
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        wp["point_code"],
                        wp["osm_node_id"],
                        wp["osm_url"],
                        wp["basin_code"],
                        wp["community_name"],
                        wp["state_name"],
                        wp["source_type"],
                        wp["status"],
                        wp.get("operator", "OpenStreetMap Survey"),
                        wp["lat"],
                        wp["lon"],
                    ),
                )
            conn.commit()

    def get_health_stats(self) -> Dict[str, Any]:
        self.initialize()
        if self.is_postgis:
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM river_basins")
                basins_n = cur.fetchone()["c"]
                cur.execute("SELECT COUNT(*) AS c FROM gauging_stations")
                stations_n = cur.fetchone()["c"]
                cur.execute("SELECT COUNT(*) AS c FROM wash_water_points")
                wash_n = cur.fetchone()["c"]
                cur.execute("SELECT COUNT(*) AS c FROM stage_discharge_measurements")
                sdm_n = cur.fetchone()["c"]
                cur.execute("SELECT COUNT(*) AS c FROM telemetry_readings")
                tel_n = cur.fetchone()["c"]
            return {
                "storage_engine": "postgis",
                "postgis_version": self.postgis_version,
                "basin_polygons_loaded": basins_n,
                "stations_loaded": stations_n,
                "wash_points_loaded": wash_n,
                "saved_field_measurements": sdm_n,
                "persisted_telemetry_rows": tel_n,
            }

        with self._sqlite_connect() as conn:
            basins_n = conn.execute("SELECT COUNT(*) FROM river_basins").fetchone()[0]
            stations_n = conn.execute("SELECT COUNT(*) FROM gauging_stations").fetchone()[0]
            wash_n = conn.execute("SELECT COUNT(*) FROM wash_water_points").fetchone()[0]
            sdm_n = conn.execute("SELECT COUNT(*) FROM stage_discharge_measurements").fetchone()[0]
            tel_n = conn.execute("SELECT COUNT(*) FROM telemetry_readings").fetchone()[0]
        return {
            "storage_engine": "sqlite",
            "storage_note": "Stateless preview DB (set DATABASE_URL to connect PostgreSQL/PostGIS)",
            "postgis_version": None,
            "basin_polygons_loaded": basins_n,
            "stations_loaded": stations_n,
            "wash_points_loaded": wash_n,
            "saved_field_measurements": sdm_n,
            "persisted_telemetry_rows": tel_n,
        }

    def get_basins_geojson(self) -> Dict[str, Any]:
        self.initialize()
        if self.is_postgis:
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT state_name, shape_iso, basin_code, authority, color, source,
                           ST_AsGeoJSON(geom) AS geom_json
                    FROM river_basins
                    ORDER BY state_name
                    """
                )
                rows = cur.fetchall()
            features = [
                {
                    "type": "Feature",
                    "geometry": json.loads(r["geom_json"]),
                    "properties": {
                        "state_name": r["state_name"],
                        "shape_iso": r["shape_iso"],
                        "basin_code": r["basin_code"],
                        "authority": r["authority"],
                        "color": r["color"],
                        "source": r["source"],
                    },
                }
                for r in rows
            ]
        else:
            with self._sqlite_connect() as conn:
                rows = conn.execute(
                    "SELECT state_name, shape_iso, basin_code, authority, color, source, geometry_json FROM river_basins ORDER BY state_name"
                ).fetchall()
            features = [
                {
                    "type": "Feature",
                    "geometry": json.loads(r["geometry_json"]),
                    "properties": {
                        "state_name": r["state_name"],
                        "shape_iso": r["shape_iso"],
                        "basin_code": r["basin_code"],
                        "authority": r["authority"],
                        "color": r["color"],
                        "source": r["source"],
                    },
                }
                for r in rows
            ]

        return {
            "type": "FeatureCollection",
            "metadata": {
                "source": "geoBoundaries gbOpen NGA ADM1 mapped to Nigerian RBDAs",
                "license": "CC-BY 4.0",
                "storage_engine": self.engine,
                "feature_count": len(features),
            },
            "features": features,
        }

    def get_stations(self) -> List[Dict[str, Any]]:
        self.initialize()
        if self.is_postgis:
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        gs.station_code, gs.basin_code, gs.authority, gs.name,
                        gs.river_name, gs.state_name,
                        gs.elevation_m::FLOAT AS elevation_m,
                        gs.zero_flow_datum_h0_m::FLOAT AS h0,
                        gs.rating_coeff_a::FLOAT AS rating_a,
                        gs.rating_exponent_b::FLOAT AS rating_b,
                        gs.rating_nse::FLOAT AS rating_nse,
                        gs.watch_stage_m::FLOAT AS watch_stage_m,
                        gs.warning_stage_m::FLOAT AS warning_stage_m,
                        gs.critical_stage_m::FLOAT AS critical_stage_m,
                        ST_Y(gs.geom) AS lat,
                        ST_X(gs.geom) AS lon,
                        (SELECT COUNT(*) FROM stage_discharge_measurements sdm WHERE sdm.station_id = gs.id) AS measurement_count
                    FROM gauging_stations gs
                    ORDER BY gs.station_code
                    """
                )
                return [dict(r) for r in cur.fetchall()]

        with self._sqlite_connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    gs.station_code, gs.basin_code, gs.authority, gs.name,
                    gs.river_name, gs.state_name, gs.elevation_m,
                    gs.zero_flow_datum_h0_m AS h0,
                    gs.rating_coeff_a AS rating_a,
                    gs.rating_exponent_b AS rating_b,
                    gs.rating_nse AS rating_nse,
                    gs.watch_stage_m, gs.warning_stage_m, gs.critical_stage_m,
                    gs.lat, gs.lon,
                    (SELECT COUNT(*) FROM stage_discharge_measurements sdm WHERE sdm.station_code = gs.station_code) AS measurement_count
                FROM gauging_stations gs
                ORDER BY gs.station_code
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def get_station_measurements(self, station_code: str) -> List[Dict[str, float]]:
        self.initialize()
        if self.is_postgis:
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT sdm.stage_m::FLOAT AS stage_m, sdm.discharge_m3s::FLOAT AS discharge_m3s
                    FROM stage_discharge_measurements sdm
                    JOIN gauging_stations gs ON gs.id = sdm.station_id
                    WHERE gs.station_code = %s
                    ORDER BY sdm.stage_m ASC
                    """,
                    (station_code,),
                )
                return [dict(r) for r in cur.fetchall()]

        with self._sqlite_connect() as conn:
            rows = conn.execute(
                "SELECT stage_m, discharge_m3s FROM stage_discharge_measurements WHERE station_code = ? ORDER BY stage_m ASC",
                (station_code,),
            ).fetchall()
            return [dict(r) for r in rows]

    def save_station_calibration(
        self,
        station_code: str,
        stages_m: Sequence[float],
        discharges_m3s: Sequence[float],
        a: float,
        b: float,
        h0: float,
        nse: float,
        method: str = "csv_field_upload",
        observer: str = "Web Workbench",
    ) -> bool:
        """Persist field stage-discharge measurements and calibrated curve parameters."""
        self.initialize()
        if self.is_postgis:
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT id FROM gauging_stations WHERE station_code = %s", (station_code,))
                row = cur.fetchone()
                if not row:
                    return False
                st_id = row["id"]
                cur.execute("DELETE FROM stage_discharge_measurements WHERE station_id = %s", (st_id,))
                for h, q in zip(stages_m, discharges_m3s):
                    cur.execute(
                        """
                        INSERT INTO stage_discharge_measurements (station_id, stage_m, discharge_m3s, method, observer)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (st_id, h, q, method, observer),
                    )
                cur.execute(
                    """
                    UPDATE gauging_stations
                    SET zero_flow_datum_h0_m = %s,
                        rating_coeff_a = %s,
                        rating_exponent_b = %s,
                        rating_nse = %s
                    WHERE id = %s
                    """,
                    (h0, a, b, nse, st_id),
                )
                conn.commit()
                return True

        with self._sqlite_connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM gauging_stations WHERE station_code = ?", (station_code,)
            ).fetchone()
            if not exists:
                return False
            conn.execute("DELETE FROM stage_discharge_measurements WHERE station_code = ?", (station_code,))
            conn.executemany(
                "INSERT INTO stage_discharge_measurements (station_code, stage_m, discharge_m3s, method, observer) VALUES (?, ?, ?, ?, ?)",
                [(station_code, h, q, method, observer) for h, q in zip(stages_m, discharges_m3s)],
            )
            conn.execute(
                """
                UPDATE gauging_stations
                SET zero_flow_datum_h0_m = ?, rating_coeff_a = ?, rating_exponent_b = ?, rating_nse = ?
                WHERE station_code = ?
                """,
                (h0, a, b, nse, station_code),
            )
            conn.commit()
            return True

    def upsert_glofas_telemetry(self, station_code: str, series: Sequence[Dict[str, Any]]) -> int:
        """Persist recent GloFAS daily discharge + rainfall observations into telemetry_readings."""
        self.initialize()
        tail = list(series)[-21:]  # last 21 days (observed + forecast)
        if not tail:
            return 0
        if self.is_postgis:
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT id FROM gauging_stations WHERE station_code = %s", (station_code,))
                row = cur.fetchone()
                if not row:
                    return 0
                st_id = row["id"]
                for item in tail:
                    cur.execute(
                        """
                        INSERT INTO telemetry_readings (
                            station_id, recorded_at, computed_q_m3s,
                            climatology_mean_q, climatology_p75_q, rainfall_mm, is_forecast, source
                        )
                        VALUES (%s, %s::timestamptz, %s, %s, %s, %s, %s, 'copernicus_glofas_v4')
                        ON CONFLICT (station_id, recorded_at, source)
                        DO UPDATE SET
                            computed_q_m3s = EXCLUDED.computed_q_m3s,
                            climatology_mean_q = EXCLUDED.climatology_mean_q,
                            climatology_p75_q = EXCLUDED.climatology_p75_q,
                            rainfall_mm = EXCLUDED.rainfall_mm,
                            is_forecast = EXCLUDED.is_forecast
                        """,
                        (
                            st_id,
                            f"{item['date']}T00:00:00Z",
                            item.get("discharge_m3s"),
                            item.get("mean_m3s"),
                            item.get("p75_m3s"),
                            item.get("rainfall_mm", 0.0),
                            bool(item.get("is_forecast", False)),
                        ),
                    )
                conn.commit()
                return len(tail)

        with self._sqlite_connect() as conn:
            for item in tail:
                conn.execute(
                    """
                    INSERT INTO telemetry_readings (
                        station_code, recorded_at, computed_q_m3s,
                        climatology_mean_q, climatology_p75_q, rainfall_mm, is_forecast, source
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'copernicus_glofas_v4')
                    ON CONFLICT(station_code, recorded_at, source)
                    DO UPDATE SET
                        computed_q_m3s = excluded.computed_q_m3s,
                        climatology_mean_q = excluded.climatology_mean_q,
                        climatology_p75_q = excluded.climatology_p75_q,
                        rainfall_mm = excluded.rainfall_mm,
                        is_forecast = excluded.is_forecast
                    """,
                    (
                        station_code,
                        f"{item['date']}T00:00:00Z",
                        item.get("discharge_m3s"),
                        item.get("mean_m3s"),
                        item.get("p75_m3s"),
                        item.get("rainfall_mm", 0.0),
                        1 if item.get("is_forecast") else 0,
                    ),
                )
            conn.commit()
            return len(tail)

    def get_wash_points_geojson(
        self,
        buffer_km: float = 50.0,
        station_alerts: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """
        Return real OpenStreetMap WASH water points as RFC 7946 GeoJSON with geodesic
        proximity to the nearest gauging station (PostGIS ST_DWithin/ST_Distance or SQLite Haversine).
        """
        self.initialize()
        alerts_map = station_alerts or {}
        features: List[Dict[str, Any]] = []

        if self.is_postgis:
            buffer_m = buffer_km * 1000.0
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        wp.point_code, wp.osm_node_id, wp.osm_url, wp.basin_code,
                        wp.community_name, wp.state_name, wp.source_type, wp.status, wp.operator,
                        ST_Y(wp.geom) AS lat,
                        ST_X(wp.geom) AS lon,
                        nearest.station_code AS nearest_station_code,
                        nearest.station_name AS nearest_station_name,
                        nearest.distance_km::FLOAT AS distance_km
                    FROM wash_water_points wp
                    LEFT JOIN LATERAL (
                        SELECT
                            gs.station_code,
                            gs.name AS station_name,
                            ROUND((ST_Distance(gs.geom::geography, wp.geom::geography) / 1000.0)::NUMERIC, 2) AS distance_km
                        FROM gauging_stations gs
                        WHERE ST_DWithin(gs.geom::geography, wp.geom::geography, %s)
                        ORDER BY gs.geom::geography <-> wp.geom::geography
                        LIMIT 1
                    ) nearest ON TRUE
                    ORDER BY nearest.distance_km ASC NULLS LAST, wp.point_code ASC
                    """,
                    (buffer_m,),
                )
                rows = cur.fetchall()
            for r in rows:
                st_code = r["nearest_station_code"]
                st_alert = alerts_map.get(st_code, "NORMAL") if st_code else None
                within_buf = st_code is not None
                features.append({
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                    "properties": {
                        "point_code": r["point_code"],
                        "osm_node_id": r["osm_node_id"],
                        "osm_url": r["osm_url"],
                        "basin_code": r["basin_code"],
                        "community_name": r["community_name"],
                        "state_name": r["state_name"],
                        "source_type": r["source_type"],
                        "status": r["status"],
                        "operator": r["operator"],
                        "within_gauge_buffer": within_buf,
                        "flood_exposure": within_buf and st_alert in ("WATCH", "WARNING", "CRITICAL"),
                        "nearest_station": (
                            {
                                "station_code": st_code,
                                "station_name": r["nearest_station_name"],
                                "distance_km": r["distance_km"],
                                "alert_level": st_alert,
                            }
                            if st_code
                            else None
                        ),
                    },
                })
        else:
            stations = self.get_stations()
            with self._sqlite_connect() as conn:
                rows = conn.execute("SELECT * FROM wash_water_points ORDER BY point_code").fetchall()
            for r in rows:
                nearest = None
                for st in stations:
                    dist = haversine_km(r["lat"], r["lon"], st["lat"], st["lon"])
                    if dist <= buffer_km:
                        if nearest is None or dist < nearest["distance_km"]:
                            nearest = {
                                "station_code": st["station_code"],
                                "station_name": st["name"],
                                "distance_km": round(dist, 2),
                                "alert_level": alerts_map.get(st["station_code"], "NORMAL"),
                            }
                features.append({
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                    "properties": {
                        "point_code": r["point_code"],
                        "osm_node_id": r["osm_node_id"],
                        "osm_url": r["osm_url"],
                        "basin_code": r["basin_code"],
                        "community_name": r["community_name"],
                        "state_name": r["state_name"],
                        "source_type": r["source_type"],
                        "status": r["status"],
                        "operator": r["operator"],
                        "within_gauge_buffer": nearest is not None,
                        "flood_exposure": nearest is not None and nearest["alert_level"] in ("WATCH", "WARNING", "CRITICAL"),
                        "nearest_station": nearest,
                    },
                })
            features.sort(
                key=lambda f: (
                    f["properties"]["nearest_station"]["distance_km"]
                    if f["properties"]["nearest_station"]
                    else 99999.0
                )
            )

        return {
            "type": "FeatureCollection",
            "metadata": {
                "source": "OpenStreetMap Nigeria water infrastructure nodes (ODbL)",
                "spatial_method": "PostGIS ST_DWithin(geography)" if self.is_postgis else "WGS84 Haversine (SQLite)",
                "buffer_km": buffer_km,
                "feature_count": len(features),
            },
            "features": features,
        }

    def get_basin_wash_scorecard(self) -> List[Dict[str, Any]]:
        """Spatial containment aggregation of real OSM water points per Nigerian RBDA."""
        self.initialize()
        if self.is_postgis:
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        rb.basin_code,
                        rb.authority,
                        COUNT(DISTINCT rb.state_name) AS states_covered,
                        COUNT(wp.id) AS total_water_points,
                        COUNT(wp.id) FILTER (WHERE wp.status = 'functional') AS functional_points,
                        ROUND(
                            100.0 * COUNT(wp.id) FILTER (WHERE wp.status = 'functional')
                            / NULLIF(COUNT(wp.id), 0),
                            1
                        )::FLOAT AS functionality_pct
                    FROM river_basins rb
                    LEFT JOIN wash_water_points wp
                      ON ST_Contains(rb.geom, wp.geom)
                    GROUP BY rb.basin_code, rb.authority
                    ORDER BY total_water_points DESC, rb.basin_code ASC
                    """
                )
                return [dict(r) for r in cur.fetchall()]

        with self._sqlite_connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    rb.basin_code,
                    rb.authority,
                    COUNT(DISTINCT rb.state_name) AS states_covered,
                    (SELECT COUNT(*) FROM wash_water_points wp WHERE wp.basin_code = rb.basin_code) AS total_water_points,
                    (SELECT COUNT(*) FROM wash_water_points wp WHERE wp.basin_code = rb.basin_code AND wp.status = 'functional') AS functional_points
                FROM river_basins rb
                GROUP BY rb.basin_code, rb.authority
                ORDER BY total_water_points DESC, rb.basin_code ASC
                """
            ).fetchall()
        out = []
        for r in rows:
            tot = r["total_water_points"]
            func = r["functional_points"]
            out.append({
                "basin_code": r["basin_code"],
                "authority": r["authority"],
                "states_covered": r["states_covered"],
                "total_water_points": tot,
                "functional_points": func,
                "functionality_pct": round(100.0 * func / tot, 1) if tot > 0 else None,
            })
        return out


store = CatchmentStore()
