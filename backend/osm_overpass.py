"""
Open Catchment DSS v2.0 — Live OpenStreetMap Overpass API Client.

Fetches real-time OpenStreetMap waterways (rivers, streams) and WASH water-access
nodes for Nigerian study areas and outputs valid RFC 7946 GeoJSON FeatureCollections.
Prioritizes responsive mirrors and returns honest errors if upstream Overpass is unavailable.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Dict, List, Tuple

OVERPASS_ENDPOINTS = (
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.osm.ch/api/interpreter",
)

# Pre-configured Nigerian hydrological & HOT mapping windows (south, west, north, east)
NIGERIA_PRESET_BBOXES: Dict[str, Tuple[float, float, float, float]] = {
    "sokoto_rima": (12.98, 5.18, 13.10, 5.32),
    "abeokuta_ogun": (7.10, 3.28, 7.22, 3.42),
    "makurdi_benue": (7.68, 8.48, 7.78, 8.60),
    "abuja_usuma": (9.00, 7.38, 9.12, 7.52),
    "lokoja_confluence": (7.74, 6.68, 7.86, 6.80),
}


def build_overpass_query(south: float, west: float, north: float, east: float) -> str:
    """Build a fast indexed Overpass QL query (no regex scans) for waterways and water points."""
    bbox = f"{south},{west},{north},{east}"
    return (
        f"[out:json][timeout:14];"
        f"("
        f'way["waterway"]({bbox});'
        f'node["amenity"="drinking_water"]({bbox});'
        f'node["man_made"="water_well"]({bbox});'
        f'node["man_made"="water_tower"]({bbox});'
        f");"
        f"out geom qt;"
    )


def overpass_to_geojson(payload: Dict[str, object], mirror: str = "OpenStreetMap Overpass API") -> Dict[str, object]:
    """Convert raw Overpass JSON elements (with geometry) into a GeoJSON FeatureCollection."""
    features: List[Dict[str, object]] = []
    elements = payload.get("elements", [])
    if not isinstance(elements, list):
        elements = []

    for el in elements:
        el_type = el.get("type")
        tags = el.get("tags") or {}
        if el_type == "way" and el.get("geometry"):
            coords = [[pt["lon"], pt["lat"]] for pt in el["geometry"] if "lon" in pt and "lat" in pt]
            if len(coords) >= 2:
                features.append({
                    "type": "Feature",
                    "id": f"way/{el.get('id')}",
                    "geometry": {"type": "LineString", "coordinates": coords},
                    "properties": {
                        "osm_id": el.get("id"),
                        "osm_type": "way",
                        "osm_url": f"https://www.openstreetmap.org/way/{el.get('id')}",
                        "feature_class": "waterway",
                        "waterway": tags.get("waterway", "stream"),
                        "name": tags.get("name", "Unnamed Waterway"),
                    },
                })
        elif el_type == "node" and "lon" in el and "lat" in el:
            features.append({
                "type": "Feature",
                "id": f"node/{el.get('id')}",
                "geometry": {"type": "Point", "coordinates": [el["lon"], el["lat"]]},
                "properties": {
                    "osm_id": el.get("id"),
                    "osm_type": "node",
                    "osm_url": f"https://www.openstreetmap.org/node/{el.get('id')}",
                    "feature_class": "osm_water_point",
                    "amenity": tags.get("amenity") or tags.get("man_made") or "water_point",
                    "name": tags.get("name", "OSM Water Point"),
                },
            })

    return {
        "type": "FeatureCollection",
        "metadata": {
            "source": f"Live OpenStreetMap Overpass ({mirror})",
            "license": "ODbL (© OpenStreetMap contributors)",
            "feature_count": len(features),
        },
        "features": features,
    }


def fetch_osm_water_features(
    south: float,
    west: float,
    north: float,
    east: float,
    timeout_sec: int = 14,
) -> Dict[str, object]:
    """Query live OpenStreetMap Overpass API and return GeoJSON."""
    if not (-90 <= south < north <= 90 and -180 <= west < east <= 180):
        raise ValueError("Invalid bounding box coordinates.")
    if (north - south) > 0.35 or (east - west) > 0.35:
        raise ValueError("Bounding box span must be <= 0.35 degrees to respect Overpass fair-use limits.")

    query = build_overpass_query(south, west, north, east)
    encoded = urllib.parse.urlencode({"data": query}).encode("utf-8")

    last_err: Exception | None = None
    for endpoint in OVERPASS_ENDPOINTS:
        try:
            req = urllib.request.Request(
                endpoint,
                data=encoded,
                headers={
                    "User-Agent": "OpenCatchmentDSS/2.0 (https://github.com/QuisTech/open-catchment-dss)",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                ct = resp.headers.get("Content-Type", "")
                body = resp.read().decode("utf-8")
                if "json" not in ct.lower() and not body.lstrip().startswith("{"):
                    raise RuntimeError(f"Non-JSON response from {endpoint}")
                raw = json.loads(body)
                return overpass_to_geojson(raw, mirror=endpoint)
        except Exception as exc:
            last_err = exc

    raise RuntimeError(f"Unable to reach live OpenStreetMap Overpass API mirrors: {last_err}")
