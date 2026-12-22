// Open Catchment DSS web workbench.
// Connects to FastAPI (/api/*) for stations, GloFAS hydrographs, CSV calibration, and OSM layers.

const ALERT_COLORS = {
  NORMAL: "#10b981",
  WATCH: "#f59e0b",
  WARNING: "#f97316",
  CRITICAL: "#ef4444",
  NO_DATA: "#94a3b8",
};

const WMO_EXAMPLE_CSV = `stage_m,discharge_m3s
0.95,12.8
1.45,34.5
2.10,81.2
2.85,164.0
3.55,274.5
4.30,428.0
5.10,632.0`;

const SAMPLE_MIDSECTION_CSV = `distance_m,depth_m,velocity_ms
0,0.0,0.0
2,0.85,0.42
5,1.65,0.78
8,2.10,0.94
11,1.50,0.71
14,0.70,0.35
16,0.0,0.0`;

const state = {
  health: null,
  basinsGeoJSON: null,
  stationsGeoJSON: null,
  washGeoJSON: null,
  osmGeoJSON: null,
  userGeoJSON: null,
  selectedStation: null,
  activeRatingCurve: null,
  activeRatingPairs: [],
  bufferKm: 50,
  hydroChart: null,
  ratingChart: null,
};

let map, basinLayer, stationLayer, washLayer, bufferLayer, osmLayer, userLayer;

function showToast(msg, durationMs = 4200) {
  const el = document.getElementById("status-toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.add("hidden"), durationMs);
}

async function apiGet(url) {
  const res = await fetch(url);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const err = await res.json();
      detail = err.detail || detail;
    } catch (_) {}
    throw new Error(detail);
  }
  return res.json();
}

async function apiPostJson(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const err = await res.json();
      detail = err.detail || detail;
    } catch (_) {}
    throw new Error(detail);
  }
  return res.json();
}

function initMap() {
  map = L.map("map", { zoomControl: true }).setView([9.05, 7.6], 6);

  const darkBase = L.layerGroup([
    L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}", {
      attribution: "Tiles &copy; Esri &mdash; Esri, DeLorme, NAVTEQ",
      maxZoom: 16,
    }),
    L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}", {
      attribution: "Labels &copy; Esri",
      maxZoom: 16,
    }),
  ]).addTo(map);

  const topoBase = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}", {
    attribution: "Tiles &copy; Esri",
    maxZoom: 18,
  });

  const osmBase = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: "&copy; OpenStreetMap contributors",
    maxZoom: 19,
  });

  const esriSat = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {
    attribution: "Tiles &copy; Esri",
    maxZoom: 18,
  });

  basinLayer = L.layerGroup().addTo(map);
  bufferLayer = L.layerGroup().addTo(map);
  osmLayer = L.layerGroup().addTo(map);
  userLayer = L.layerGroup().addTo(map);
  washLayer = L.layerGroup().addTo(map);
  stationLayer = L.layerGroup().addTo(map);

  L.control.layers(
    { "Dark GIS": darkBase, "Hydro Topo": topoBase, "OpenStreetMap": osmBase, "Esri Satellite": esriSat },
    {
      "Official States / RBDAs": basinLayer,
      "Live GloFAS Gauges": stationLayer,
      "Real OSM WASH Nodes": washLayer,
      "Gauge Proximity Buffers": bufferLayer,
      "Live OSM Waterways": osmLayer,
      "Imported User GeoJSON": userLayer,
    },
    { collapsed: true }
  ).addTo(map);
}

function renderBasins() {
  basinLayer.clearLayers();
  if (!state.basinsGeoJSON) return;
  document.getElementById("kpi-basins").textContent = state.basinsGeoJSON.features.length;

  L.geoJSON(state.basinsGeoJSON, {
    style: (f) => ({
      color: f.properties.color || "#38bdf8",
      weight: 1.2,
      fillOpacity: 0.08,
    }),
    onEachFeature: (f, layer) => {
      const p = f.properties;
      layer.bindPopup(
        `<strong>${p.state_name}</strong><br/>` +
        `Authority: ${p.authority} (${p.basin_code})<br/>` +
        `<small>${p.source}</small>`
      );
    },
  }).addTo(basinLayer);
}

function renderStations() {
  stationLayer.clearLayers();
  bufferLayer.clearLayers();
  if (!state.stationsGeoJSON) return;

  const feats = state.stationsGeoJSON.features || [];
  document.getElementById("kpi-gauges").textContent = feats.length;

  feats.forEach((f) => {
    const p = f.properties;
    const [lon, lat] = f.geometry.coordinates;
    const live = p.live_hydrology;
    const alert = live ? live.alert_level : "NO_DATA";
    const color = ALERT_COLORS[alert] || "#38bdf8";

    // Render proximity buffer around each gauge
    L.circle([lat, lon], {
      radius: state.bufferKm * 1000,
      color,
      weight: 1,
      dashArray: "4 6",
      fillColor: color,
      fillOpacity: 0.05,
    }).addTo(bufferLayer);

    const marker = L.circleMarker([lat, lon], {
      radius: 9,
      color: "#ffffff",
      weight: 2,
      fillColor: color,
      fillOpacity: 0.94,
    }).addTo(stationLayer);

    const todayQ = live && live.latest_discharge_m3s != null ? `${live.latest_discharge_m3s} m³/s` : "n/a";
    const peak90 = live ? `${live.observed_peak_m3s} m³/s` : "n/a";
    marker.bindTooltip(`${p.name} — ${todayQ} (${alert})`, { direction: "top" });
    marker.bindPopup(
      `<strong>${p.name}</strong> (${p.station_code})<br/>` +
      `River: ${p.river_name} | ${p.authority}<br/>` +
      `Live GloFAS Q today: <b>${todayQ}</b><br/>` +
      `90-day Peak: <b>${peak90}</b> | Status: <b>${alert}</b>`
    );
    marker.on("click", () => selectStation(f));
  });
}

function selectStation(feature) {
  state.selectedStation = feature;
  const p = feature.properties;
  const live = p.live_hydrology;
  const alert = live ? live.alert_level : "NO_DATA";

  document.getElementById("st-name").textContent = p.name;
  document.getElementById("st-meta").textContent = `${p.river_name} • ${p.state_name} • ${p.authority} (${p.station_code})`;
  document.getElementById("rc-target-station").textContent = p.station_code;

  const badge = document.getElementById("st-alert-badge");
  badge.textContent = alert;
  badge.className = `badge badge-${alert}`;

  if (live) {
    document.getElementById("gl-today").textContent = live.latest_discharge_m3s != null ? live.latest_discharge_m3s.toLocaleString() : "--";
    document.getElementById("gl-fcst").textContent = live.forecast_peak_m3s != null ? live.forecast_peak_m3s.toLocaleString() : "--";
    document.getElementById("gl-peak90").textContent = live.observed_peak_m3s != null ? `${live.observed_peak_m3s.toLocaleString()} (${live.observed_peak_date})` : "--";
    document.getElementById("gl-p75").textContent = live.climatology_p75_m3s != null ? live.climatology_p75_m3s.toLocaleString() : "--";
    document.getElementById("gl-vol").textContent = live.observed_runoff_volume_mcm != null ? live.observed_runoff_volume_mcm.toLocaleString() : "--";
    document.getElementById("gl-rain").textContent = live.observed_rainfall_mm != null ? live.observed_rainfall_mm : "--";
    document.getElementById("gl-source-note").textContent =
      `Live Copernicus GloFAS v4 grid (${live.glofas_grid_lat}, ${live.glofas_grid_lon}) • Fetched ${live.fetched_at_utc}`;
    renderHydrographChart(live.series || []);
  } else {
    document.getElementById("gl-source-note").textContent = "Live GloFAS feed unavailable for this station.";
  }

  // If this station already has a saved calibration in DB, populate Tab 2 automatically
  if (p.rating_curve && p.saved_measurements && p.saved_measurements.length >= 3) {
    state.activeRatingCurve = p.rating_curve;
    state.activeRatingPairs = p.saved_measurements;
    document.getElementById("rc-input").value =
      "stage_m,discharge_m3s\n" + p.saved_measurements.map((m) => `${m.stage_m},${m.discharge_m3s}`).join("\n");
    displayRatingCurve(p.rating_curve, p.saved_measurements, `Loaded saved DB calibration for ${p.station_code}`);
  }
}

function renderHydrographChart(series) {
  const ctx = document.getElementById("hydroChart").getContext("2d");
  if (state.hydroChart) state.hydroChart.destroy();

  const labels = series.map((r) => r.date.slice(5)); // MM-DD
  const obsQ = series.map((r) => (r.is_forecast ? null : r.discharge_m3s));
  const fcstQ = series.map((r, idx) => {
    if (r.is_forecast) return r.discharge_m3s;
    // Bridge last observed point to first forecast point cleanly
    if (idx + 1 < series.length && series[idx + 1].is_forecast) return r.discharge_m3s;
    return null;
  });
  const p75Line = series.map((r) => r.p75_m3s);
  const rainBars = series.map((r) => r.rainfall_mm);

  state.hydroChart = new Chart(ctx, {
    type: "bar",
    data: {
      labels,
      datasets: [
        {
          type: "line",
          label: "Observed Q (m³/s)",
          data: obsQ,
          borderColor: "#38bdf8",
          backgroundColor: "rgba(56,189,248,0.14)",
          fill: true,
          tension: 0.25,
          pointRadius: 0,
          borderWidth: 2,
          yAxisID: "yQ",
        },
        {
          type: "line",
          label: "10d Forecast Q",
          data: fcstQ,
          borderColor: "#f59e0b",
          borderDash: [5, 4],
          tension: 0.25,
          pointRadius: 2,
          borderWidth: 2,
          yAxisID: "yQ",
        },
        {
          type: "line",
          label: "GloFAS P75",
          data: p75Line,
          borderColor: "rgba(239,68,68,0.65)",
          borderDash: [2, 3],
          pointRadius: 0,
          borderWidth: 1.2,
          yAxisID: "yQ",
        },
        {
          type: "bar",
          label: "Rainfall (mm)",
          data: rainBars,
          backgroundColor: "rgba(16,185,129,0.55)",
          yAxisID: "yRain",
        },
      ],
    },
    options: {
      responsive: true,
      interaction: { mode: "index", intersect: false },
      plugins: { legend: { labels: { color: "#cbd5e1", font: { size: 10 }, boxWidth: 10 } } },
      scales: {
        x: { ticks: { color: "#93a4c3", maxTicksLimit: 8 }, grid: { display: false } },
        yQ: {
          position: "left",
          title: { display: true, text: "Discharge (m³/s)", color: "#38bdf8", font: { size: 10 } },
          ticks: { color: "#93a4c3" },
          grid: { color: "#1e2e4f" },
        },
        yRain: {
          position: "right",
          title: { display: true, text: "Rain (mm)", color: "#10b981", font: { size: 10 } },
          ticks: { color: "#93a4c3" },
          grid: { display: false },
        },
      },
    },
  });
}

function displayRatingCurve(rc, pairs, noteText = "") {
  state.activeRatingCurve = rc;
  state.activeRatingPairs = pairs;
  document.getElementById("rc-formula").textContent = rc.formula;
  document.getElementById("rc-r2").textContent = rc.r_squared != null ? rc.r_squared.toFixed(4) : "--";
  document.getElementById("rc-nse").textContent = rc.nse != null ? rc.nse.toFixed(4) : "--";
  document.getElementById("rc-rmse").textContent = rc.rmse_m3s != null ? rc.rmse_m3s.toFixed(2) : "--";
  document.getElementById("rc-save-status").textContent = noteText;
  updateStageLookup();

  const ctx = document.getElementById("ratingChart").getContext("2d");
  if (state.ratingChart) state.ratingChart.destroy();
  state.ratingChart = new Chart(ctx, {
    type: "scatter",
    data: {
      datasets: [
        {
          label: "Field Measurements",
          data: pairs.map((pt) => ({ x: pt.stage_m, y: pt.discharge_m3s })),
          backgroundColor: "#f59e0b",
          pointRadius: 5,
        },
        {
          label: "Fitted Power-Law Curve",
          type: "line",
          data: (rc.curve_points || []).map((pt) => ({ x: pt.stage_m, y: pt.discharge_m3s })),
          borderColor: "#38bdf8",
          borderWidth: 2,
          pointRadius: 0,
          tension: 0.25,
        },
      ],
    },
    options: {
      responsive: true,
      plugins: { legend: { labels: { color: "#cbd5e1", font: { size: 10 } } } },
      scales: {
        x: { title: { display: true, text: "Stage h (m)", color: "#93a4c3", font: { size: 10 } }, ticks: { color: "#93a4c3" }, grid: { color: "#1e2e4f" } },
        y: { title: { display: true, text: "Discharge Q (m³/s)", color: "#93a4c3", font: { size: 10 } }, ticks: { color: "#93a4c3" }, grid: { color: "#1e2e4f" } },
      },
    },
  });
}

function updateStageLookup() {
  const out = document.getElementById("stage-lookup-out");
  const rc = state.activeRatingCurve;
  if (!rc) {
    out.textContent = "-- m³/s";
    return;
  }
  const h = parseFloat(document.getElementById("stage-lookup").value);
  if (isNaN(h)) return;
  const eff = h - rc.h0;
  const q = eff > 0 ? rc.a * (eff ** rc.b) : 0;
  out.textContent = `${q.toFixed(2)} m³/s`;
}

async function calibrateFromTextarea() {
  const raw = document.getElementById("rc-input").value.trim();
  if (!raw) {
    showToast("Paste stage_m, discharge_m3s rows or upload a CSV first.");
    return;
  }
  const lines = raw.split(/\r?\n/).map((l) => l.trim()).filter((l) => l && !l.startsWith("#"));
  const stages = [];
  const discharges = [];
  lines.forEach((line, idx) => {
    const parts = line.split(/[,\s]+/).map((s) => parseFloat(s));
    if (parts.length >= 2 && !isNaN(parts[0]) && !isNaN(parts[1])) {
      stages.push(parts[0]);
      discharges.push(parts[1]);
    } else if (idx > 0) {
      // ignore non-numeric header on line 0
    }
  });
  if (stages.length < 3) {
    showToast("Need at least 3 valid numeric (stage_m, discharge_m3s) rows.");
    return;
  }
  const shouldSave = document.getElementById("chk-save-station").checked && state.selectedStation;
  const stationCode = shouldSave ? state.selectedStation.properties.station_code : null;
  try {
    const res = await apiPostJson("/api/rating-curve/fit", {
      stages_m: stages,
      discharges_m3s: discharges,
      station_code: stationCode,
    });
    const pairs = stages.map((h, i) => ({ stage_m: h, discharge_m3s: discharges[i] }));
    const note = res.persisted
      ? `Saved ${stages.length} measurements to ${stationCode} (${res.storage_engine})`
      : `Calibrated via FastAPI (${stages.length} pairs, not persisted)`;
    displayRatingCurve(res, pairs, note);
    showToast(`Rating curve fitted (NSE = ${res.nse.toFixed(4)})`);
  } catch (err) {
    showToast(`Calibration error: ${err.message}`);
  }
}

async function uploadRatingCurveCSV(file) {
  const form = new FormData();
  form.append("file", file);
  const shouldSave = document.getElementById("chk-save-station").checked && state.selectedStation;
  if (shouldSave) {
    form.append("station_code", state.selectedStation.properties.station_code);
  }
  try {
    const res = await fetch("/api/upload/rating-curve-csv", { method: "POST", body: form });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    document.getElementById("rc-input").value =
      "stage_m,discharge_m3s\n" + data.pairs.map((p) => `${p.stage_m},${p.discharge_m3s}`).join("\n");
    const note = data.persisted
      ? `Uploaded ${data.filename} (${data.rows_parsed} rows) -> persisted to ${data.station_code} (${data.storage_engine})`
      : `Uploaded ${data.filename} (${data.rows_parsed} rows) calibrated via FastAPI`;
    displayRatingCurve(data, data.pairs, note);
    showToast(`CSV calibrated: ${data.rows_parsed} rows, NSE = ${data.nse.toFixed(4)}`);
  } catch (err) {
    showToast(`CSV upload failed: ${err.message}`);
  }
}

async function computeMidsectionFromTextarea() {
  const lines = document.getElementById("midsection-input").value.trim().split(/\r?\n/).filter((l) => l.trim() && !l.trim().startsWith("#"));
  const distances = [], depths = [], velocities = [];
  lines.forEach((line) => {
    const nums = line.split(/[,\s]+/).map((s) => parseFloat(s));
    if (nums.length >= 3 && !isNaN(nums[0]) && !isNaN(nums[1]) && !isNaN(nums[2])) {
      distances.push(nums[0]);
      depths.push(nums[1]);
      velocities.push(nums[2]);
    }
  });
  try {
    const res = await apiPostJson("/api/hydrometry/midsection", {
      distances_m: distances,
      depths_m: depths,
      mean_velocities_ms: velocities,
    });
    renderMidsectionResult(res);
    showToast(`ISO 748 discharge computed via FastAPI: ${res.total_discharge_m3s} m³/s`);
  } catch (err) {
    showToast(`ISO 748 error: ${err.message}`);
  }
}

async function uploadMidsectionCSV(file) {
  const form = new FormData();
  form.append("file", file);
  try {
    const res = await fetch("/api/upload/midsection-csv", { method: "POST", body: form });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    document.getElementById("midsection-input").value =
      "distance_m,depth_m,velocity_ms\n" + data.panels.map((p) => `${p.station_m},${p.depth_m},${p.velocity_ms}`).join("\n");
    renderMidsectionResult(data);
    showToast(`ISO 748 CSV computed: Q = ${data.total_discharge_m3s} m³/s`);
  } catch (err) {
    showToast(`ISO 748 CSV failed: ${err.message}`);
  }
}

function renderMidsectionResult(res) {
  document.getElementById("mid-q").textContent = res.total_discharge_m3s;
  document.getElementById("mid-area").textContent = res.total_area_m2;
  document.getElementById("mid-width").textContent = res.channel_width_m;
  document.getElementById("mid-vel").textContent = res.mean_velocity_ms;
}

async function refreshWashAndScorecard() {
  try {
    const [washGJ, scorecard] = await Promise.all([
      apiGet(`/api/wash-points?buffer_km=${state.bufferKm}`),
      apiGet("/api/analytics/basin-scorecard"),
    ]);
    state.washGeoJSON = washGJ;
    renderWashPoints();
    renderBasinScorecard(scorecard);
    renderStations(); // refresh buffer circle radius
  } catch (err) {
    showToast(`WASH query error: ${err.message}`);
  }
}

function renderWashPoints() {
  washLayer.clearLayers();
  const list = document.getElementById("wash-list");
  list.innerHTML = "";
  if (!state.washGeoJSON) return;

  const feats = state.washGeoJSON.features || [];
  document.getElementById("kpi-wash").textContent = feats.length;
  document.getElementById("wash-method-note").textContent =
    `${state.washGeoJSON.metadata.spatial_method} • ${feats.length} verified OpenStreetMap nodes`;

  feats.forEach((f) => {
    const p = f.properties;
    const [lon, lat] = f.geometry.coordinates;
    const ok = p.status === "functional";

    L.circleMarker([lat, lon], {
      radius: 5.5,
      color: p.within_gauge_buffer ? "#fbbf24" : "#0f172a",
      weight: p.within_gauge_buffer ? 2 : 1.2,
      fillColor: ok ? "#38bdf8" : "#fb7185",
      fillOpacity: 0.9,
    })
      .bindPopup(
        `<strong>${p.community_name}</strong><br/>` +
        `Type: ${p.source_type} | Status: ${p.status}<br/>` +
        `State: ${p.state_name} (${p.basin_code})<br/>` +
        (p.nearest_station
          ? `Nearest Gauge: <b>${p.nearest_station.station_name}</b> (${p.nearest_station.distance_km} km)<br/>`
          : `Outside ${state.bufferKm} km gauge buffer<br/>`) +
        `<a href="${p.osm_url}" target="_blank" rel="noopener">Verify on OpenStreetMap (#${p.osm_node_id})</a>`
      )
      .addTo(washLayer);

    const card = document.createElement("div");
    card.className = `wash-item ${p.within_gauge_buffer ? "exposed" : ""}`;
    card.innerHTML = `
      <div class="wash-top">
        <span>${p.community_name}</span>
        <span>${p.nearest_station ? `${p.nearest_station.distance_km} km` : "—"}</span>
      </div>
      <div class="wash-sub">
        ${p.state_name} &bull; ${p.source_type.replace("_", " ")} &bull;
        <a href="${p.osm_url}" target="_blank" rel="noopener">OSM #${p.osm_node_id}</a>
      </div>
    `;
    list.appendChild(card);
  });
}

function renderBasinScorecard(scorecard) {
  const el = document.getElementById("rbda-scorecard");
  const active = (scorecard.basins || []).filter((b) => b.total_water_points > 0);
  el.innerHTML = `
    <div class="formula-title">RBDA Spatial Rollup (${scorecard.spatial_method})</div>
    <table class="scorecard-table">
      <thead><tr><th>RBDA</th><th>States</th><th>OSM Nodes</th><th>Func %</th></tr></thead>
      <tbody>
        ${active
          .map(
            (b) =>
              `<tr><td>${b.authority}</td><td>${b.states_covered}</td><td>${b.total_water_points}</td><td>${b.functionality_pct ?? "--"}%</td></tr>`
          )
          .join("")}
      </tbody>
    </table>
  `;
}

async function fetchLiveOSM() {
  const preset = document.getElementById("osm-preset").value;
  const btn = document.getElementById("btn-load-osm");
  btn.disabled = true;
  btn.textContent = "Querying OSM...";
  try {
    const gj = await apiGet(`/api/osm/waterways?preset=${encodeURIComponent(preset)}`);
    state.osmGeoJSON = gj;
    osmLayer.clearLayers();
    const layer = L.geoJSON(gj, {
      style: { color: "#22d3ee", weight: 2.3, opacity: 0.9 },
      pointToLayer: (f, latlng) =>
        L.circleMarker(latlng, { radius: 4.5, color: "#083344", weight: 1, fillColor: "#22d3ee", fillOpacity: 0.95 }),
      onEachFeature: (f, lyr) => {
        const pr = f.properties;
        lyr.bindPopup(
          `<strong>${pr.name}</strong><br/>Type: ${pr.waterway || pr.amenity}<br/>` +
          `<a href="${pr.osm_url}" target="_blank" rel="noopener">View on OpenStreetMap</a>`
        );
      },
    }).addTo(osmLayer);

    document.getElementById("kpi-osm").textContent = gj.features.length;
    if (gj.features.length > 0) {
      map.fitBounds(layer.getBounds().pad(0.15));
      showToast(`Loaded ${gj.features.length} live OSM features from ${gj.metadata.source}`);
    } else {
      showToast("Live Overpass returned 0 mapped waterways in this window.");
    }
  } catch (err) {
    showToast(`Live OSM Overpass error: ${err.message}`, 6000);
  } finally {
    btn.disabled = false;
    btn.textContent = "Fetch Live OSM";
  }
}

function importUserGeoJSON(file) {
  const reader = new FileReader();
  reader.onload = () => {
    try {
      const gj = JSON.parse(reader.result);
      if (!gj || (gj.type !== "FeatureCollection" && gj.type !== "Feature")) {
        throw new Error("File must be a valid GeoJSON Feature or FeatureCollection.");
      }
      state.userGeoJSON = gj;
      userLayer.clearLayers();
      const lyr = L.geoJSON(gj, {
        style: { color: "#a855f7", weight: 2.5, fillOpacity: 0.2 },
        pointToLayer: (_, latlng) =>
          L.circleMarker(latlng, { radius: 6, color: "#ffffff", weight: 1.5, fillColor: "#a855f7", fillOpacity: 0.9 }),
      }).addTo(userLayer);
      map.fitBounds(lyr.getBounds().pad(0.15));
      showToast(`Overlayed ${file.name} on map`);
    } catch (err) {
      showToast(`GeoJSON import error: ${err.message}`);
    }
  };
  reader.readAsText(file);
}

function exportGeoJSON() {
  const combined = {
    type: "FeatureCollection",
    metadata: {
      exported_at: new Date().toISOString(),
      source: "Open Catchment DSS v2.0 (github.com/QuisTech/open-catchment-dss)",
      storage_engine: state.health ? state.health.storage_engine : "unknown",
    },
    features: [
      ...(state.stationsGeoJSON?.features || []),
      ...(state.washGeoJSON?.features || []),
      ...(state.osmGeoJSON?.features || []),
    ],
  };
  const blob = new Blob([JSON.stringify(combined, null, 2)], { type: "application/geo+json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "open-catchment-dss-live-export.geojson";
  a.click();
  showToast(`Exported ${combined.features.length} GeoJSON features`);
}

function wireUI() {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });

  document.getElementById("btn-load-osm").addEventListener("click", fetchLiveOSM);
  document.getElementById("btn-export-geojson").addEventListener("click", exportGeoJSON);
  document.getElementById("input-geojson-file").addEventListener("change", (e) => {
    if (e.target.files[0]) importUserGeoJSON(e.target.files[0]);
    e.target.value = "";
  });

  document.getElementById("btn-refresh-live").addEventListener("click", async () => {
    showToast("Refreshing live Copernicus GloFAS v4 & Open-Meteo data...");
    try {
      state.stationsGeoJSON = await apiGet("/api/stations?include_live=true&refresh=true&persist_telemetry=true");
      renderStations();
      if (state.selectedStation) {
        const updated = state.stationsGeoJSON.features.find(
          (f) => f.properties.station_code === state.selectedStation.properties.station_code
        );
        if (updated) selectStation(updated);
      }
      showToast("Live GloFAS feed refreshed and persisted to DB.");
    } catch (err) {
      showToast(`Refresh failed: ${err.message}`);
    }
  });

  document.getElementById("btn-rc-example").addEventListener("click", () => {
    document.getElementById("rc-input").value = WMO_EXAMPLE_CSV;
    calibrateFromTextarea();
  });
  document.getElementById("btn-fit-rc").addEventListener("click", calibrateFromTextarea);
  document.getElementById("input-rc-csv").addEventListener("change", (e) => {
    if (e.target.files[0]) uploadRatingCurveCSV(e.target.files[0]);
    e.target.value = "";
  });
  document.getElementById("stage-lookup").addEventListener("input", updateStageLookup);

  document.getElementById("btn-calc-mid").addEventListener("click", computeMidsectionFromTextarea);
  document.getElementById("btn-reset-mid").addEventListener("click", () => {
    document.getElementById("midsection-input").value = SAMPLE_MIDSECTION_CSV;
    computeMidsectionFromTextarea();
  });
  document.getElementById("input-mid-csv").addEventListener("change", (e) => {
    if (e.target.files[0]) uploadMidsectionCSV(e.target.files[0]);
    e.target.value = "";
  });

  const slider = document.getElementById("buffer-slider");
  slider.addEventListener("input", () => {
    document.getElementById("buffer-val").textContent = `${slider.value} km`;
  });
  slider.addEventListener("change", () => {
    state.bufferKm = parseInt(slider.value, 10);
    refreshWashAndScorecard();
  });
}

async function bootstrap() {
  initMap();
  wireUI();

  const pill = document.getElementById("mode-pill");
  try {
    const [health, basins, stations, wash, scorecard] = await Promise.all([
      apiGet("/api/health"),
      apiGet("/api/basins"),
      apiGet("/api/stations?include_live=true"),
      apiGet(`/api/wash-points?buffer_km=${state.bufferKm}`),
      apiGet("/api/analytics/basin-scorecard"),
    ]);

    state.health = health;
    state.basinsGeoJSON = basins;
    state.stationsGeoJSON = stations;
    state.washGeoJSON = wash;

    if (health.storage_engine === "postgis") {
      pill.textContent = `FastAPI v2 • PostGIS Live`;
      pill.className = "pill pill-pg";
    } else {
      pill.textContent = `FastAPI v2 • SQLite Preview`;
      pill.className = "pill";
    }

    renderBasins();
    renderStations();
    renderWashPoints();
    renderBasinScorecard(scorecard);

    // Default to Lokoja Niger-Benue Confluence (always rich live discharge!)
    const lokoja =
      stations.features.find((f) => f.properties.station_code === "LOK-CON-02") || stations.features[0];
    if (lokoja) selectStation(lokoja);

    computeMidsectionFromTextarea();
  } catch (err) {
    pill.textContent = "FastAPI Offline";
    pill.className = "pill pill-err";
    showToast(`Backend connection failed: ${err.message}`, 7000);
  }
}

document.addEventListener("DOMContentLoaded", bootstrap);
