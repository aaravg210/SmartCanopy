"""
OpenStreetMap infrastructure masks for planting-site analysis.

Fast path: a local GeoPackage built by `python scripts/refresh_osm_cache.py`
(layers: roads, buildings, parking, leisure). Each request reads only the
features in its bounding box via the GeoPackage R-tree index (~tens of ms).

Fallback: ONE combined live Overpass query with a short timeout. If that also
fails, analysis continues NDVI-only (NDVI already rejects roofs and pavement;
OSM is a safety net) and the result is flagged `osm_available: False`.

Public Overpass routinely takes 60-90 s per query or returns 502, which is why
the request path must never depend on it.
"""

import logging
import os
from typing import Dict, Optional

import geopandas as gpd
import numpy as np
from rasterio import features
from shapely.geometry import box

from cv.site_analysis import Grid

logger = logging.getLogger(__name__)

_DEFAULT_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
OSM_CACHE_DIR = os.environ.get("OSM_CACHE_DIR", _DEFAULT_CACHE_DIR)
OSM_GPKG_PATH = os.path.join(OSM_CACHE_DIR, "osm_ocf.gpkg")
# Older per-layer cache files, still honoured if present
LEGACY_GPKG = {
    "roads": os.path.join(OSM_CACHE_DIR, "ocf_roads.gpkg"),
    "buildings": os.path.join(OSM_CACHE_DIR, "ocf_buildings.gpkg"),
    "parking": os.path.join(OSM_CACHE_DIR, "ocf_parking.gpkg"),
}

LAYERS = ("roads", "buildings", "parking", "leisure")

# Tags per layer (used by the live fallback and the cache refresh script)
LAYER_TAGS = {
    "roads": {"highway": True},
    "buildings": {"building": True},
    "parking": {"amenity": "parking"},
    # Hard-surface / non-plantable leisure. Parks and gardens are deliberately excluded.
    "leisure": {"leisure": ["tennis_court", "swimming_pool", "pitch", "sports_centre",
                            "track", "ice_rink", "golf_course", "playground"]},
}

LIVE_TIMEOUT_S = 10

# Clearance buffers (metres)
BUFFER_BUILDING_M = 3.0
BUFFER_PARKING_M = 1.0
BUFFER_LEISURE_M = 1.0
# Roads are mapped as centre-lines: buffer by an approximate half carriageway width
ROAD_HALF_WIDTH_M = {
    "motorway": 12.0, "trunk": 10.0, "primary": 7.0, "secondary": 6.0, "tertiary": 5.0,
    "motorway_link": 5.0, "trunk_link": 5.0, "primary_link": 4.5, "secondary_link": 4.5,
    "tertiary_link": 4.0, "residential": 4.0, "unclassified": 4.0, "living_street": 3.5,
    "service": 2.5, "road": 4.0, "busway": 4.0,
    "footway": 1.0, "path": 1.0, "cycleway": 1.0, "pedestrian": 1.5, "steps": 1.0,
    "track": 1.5, "bridleway": 1.0, "corridor": 1.0,
}
ROAD_HALF_WIDTH_DEFAULT_M = 3.0
# Highway values that are not hard surfaces
ROAD_IGNORE = {"proposed", "construction", "abandoned", "razed", "disused", "platform"}


class OSMFilter:
    """Loads OSM infrastructure and rasterises it onto an analysis grid."""

    def __init__(self):
        self.gpkg_available = os.path.exists(OSM_GPKG_PATH)
        self.legacy_available = {k: os.path.exists(p) for k, p in LEGACY_GPKG.items()}
        src = ("osm_ocf.gpkg" if self.gpkg_available
               else "legacy gpkg" if any(self.legacy_available.values()) else "live Overpass only")
        print(f"✓ OSM Filter initialized ({src})")

    # ------------------------------------------------------------------ fetch

    def get_infrastructure_data(self, grid: Grid) -> Dict:
        """
        Return {'roads','buildings','parking','leisure': GeoDataFrame (EPSG:4326),
                'available': bool, 'source': str} for the grid's bounding box.
        """
        bbox = grid.bbox_wgs84()
        layers: Dict[str, Optional[gpd.GeoDataFrame]] = {name: None for name in LAYERS}
        sources = set()

        for name in LAYERS:
            gdf = None
            if self.gpkg_available:
                gdf = self._read_gpkg(OSM_GPKG_PATH, bbox, layer=name)
            elif self.legacy_available.get(name):
                gdf = self._read_gpkg(LEGACY_GPKG[name], bbox)
            if gdf is not None:
                layers[name] = gdf
                sources.add("cache")

        missing = [n for n, g in layers.items() if g is None]
        if missing:
            live = self._fetch_live(bbox, missing)
            if live is not None:
                layers.update(live)
                sources.add("live")

        available = all(layers[n] is not None for n in ("roads", "buildings"))
        out = {n: (g if g is not None else gpd.GeoDataFrame(geometry=[], crs="EPSG:4326"))
               for n, g in layers.items()}
        out["available"] = available
        out["source"] = "+".join(sorted(sources)) or "none"
        return out

    @staticmethod
    def _read_gpkg(path: str, bbox, layer: Optional[str] = None) -> Optional[gpd.GeoDataFrame]:
        try:
            gdf = gpd.read_file(path, layer=layer, bbox=bbox)
            if gdf.crs is None:
                gdf = gdf.set_crs("EPSG:4326")
            return gdf
        except Exception as e:
            logger.warning(f"Could not read OSM cache {path} layer={layer}: {e}")
            return None

    @staticmethod
    def _fetch_live(bbox, layer_names) -> Optional[Dict[str, gpd.GeoDataFrame]]:
        """One combined Overpass query for all missing layers, with a hard timeout."""
        try:
            import osmnx as ox
            ox.settings.requests_timeout = LIVE_TIMEOUT_S
            ox.settings.overpass_rate_limit = False
            tags: Dict = {}
            for n in layer_names:
                for k, v in LAYER_TAGS[n].items():
                    if k in tags and tags[k] is not True:
                        tags[k] = list(set(_as_list(tags[k]) + _as_list(v)))
                    else:
                        tags[k] = v
            gdf = ox.features.features_from_polygon(box(*bbox), tags=tags)
        except Exception as e:
            logger.warning(f"Live OSM fetch failed ({type(e).__name__}: {str(e)[:120]})")
            return None
        return {n: split_layer(gdf, n) for n in layer_names}

    # ------------------------------------------------------------------ rasterise

    def rasterize(self, osm_data: Dict, grid: Grid) -> Dict[str, Optional[np.ndarray]]:
        """
        Rasterise OSM layers onto the grid.

        Returns {'infra': buffered union of all layers (planting forbidden),
                 'buildings': raw building footprints, 'roads': road surface}.
        Masks are None when OSM data is unavailable.
        """
        if not osm_data.get("available"):
            infra = self._burn(self._buffered(osm_data, grid), grid)  # whatever we have
            return {"infra": infra, "buildings": None, "roads": None}

        layers_utm = {n: _to_crs(osm_data[n], grid.crs) for n in LAYERS}
        buildings = self._burn(_polygons(layers_utm["buildings"]).geometry, grid)
        road_geoms = _road_surface(layers_utm["roads"])
        roads = self._burn(road_geoms, grid)
        infra = self._burn(self._buffered(osm_data, grid, layers_utm), grid)
        return {"infra": infra, "buildings": buildings, "roads": roads}

    @staticmethod
    def _buffered(osm_data: Dict, grid: Grid, layers_utm: Optional[Dict] = None):
        if layers_utm is None:
            layers_utm = {n: _to_crs(osm_data[n], grid.crs) for n in LAYERS}
        geoms = []
        geoms += list(_road_surface(layers_utm["roads"]))
        geoms += list(_polygons(layers_utm["buildings"]).geometry.buffer(BUFFER_BUILDING_M))
        geoms += list(_polygons(layers_utm["parking"]).geometry.buffer(BUFFER_PARKING_M))
        geoms += list(_polygons(layers_utm["leisure"]).geometry.buffer(BUFFER_LEISURE_M))
        return geoms

    @staticmethod
    def _burn(geoms, grid: Grid) -> np.ndarray:
        shapes = [(g, 1) for g in geoms if g is not None and not g.is_empty]
        if not shapes:
            return np.zeros(grid.shape, dtype=bool)
        return features.rasterize(shapes, out_shape=grid.shape, transform=grid.affine,
                                  fill=0, dtype=np.uint8, all_touched=True).astype(bool)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _as_list(v):
    return list(v) if isinstance(v, (list, tuple, set)) else [v]


def _to_crs(gdf: gpd.GeoDataFrame, crs: str) -> gpd.GeoDataFrame:
    if gdf is None or len(gdf) == 0:
        return gpd.GeoDataFrame(geometry=[], crs=crs)
    if gdf.crs is None:
        gdf = gdf.set_crs("EPSG:4326")
    return gdf.to_crs(crs)


def _polygons(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    if len(gdf) == 0:
        return gdf
    return gdf[gdf.geometry.geom_type.isin(["Polygon", "MultiPolygon"])]


def _road_surface(roads_utm: gpd.GeoDataFrame):
    """Buffer road lines by a per-class half width; polygons (areas) by 0.5 m."""
    if len(roads_utm) == 0:
        return []
    out = []
    hw = roads_utm["highway"] if "highway" in roads_utm.columns else None
    for i, geom in enumerate(roads_utm.geometry):
        if geom is None or geom.is_empty or geom.geom_type in ("Point", "MultiPoint"):
            continue
        cls = str(hw.iloc[i]) if hw is not None else ""
        if cls in ROAD_IGNORE:
            continue
        if geom.geom_type in ("Polygon", "MultiPolygon"):
            out.append(geom.buffer(0.5))
        else:
            out.append(geom.buffer(ROAD_HALF_WIDTH_M.get(cls, ROAD_HALF_WIDTH_DEFAULT_M)))
    return out


def split_layer(gdf: gpd.GeoDataFrame, layer: str) -> gpd.GeoDataFrame:
    """Pick the features belonging to one layer out of a combined-tags OSM result."""
    if gdf is None or len(gdf) == 0:
        return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")
    (key, val), = LAYER_TAGS[layer].items()
    if key not in gdf.columns:
        return gpd.GeoDataFrame(geometry=[], crs=gdf.crs)
    col = gdf[key]
    if val is True:
        sel = col.notna()
    else:
        sel = col.isin(_as_list(val))
    keep = [c for c in ("geometry", key, "name") if c in gdf.columns]
    return gdf.loc[sel, keep].copy()


if __name__ == "__main__":
    import time
    lat, lon = 37.33548, -121.88823  # San Jose City Hall
    g = Grid.centered_on(lat, lon, 40)
    f = OSMFilter()
    t = time.time()
    data = f.get_infrastructure_data(g)
    masks = f.rasterize(data, g)
    print(f"source={data['source']} available={data['available']} in {time.time() - t:.1f}s")
    for n in LAYERS:
        print(f"  {n}: {len(data[n])} features")
    print(f"  infra mask covers {masks['infra'].mean() * 100:.1f}% of grid")
