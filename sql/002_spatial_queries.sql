-- Open Catchment DSS v2.0 — Production PostGIS Analytical Queries
-- Executed directly by backend/db.py when DATABASE_URL points to PostgreSQL/PostGIS.

-- 1. Geodesic Flood-Proximity Screening (ST_DWithin in true WGS84 geography meters)
SELECT
    wp.point_code,
    wp.osm_node_id,
    wp.osm_url,
    wp.basin_code,
    wp.community_name,
    wp.state_name,
    wp.source_type,
    wp.status,
    wp.operator,
    ST_Y(wp.geom) AS lat,
    ST_X(wp.geom) AS lon,
    nearest.station_code,
    nearest.station_name,
    nearest.distance_km
FROM wash_water_points wp
LEFT JOIN LATERAL (
    SELECT
        gs.station_code,
        gs.name AS station_name,
        ROUND((ST_Distance(gs.geom::geography, wp.geom::geography) / 1000.0)::NUMERIC, 2) AS distance_km
    FROM gauging_stations gs
    WHERE ST_DWithin(gs.geom::geography, wp.geom::geography, 50000)
    ORDER BY gs.geom::geography <-> wp.geom::geography
    LIMIT 1
) nearest ON TRUE
ORDER BY nearest.distance_km ASC NULLS LAST;

-- 2. Spatial Containment Scorecard: Count Real OSM Water Points Inside Each RBDA Polygon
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
    ) AS functionality_pct
FROM river_basins rb
LEFT JOIN wash_water_points wp
  ON ST_Contains(rb.geom, wp.geom)
GROUP BY rb.basin_code, rb.authority
ORDER BY total_water_points DESC;

-- 3. Export Official geoBoundaries State/RBDA Polygons as RFC 7946 GeoJSON
SELECT jsonb_build_object(
    'type', 'FeatureCollection',
    'features', COALESCE(jsonb_agg(
        jsonb_build_object(
            'type', 'Feature',
            'geometry', ST_AsGeoJSON(geom)::jsonb,
            'properties', jsonb_build_object(
                'state_name', state_name,
                'shape_iso', shape_iso,
                'basin_code', basin_code,
                'authority', authority,
                'color', color,
                'source', source
            )
        )
    ), '[]'::jsonb)
) AS geojson
FROM river_basins;
