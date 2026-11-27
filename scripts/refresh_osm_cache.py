"""
Build the local OSM infrastructure cache for the OCF service area.

Writes ONE GeoPackage, cache/osm_ocf.gpkg (or $OSM_CACHE_DIR/osm_ocf.gpkg), with
layers roads, buildings, parking, leisure. OSMFilter reads it per request
using the GeoPackage R-tree index, so analysis never waits on Overpass.

The area is fetched in tiles (one combined-tags Overpass query per tile, with
retries; failed tiles are split into quarters) because a single query for the
whole county routinely times out.

Run:  python scripts/refresh_osm_cache.py [--tile-deg 0.1]
Re-run monthly to pick up new construction.
"""

import argparse
import os
import sys
import time

import geopandas as gpd
import pandas as pd
from shapely.geometry import box

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import osmnx as ox  # noqa: E402

from osm_filter import LAYER_TAGS, LAYERS, OSM_GPKG_PATH, split_layer  # noqa: E402

# OCF service area: Santa Clara County + southern Alameda County
BBOX_WEST, BBOX_SOUTH, BBOX_EAST, BBOX_NORTH = -122.25, 37.10, -121.55, 37.60

MAX_SPLIT_DEPTH = 2
RETRIES = 3


def combined_tags() -> dict:
    tags: dict = {}
    for layer in LAYERS:
        for k, v in LAYER_TAGS[layer].items():
            tags[k] = v
    return tags


def fetch_tile(west, south, east, north, depth=0):
    """Return a list of GeoDataFrames for this tile (splitting on repeated failure)."""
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tile-deg", type=float, default=0.1)
    ap.add_argument("--out", default=OSM_GPKG_PATH)
    args = ap.parse_args()

    ox.settings.requests_timeout = 300
    ox.settings.use_cache = False

    xs = []
    x = BBOX_WEST
    while x < BBOX_EAST - 1e-9:
        xs.append((x, min(x + args.tile_deg, BBOX_EAST)))
        x += args.tile_deg
    ys = []
    y = BBOX_SOUTH
    while y < BBOX_NORTH - 1e-9:
        ys.append((y, min(y + args.tile_deg, BBOX_NORTH)))
        y += args.tile_deg
    tiles = [(w, s, e, n) for (w, e) in xs for (s, n) in ys]

    print(f"Fetching {len(tiles)} tiles of {args.tile_deg}° over "
          f"{BBOX_SOUTH},{BBOX_WEST} → {BBOX_NORTH},{BBOX_EAST}")
    parts = []
    t_start = time.time()
    for i, (w, s, e, n) in enumerate(tiles, 1):
        t = time.time()
        got = fetch_tile(w, s, e, n)
        count = sum(len(g) for g in got)
        parts += got
        print(f"  [{i}/{len(tiles)}] {count} features in {time.time() - t:.0f}s")

    combined = pd.concat(parts) if parts else gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")
    combined = combined[~combined.index.duplicated(keep="first")]  # tiles overlap at edges
    combined = gpd.GeoDataFrame(combined, geometry="geometry", crs="EPSG:4326")

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    tmp = args.out + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    for layer in LAYERS:
        gdf = split_layer(combined, layer)
        gdf = gdf[gdf.geometry.notna()].reset_index(drop=True)
        gdf.to_file(tmp, layer=layer, driver="GPKG")
        print(f"  ✓ {layer}: {len(gdf)} features")
    os.replace(tmp, args.out)
    print(f"\n✓ Wrote {args.out} in {(time.time() - t_start) / 60:.1f} min")


if __name__ == "__main__":
    main()
