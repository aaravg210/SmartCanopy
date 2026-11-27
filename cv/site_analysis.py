"""
Planting-site analysis on a metric raster grid.

Inputs are float arrays sampled on a common projected (UTM) grid with square
pixels of ``Grid.pixel_m`` metres:

    R, G, B, N   NAIP digital numbers (0-255)
    slope        terrain slope in degrees            (optional)
    canopy_h     canopy height in metres (Meta CHM)  (optional)

plus optional boolean masks rasterised from OpenStreetMap on the same grid.

This module does no network or Earth Engine access, so it is deterministic and
unit-testable on synthetic arrays (see tests/test_site_analysis.py).

Pipeline:
    classify_land_cover()  -> per-pixel classes + "plantable" mask
    find_planting_sites()  -> distance-transform clearance, greedy placement,
                              scored sites with exact lat/lon
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import IntEnum
from functools import cached_property
from typing import Dict, List, Optional, Tuple

import numpy as np
from scipy import ndimage

# Bump whenever thresholds or scoring change, so cached results are invalidated.
CV_VERSION = "2.1"

# ---------------------------------------------------------------------------
# Classification thresholds (true NDVI, NAIP DN 0-255)
# ---------------------------------------------------------------------------

NDVI_IMPERVIOUS_MAX = 0.10      # below: concrete, asphalt, roofs, gravel
# Between the two: bare soil / mulch / dry lawn — but weathered concrete and
# concrete/grass mixed pixels also land here in NAIP, so this band is NOT plantable.
NDVI_VEGETATION_MIN = 0.20      # every plantable pixel must be at least this green
SITE_MIN_AVG_NDVI = 0.25        # and a site's surrounding ground must average this

WATER_NDVI_MAX = 0.0
WATER_NIR_MAX = 60              # water absorbs NIR strongly

SHADOW_BRIGHTNESS_MAX = 40      # mean of R,G,B,N; deep shadow is unreliable
SHADOW_NDVI_MAX = 0.30          # shadowed lawn above this is still kept

CANOPY_HEIGHT_MIN_M = 2.5       # CHM height that counts as an existing tree
CANOPY_HEIGHT_NDVI_MIN = 0.20   # ...and still green today (tree not removed)

# Texture fallback, used for canopy detection when no canopy-height band exists
CANOPY_TEXTURE_WINDOW_PX = 5
CANOPY_TEXTURE_NDVI_MIN = 0.35
CANOPY_TEXTURE_STD_MIN = 18.0   # NIR std-dev (DN): crowns are rough, lawns smooth
CANOPY_DARK_NDVI_MIN = 0.45
CANOPY_DARK_VISIBLE_MAX = 60    # mean RGB (DN): crowns are darker than lawns
CANOPY_MIN_AREA_M2 = 3.0        # ignore isolated textured specks
CANOPY_MAX_HOLE_M2 = 4.0        # gaps inside a crown smaller than this count as canopy

CANOPY_BUFFER_M = 2.0           # keep new trees out from under existing crowns
MIN_COMPONENT_M2 = 4.0          # drop plantable fragments smaller than this

# ---------------------------------------------------------------------------
# Placement and scoring
# ---------------------------------------------------------------------------

# Min distance from a site to the nearest non-plantable pixel (≈ 6 ft wide strip)
MIN_CLEARANCE_M = 0.9
SPACE_FULL_M = 4.0              # clearance at which the space score saturates
MAX_CANOPY_RADIUS_M = 6.0       # cap used for spacing and reported canopy size
MIN_SPACING_M = 6.0             # min distance between recommended trees (~20 ft)
SLOPE_MAX_DEG = 15.0
MAX_SITES = 8

SCORE_WEIGHTS = {
    "space": 0.35,
    "surface": 0.25,
    "building": 0.15,
    "slope": 0.10,
    "proximity": 0.15,
}
# Distance-to-building scoring curve (metres -> score)
BUILDING_SCORE_X = [0.0, 2.0, 4.0, 10.0, 20.0]
BUILDING_SCORE_Y = [0.0, 0.2, 1.0, 1.0, 0.8]
BUILDING_SCORE_UNKNOWN = 0.7    # no OSM data available

# Tree size classes by mature canopy diameter (metres)
SIZE_SMALL_MAX_M = 7.6          # < 25 ft
SIZE_MEDIUM_MAX_M = 12.2        # < 40 ft


class LandCover(IntEnum):
    NODATA = 0
    WATER = 1
    IMPERVIOUS = 2
    SHADOW = 3
    BARE = 4
    VEGETATION = 5
    CANOPY = 6
    INFRASTRUCTURE = 7


# ---------------------------------------------------------------------------
# Grid geometry
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Grid:
    """North-up raster grid in a projected CRS. (x0, y0) is the top-left corner."""

    x0: float
    y0: float
    pixel_m: float
    width: int
    height: int
    crs: str  # e.g. "EPSG:32610"

    @staticmethod
    def utm_crs_for(lat: float, lon: float) -> str:
        zone = int((lon + 180) // 6) + 1
        return f"EPSG:{32600 + zone if lat >= 0 else 32700 + zone}"

    @classmethod
    def centered_on(cls, lat: float, lon: float, half_size_m: float,
                    pixel_m: float = 0.6) -> "Grid":
        """Square grid of side 2*half_size_m centred on (lat, lon), snapped to pixel_m."""
        crs = cls.utm_crs_for(lat, lon)
        from pyproj import Transformer
        x, y = Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform(lon, lat)
        n = int(math.ceil(2 * half_size_m / pixel_m))
        x0 = math.floor((x - n * pixel_m / 2) / pixel_m) * pixel_m
        y0 = math.ceil((y + n * pixel_m / 2) / pixel_m) * pixel_m
        return cls(x0=x0, y0=y0, pixel_m=pixel_m, width=n, height=n, crs=crs)

    @property
    def shape(self) -> Tuple[int, int]:
        return (self.height, self.width)

    @property
    def bounds(self) -> Tuple[float, float, float, float]:
        """(minx, miny, maxx, maxy) in grid CRS."""
        return (self.x0, self.y0 - self.height * self.pixel_m,
                self.x0 + self.width * self.pixel_m, self.y0)

    @property
    def affine(self):
        """rasterio-compatible Affine transform."""
        from affine import Affine
        return Affine(self.pixel_m, 0.0, self.x0, 0.0, -self.pixel_m, self.y0)

    @cached_property
    def _to_wgs84(self):
        from pyproj import Transformer
        return Transformer.from_crs(self.crs, "EPSG:4326", always_xy=True)

    @cached_property
    def _from_wgs84(self):
        from pyproj import Transformer
        return Transformer.from_crs("EPSG:4326", self.crs, always_xy=True)

    def pixel_to_xy(self, row: float, col: float) -> Tuple[float, float]:
        return (self.x0 + (col + 0.5) * self.pixel_m,
                self.y0 - (row + 0.5) * self.pixel_m)

    def pixel_to_latlon(self, row: float, col: float) -> Tuple[float, float]:
        x, y = self.pixel_to_xy(row, col)
        lon, lat = self._to_wgs84.transform(x, y)
        return (lat, lon)

    def latlon_to_pixel(self, lat: float, lon: float) -> Tuple[float, float]:
        x, y = self._from_wgs84.transform(lon, lat)
        return ((self.y0 - y) / self.pixel_m - 0.5, (x - self.x0) / self.pixel_m - 0.5)

    def bbox_wgs84(self) -> Tuple[float, float, float, float]:
        """(min_lon, min_lat, max_lon, max_lat) covering the grid."""
        minx, miny, maxx, maxy = self.bounds
        xs = [minx, maxx, minx, maxx]
        ys = [miny, miny, maxy, maxy]
        lons, lats = self._to_wgs84.transform(xs, ys)
        return (min(lons), min(lats), max(lons), max(lats))


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

@dataclass
class Classification:
    classes: np.ndarray            # uint8 LandCover per pixel
    ndvi: np.ndarray               # float, NaN where nodata
    plantable: np.ndarray          # bool
    canopy: np.ndarray             # bool, existing tree canopy (before buffer)
    canopy_source: str             # "canopy_height" | "texture"
    pixel_m: float
    stats: Dict[str, float] = field(default_factory=dict)


def compute_ndvi(red: np.ndarray, nir: np.ndarray) -> np.ndarray:
    red = red.astype(np.float64)
    nir = nir.astype(np.float64)
    denom = nir + red
    with np.errstate(divide="ignore", invalid="ignore"):
        ndvi = np.where(denom > 0, (nir - red) / denom, np.nan)
    return ndvi


def _local_std(a: np.ndarray, size: int) -> np.ndarray:
    a = a.astype(np.float64)
    mean = ndimage.uniform_filter(a, size=size, mode="nearest")
    mean_sq = ndimage.uniform_filter(a * a, size=size, mode="nearest")
    return np.sqrt(np.maximum(mean_sq - mean * mean, 0.0))


def _remove_small(mask: np.ndarray, min_pixels: int) -> np.ndarray:
    if min_pixels <= 1 or not mask.any():
        return mask
    labeled, n = ndimage.label(mask)
    if n == 0:
        return mask
    sizes = np.bincount(labeled.ravel())
    keep = sizes >= min_pixels
    keep[0] = False
    return keep[labeled]


def _remove_large(mask: np.ndarray, max_pixels: int) -> np.ndarray:
    """Keep only connected components with at most max_pixels pixels."""
    if not mask.any():
        return mask
    labeled, _ = ndimage.label(mask)
    sizes = np.bincount(labeled.ravel())
    keep = sizes <= max_pixels
    keep[0] = False
    return keep[labeled]


def _detect_canopy(bands: Dict[str, np.ndarray], ndvi: np.ndarray, valid: np.ndarray,
                   pixel_m: float) -> Tuple[np.ndarray, str]:
    ndvi0 = np.nan_to_num(ndvi, nan=-1.0)
    chm = bands.get("canopy_h")
    if chm is not None:
        canopy = valid & (chm >= CANOPY_HEIGHT_MIN_M) & (ndvi0 >= CANOPY_HEIGHT_NDVI_MIN)
        source = "canopy_height"
    else:
        nir_std = _local_std(bands["N"], CANOPY_TEXTURE_WINDOW_PX)
        visible = (bands["R"].astype(np.float64) + bands["G"] + bands["B"]) / 3.0
        textured = (ndvi0 >= CANOPY_TEXTURE_NDVI_MIN) & (nir_std >= CANOPY_TEXTURE_STD_MIN)
        dark_green = (ndvi0 >= CANOPY_DARK_NDVI_MIN) & (visible <= CANOPY_DARK_VISIBLE_MAX)
        canopy = valid & (textured | dark_green)
        source = "texture"
    # Fill small gaps inside crowns (not whole lawns enclosed by a ring of trees), drop specks
    canopy = ndimage.binary_closing(canopy, structure=np.ones((3, 3)), iterations=1)
    holes = ndimage.binary_fill_holes(canopy) & ~canopy
    canopy = (canopy | _remove_large(holes, int(round(CANOPY_MAX_HOLE_M2 / pixel_m ** 2)))) & valid
    canopy = _remove_small(canopy, int(round(CANOPY_MIN_AREA_M2 / pixel_m ** 2)))
    return canopy, source


def classify_land_cover(bands: Dict[str, np.ndarray], pixel_m: float,
                        infra_mask: Optional[np.ndarray] = None,
                        radius_mask: Optional[np.ndarray] = None) -> Classification:
    """
    Classify every pixel and derive the plantable mask.

    Args:
        bands: dict with R, G, B, N (required) and optional canopy_h.
        pixel_m: pixel size in metres.
        infra_mask: True where OSM infrastructure (already buffered) forbids planting.
        radius_mask: optional analysis-area mask used only for summary stats.
    """
    R = bands["R"].astype(np.float64)
    G = bands["G"].astype(np.float64)
    B = bands["B"].astype(np.float64)
    N = bands["N"].astype(np.float64)

    ndvi = compute_ndvi(R, N)
    valid = np.isfinite(ndvi) & ((R + G + B + N) > 0)
    ndvi0 = np.nan_to_num(ndvi, nan=-1.0)
    brightness = (R + G + B + N) / 4.0

    classes = np.full(ndvi.shape, LandCover.NODATA, dtype=np.uint8)
    classes[valid] = LandCover.IMPERVIOUS
    classes[valid & (ndvi0 >= NDVI_IMPERVIOUS_MAX)] = LandCover.BARE
    classes[valid & (ndvi0 >= NDVI_VEGETATION_MIN)] = LandCover.VEGETATION

    water = valid & (ndvi0 < WATER_NDVI_MAX) & (N < WATER_NIR_MAX)
    classes[water] = LandCover.WATER
    shadow = valid & ~water & (brightness < SHADOW_BRIGHTNESS_MAX) & (ndvi0 < SHADOW_NDVI_MAX)
    classes[shadow] = LandCover.SHADOW

    canopy, canopy_source = _detect_canopy(bands, ndvi, valid, pixel_m)
    classes[canopy] = LandCover.CANOPY

    if infra_mask is not None:
        classes[valid & infra_mask] = LandCover.INFRASTRUCTURE

    plantable = classes == LandCover.VEGETATION
    if canopy.any():
        dist_to_canopy = ndimage.distance_transform_edt(~canopy) * pixel_m
        plantable &= dist_to_canopy > CANOPY_BUFFER_M
    plantable = ndimage.binary_opening(plantable, structure=np.ones((3, 3)))
    plantable = _remove_small(plantable, int(round(MIN_COMPONENT_M2 / pixel_m ** 2)))

    area = radius_mask if radius_mask is not None else np.ones(ndvi.shape, dtype=bool)
    n = max(int(area.sum()), 1)
    stats = {
        "canopy_cover_pct": round(100.0 * float((canopy & area).sum()) / n, 1),
        "plantable_pct": round(100.0 * float((plantable & area).sum()) / n, 1),
        "impervious_pct": round(100.0 * float(np.isin(classes, (
            LandCover.IMPERVIOUS, LandCover.INFRASTRUCTURE))[area].sum()) / n, 1),
        "vegetation_pct": round(100.0 * float((classes == LandCover.VEGETATION)[area].sum()) / n, 1),
        "nodata_pct": round(100.0 * float((~valid & area).sum()) / n, 1),
    }

    return Classification(classes=classes, ndvi=ndvi, plantable=plantable, canopy=canopy,
                          canopy_source=canopy_source, pixel_m=pixel_m, stats=stats)


# ---------------------------------------------------------------------------
# Site placement
# ---------------------------------------------------------------------------

def clearance_map(plantable: np.ndarray, pixel_m: float) -> np.ndarray:
    """Metres from each plantable pixel to the nearest non-plantable ground (or grid edge)."""
    padded = np.pad(plantable, 1, constant_values=False)
    edt = ndimage.distance_transform_edt(padded)[1:-1, 1:-1]
    return np.where(plantable, np.maximum(edt - 0.5, 0.0) * pixel_m, 0.0)


def _distance_to(mask: Optional[np.ndarray], pixel_m: float, shape) -> Optional[np.ndarray]:
    if mask is None:
        return None
    if not mask.any():
        return np.full(shape, np.inf)
    return ndimage.distance_transform_edt(~mask) * pixel_m


def size_class(diameter_m: float) -> str:
    if diameter_m < SIZE_SMALL_MAX_M:
        return "small"
    if diameter_m < SIZE_MEDIUM_MAX_M:
        return "medium"
    return "large"


def find_planting_sites(cls: Classification, grid: Grid, center_latlon: Tuple[float, float],
                        buffer_m: float, slope: Optional[np.ndarray] = None,
                        building_mask: Optional[np.ndarray] = None,
                        road_mask: Optional[np.ndarray] = None,
                        max_sites: int = MAX_SITES) -> List[dict]:
    """
    Place up to ``max_sites`` trees inside plantable ground.

    Every site is a pixel with at least MIN_CLEARANCE_M of plantable ground around
    it (so it can never sit on pavement), within ``buffer_m`` of the address, and
    at least max(MIN_SPACING_M, r_i + r_j) from every other chosen site.

    Args:
        building_mask: raw OSM building footprints (None = OSM unavailable).
        road_mask: OSM road surface (None = OSM unavailable).
    """
    p = cls.pixel_m
    shape = cls.plantable.shape
    rows, cols = np.indices(shape)
    c_row, c_col = grid.latlon_to_pixel(*center_latlon)
    dist_center_m = np.hypot(rows - c_row, cols - c_col) * p

    clearance = clearance_map(cls.plantable, p)
    candidates = cls.plantable & (clearance >= MIN_CLEARANCE_M) & (dist_center_m <= buffer_m)
    if slope is not None:
        candidates &= np.nan_to_num(slope, nan=0.0, posinf=0.0, neginf=0.0) < SLOPE_MAX_DEG
    if not candidates.any():
        return []

    # Mean NDVI of plantable ground in a ~2 m neighbourhood
    win = 2 * max(1, int(round(2.0 / p))) + 1
    ndvi0 = np.nan_to_num(cls.ndvi, nan=0.0)
    pf = cls.plantable.astype(np.float64)
    num = ndimage.uniform_filter(ndvi0 * pf, size=win)
    den = ndimage.uniform_filter(pf, size=win)
    ok = den > 1e-6
    ndvi_local = np.zeros(shape)
    ndvi_local[ok] = num[ok] / den[ok]
    candidates &= ndvi_local >= SITE_MIN_AVG_NDVI
    if not candidates.any():
        return []

    dist_building = _distance_to(building_mask, p, shape)
    dist_road = _distance_to(road_mask, p, shape)

    space_s = np.clip((clearance - MIN_CLEARANCE_M) / (SPACE_FULL_M - MIN_CLEARANCE_M), 0, 1)
    surface_s = np.clip((ndvi_local - SITE_MIN_AVG_NDVI) / (0.50 - SITE_MIN_AVG_NDVI), 0, 1)
    if dist_building is None:
        building_s = np.full(shape, BUILDING_SCORE_UNKNOWN)
    else:
        building_s = np.interp(np.minimum(dist_building, 1e6), BUILDING_SCORE_X, BUILDING_SCORE_Y)
    slope_s = (np.ones(shape) if slope is None
               else np.clip(1 - np.nan_to_num(slope, nan=0.0, posinf=0.0, neginf=0.0) / SLOPE_MAX_DEG, 0, 1))
    proximity_s = 1 - 0.5 * np.clip(dist_center_m / max(buffer_m, 1e-6), 0, 1)

    w = SCORE_WEIGHTS
    score = (w["space"] * space_s + w["surface"] * surface_s + w["building"] * building_s
             + w["slope"] * slope_s + w["proximity"] * proximity_s)

    cand_r, cand_c = np.nonzero(candidates)
    order = np.argsort(-score[cand_r, cand_c], kind="stable")

    picked: List[Tuple[int, int, float]] = []  # (row, col, capped radius m)
    for i in order:
        r, c = int(cand_r[i]), int(cand_c[i])
        rad = min(float(clearance[r, c]), MAX_CANOPY_RADIUS_M)
        ok = True
        for pr, pc, prad in picked:
            if math.hypot(r - pr, c - pc) * p < max(MIN_SPACING_M, rad + prad):
                ok = False
                break
        if ok:
            picked.append((r, c, rad))
            if len(picked) >= max_sites:
                break

    labeled, _ = ndimage.label(cls.plantable)
    comp_sizes = np.bincount(labeled.ravel())
    slope_arr = None if slope is None else np.nan_to_num(slope, nan=0.0, posinf=0.0, neginf=0.0)

    sites: List[dict] = []
    for k, (r, c, rad) in enumerate(picked):
        # Canopy room: clearance (capped) minus any overlap with neighbours' canopy discs.
        # The spacing rule guarantees d >= rad_i + rad_j unless MIN_SPACING dominated.
        eff = rad
        for j, (pr, pc, prad) in enumerate(picked):
            if j != k:
                eff = min(eff, max(math.hypot(r - pr, c - pc) * p - prad,
                                   math.hypot(r - pr, c - pc) * p / 2))
        diameter = 2 * eff

        disc_r = max(1, int(round(min(max(eff, 1.0), 2.0) / p)))
        r0, r1 = max(0, r - disc_r), min(shape[0], r + disc_r + 1)
        c0, c1 = max(0, c - disc_r), min(shape[1], c + disc_r + 1)
        yy, xx = np.ogrid[r0:r1, c0:c1]
        disc = ((yy - r) ** 2 + (xx - c) ** 2 <= disc_r ** 2) & cls.plantable[r0:r1, c0:c1]
        nd = cls.ndvi[r0:r1, c0:c1][disc]
        avg_ndvi = float(np.nanmean(nd)) if nd.size and np.isfinite(nd).any() else float(ndvi_local[r, c])
        avg_slope = (float(slope_arr[r0:r1, c0:c1][disc].mean())
                     if slope_arr is not None and disc.any() else 0.0)
        if not math.isfinite(avg_slope):
            avg_slope = 0.0

        if avg_ndvi < SITE_MIN_AVG_NDVI:
            continue  # never show the user a site whose reported NDVI is below the bar
        area_px = int(comp_sizes[labeled[r, c]])
        lat, lon = grid.pixel_to_latlon(r, c)
        sites.append({
            "location": (c, r),  # (x, y) pixel, kept for compatibility
            "location_lat": lat,
            "location_lon": lon,
            "pixel_m": p,
            "clearance_m": round(float(clearance[r, c]), 2),
            "max_canopy_diameter_m": round(diameter, 1),
            "size_class": size_class(diameter),
            "area_pixels": area_px,
            "area_m2": round(area_px * p * p, 1),
            "avg_ndvi": avg_ndvi,
            "avg_slope": avg_slope,
            "surface": "vegetation",
            "distance_to_building_m": (None if dist_building is None
                                       else _finite_or_none(dist_building[r, c])),
            "distance_to_road_m": (None if dist_road is None
                                   else _finite_or_none(dist_road[r, c])),
            "distance_to_address_m": round(float(dist_center_m[r, c]), 1),
            "suitability_score": float(score[r, c]),
            "score_components": {
                "space": round(float(space_s[r, c]), 3),
                "surface": round(float(surface_s[r, c]), 3),
                "building": round(float(building_s[r, c]), 3),
                "slope": round(float(slope_s[r, c]), 3),
                "proximity": round(float(proximity_s[r, c]), 3),
            },
        })
    return sites


def _finite_or_none(v: float) -> Optional[float]:
    return round(float(v), 1) if np.isfinite(v) else None


def radius_mask(grid: Grid, center_latlon: Tuple[float, float], buffer_m: float) -> np.ndarray:
    rows, cols = np.indices(grid.shape)
    c_row, c_col = grid.latlon_to_pixel(*center_latlon)
    return np.hypot(rows - c_row, cols - c_col) * grid.pixel_m <= buffer_m
