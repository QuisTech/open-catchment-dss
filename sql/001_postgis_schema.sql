-- Open Catchment DSS v2.0 — PostgreSQL / PostGIS Spatial Schema
-- SRID 4326 (WGS 84) with GiST spatial indexing for official geoBoundaries
-- Nigeria state/RBDA polygons, hydrometric gauging stations, field rating-curve
-- calibrations, Copernicus GloFAS + AWS telemetry, and real OSM WASH water points.

CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- 1. Administrative & River Basin Development Authority (RBDA) Polygons
CREATE TABLE IF NOT EXISTS river_basins (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    state_name      VARCHAR(120) UNIQUE NOT NULL,
    shape_iso       VARCHAR(24),
    basin_code      VARCHAR(32) NOT NULL,
    authority       VARCHAR(160) NOT NULL,
    color           VARCHAR(16) NOT NULL DEFAULT '#0ea5e9',
    source          VARCHAR(160) NOT NULL DEFAULT 'geoBoundaries gbOpen NGA ADM1 (CC-BY 4.0)',
    geom            GEOMETRY(MultiPolygon, 4326) NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_river_basins_geom
    ON river_basins USING GIST (geom);

CREATE INDEX IF NOT EXISTS idx_river_basins_code
    ON river_basins (basin_code);

-- 2. Hydrometric Gauging Stations
CREATE TABLE IF NOT EXISTS gauging_stations (
    id                      UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    station_code            VARCHAR(40) UNIQUE NOT NULL,
    basin_code              VARCHAR(32) NOT NULL,
    authority               VARCHAR(160),
    name                    VARCHAR(160) NOT NULL,
    river_name              VARCHAR(120) NOT NULL,
    state_name              VARCHAR(80) NOT NULL,
    elevation_m             NUMERIC(8, 2),
    zero_flow_datum_h0_m    NUMERIC(8, 4),
    rating_coeff_a          NUMERIC(12, 5),
    rating_exponent_b       NUMERIC(8, 5),
    rating_nse              NUMERIC(8, 5),
    watch_stage_m           NUMERIC(8, 3) NOT NULL,
    warning_stage_m         NUMERIC(8, 3) NOT NULL,
    critical_stage_m        NUMERIC(8, 3) NOT NULL,
    geom                    GEOMETRY(Point, 4326) NOT NULL,
    metadata                JSONB NOT NULL DEFAULT '{}'::JSONB,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_gauging_stations_geom
    ON gauging_stations USING GIST (geom);

-- 3. Field Current-Meter Calibration Measurements (Stage-Discharge Pairs)
CREATE TABLE IF NOT EXISTS stage_discharge_measurements (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    station_id          UUID NOT NULL REFERENCES gauging_stations(id) ON DELETE CASCADE,
    measured_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    stage_m             NUMERIC(8, 3) NOT NULL CHECK (stage_m >= 0),
    discharge_m3s       NUMERIC(12, 4) NOT NULL CHECK (discharge_m3s > 0),
    method              VARCHAR(64) NOT NULL DEFAULT 'csv_field_upload',
    observer            VARCHAR(120),
    quality_flag        VARCHAR(24) NOT NULL DEFAULT 'verified'
);

CREATE INDEX IF NOT EXISTS idx_sdm_station_time
    ON stage_discharge_measurements (station_id, measured_at DESC);

-- 4. Continuous Hydrometric, Copernicus GloFAS & Open-Meteo Telemetry
CREATE TABLE IF NOT EXISTS telemetry_readings (
    id                  BIGSERIAL PRIMARY KEY,
    station_id          UUID NOT NULL REFERENCES gauging_stations(id) ON DELETE CASCADE,
    recorded_at         TIMESTAMPTZ NOT NULL,
    stage_m             NUMERIC(8, 3),
    computed_q_m3s      NUMERIC(12, 4),
    climatology_mean_q  NUMERIC(12, 4),
    climatology_p75_q   NUMERIC(12, 4),
    rainfall_mm         NUMERIC(8, 2) DEFAULT 0.00,
    is_forecast         BOOLEAN NOT NULL DEFAULT FALSE,
    source              VARCHAR(64) NOT NULL DEFAULT 'copernicus_glofas_v4',
    UNIQUE (station_id, recorded_at, source)
);

CREATE INDEX IF NOT EXISTS idx_telemetry_station_time
    ON telemetry_readings (station_id, recorded_at DESC);

-- 5. Real OpenStreetMap WASH Water-Access Infrastructure Nodes
CREATE TABLE IF NOT EXISTS wash_water_points (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    point_code          VARCHAR(48) UNIQUE NOT NULL,
    osm_node_id         BIGINT UNIQUE,
    osm_url             VARCHAR(256),
    basin_code          VARCHAR(32) NOT NULL,
    community_name      VARCHAR(200) NOT NULL,
    state_name          VARCHAR(80) NOT NULL,
    source_type         VARCHAR(64) NOT NULL,
    status              VARCHAR(32) NOT NULL CHECK (status IN ('functional', 'needs_repair', 'non_functional')),
    operator            VARCHAR(160) DEFAULT 'OpenStreetMap Survey',
    geom                GEOMETRY(Point, 4326) NOT NULL,
    last_verified_at    DATE NOT NULL DEFAULT CURRENT_DATE
);

CREATE INDEX IF NOT EXISTS idx_wash_water_points_geom
    ON wash_water_points USING GIST (geom);

CREATE INDEX IF NOT EXISTS idx_wash_water_points_status
    ON wash_water_points (status);
