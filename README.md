# Open Catchment DSS

[![CI](https://github.com/QuisTech/open-catchment-dss/actions/workflows/ci.yml/badge.svg)](https://github.com/QuisTech/open-catchment-dss/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Open-source hydrological and WASH spatial decision support workbench for Nigerian river basins. Built with Python (`FastAPI`, `psycopg3`), PostgreSQL/PostGIS, Leaflet, and Chart.js.

- **Live deployment:** [open-catchment-dss-web.vercel.app](https://open-catchment-dss-web.vercel.app)
- **Health endpoint:** [`/api/health`](https://open-catchment-dss-web.vercel.app/api/health)
- **OpenAPI docs:** [`/docs`](https://open-catchment-dss-web.vercel.app/docs)

---

## What It Does

- **River discharge and rainfall (`backend/live_feeds.py`):** Fetches daily observed discharge (90 days) and 10-day forecasts from the Copernicus/ECMWF GloFAS v4 API (via Open-Meteo Flood API) alongside Open-Meteo daily rainfall across seven Nigerian river mainstems (Onitsha, Lokoja, Jebba, Makurdi, Yola, Sokoto/Wurno, Abeokuta).
- **PostGIS spatial storage (`backend/db.py`, `sql/`):** Uses `psycopg3` against PostgreSQL 16 + PostGIS 3.4 (`SRID 4326`, GiST indexes) for `ST_DWithin` geodesic proximity checks, `ST_Contains` RBDA rollups, `ST_AsGeoJSON` exports, and calibration/telemetry persistence when `DATABASE_URL` is configured. Falls back to SQLite for stateless previews and reports the active engine in `/api/health`.
- **Hydrometry and CSV uploads (`backend/hydrometry.py`):** Fits power-law stage-discharge rating curves (`Q = a * (h - h0)^b`) optimizing `h0` for Nash-Sutcliffe Efficiency (`NSE`), computes ISO 748 mid-section current-meter discharge, and accepts uploaded `.csv` field sheets.
- **Open geospatial layers (`backend/data/`, `backend/osm_overpass.py`):** Ships simplified official geoBoundaries Nigeria ADM1 state polygons mapped to Nigerian River Basin Development Authorities (RBDAs), verified OpenStreetMap water-access nodes linked back to `openstreetmap.org/node/<id>`, live Overpass waterway queries, and local `.geojson` map import/export.

---

## Local Setup

### With Docker Compose (FastAPI + PostGIS 16)

```bash
git clone https://github.com/QuisTech/open-catchment-dss.git
cd open-catchment-dss
docker compose up --build
```

App and API run at `http://localhost:8000` with `/api/health` reporting `"storage_engine": "postgis"`.

### Python Virtual Environment

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
pytest -v
uvicorn backend.main:app --reload
```

To run the PostGIS spatial integration tests against local Docker PostGIS:

```bash
docker compose up -d postgis
DATABASE_URL=postgresql://hydro:hydro_dev_password@localhost:5432/catchment_dss pytest -v
```

### Connecting PostgreSQL/PostGIS on Vercel

Add `DATABASE_URL` (for example from Neon or Supabase with PostGIS enabled) in Vercel Project Settings. On startup the API creates the schema, seeds the reference boundaries/stations/OSM nodes idempotently, and switches `/api/health` to `postgis`.

---

## API Endpoints

| Method | Path | Notes |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Active storage engine (`postgis` or `sqlite`), PostGIS version, row counts |
| `GET` | `/api/basins` | 37 geoBoundaries Nigeria ADM1/RBDA polygons as GeoJSON |
| `GET` | `/api/stations` | 7 river stations with live GloFAS discharge, 10-day forecast, and rainfall |
| `GET` | `/api/wash-points?buffer_km=50` | OpenStreetMap water nodes with geodesic distance to nearest gauge |
| `GET` | `/api/analytics/basin-scorecard` | Per-RBDA water-point rollup (`ST_Contains` on PostGIS) |
| `POST` | `/api/rating-curve/fit` | Fit `Q = a * (h - h0)^b` from JSON (optional DB persistence) |
| `POST` | `/api/upload/rating-curve-csv` | Upload `(stage_m, discharge_m3s)` CSV and optionally save to station |
| `POST` | `/api/hydrometry/midsection` | ISO 748 mid-section discharge from JSON |
| `POST` | `/api/upload/midsection-csv` | Upload `(distance_m, depth_m, velocity_ms)` CSV |
| `GET` | `/api/osm/waterways?preset=...` | Live Overpass waterways and water-point GeoJSON |

---

## Data Sources & License

- Code: [MIT License](LICENSE)
- River discharge: Copernicus EMS GloFAS v4 via [Open-Meteo Flood API](https://open-meteo.com/en/docs/flood-api) (CC-BY 4.0)
- Rainfall: [Open-Meteo Weather API](https://open-meteo.com/) (CC-BY 4.0)
- Boundaries: [geoBoundaries gbOpen NGA ADM1](https://www.geoboundaries.org/) (CC-BY 4.0)
- Waterways & water points: © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors (ODbL)
