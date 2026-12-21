"""
Open Catchment DSS — Core Hydrometry & Spatial Hydrology Engine.

Implements WMO / ISO-aligned hydrological computations using pure standard-library math:
  1. Power-law stage-discharge rating curve calibration: Q = a * (h - h0)^b
     with zero-flow datum (h0) optimization, R^2, RMSE, and Nash-Sutcliffe Efficiency (NSE).
  2. ISO 748 mid-section current-meter cross-section discharge computation.
  3. Storm hydrograph analysis, trapezoidal runoff volume, and flood stage alert classification.
  4. WGS84 geodesic Haversine distance & WASH flood-proximity screening.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional, Sequence, Tuple


@dataclass
class RatingCurveResult:
    a: float
    b: float
    h0: float
    r_squared: float
    nse: float
    rmse_m3s: float
    sample_count: int
    formula: str
    curve_points: List[Dict[str, float]]


def _fit_log_linear(stages: Sequence[float], discharges: Sequence[float], h0: float) -> Tuple[float, float, float, float, float]:
    """Fit Q = a * (h - h0)^b via ordinary least squares in log-log space."""
    xs = [math.log(h - h0) for h in stages]
    ys = [math.log(q) for q in discharges]
    n = len(xs)
    x_mean = sum(xs) / n
    y_mean = sum(ys) / n

    sxx = sum((x - x_mean) ** 2 for x in xs)
    if sxx <= 1e-12:
        raise ValueError("Stage values must contain variation to fit a rating curve.")

    sxy = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys))
    b = sxy / sxx
    ln_a = y_mean - b * x_mean
    a = math.exp(ln_a)

    # Goodness-of-fit in physical discharge space (m^3/s)
    preds = [a * ((h - h0) ** b) for h in stages]
    q_mean = sum(discharges) / n
    ss_res = sum((q - qp) ** 2 for q, qp in zip(discharges, preds))
    ss_tot = sum((q - q_mean) ** 2 for q in discharges)

    nse = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-12 else 1.0
    rmse = math.sqrt(ss_res / n)

    # Log-space R^2
    ss_res_log = sum((y - (ln_a + b * x)) ** 2 for x, y in zip(xs, ys))
    ss_tot_log = sum((y - y_mean) ** 2 for y in ys)
    r_sq = 1.0 - (ss_res_log / ss_tot_log) if ss_tot_log > 1e-12 else 1.0

    return a, b, r_sq, nse, rmse


def fit_rating_curve(
    stages_m: Sequence[float],
    discharges_m3s: Sequence[float],
    fixed_h0_m: Optional[float] = None,
    curve_steps: int = 25,
) -> RatingCurveResult:
    """
    Calibrate a stage-discharge rating curve Q = a * (h - h0)^b.

    If `fixed_h0_m` is None, searches candidate zero-flow datum values below
    min(stages_m) to maximize Nash-Sutcliffe Efficiency (NSE) in discharge space.
    """
    if len(stages_m) != len(discharges_m3s):
        raise ValueError("stages_m and discharges_m3s must have equal length.")
    if len(stages_m) < 3:
        raise ValueError("At least 3 stage-discharge pairs are required for calibration.")
    if any(q <= 0 for q in discharges_m3s):
        raise ValueError("All discharge measurements must be strictly positive (m^3/s).")

    min_h = min(stages_m)
    max_h = max(stages_m)

    if fixed_h0_m is not None:
        if fixed_h0_m >= min_h:
            raise ValueError(f"fixed_h0_m ({fixed_h0_m}) must be less than minimum stage ({min_h}).")
        best_h0 = float(fixed_h0_m)
        best_a, best_b, best_r2, best_nse, best_rmse = _fit_log_linear(stages_m, discharges_m3s, best_h0)
    else:
        # Coarse-to-fine search over realistic zero-flow datum range
        lower = max(-2.0, min_h - 3.0)
        upper = min_h - 0.02
        best_tuple = None

        def _scan(lo: float, hi: float, steps: int):
            nonlocal best_tuple
            span = hi - lo
            for i in range(steps + 1):
                cand_h0 = lo + (span * i / steps)
                if cand_h0 >= min_h - 1e-4:
                    continue
                try:
                    a, b, r2, nse, rmse = _fit_log_linear(stages_m, discharges_m3s, cand_h0)
                    if b <= 0.2 or b > 6.0:
                        continue
                    if best_tuple is None or nse > best_tuple[4]:
                        best_tuple = (cand_h0, a, b, r2, nse, rmse)
                except ValueError:
                    continue

        _scan(lower, upper, 120)
        if best_tuple is None:
            cand_h0 = min(0.0, min_h - 0.05)
            a, b, r2, nse, rmse = _fit_log_linear(stages_m, discharges_m3s, cand_h0)
            best_tuple = (cand_h0, a, b, r2, nse, rmse)
        else:
            # Fine refinement around best h0
            c = best_tuple[0]
            _scan(max(lower, c - 0.15), min(upper, c + 0.15), 100)

        best_h0, best_a, best_b, best_r2, best_nse, best_rmse = best_tuple

    # Generate smooth fitted rating curve points across observed range (+15% extrapolation)
    h_start = max(best_h0 + 0.05, min_h * 0.9)
    h_end = max_h * 1.15
    points: List[Dict[str, float]] = []
    for i in range(curve_steps):
        h_val = h_start + (h_end - h_start) * i / max(1, curve_steps - 1)
        q_val = best_a * ((h_val - best_h0) ** best_b)
        points.append({"stage_m": round(h_val, 3), "discharge_m3s": round(q_val, 3)})

    sign = "-" if best_h0 >= 0 else "+"
    formula = f"Q = {best_a:.4f} * (h {sign} {abs(best_h0):.3f})^{best_b:.4f}"

    return RatingCurveResult(
        a=round(best_a, 5),
        b=round(best_b, 5),
        h0=round(best_h0, 4),
        r_squared=round(best_r2, 5),
        nse=round(best_nse, 5),
        rmse_m3s=round(best_rmse, 4),
        sample_count=len(stages_m),
        formula=formula,
        curve_points=points,
    )


def evaluate_rating_curve(stage_m: float, a: float, b: float, h0: float) -> float:
    """Compute instantaneous discharge Q (m^3/s) from river stage h (m)."""
    effective_head = stage_m - h0
    if effective_head <= 0:
        return 0.0
    return a * (effective_head ** b)


def compute_midsection_discharge(
    distances_m: Sequence[float],
    depths_m: Sequence[float],
    mean_velocities_ms: Sequence[float],
) -> Dict[str, object]:
    """
    Compute total river discharge using the ISO 748 / WMO mid-section current-meter method.
    distances_m must be strictly increasing from left bank to right bank.
    """
    n = len(distances_m)
    if not (n == len(depths_m) == len(mean_velocities_ms)):
        raise ValueError("distances_m, depths_m, and mean_velocities_ms must match in length.")
    if n < 3:
        raise ValueError("At least 3 cross-section verticals (including banks) are required.")
    if any(distances_m[i + 1] <= distances_m[i] for i in range(n - 1)):
        raise ValueError("distances_m must be strictly increasing across the channel.")
    if any(d < 0 for d in depths_m) or any(v < 0 for v in mean_velocities_ms):
        raise ValueError("Depths and velocities must be non-negative.")

    panels: List[Dict[str, float]] = []
    total_area = 0.0
    total_q = 0.0

    for i in range(n):
        if i == 0:
            width = (distances_m[1] - distances_m[0]) / 2.0
        elif i == n - 1:
            width = (distances_m[-1] - distances_m[-2]) / 2.0
        else:
            width = (distances_m[i + 1] - distances_m[i - 1]) / 2.0

        area = width * depths_m[i]
        q_panel = area * mean_velocities_ms[i]
        total_area += area
        total_q += q_panel

        panels.append({
            "station_m": round(distances_m[i], 3),
            "width_m": round(width, 3),
            "depth_m": round(depths_m[i], 3),
            "velocity_ms": round(mean_velocities_ms[i], 3),
            "area_m2": round(area, 3),
            "discharge_m3s": round(q_panel, 4),
        })

    mean_velocity = total_q / total_area if total_area > 0 else 0.0
    channel_width = distances_m[-1] - distances_m[0]

    return {
        "total_discharge_m3s": round(total_q, 4),
        "total_area_m2": round(total_area, 3),
        "channel_width_m": round(channel_width, 3),
        "mean_velocity_ms": round(mean_velocity, 4),
        "vertical_count": n,
        "panels": panels,
    }


def classify_flood_alert(
    stage_m: float,
    watch_stage_m: float,
    warning_stage_m: float,
    critical_stage_m: float,
) -> str:
    """Classify hydrometric flood alert tier from current water level."""
    if stage_m >= critical_stage_m:
        return "CRITICAL"
    if stage_m >= warning_stage_m:
        return "WARNING"
    if stage_m >= watch_stage_m:
        return "WATCH"
    return "NORMAL"


def analyze_hydrograph(
    readings: Sequence[Dict[str, object]],
    a: float,
    b: float,
    h0: float,
    watch_stage_m: float,
    warning_stage_m: float,
    critical_stage_m: float,
) -> Dict[str, object]:
    """
    Analyze a time-series hydrograph (stage + rainfall) and compute peak discharge,
    storm runoff volume (trapezoidal integration), and alert status.
    """
    if not readings:
        raise ValueError("readings must contain at least one observation.")

    enriched: List[Dict[str, object]] = []
    parsed_times: List[datetime] = []
    q_series: List[float] = []

    peak_stage = -1.0
    peak_q = -1.0
    peak_time = ""
    total_rain_mm = 0.0

    for r in readings:
        ts_str = str(r["recorded_at"])
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        stage = float(r["stage_m"])
        rain = float(r.get("rainfall_mm", 0.0))
        q = evaluate_rating_curve(stage, a, b, h0)
        alert = classify_flood_alert(stage, watch_stage_m, warning_stage_m, critical_stage_m)

        parsed_times.append(dt)
        q_series.append(q)
        total_rain_mm += rain

        if q > peak_q:
            peak_q = q
            peak_stage = stage
            peak_time = ts_str

        enriched.append({
            "recorded_at": ts_str,
            "stage_m": round(stage, 3),
            "discharge_m3s": round(q, 3),
            "rainfall_mm": round(rain, 2),
            "alert_level": alert,
        })

    # Trapezoidal runoff volume integration in cubic meters (m^3)
    volume_m3 = 0.0
    for i in range(len(q_series) - 1):
        dt_sec = max(0.0, (parsed_times[i + 1] - parsed_times[i]).total_seconds())
        volume_m3 += 0.5 * (q_series[i] + q_series[i + 1]) * dt_sec

    latest = enriched[-1]
    return {
        "latest_stage_m": latest["stage_m"],
        "latest_discharge_m3s": latest["discharge_m3s"],
        "current_alert_level": latest["alert_level"],
        "peak_stage_m": round(peak_stage, 3),
        "peak_discharge_m3s": round(peak_q, 3),
        "peak_recorded_at": peak_time,
        "total_rainfall_mm": round(total_rain_mm, 2),
        "total_runoff_volume_m3": round(volume_m3, 1),
        "total_runoff_volume_mcm": round(volume_m3 / 1_000_000.0, 4),
        "series": enriched,
    }


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in kilometers between two WGS84 points."""
    r_earth = 6371.0088
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    h = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * r_earth * math.asin(min(1.0, math.sqrt(h)))


def parse_rating_curve_csv(csv_text: str) -> Tuple[List[float], List[float]]:
    """
    Parse a field rating-curve CSV containing stage (m) and discharge (m^3/s) columns.
    Supports optional header row, UTF-8 BOM, and comment lines starting with '#'.
    """
    import csv
    import io

    cleaned = csv_text.lstrip("\ufeff").strip()
    if not cleaned:
        raise ValueError("Uploaded CSV is empty.")

    stages: List[float] = []
    discharges: List[float] = []
    reader = csv.reader(io.StringIO(cleaned))
    for line_no, row in enumerate(reader, start=1):
        if not row or all(not c.strip() for c in row):
            continue
        first = row[0].strip()
        if first.startswith("#"):
            continue
        if len(row) < 2:
            raise ValueError(f"Line {line_no}: expected at least 2 columns (stage_m, discharge_m3s).")
        try:
            h = float(row[0].strip())
            q = float(row[1].strip())
        except ValueError:
            if not stages:
                continue  # header row (even after leading '#' comment lines)
            raise ValueError(f"Line {line_no}: non-numeric value encountered ({row[:2]}).")
        stages.append(h)
        discharges.append(q)

    if len(stages) < 3:
        raise ValueError("CSV must contain at least 3 valid numeric (stage_m, discharge_m3s) rows.")
    return stages, discharges


def parse_midsection_csv(csv_text: str) -> Tuple[List[float], List[float], List[float]]:
    """
    Parse an ISO 748 field cross-section CSV with columns:
    distance_m, depth_m, velocity_ms (optional header row supported).
    """
    import csv
    import io

    cleaned = csv_text.lstrip("\ufeff").strip()
    if not cleaned:
        raise ValueError("Uploaded CSV is empty.")

    distances: List[float] = []
    depths: List[float] = []
    velocities: List[float] = []
    reader = csv.reader(io.StringIO(cleaned))
    for line_no, row in enumerate(reader, start=1):
        if not row or all(not c.strip() for c in row):
            continue
        first = row[0].strip()
        if first.startswith("#"):
            continue
        if len(row) < 3:
            raise ValueError(f"Line {line_no}: expected 3 columns (distance_m, depth_m, velocity_ms).")
        try:
            d = float(row[0].strip())
            z = float(row[1].strip())
            v = float(row[2].strip())
        except ValueError:
            if not distances:
                continue
            raise ValueError(f"Line {line_no}: non-numeric value encountered ({row[:3]}).")
        distances.append(d)
        depths.append(z)
        velocities.append(v)

    if len(distances) < 3:
        raise ValueError("CSV must contain at least 3 valid cross-section verticals.")
    return distances, depths, velocities
