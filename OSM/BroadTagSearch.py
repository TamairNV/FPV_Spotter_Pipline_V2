import math
import os
import subprocess

import math
import os
import subprocess

from multiprocessing import Pool, cpu_count
import osmium
import csv
import json

FPV_TAG_FILTERS = {
    # Parks & open fields (NOT farmland)
    """
    "parks": {
        "leisure": ["park", "recreation_ground", "common", "nature_reserve", "garden"],
        "natural": ["heath", "grassland"],
        "landuse": ["grass", "meadow", "village_green"],
    },
    """
    # Brownfield & disused industrial
    "brownfield": {
        "landuse": ["brownfield", "construction"],
        "abandoned:landuse": ["industrial", "quarry"],
        "disused:landuse": ["industrial"],
    },
    # Quarries (active + abandoned)
    "quarry": {
        "landuse": ["quarry"],
        "abandoned:landuse": ["quarry"],
    },
    # Ruins (ruined / collapsed structures)
    "ruins": {
        "building": ["ruins"],
        "ruins": ["yes"],
        "historic": ["ruins", "archaeological_site"],
        "building:condition": ["ruins"],
    },
    # Abandoned buildings (still standing)
    "bando": {
        "abandoned:building": ["yes"],
        "building": ["abandoned"],
        "disused:building": ["yes"],
        "abandoned:amenity": ["yes"],
        "abandoned": ["yes"],
        "disused": ["yes"],
        "building:condition": ["abandoned", "derelict", "dilapidated"],
    },
    # Towers
    "tower": {
        "man_made": ["tower", "water_tower",
                     "observation_tower", "cooling_tower", "mast",
                     "chimney"],
    },
}


TAG_TO_SPOTTYPE = {}
for spot_type, tag_dict in FPV_TAG_FILTERS.items():
    for key, values in tag_dict.items():
        for val in values:
            TAG_TO_SPOTTYPE[f"{key}={val}"] = spot_type


def build_osmium_tag_filter(tag_config):

    expressions = []
    for key, values in tag_config.items():
        flat = {k: v for cat in tag_config.values() for k, v in cat.items()}
    # Flatten all keys across all spot types into one expression set
    all_tags = set()
    for spot_type, tag_dict in tag_config.items():
        for key, values in tag_dict.items():
            val_str = ",".join(values)
            all_tags.add(f"{key}={val_str}")
    return " ".join(sorted(all_tags))

# ─────────────────────────────────────────────
# Osmium pre-filter
# ─────────────────────────────────────────────

def pre_filter_pbf(input_pbf: str, output_pbf: str, tag_config: dict = None) -> str:

    if tag_config is None:
        tag_config = FPV_TAG_FILTERS

    filter_expr = build_osmium_tag_filter(tag_config)
    filter_args = filter_expr.split(" ")
    print(filter_expr)
    cmd = [
        "osmium", "tags-filter",
        input_pbf,
        *filter_args,
        "-o", output_pbf,
        "--overwrite",
    ]

    print(f"Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"osmium failed:\n{result.stderr}")

    print(f"Filtered PBF written to {output_pbf}")
    return output_pbf


# ─────────────────────────────────────────────
# Pyosmium streaming handler
# ─────────────────────────────────────────────


# ─────────────────────────────────────────────
# Offshore / marine structure blacklist
#   Excludes anything you can't launch from land: oil & gas platforms,
#   petroleum wells, and features explicitly tagged offshore. Matched
#   before positive classification so a blacklisted tag always wins.
# ─────────────────────────────────────────────

OSM_BLACKLIST = {
    "man_made": [
        "petroleum_well", "offshore_platform", "platform",
        "oil_well", "gas_well", "monitoring_station",
        # bridge pylons / supports mapped as man_made
        "bridge", "pillar", "pier",
    ],
    "seamark:type": [
        "platform", "offshore_platform", "production_platform",
        "well", "oil_rig", "mooring",
    ],
    "location": ["offshore", "underwater", "underground"],
    "industrial": ["oil", "gas", "well"],
    # tower:type values that aren't worth flying (floodlights, sensors,
    # church/bell towers, minarets, bridge pylons, etc.)
    "tower:type": [
        "lighting", "monitoring", "radar", "siren", "hose",
        "diving", "solar", "suspension",
        "bell_tower", "minaret", "clock", "church", "bridge",
        "telecommunication", "communication",
    ],
    # Churches & other places of worship mapped as/with a tower
    "building": [
        "church", "cathedral", "chapel", "mosque", "temple",
        "synagogue", "shrine", "monastery", "religious",
    ],
    "amenity": ["place_of_worship"],
}

# Keys whose mere presence blacklists a feature, regardless of value.
#   contact:* → phone/telecom masts almost always carry a contact number
#   religion  → any religious structure (churches, etc.)
#   bridge:support / bridge → bridge pylons and supports
OSM_BLACKLIST_KEYS = [
    "contact:mobile", "contact:phone",
    "religion",
    "bridge:support", "bridge:structure",
]


def is_blacklisted(tags: dict) -> bool:
    """True if the feature is an offshore/marine or telecom structure we skip."""
    if any(k in tags for k in OSM_BLACKLIST_KEYS):
        return True
    for key, values in OSM_BLACKLIST.items():
        val = tags.get(key)
        if val is None:
            continue
        # handle compound values like "communication;lighting"
        parts = [p.strip() for p in val.split(";")]
        if any(p in values for p in parts):
            return True
    return False


def is_communication_tower(tags: dict) -> bool:
    """True if the feature is a communication tower/mast we want to exclude."""
    comm_values = {"communication", "communications"}
    for key in ("tower:type", "mast:type"):
        val = tags.get(key, "").strip().lower()
        if val in comm_values:
            return True
        # e.g. tower:type=communication;lighting
        if any(part.strip().lower() in comm_values for part in val.split(";")):
            return True
    # communication:* tags (mobile_phone, radio, television, etc.)
    if any(k.startswith("communication:") for k in tags):
        return True
    return False


def classify_spot(tags: dict) -> tuple:

    # Never collect offshore/marine structures (oil rigs, wells, platforms)
    if is_blacklisted(tags):
        return None, None

    # Never collect communication towers/masts
    if is_communication_tower(tags):
        return None, None

    priority = ["tower", "ruins", "bando", "quarry", "brownfield", "parks"]

    for spot_type in priority:
        if spot_type not in FPV_TAG_FILTERS:
            continue
        for key, values in FPV_TAG_FILTERS[spot_type].items():
            if key in tags and tags[key] in values:
                return spot_type, tags[key]

    return None, None


# ─────────────────────────────────────────────
# Ruins quality filter
#   Weeds out "little rocks / a few walls": standing stones, burial
#   mounds, earthworks and trivially small footprints. Tune the knobs
#   below to make it stricter or looser.
# ─────────────────────────────────────────────

RUINS_MIN_WAY_AREA = 150  # m²  minimum footprint for a ruin mapped as a polygon

# archaeological_site sub-values that are stones / mounds / marks in the
# ground rather than a standing structure worth flying.
RUINS_EXCLUDE_ARCH = {
    "megalith", "tumulus", "cairn", "petroglyph", "burial", "rock_art",
    "ridge_and_furrow", "earthwork", "enclosure", "field_system",
    "findspot", "mound", "standing_stone",
}


def ruins_keep(tags: dict, area_m2, geom_type) -> bool:
    """Return False for low-value ruins (single stones, mounds, few walls)."""
    # Standing stones / stone circles / dolmens → single rocks
    if "megalith_type" in tags:
        return False
    # Non-structural archaeological features
    if tags.get("archaeological_site") in RUINS_EXCLUDE_ARCH:
        return False
    # Tiny polygons = "a few walls"
    if geom_type == "way" and area_m2 is not None and area_m2 < RUINS_MIN_WAY_AREA:
        return False
    return True


def polygon_centroid(coords):
    """Returns (lat, lon) of the polygon centroid."""
    if len(coords) < 3:
        lon, lat = coords[0]
        return lat, lon

    # Close the polygon if needed
    if coords[0] != coords[-1]:
        coords = list(coords) + [coords[0]]

    area = 0.0
    cx, cy = 0.0, 0.0

    for i in range(len(coords) - 1):
        lon1, lat1 = coords[i]
        lon2, lat2 = coords[i + 1]
        cross = lon1 * lat2 - lon2 * lat1
        area += cross
        cx += (lon1 + lon2) * cross
        cy += (lat1 + lat2) * cross

    area /= 2
    if area == 0:
        # Degenerate — fall back to first point
        return coords[0][1], coords[0][0]

    cx /= (6 * area)
    cy /= (6 * area)
    return cy, cx  # (lat, lon)

def _calc_area_m2_fast(coords):
    if len(coords) < 3:
        return None
    is_closed = coords[0] == coords[-1]
    if not is_closed:
        coords = list(coords) + [coords[0]]
    mean_lat = sum(c[1] for c in coords) / len(coords)
    cos_lat = math.cos(math.radians(mean_lat))
    m_per_deg_lat = 111320.0
    m_per_deg_lon = 111320.0 * cos_lat
    area = 0.0
    for i in range(len(coords) - 1):
        lon1, lat1 = coords[i]
        lon2, lat2 = coords[i + 1]
        x1, y1 = lon1 * m_per_deg_lon, lat1 * m_per_deg_lat
        x2, y2 = lon2 * m_per_deg_lon, lat2 * m_per_deg_lat
        area += (x1 * y2 - x2 * y1)
    return round(abs(area) / 2, 2)




# ─────────────────────────────────────────────
# Split PBF into N chunks by bounding box
# ─────────────────────────────────────────────

def split_pbf(input_pbf: str, output_dir: str, num_chunks: int = None) -> list:

    if num_chunks is None:
        num_chunks = cpu_count()

    chunks = []

    # Great Britain bbox: roughly -8.6 to 1.8 lon, 49.9 to 60.8 lat
    # Split into a grid
    min_lon, max_lon = -8.6, 1.8
    min_lat, max_lat = 49.9, 60.8

    # Split into rows and cols that multiply to ~num_chunks
    cols = int(math.ceil(math.sqrt(num_chunks)))
    rows = int(math.ceil(num_chunks / cols))

    lon_step = (max_lon - min_lon) / cols
    lat_step = (max_lat - min_lat) / rows

    for row in range(rows):
        for col in range(cols):
            chunk_idx = row * cols + col
            if chunk_idx >= num_chunks:
                break

            bbox = (
                f"{min_lon + col * lon_step},"
                f"{min_lat + row * lat_step},"
                f"{min_lon + (col + 1) * lon_step},"
                f"{max_lat + (row + 1) * lat_step}"
            )
            chunk_path = os.path.join(output_dir, f"chunk_{chunk_idx}.osm.pbf")

            cmd = [
                "osmium", "extract",
                "-b", bbox,
                input_pbf,
                "-o", chunk_path,
                "--overwrite",
            ]

            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode != 0:
                print(f"Warning: chunk {chunk_idx} failed: {result.stderr[:200]}")
                continue
            chunks.append(chunk_path)

    print(f"Split into {len(chunks)} chunks")
    return chunks


# ─────────────────────────────────────────────
# Worker: process a single chunk PBF
# ─────────────────────────────────────────────

def _process_chunk(chunk_pbf: str) -> list:
    """Process one chunk PBF and return list of spot dicts."""
    handler = _ChunkHandler()
    handler.apply_file(chunk_pbf, locations=True)
    return handler.spots


class _ChunkHandler(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.spots = []

    def node(self, n):
        tags = {t.k: t.v for t in n.tags}
        if not tags:
            return
        spot_type, sub_type = classify_spot(tags)
        if spot_type is None:
            return
        if spot_type == "ruins" and not ruins_keep(tags, None, "node"):
            return
        self.spots.append({
            "osm_id": f"n{n.id}",
            "lat": n.location.lat,
            "lon": n.location.lon,
            "geom_type": "node",
            "spot_type": spot_type,
            "sub_type": sub_type,
            "area_m2": None,
            "osm_tags": json.dumps(dict(tags), ensure_ascii=False),
        })

    def way(self, w):
        tags = {t.k: t.v for t in w.tags}
        if not tags:
            return
        spot_type, sub_type = classify_spot(tags)
        if spot_type is None:
            return
        coords = [(n.lon, n.lat) for n in w.nodes if n.location.valid()]
        if len(coords) < 3:
            return
        area = _calc_area_m2_fast(coords)
        if spot_type == "ruins" and not ruins_keep(tags, area, "way"):
            return
        lat, lon = polygon_centroid(coords)
        self.spots.append({
            "osm_id": f"w{w.id}",
            "lat": lat,
            "lon": lon,
            "geom_type": "way",
            "spot_type": spot_type,
            "sub_type": sub_type,
            "area_m2": area,
            "osm_tags": json.dumps(dict(tags), ensure_ascii=False),
        })


# ─────────────────────────────────────────────
# Parallel extraction
# ─────────────────────────────────────────────

def run_extraction_parallel(filtered_pbf: str, output_csv: str, num_workers: int = None) -> str:
    if num_workers is None:
        num_workers = cpu_count()

    chunk_dir = os.path.join(os.path.dirname(output_csv), "chunks")
    os.makedirs(chunk_dir, exist_ok=True)

    # Step 1: Split PBF into chunks
    print("Splitting PBF into chunks...")
    chunks = split_pbf(filtered_pbf, chunk_dir, num_workers)

    # Step 2: Process chunks in parallel
    print(f"Processing {len(chunks)} chunks with {num_workers} workers...")
    with Pool(num_workers) as pool:
        results = pool.map(_process_chunk, chunks)

    # Step 3: Flatten + write CSV
    fieldnames = [
        "osm_id", "lat", "lon", "geom_type",
        "spot_type", "sub_type", "area_m2", "osm_tags",
    ]

    total = 0
    MIN_AREA = 30000  # m²
    # Only open-space spots need a minimum area; point-of-interest structures
    # (towers, ruins, abandoned buildings) are kept regardless of footprint.
    AREA_FILTERED_TYPES = {"parks", "brownfield", "quarry"}
    seen_ids = set()
    with open(output_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for spot_list in results:
            for row in spot_list:
                if row["osm_id"] in seen_ids:
                    continue
                seen_ids.add(row["osm_id"])
                if (row["spot_type"] in AREA_FILTERED_TYPES
                        and row["area_m2"] is not None
                        and row["area_m2"] < MIN_AREA):
                    continue
                writer.writerow(row)
                total += 1


    # Cleanup chunks
    for chunk in chunks:
        os.remove(chunk)
    try:
        os.rmdir(chunk_dir)
    except OSError:
        pass

    print(f"Extracted {total:,} spots → {output_csv}")
    return output_csv


# ─────────────────────────────────────────────
# Updated pipeline
# ─────────────────────────────────────────────

def build_pipeline(input_pbf: str, output_dir: str = "."):
    filtered_pbf = os.path.join(output_dir, "filtered.osm.pbf")
    output_csv = os.path.join(output_dir, "fpv_spots_raw.csv")

    pre_filter_pbf(input_pbf, filtered_pbf)
    run_extraction_parallel(filtered_pbf, output_csv)   # ← changed

    print("Pipeline complete.")
    return output_csv

if __name__ == "__main__":
    build_pipeline('../data/great-britain-260515.osm.pbf','output/')

