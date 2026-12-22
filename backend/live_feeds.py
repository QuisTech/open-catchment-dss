"""
Open Catchment DSS v2.0 — Real-Time Copernicus/ECMWF GloFAS v4 & Open-Meteo Feeds.

Queries real daily river discharge (m^3/s) + 10-day flood forecast from the
Copernicus Emergency Management Service GloFAS v4 API (via Open-Meteo Flood API)
and daily catchment rainfall (mm) from the Open-Meteo Weather API.
Zero synthetic telemetry; zero API key required.
"""

from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

GLOFAS_API_URL = "https://flood-api.open-meteo.com/v1/flood"
WEATHER_API_URL = "https://api.open-meteo.com/v1/forecast"
USER_AGENT = "OpenCatchmentDSS/2.0 (https://github.com/QuisTech/open-catchment-dss)"

# 15-minute in-memory TTL cache to respect upstream fair use while staying live
_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
CACHE_TTL_SECONDS = 900


def _http_get_json(url: str, timeout: int = 15) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def classify_glofas_flow_status(
    current_q: Optional[float],
    forecast_peak_q: Optional[float],
    seasonal_p75_q: Optional[float],
    seasonal_peak_q: Optional[float],
) -> str:
    """
    Classify live hydrological flow state objectively against the station's observed
    90-day seasonal flow regime (p75 and peak) plus incoming 10-day GloFAS forecast surge.
    """
    candidates = [v for v in (current_q, forecast_peak_q) if v is not None]
    if not candidates:
        return "NO_DATA"
    active_q = max(candidates)

    # Guard against near-dry seasonal streams
    if active_q < 2.0:
        return "NORMAL"

    p75 = seasonal_p75_q if (seasonal_p75_q is not None and seasonal_p75_q > 0) else None
    peak = seasonal_peak_q if (seasonal_peak_q is not None and seasonal_peak_q > 0) else None

    if peak is not None and p75 is not None and active_q >= peak * 0.90 and active_q >= p75 * 1.25:
        return "CRITICAL"
    if p75 is not None and active_q >= p75 * 1.15:
        return "WARNING"
    if p75 is not None and active_q >= p75:
        return "WATCH"
    if (
        current_q is not None
        and forecast_peak_q is not None
        and current_q > 5.0
        and forecast_peak_q >= current_q * 1.35
        and (p75 is None or forecast_peak_q >= p75 * 0.50)
    ):
        return "WATCH"
    return "NORMAL"


def parse_glofas_and_weather_series(
    glofas_row: Dict[str, Any],
    weather_row: Optional[Dict[str, Any]] = None,
    today_iso: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Combine a GloFAS daily payload and an Open-Meteo precipitation payload into
    a unified hydrological time series + summary statistics.
    """
    daily = glofas_row.get("daily") or {}
    times: List[str] = list(daily.get("time") or [])
    q_list: List[Optional[float]] = list(daily.get("river_discharge") or [])
    q_mean_list: List[Optional[float]] = list(daily.get("river_discharge_mean") or [])
    q_p75_list: List[Optional[float]] = list(daily.get("river_discharge_p75") or [])
    q_max_list: List[Optional[float]] = list(daily.get("river_discharge_max") or [])

    rain_map: Dict[str, float] = {}
    if weather_row and isinstance(weather_row.get("daily"), dict):
        wd = weather_row["daily"]
        for t, p in zip(wd.get("time") or [], wd.get("precipitation_sum") or []):
            if p is not None:
                rain_map[str(t)] = float(p)

    today_str = today_iso or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    series: List[Dict[str, Any]] = []
    past_qs: List[Tuple[str, float]] = []
    forecast_qs: List[Tuple[str, float]] = []
    observed_rain_mm = 0.0
    forecast_rain_mm = 0.0

    today_q: Optional[float] = None
    today_mean: Optional[float] = None
    today_p75: Optional[float] = None
    today_max: Optional[float] = None

    for idx, dt_str in enumerate(times):
        q = q_list[idx] if idx < len(q_list) else None
        qm = q_mean_list[idx] if idx < len(q_mean_list) else None
        qp75 = q_p75_list[idx] if idx < len(q_p75_list) else None
        qmax = q_max_list[idx] if idx < len(q_max_list) else None
        rain = rain_map.get(dt_str, 0.0)
        is_fc = dt_str > today_str

        if q is not None:
            if is_fc:
                forecast_qs.append((dt_str, float(q)))
            else:
                past_qs.append((dt_str, float(q)))

        if is_fc:
            forecast_rain_mm += rain
        else:
            observed_rain_mm += rain

        if dt_str == today_str:
            today_q = float(q) if q is not None else None
            today_mean = float(qm) if qm is not None else None
            today_p75 = float(qp75) if qp75 is not None else None
            today_max = float(qmax) if qmax is not None else None

        series.append({
            "date": dt_str,
            "discharge_m3s": round(float(q), 3) if q is not None else None,
            "mean_m3s": round(float(qm), 3) if qm is not None else None,
            "p75_m3s": round(float(qp75), 3) if qp75 is not None else None,
            "max_m3s": round(float(qmax), 3) if qmax is not None else None,
            "rainfall_mm": round(rain, 2),
            "is_forecast": is_fc,
        })

    # Fallback to latest non-null observed day if exact UTC date isn't present
    if today_q is None and past_qs:
        today_q = past_qs[-1][1]
        for row in reversed(series):
            if not row["is_forecast"] and row["discharge_m3s"] is not None:
                today_mean = row["mean_m3s"]
                today_p75 = row["p75_m3s"]
                today_max = row["max_m3s"]
                break

    obs_peak_date, obs_peak_q = max(past_qs, key=lambda x: x[1]) if past_qs else ("", 0.0)
    fc_peak_date, fc_peak_q = max(forecast_qs, key=lambda x: x[1]) if forecast_qs else ("", today_q or 0.0)

    # Trapezoidal runoff volume across observed window (daily intervals = 86,400 s)
    vol_m3 = 0.0
    for i in range(len(past_qs) - 1):
        vol_m3 += 0.5 * (past_qs[i][1] + past_qs[i + 1][1]) * 86400.0

    # Compute observed seasonal 75th percentile from the full observed window
    sorted_obs = sorted(q for _, q in past_qs)
    if sorted_obs:
        p75_idx = min(len(sorted_obs) - 1, int(0.75 * (len(sorted_obs) - 1)))
        seasonal_p75 = sorted_obs[p75_idx]
    else:
        seasonal_p75 = today_p75

    alert_level = classify_glofas_flow_status(
        current_q=today_q,
        forecast_peak_q=fc_peak_q,
        seasonal_p75_q=seasonal_p75,
        seasonal_peak_q=obs_peak_q,
    )

    anomaly_pct = None
    if today_q is not None and today_mean is not None and today_mean > 0.01:
        anomaly_pct = round(((today_q - today_mean) / today_mean) * 100.0, 1)

    return {
        "source": "Copernicus / ECMWF GloFAS v4 (via Open-Meteo Flood API) + Open-Meteo Precipitation",
        "fetched_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "glofas_grid_lat": glofas_row.get("latitude"),
        "glofas_grid_lon": glofas_row.get("longitude"),
        "today_date": today_str,
        "latest_discharge_m3s": round(today_q, 2) if today_q is not None else None,
        "climatology_mean_m3s": round(today_mean, 2) if today_mean is not None else None,
        "climatology_p75_m3s": round(seasonal_p75, 2) if seasonal_p75 is not None else None,
        "anomaly_vs_mean_pct": anomaly_pct,
        "observed_peak_m3s": round(obs_peak_q, 2),
        "observed_peak_date": obs_peak_date,
        "forecast_peak_m3s": round(fc_peak_q, 2),
        "forecast_peak_date": fc_peak_date,
        "observed_rainfall_mm": round(observed_rain_mm, 1),
        "forecast_rainfall_7d_mm": round(forecast_rain_mm, 1),
        "observed_runoff_volume_mcm": round(vol_m3 / 1_000_000.0, 2),
        "alert_level": alert_level,
        "series": series,
    }


def fetch_live_hydrology_batch(
    stations: Sequence[Dict[str, Any]],
    past_days: int = 90,
    forecast_days: int = 10,
    force_refresh: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """
    Fetch real live GloFAS discharge + Open-Meteo rainfall for all stations in ONE batch.
    Returns mapping of {station_code: parsed_hydrology_dict}.
    """
    cache_key = f"{','.join(s['station_code'] for s in stations)}:{past_days}:{forecast_days}"
    now = time.time()
    if not force_refresh and cache_key in _CACHE:
        ts, payload = _CACHE[cache_key]
        if now - ts < CACHE_TTL_SECONDS:
            return payload

    if not stations:
        return {}

    lats = ",".join(str(s["lat"]) for s in stations)
    lons = ",".join(str(s["lon"]) for s in stations)

    glofas_url = (
        f"{GLOFAS_API_URL}?latitude={lats}&longitude={lons}"
        f"&daily=river_discharge,river_discharge_mean,river_discharge_p75,river_discharge_max"
        f"&past_days={past_days}&forecast_days={forecast_days}"
    )
    weather_url = (
        f"{WEATHER_API_URL}?latitude={lats}&longitude={lons}"
        f"&daily=precipitation_sum&past_days={min(past_days, 30)}&forecast_days=7&timezone=UTC"
    )

    glofas_raw = _http_get_json(glofas_url, timeout=18)
    glofas_rows = glofas_raw if isinstance(glofas_raw, list) else [glofas_raw]

    try:
        weather_raw = _http_get_json(weather_url, timeout=15)
        weather_rows = weather_raw if isinstance(weather_raw, list) else [weather_raw]
    except Exception:
        weather_rows = [None] * len(stations)

    out: Dict[str, Dict[str, Any]] = {}
    for idx, st in enumerate(stations):
        g_row = glofas_rows[idx] if idx < len(glofas_rows) else {}
        w_row = weather_rows[idx] if idx < len(weather_rows) else None
        out[st["station_code"]] = parse_glofas_and_weather_series(g_row, w_row)

    _CACHE[cache_key] = (now, out)
    return out
