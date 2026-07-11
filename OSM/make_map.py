"""Generate a self-contained Leaflet map of all FPV spots from the raw CSV.

Usage:  python make_map.py [input_csv] [output_html]
Defaults: output/fpv_spots_raw.csv -> output/fpv_map.html
"""
import csv
import json
import os
import sys

INPUT = sys.argv[1] if len(sys.argv) > 1 else "output/fpv_spots_raw.csv"
OUTPUT = sys.argv[2] if len(sys.argv) > 2 else "output/fpv_map.html"

TYPES = ["tower", "ruins", "bando", "quarry", "brownfield", "parks"]
COLORS = {
    "tower": "#e6194b",
    "ruins": "#42d4f4",
    "bando": "#f58231",
    "quarry": "#911eb4",
    "brownfield": "#808000",
    "parks": "#3cb44b",
}

pts = []
with open(INPUT, newline="", encoding="utf-8") as f:
    for r in csv.DictReader(f):
        try:
            lat = round(float(r["lat"]), 5)
            lon = round(float(r["lon"]), 5)
        except (ValueError, KeyError):
            continue
        ti = TYPES.index(r["spot_type"]) if r["spot_type"] in TYPES else -1
        if ti < 0:
            continue
        pts.append([lat, lon, ti, r.get("sub_type", ""), r.get("osm_id", "")])

print(f"{len(pts):,} points")

html = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FPV Spots Map</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
<link rel="stylesheet" href="https://unpkg.com/leaflet.markercluster@1.5.3/dist/MarkerCluster.css"/>
<link rel="stylesheet" href="https://unpkg.com/leaflet.markercluster@1.5.3/dist/MarkerCluster.Default.css"/>
<style>
  html,body{margin:0;height:100%}
  #map{height:100%}
  #panel{position:absolute;top:10px;right:10px;z-index:1000;background:#fff;
    padding:10px 12px;border-radius:8px;box-shadow:0 1px 6px rgba(0,0,0,.3);
    font:13px/1.4 system-ui,sans-serif;max-width:200px}
  #panel h4{margin:0 0 6px}
  #panel label{display:flex;align-items:center;gap:6px;cursor:pointer;margin:2px 0}
  .dot{width:11px;height:11px;border-radius:50%;display:inline-block}
  #count{margin-top:6px;color:#555;font-size:12px}
</style>
</head>
<body>
<div id="map"></div>
<div id="panel">
  <h4>Spot types</h4>
  <div id="toggles"></div>
  <div id="count"></div>
</div>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script src="https://unpkg.com/leaflet.markercluster@1.5.3/dist/leaflet.markercluster.js"></script>
<script>
const TYPES = __TYPES__;
const COLORS = __COLORS__;
const PTS = __DATA__;

const map = L.map('map').setView([54.5, -3.0], 6);
L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
  {maxZoom:19, attribution:'&copy; OpenStreetMap'}).addTo(map);

const groups = {};
TYPES.forEach(t => { groups[t] = L.markerClusterGroup({chunkedLoading:true}); });

PTS.forEach(p => {
  const [lat, lon, ti, sub, id] = p;
  const t = TYPES[ti];
  const m = L.circleMarker([lat, lon], {
    radius:5, color:'#fff', weight:1, fillColor:COLORS[t], fillOpacity:.9
  });
  const g = `https://www.google.com/maps/@${lat},${lon},250m/data=!3m1!1e3`;
  const o = `https://www.openstreetmap.org/${id.startsWith('w')?'way/'+id.slice(1):'node/'+id.slice(1)}`;
  m.bindPopup(
    `<b>${t}</b>${sub? ' &middot; '+sub : ''}<br>${lat}, ${lon}<br>`+
    `<a href="${g}" target="_blank">Satellite</a> | <a href="${o}" target="_blank">OSM</a>`
  );
  groups[t].addLayer(m);
});

const counts = {};
TYPES.forEach(t => counts[t] = 0);
PTS.forEach(p => counts[TYPES[p[2]]]++);

const togglesEl = document.getElementById('toggles');
TYPES.forEach(t => {
  map.addLayer(groups[t]);
  const lbl = document.createElement('label');
  lbl.innerHTML =
    `<input type="checkbox" checked data-t="${t}">`+
    `<span class="dot" style="background:${COLORS[t]}"></span>`+
    `${t} <span style="color:#888">(${counts[t].toLocaleString()})</span>`;
  lbl.querySelector('input').addEventListener('change', e => {
    if (e.target.checked) map.addLayer(groups[t]);
    else map.removeLayer(groups[t]);
  });
  togglesEl.appendChild(lbl);
});

document.getElementById('count').textContent = PTS.length.toLocaleString() + ' total spots';
</script>
</body>
</html>"""

html = (html
        .replace("__TYPES__", json.dumps(TYPES))
        .replace("__COLORS__", json.dumps(COLORS))
        .replace("__DATA__", json.dumps(pts, separators=(",", ":"))))

os.makedirs(os.path.dirname(OUTPUT) or ".", exist_ok=True)
with open(OUTPUT, "w", encoding="utf-8") as f:
    f.write(html)
print(f"Wrote {OUTPUT} ({os.path.getsize(OUTPUT)/1e6:.1f} MB)")
