"""Open Catchment DSS v2.0 — FastAPI Geospatial & Real-Time Hydrometric REST API."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.db import store
from backend.hydrometry import (
    compute_midsection_discharge,
    fit_rating_curve,
    parse_midsection_csv,
    parse_rating_curve_csv,
)
from backend.live_feeds import fetch_live_hydrology_batch
from backend.osm_overpass import NIGERIA_PRESET_BBOXES, fetch_osm_water_features

app = FastAPI(
    title="Open Catchment DSS API",
    description=(
        "Hydrological and WASH spatial decision support API backed by PostGIS/SQLite, "
        "Copernicus GloFAS v4 discharge forecasts, Open-Meteo rainfall, ISO 748 hydrometry, "
        "and OpenStreetMap Overpass."
    ),
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class RatingCurveRequest(BaseModel):
    stages_m: List[float] = Field(..., min_length=3, description="Observed water levels h (m)")
    discharges_m3s: List[float] = Field(..., min_length=3, description="Measured discharges Q (m^3/s)")
    fixed_h0_m: Optional[float] = Field(None, description="Optional fixed zero-flow datum h0 (m)")
    station_code: Optional[str] = Field(None, description="Optional station_code to persist calibration to DB")


class CrossSectionRequest(BaseModel):
    distances_m: List[float] = Field(..., min_length=3, description="Strictly increasing bank distances (m)")
    depths_m: List[float] = Field(..., min_length=3, description="Vertical depths (m)")
    mean_velocities_ms: List[float] = Field(..., min_length=3, description="Mean column velocities (m/s)")


@app.get("/api/health")
def health() -> Dict[str, Any]:
    stats = store.get_health_stats()
    return {
        "status": "ok",
        "service": "open-catchment-dss",
        "version": "2.0.0",
        "live_feeds": [
            "Copernicus/ECMWF GloFAS v4 (Open-Meteo Flood API)",
            "Open-Meteo Daily Precipitation API",
            "OpenStreetMap Overpass API",
        ],
        "osm_presets": list(NIGERIA_PRESET_BBOXES.keys()),
        **stats,
    }


@app.get("/api/basins")
def get_basins() -> Dict[str, Any]:
    """Return all 37 official geoBoundaries Nigeria ADM1/RBDA polygons as RFC 7946 GeoJSON."""
    return store.get_basins_geojson()


@app.get("/api/stations")
def get_stations(
    include_live: bool = Query(True, description="Fetch live Copernicus GloFAS discharge & Open-Meteo rainfall"),
    past_days: int = Query(90, ge=7, le=180),
    forecast_days: int = Query(10, ge=1, le=30),
    refresh: bool = Query(False, description="Bypass 15-min live feed TTL cache"),
    persist_telemetry: bool = Query(False, description="Persist fetched GloFAS telemetry snapshot into DB"),
) -> Dict[str, Any]:
    """Return Nigerian gauging stations from DB enriched with live Copernicus GloFAS hydrology."""
    stations = store.get_stations()
    live_map: Dict[str, Dict[str, Any]] = {}
    live_error: Optional[str] = None

    if include_live and stations:
        try:
            live_map = fetch_live_hydrology_batch(
                stations,
                past_days=past_days,
                forecast_days=forecast_days,
                force_refresh=refresh,
            )
            if persist_telemetry:
                for code, payload in live_map.items():
                    store.upsert_glofas_telemetry(code, payload.get("series", []))
        except Exception as exc:
            live_error = str(exc)

    features = []
    for st in stations:
        code = st["station_code"]
        live = live_map.get(code)
        saved_pairs = store.get_station_measurements(code)
        calibrated = None
        if st.get("rating_a") is not None and st.get("rating_b") is not None and st.get("h0") is not None:
            if len(saved_pairs) >= 3:
                rc = fit_rating_curve(
                    [p["stage_m"] for p in saved_pairs],
                    [p["discharge_m3s"] for p in saved_pairs],
                )
                calibrated = rc.__dict__
            else:
                sign = "-" if st["h0"] >= 0 else "+"
                calibrated = {
                    "a": st["rating_a"],
                    "b": st["rating_b"],
                    "h0": st["h0"],
                    "nse": st.get("rating_nse"),
                    "formula": f"Q = {st['rating_a']:.4f} * (h {sign} {abs(st['h0']):.3f})^{st['rating_b']:.4f}",
                    "curve_points": [],
                }

        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [st["lon"], st["lat"]]},
            "properties": {
                "station_code": code,
                "basin_code": st["basin_code"],
                "authority": st.get("authority"),
                "name": st["name"],
                "river_name": st["river_name"],
                "state_name": st["state_name"],
                "elevation_m": st.get("elevation_m"),
                "watch_stage_m": st["watch_stage_m"],
                "warning_stage_m": st["warning_stage_m"],
                "critical_stage_m": st["critical_stage_m"],
                "saved_measurements": saved_pairs,
                "rating_curve": calibrated,
                "live_hydrology": live,
            },
        })

    return {
        "type": "FeatureCollection",
        "metadata": {
            "storage_engine": store.engine,
            "live_feed_status": "ok" if (include_live and not live_error) else ("disabled" if not include_live else "error"),
            "live_feed_error": live_error,
            "station_count": len(features),
        },
        "features": features,
    }


@app.get("/api/wash-points")
def get_wash_points(
    buffer_km: float = Query(50.0, ge=1.0, le=250.0, description="Spatial proximity radius around river gauges (km)"),
    include_live_alerts: bool = Query(True, description="Annotate exposure against live GloFAS station alert levels"),
) -> Dict[str, Any]:
    """Return real OpenStreetMap Nigeria WASH water points with PostGIS ST_DWithin / geodesic proximity."""
    alerts: Dict[str, str] = {}
    if include_live_alerts:
        try:
            stations = store.get_stations()
            live_map = fetch_live_hydrology_batch(stations, past_days=90, forecast_days=10)
            alerts = {code: data.get("alert_level", "NORMAL") for code, data in live_map.items()}
        except Exception:
            alerts = {}
    return store.get_wash_points_geojson(buffer_km=buffer_km, station_alerts=alerts)


@app.get("/api/analytics/basin-scorecard")
def get_basin_scorecard() -> Dict[str, Any]:
    """Return per-RBDA real OSM water-point coverage via PostGIS ST_Contains (or SQLite rollup)."""
    rows = store.get_basin_wash_scorecard()
    return {
        "storage_engine": store.engine,
        "spatial_method": "PostGIS ST_Contains(rb.geom, wp.geom)" if store.is_postgis else "SQLite basin_code aggregation",
        "basins": rows,
    }


@app.post("/api/rating-curve/fit")
def api_fit_rating_curve(req: RatingCurveRequest) -> Dict[str, Any]:
    try:
        res = fit_rating_curve(req.stages_m, req.discharges_m3s, fixed_h0_m=req.fixed_h0_m)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    persisted = False
    if req.station_code:
        persisted = store.save_station_calibration(
            station_code=req.station_code,
            stages_m=req.stages_m,
            discharges_m3s=req.discharges_m3s,
            a=res.a,
            b=res.b,
            h0=res.h0,
            nse=res.nse,
            method="api_json_calibration",
        )
        if not persisted:
            raise HTTPException(status_code=404, detail=f"Unknown station_code: {req.station_code}")

    return {**res.__dict__, "persisted": persisted, "storage_engine": store.engine}


@app.post("/api/upload/rating-curve-csv")
async def api_upload_rating_curve_csv(
    file: UploadFile = File(...),
    station_code: Optional[str] = Form(None),
    fixed_h0_m: Optional[float] = Form(None),
) -> Dict[str, Any]:
    """Upload a real field CSV (stage_m, discharge_m3s), calibrate rating curve, and optionally persist to DB."""
    raw_bytes = await file.read()
    if len(raw_bytes) > 2_000_000:
        raise HTTPException(status_code=413, detail="CSV file exceeds 2 MB limit.")
    try:
        text = raw_bytes.decode("utf-8", errors="replace")
        stages, discharges = parse_rating_curve_csv(text)
        res = fit_rating_curve(stages, discharges, fixed_h0_m=fixed_h0_m)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    persisted = False
    if station_code and station_code.strip():
        persisted = store.save_station_calibration(
            station_code=station_code.strip(),
            stages_m=stages,
            discharges_m3s=discharges,
            a=res.a,
            b=res.b,
            h0=res.h0,
            nse=res.nse,
            method="csv_field_upload",
        )
        if not persisted:
            raise HTTPException(status_code=404, detail=f"Unknown station_code: {station_code}")

    return {
        "filename": file.filename,
        "rows_parsed": len(stages),
        "pairs": [{"stage_m": h, "discharge_m3s": q} for h, q in zip(stages, discharges)],
        "persisted": persisted,
        "station_code": station_code.strip() if station_code and station_code.strip() else None,
        "storage_engine": store.engine,
        **res.__dict__,
    }


@app.post("/api/hydrometry/midsection")
def api_midsection(req: CrossSectionRequest) -> Dict[str, Any]:
    try:
        return compute_midsection_discharge(req.distances_m, req.depths_m, req.mean_velocities_ms)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/upload/midsection-csv")
async def api_upload_midsection_csv(file: UploadFile = File(...)) -> Dict[str, Any]:
    """Upload a field ISO 748 cross-section CSV (distance_m, depth_m, velocity_ms) and compute discharge Q."""
    raw_bytes = await file.read()
    if len(raw_bytes) > 2_000_000:
        raise HTTPException(status_code=413, detail="CSV file exceeds 2 MB limit.")
    try:
        text = raw_bytes.decode("utf-8", errors="replace")
        distances, depths, velocities = parse_midsection_csv(text)
        res = compute_midsection_discharge(distances, depths, velocities)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return {"filename": file.filename, **res}


@app.get("/api/osm/waterways")
def api_osm_waterways(
    preset: Optional[str] = Query(None, description="Preset area: sokoto_rima, abeokuta_ogun, makurdi_benue, abuja_usuma, lokoja_confluence"),
    south: Optional[float] = None,
    west: Optional[float] = None,
    north: Optional[float] = None,
    east: Optional[float] = None,
) -> Dict[str, Any]:
    if preset:
        if preset not in NIGERIA_PRESET_BBOXES:
            raise HTTPException(status_code=400, detail=f"Unknown preset. Choose from: {list(NIGERIA_PRESET_BBOXES)}")
        south, west, north, east = NIGERIA_PRESET_BBOXES[preset]
    elif None in (south, west, north, east):
        raise HTTPException(status_code=400, detail="Provide either `preset` or all of south, west, north, east.")

    try:
        return fetch_osm_water_features(south, west, north, east)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


# Serve interactive Web GIS frontend when running via Uvicorn / Docker locally
_public_dir = Path(__file__).resolve().parent.parent / "public"
if _public_dir.exists():
    app.mount("/", StaticFiles(directory=str(_public_dir), html=True), name="public")
