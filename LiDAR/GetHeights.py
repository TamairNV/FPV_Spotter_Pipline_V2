import requests, numpy as np, matplotlib.pyplot as plt
from scipy.ndimage import uniform_filter, maximum_filter, minimum_filter, label
from rasterio.io import MemoryFile
from pyproj import Transformer

FR_WCS  = "https://environment.data.gov.uk/spatialdata/lidar-composite-digital-surface-model-first-return-dsm-1m/wcs"
FR_COV  = "df4e3ec3-315e-48aa-aaaf-b5ae74d7b2bb__Lidar_Composite_Elevation_FZ_DSM_1m"
LR_WCS  = "https://environment.data.gov.uk/spatialdata/lidar-composite-digital-surface-model-last-return-dsm-1m/wcs"
LR_COV  = "9ba4d5ac-d596-445a-9056-dae3ddec0178__Lidar_Composite_Elevation_LZ_DSM_1m"
DTM_WCS = "https://environment.data.gov.uk/spatialdata/lidar-composite-digital-terrain-model-dtm-1m/wcs"
DTM_COV = "13787b9a-26a4-4775-8523-806d13af58fc__Lidar_Composite_Elevation_DTM_1m"

_tf = Transformer.from_crs("EPSG:4326", "EPSG:27700", always_xy=True)


def fetch_raster(wcs_url, cov_id, lat, lon, radius_m):
    e, n = _tf.transform(lon, lat)
    params = {
        "service": "WCS", "version": "2.0.1", "request": "GetCoverage",
        "coverageId": cov_id, "format": "image/tiff",
        "subset": [f"E({e-radius_m},{e+radius_m})", f"N({n-radius_m},{n+radius_m})"]
    }
    r = requests.get(wcs_url, params=params, timeout=120)
    r.raise_for_status()
    if b"ExceptionReport" in r.content[:500]:
        raise RuntimeError(r.content[:800].decode(errors="ignore"))
    with MemoryFile(r.content) as mf, mf.open() as ds:
        data = ds.read(1).astype("float32")
        nodata = ds.nodata
    if nodata is not None:
        data[data == nodata] = np.nan
    return data


def score_structure(relief, wall, core_mask):
    """Score based on wall structures + flyable openness within the core."""
    wall_core = wall & core_mask
    core_relief = relief[core_mask & ~np.isnan(relief)]
    n_core = np.count_nonzero(core_mask)

    if n_core == 0 or len(core_relief) == 0:
        return {k: 0 for k in ['total','wall_score','relief_score','area_score',
                               'openness_score','wall_frac','relief_p90',
                               'max_area_m2','open_frac']}

    # 1. WALL PRESENCE (0-30): fraction of core that is standing structure
    wall_frac = np.count_nonzero(wall_core) / n_core
    wall_score = min(wall_frac / 0.20, 1.0) * 30   # 20% wall coverage = full

    # 2. RELIEF HEIGHT (0-30): 90th pct height above local ground
    relief_p90 = np.percentile(core_relief, 90)
    relief_score = min(relief_p90 / 6.0, 1.0) * 30  # 6m+ = full

    # 3. STRUCTURE AREA (0-25): biggest connected wall blob (rejects spikes)
    labeled, nlab = label(wall_core)
    if nlab > 0:
        sizes = np.bincount(labeled.ravel())[1:]
        max_area_m2 = sizes.max()          # 1px = 1m2 at 1m res
    else:
        max_area_m2 = 0
    area_score = min(max_area_m2 / 60.0, 1.0) * 25  # 60m2 connected = full

    # 4. OPENNESS (0-15): flyable interior. Walls present AND gaps between them.
    open_frac = np.count_nonzero((relief < 1.0) & core_mask) / n_core
    # reward the sweet spot: mostly open but with real walls around
    if wall_frac > 0.03 and 0.3 < open_frac < 0.95:
        openness_score = 15
    elif wall_frac > 0.03:
        openness_score = 7
    else:
        openness_score = 0   # solid mass (aqueduct) or empty field = no bonus

    total = wall_score + relief_score + area_score + openness_score
    return {
        'total':          round(total, 1),
        'wall_score':     round(wall_score, 1),
        'relief_score':   round(relief_score, 1),
        'area_score':     round(area_score, 1),
        'openness_score': round(openness_score, 1),
        'wall_frac':      round(wall_frac, 3),
        'relief_p90':     round(relief_p90, 1),
        'max_area_m2':    int(max_area_m2),
        'open_frac':      round(open_frac, 3),
    }


def analyze_spot(lat, lon, radius_m=200, core_radius=45,
                 tree_threshold=2.0, structure_floor=3.0):
    print("Fetching first return DSM...")
    fr = fetch_raster(FR_WCS, FR_COV, lat, lon, radius_m)
    print("Fetching last return DSM...")
    lr = fetch_raster(LR_WCS, LR_COV, lat, lon, radius_m)
    print("Fetching DTM...")
    dtm = fetch_raster(DTM_WCS, DTM_COV, lat, lon, radius_m)

    h = min(fr.shape[0], lr.shape[0], dtm.shape[0])
    w = min(fr.shape[1], lr.shape[1], dtm.shape[1])
    fr, lr, dtm = fr[:h,:w], lr[:h,:w], dtm[:h,:w]

    # height above terrain (last return penetrates canopy)
    height = lr - dtm
    height[height < 0] = 0

    # soft tree removal: tall canopy gap only, walls preserved
    veg = fr - lr
    veg_smooth = uniform_filter(np.nan_to_num(veg, nan=0), size=5)
    trees = (veg_smooth > tree_threshold) & ((fr - dtm) > structure_floor)
    height_clean = height.copy()
    height_clean[trees] = np.nan

    # LOCAL RELIEF: height above nearby ground — makes walls pop regardless
    # of whether they sit in grass or near trees. Immune to courtyard averaging.
    filled = np.nan_to_num(height_clean, nan=0)
    local_floor = minimum_filter(filled, size=21)
    relief = filled - local_floor
    relief[np.isnan(height_clean)] = np.nan

    wall = relief > 1.5   # standing structure = 1.5m+ above local ground

    center = (h // 2, w // 2)
    yy, xx = np.ogrid[:h, :w]
    dist = np.sqrt((yy - center[0])**2 + (xx - center[1])**2)
    core_mask = dist <= core_radius

    score = score_structure(relief, wall, core_mask)

    # ---- plots ----
    fig, axes = plt.subplots(2, 3, figsize=(20, 13))

    im00 = axes[0,0].imshow(fr, cmap="terrain")
    axes[0,0].set_title("First Return (canopy + roofs)")
    plt.colorbar(im00, ax=axes[0,0], shrink=0.7)

    im01 = axes[0,1].imshow(lr, cmap="terrain")
    axes[0,1].set_title("Last Return (penetrates trees)")
    plt.colorbar(im01, ax=axes[0,1], shrink=0.7)

    im02 = axes[0,2].imshow(veg, cmap="coolwarm")
    axes[0,2].set_title("First - Last (canopy gap)")
    plt.colorbar(im02, ax=axes[0,2], shrink=0.7)

    im10 = axes[1,0].imshow(relief, cmap="magma")
    axes[1,0].set_title("Local Relief (walls pop above ground)")
    plt.colorbar(im10, ax=axes[1,0], shrink=0.7)

    im11 = axes[1,1].imshow(wall.astype(float), cmap="hot")
    axes[1,1].set_title("Detected Walls (relief > 1.5m)")

    im12 = axes[1,2].imshow(relief, cmap="magma")
    axes[1,2].set_title("Score Zone (core)")
    plt.colorbar(im12, ax=axes[1,2], shrink=0.7)
    circle = plt.Circle((center[1], center[0]), core_radius,
                        fill=False, color='lime', linewidth=2, linestyle='--')
    axes[1,2].add_patch(circle)
    axes[1,2].text(center[1] + core_radius, center[0],
                   f'Core {core_radius}m', color='lime', fontsize=8)

    for ax in axes.flat:
        ax.set_xticks([]); ax.set_yticks([])
    plt.tight_layout()
    plt.show()

    print(f"\n{'='*55}")
    print(f"  FPV SPOT SCORE: {score['total']}/100")
    print(f"{'='*55}")
    print(f"  Walls:     {score['wall_score']}/30  ({score['wall_frac']*100:.1f}% of core is structure)")
    print(f"  Relief:    {score['relief_score']}/30  (P90 = {score['relief_p90']}m above ground)")
    print(f"  Area:      {score['area_score']}/25  (biggest blob = {score['max_area_m2']}m2)")
    print(f"  Openness:  {score['openness_score']}/15  ({score['open_frac']*100:.1f}% flyable open)")
    print(f"{'='*55}")

    return score


# Ravensworth Castle (ruin) — center in courtyard
#score = analyze_spot(54.933627030252644, -1.7197776792768895, radius_m=200)
# Aqueduct
#score = analyze_spot(54.92662479022985, -1.6380933854044462, radius_m=100)
score = analyze_spot(54.97207, -1.61961, radius_m=100)

