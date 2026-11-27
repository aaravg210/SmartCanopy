"""
Build the local OSM infrastructure cache for the OCF service area.

Writes ONE GeoPackage, cache/osm_ocf.gpkg (or $OSM_CACHE_DIR/osm_ocf.gpkg), with
layers roads, buildings, parking, leisure. OSMFilter reads it per request
using the GeoPackage R-tree index, so analysis never waits on Overpass.

Sources:
  geofabrik (default)  Download Geofabrik's daily Northern California extract
                       (~650 MB .osm.pbf) and cut the OCF bbox out with GDAL's
                       ogr2ogr. Reliable; takes ~15-40 min on a small VM.
  overpass             Tiled Overpass queries with retries. Public Overpass is
                       frequently overloaded (502/504/406), so this often fails.

Run:  python scripts/refresh_osm_cache.py [--source geofabrik|overpass]
Re-run monthly to pick up new construction.
"""

import argparse
import os
import subprocess
import sys
import time

import geopandas as gpd
import pandas as pd
from shapely.geometry import box

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from osm_filter import LAYER_TAGS, LAYERS, OSM_GPKG_PATH, split_layer  # noqa: E402

# OCF service area: Santa Clara County + southern Alameda County
BBOX_WEST, BBOX_SOUTH, BBOX_EAST, BBOX_NORTH = -122.25, 37.10, -121.55, 37.60

GEOFABRIK_URL = "https://download.geofabrik.de/north-america/us/california/norcal-latest.osm.pbf"
PBF_MAX_AGE_DAYS = 6

MAX_SPLIT_DEPTH = 2
RETRIES = 3


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def write_layers(layers: dict, out_path: str):
    """Write {layer: GeoDataFrame} to out_path atomically (tmp file + rename)."""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = out_path + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    for layer in LAYERS:
        gdf = layers[layer]
        gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty].reset_index(drop=True)
        if gdf.crs is None:
            gdf = gdf.set_crs("EPSG:4326")
        gdf.to_file(tmp, layer=layer, driver="GPKG")
        print(f"  ✓ {layer}: {len(gdf)} features")
    os.replace(tmp, out_path)


# ---------------------------------------------------------------------------
# Geofabrik
# ---------------------------------------------------------------------------

def download(url: str, dest: str):
    import requests
    if os.path.exists(dest) and (time.time() - os.path.getmtime(dest)) < PBF_MAX_AGE_DAYS * 86400:
        print(f"Using existing {dest}")
        return
    print(f"Downloading {url} …")
    part = dest + ".part"
    t = time.time()
    with requests.get(url, stream=True, timeout=60,
                      headers={"User-Agent": "SmartCanopy-cache-builder"}) as r:
        r.raise_for_status()
        total = int(r.headers.get("Content-Length", 0))
        done, next_report = 0, 0
        with open(part, "wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                f.write(chunk)
                done += len(chunk)
                if total and done >= next_report:
                    print(f"  {done / 1e6:.0f}/{total / 1e6:.0f} MB")
                    next_report += total // 10
    os.replace(part, dest)
    print(f"  ✓ downloaded in {time.time() - t:.0f}s")


def build_from_geofabrik(out_path: str, keep_pbf: bool):
    cache_dir = os.path.dirname(out_path)
    os.makedirs(cache_dir, exist_ok=True)
    pbf = os.path.join(cache_dir, "norcal-latest.osm.pbf")
    raw = os.path.join(cache_dir, "osm_raw_bbox.gpkg")

    download(GEOFABRIK_URL, pbf)

    if os.path.exists(raw):
        os.remove(raw)
    print("Extracting OCF bbox with ogr2ogr (single pass over the .pbf) …")
    t = time.time()
    subprocess.run([
        "ogr2ogr", "-f", "GPKG", raw, pbf,
        "-spat", str(BBOX_WEST), str(BBOX_SOUTH), str(BBOX_EAST), str(BBOX_NORTH),
        "-gt", "65536",
        "--config", "OSM_MAX_TMPFILE_SIZE", "1024",
        "lines", "multipolygons",
    ], check=True)
    print(f"  ✓ extracted in {(time.time() - t) / 60:.1f} min")

    leisure_vals = LAYER_TAGS["leisure"]["leisure"]
    leisure_sql = ", ".join(f"'{v}'" for v in leisure_vals)

    def read(layer, where, keep):
        gdf = gpd.read_file(raw, layer=layer, where=where)
        cols = [c for c in keep if c in gdf.columns] + ["geometry"]
        return gdf[cols]

    layers = {
        "roads": read("lines", "highway IS NOT NULL", ["highway", "name"]),
        "buildings": read("multipolygons", "building IS NOT NULL", ["building", "name"]),
        "parking": read("multipolygons", "amenity = 'parking'", ["amenity", "name"]),
        "leisure": read("multipolygons", f"leisure IN ({leisure_sql})", ["leisure", "name"]),
    }
    write_layers(layers, out_path)

    os.remove(raw)
    if not keep_pbf:
        os.remove(pbf)


# ---------------------------------------------------------------------------
# Overpass (fallback)
# ---------------------------------------------------------------------------

def combined_tags() -> dict:
    tags: dict = {}
    for layer in LAYERS:
        for k, v in LAYER_TAGS[layer].items():
            tags[k] = v
    return tags


def fetch_tile(west, south, east, north, depth=0):
    """Return a list of GeoDataFrames for this tile (splitting on repeated failure)."""
    import osmnx as ox
    tags = combined_tags()
    for attempt in range(1, RETRIES + 1):
        try:
            gdf = ox.features.features_from_polygon(box(west, south, east, north), tags=tags)
            return [gdf]
        except ox._errors.InsufficientResponseError:
            return []  # empty tile
        except Exception as e:
            print(f"    attempt {attempt} failed: {type(e).__name__}: {str(e)[:100]}")
            time.sleep(10 * attempt)
    if depth >= MAX_SPLIT_DEPTH:
        raise RuntimeError(f"Tile {west},{south},{east},{north} failed after splitting")
    print(f"    splitting tile (depth {depth + 1})")
    mx, my = (west + east) / 2, (south + north) / 2
    out = []
    for w, s, e, n in [(west, south, mx, my), (mx, south, east, my),
                       (west, my, mx, north), (mx, my, east, north)]:
        out += fetch_tile(w, s, e, n, depth + 1)
    return out


def build_from_overpass(out_path: str, tile_deg: float):
    import osmnx as ox
    ox.settings.requests_timeout = 300
    ox.settings.use_cache = False

    def steps(lo, hi):
        out, v = [], lo
        while v < hi - 1e-9:
            out.append((v, min(v + tile_deg, hi)))
            v += tile_deg
        return out

    tiles = [(w, s, e, n) for (w, e) in steps(BBOX_WEST, BBOX_EAST)
             for (s, n) in steps(BBOX_SOUTH, BBOX_NORTH)]
    print(f"Fetching {len(tiles)} tiles of {tile_deg}° from Overpass")
    parts = []
    for i, (w, s, e, n) in enumerate(tiles, 1):
        t = time.time()
        got = fetch_tile(w, s, e, n)
        parts += got
        print(f"  [{i}/{len(tiles)}] {sum(len(g) for g in got)} features in {time.time() - t:.0f}s")

    combined = pd.concat(parts) if parts else gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")
    combined = combined[~combined.index.duplicated(keep="first")]  # tiles overlap at edges
    combined = gpd.GeoDataFrame(combined, geometry="geometry", crs="EPSG:4326")
    write_layers({layer: split_layer(combined, layer) for layer in LAYERS}, out_path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["geofabrik", "overpass"], default="geofabrik")
    ap.add_argument("--tile-deg", type=float, default=0.1, help="overpass tile size")
    ap.add_argument("--keep-pbf", action="store_true", help="keep the downloaded .pbf")
    ap.add_argument("--out", default=OSM_GPKG_PATH)
    args = ap.parse_args()

    t_start = time.time()
    print(f"Building {args.out} from {args.source} for bbox "
          f"{BBOX_SOUTH},{BBOX_WEST} → {BBOX_NORTH},{BBOX_EAST}")
    if args.source == "geofabrik":
        build_from_geofabrik(args.out, args.keep_pbf)
    else:
        build_from_overpass(args.out, args.tile_deg)
    print(f"\n✓ Wrote {args.out} in {(time.time() - t_start) / 60:.1f} min")


if __name__ == "__main__":
    main()
