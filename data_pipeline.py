"""
Core Data Pipeline for Urban Tree Analysis

Fetches NAIP imagery (R, G, B, NIR), 10 m 3DEP slope and (when available) a
1 m canopy-height model from Google Earth Engine in a SINGLE computePixels
request, returned as float numpy arrays on a metric UTM grid.

No PNG thumbnails / 8-bit quantisation: NDVI is computed locally on raw values.
"""

import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Optional, Tuple

import ee
import numpy as np
from geopy.geocoders import Nominatim

from cv.site_analysis import Grid

logger = logging.getLogger(__name__)

_GEE_PROJECT = os.environ.get('GEE_PROJECT', 'urban-tree-ai')

NAIP_COLLECTION = 'USDA/NAIP/DOQQ'
DEM_COLLECTION = 'USGS/3DEP/10m_collection'
DEM_SCALE_M = 10
# Meta / WRI global 1 m canopy height (GEE community catalog). Override or set
# to an empty string via env to disable; failures fall back to texture detection.
CANOPY_HEIGHT_COLLECTION = os.environ.get(
    'CANOPY_HEIGHT_COLLECTION', 'projects/meta-forest-monitoring-okw37/assets/CanopyHeight')
CANOPY_HEIGHT_BAND = os.environ.get('CANOPY_HEIGHT_BAND', 'cover_code')

PIXEL_M = 0.6                 # NAIP native resolution in California
GRID_MARGIN_M = 10            # extra context around the analysis radius
GEE_DEADLINE_MS = 30_000      # per-request deadline for Earth Engine calls


def _init_gee():
    """
    Initialize GEE, preferring a service account JSON credential for headless
    production deployments (Oracle Cloud, Docker, etc.).

    Priority:
    1. GOOGLE_APPLICATION_CREDENTIALS_JSON env var — JSON string of a GCP
       Service Account key with Earth Engine API access. Set this in production.
    2. Interactive / Application Default Credentials — used for local dev after
       running `earthengine authenticate`.
    """
    sa_json = os.environ.get('GOOGLE_APPLICATION_CREDENTIALS_JSON')
    if sa_json:
        creds_dict = json.loads(sa_json)
        credentials = ee.ServiceAccountCredentials(creds_dict['client_email'], key_data=sa_json)
        ee.Initialize(credentials=credentials, project=_GEE_PROJECT)
        print("✓ GEE initialized via service account")
    else:
        ee.Initialize(project=_GEE_PROJECT)
        print("✓ GEE initialized via application default credentials")
    ee.data.setDeadline(GEE_DEADLINE_MS)


class TreeDataPipeline:
    """Handles all data fetching from Google Earth Engine"""

    def __init__(self):
        try:
            _init_gee()
        except Exception as e:
            print("✗ GEE init failed. For local dev: run `earthengine authenticate`. "
                  "For production: set GOOGLE_APPLICATION_CREDENTIALS_JSON env var.")
            raise e
        self.geocoder = Nominatim(user_agent="smartcanopy_urban_tree_planner", timeout=10)
        # None = untested, True/False after the first request
        self._canopy_height_ok: Optional[bool] = None if CANOPY_HEIGHT_COLLECTION else False

    # ------------------------------------------------------------------ geocode

    def geocode_address(self, address: str) -> Optional[Tuple[float, float]]:
        """Nominatim fallback geocoder (the frontend normally passes Mapbox coords)."""
        try:
            location = self.geocoder.geocode(address)
            if location:
                return (location.latitude, location.longitude)
            print(f"✗ Could not find location for: {address}")
        except Exception as e:
            print(f"✗ Geocoding error: {e}")
        return None

    # ------------------------------------------------------------------ images

    @staticmethod
    def _naip_latest_mosaic(region: ee.Geometry) -> Tuple[ee.Image, ee.ComputedObject]:
        """Mosaic of the most recent NAIP year covering the region (not a single DOQQ tile)."""
        col = ee.ImageCollection(NAIP_COLLECTION).filterBounds(region)
        latest = col.sort('system:time_start', False).first()
        latest_date = ee.Date(latest.get('system:time_start'))
        year = latest_date.get('year')
        mosaic = col.filter(ee.Filter.calendarRange(year, year, 'year')).mosaic()
        return mosaic.select(['R', 'G', 'B', 'N']), latest_date.format('YYYY-MM-dd')

    @staticmethod
    def _slope(region: ee.Geometry, crs: str) -> ee.Image:
        # Compute slope at the DEM's native 10 m on a fixed projection. Computing it
        # directly in the 0.6 m output grid yields -inf everywhere.
        dem = (ee.ImageCollection(DEM_COLLECTION).filterBounds(region).mosaic()
               .reproject(crs=crs, scale=DEM_SCALE_M))
        return ee.Terrain.slope(dem).rename('slope')

    @staticmethod
    def _canopy_height() -> ee.Image:
        return (ee.ImageCollection(CANOPY_HEIGHT_COLLECTION).mosaic()
                .select([CANOPY_HEIGHT_BAND]).rename('canopy_h'))

    @staticmethod
    def _compute_pixels(image: ee.Image, grid: Grid) -> np.ndarray:
        return ee.data.computePixels({
            'expression': image,
            'fileFormat': 'NUMPY_NDARRAY',
            'grid': {
                'dimensions': {'width': grid.width, 'height': grid.height},
                'affineTransform': {
                    'scaleX': grid.pixel_m, 'shearX': 0, 'translateX': grid.x0,
                    'shearY': 0, 'scaleY': -grid.pixel_m, 'translateY': grid.y0,
                },
                'crsCode': grid.crs,
            },
        })

    def fetch_bands(self, lat: float, lon: float, buffer_m: int) -> Optional[Dict]:
        """
        Fetch R, G, B, N, slope (+ canopy_h) on a UTM grid around (lat, lon).

        Returns {'bands': {name: float32 array}, 'grid': Grid, 'naip_date': str,
                 'has_canopy_height': bool} or None if there is no NAIP coverage.
        """
        grid = Grid.centered_on(lat, lon, buffer_m + GRID_MARGIN_M, PIXEL_M)
        region = ee.Geometry.Point([lon, lat]).buffer(buffer_m + 2 * GRID_MARGIN_M).bounds()

        naip, naip_date = self._naip_latest_mosaic(region)
        base = naip.unmask(0).toFloat().addBands(self._slope(region, grid.crs).unmask(0).toFloat())

        t0 = time.time()
        with ThreadPoolExecutor(max_workers=2) as ex:
            date_future = ex.submit(naip_date.getInfo)
            arr, has_chm = self._fetch_with_optional_chm(base, grid)
            try:
                date_str = date_future.result()
            except Exception as e:  # empty collection -> no NAIP here
                logger.warning(f"NAIP date lookup failed: {e}")
                date_str = None
        logger.info(f"GEE computePixels {grid.width}x{grid.height} in {time.time() - t0:.1f}s")

        if arr is None or date_str is None:
            return None

        bands = {name: np.asarray(arr[name], dtype=np.float32) for name in arr.dtype.names}
        slope = bands['slope']
        bad = ~np.isfinite(slope) | (slope < 0) | (slope > 90)
        if bad.any():
            logger.warning(f"Slope band has {bad.mean():.0%} invalid pixels; treating them as unknown")
            bands['slope'] = np.where(bad, np.nan, slope).astype(np.float32)
        if not has_chm:
            bands.pop('canopy_h', None)
        if not (bands['R'] + bands['N']).any():
            return None

        return {'bands': bands, 'grid': grid, 'naip_date': date_str,
                'has_canopy_height': has_chm}

    def _fetch_with_optional_chm(self, base: ee.Image, grid: Grid):
        if self._canopy_height_ok is not False:
            try:
                img = base.addBands(self._canopy_height().unmask(0).toFloat())
                arr = self._compute_pixels(img, grid)
                self._canopy_height_ok = True
                return arr, True
            except Exception as e:
                if self._canopy_height_ok is None:
                    logger.warning(f"Canopy-height band unavailable ({e}); using texture fallback")
                    self._canopy_height_ok = False
                else:
                    logger.warning(f"computePixels with canopy height failed: {e}; retrying without")
        try:
            return self._compute_pixels(base, grid), False
        except Exception as e:
            logger.error(f"computePixels failed: {e}")
            return None, False

    # ------------------------------------------------------------------ main

    def analyze_location(self, address: str, buffer_m: int = 30,
                         coords: Optional[Tuple[float, float]] = None) -> Optional[Dict]:
        """
        Resolve coordinates and fetch all raster data for a location.

        Args:
            address: Street address (used for display; geocoding skipped when coords given)
            buffer_m: Analysis radius in metres
            coords: Optional (lat, lon) from a better geocoder (Mapbox)
        """
        if coords is not None:
            lat, lon = coords
        else:
            resolved = self.geocode_address(address)
            if not resolved:
                return None
            lat, lon = resolved

        data = self.fetch_bands(lat, lon, buffer_m)
        if data is None:
            print(f"✗ No NAIP imagery available at ({lat:.5f}, {lon:.5f})")
            return None

        data.update({'address': address, 'coordinates': (lat, lon), 'buffer_meters': buffer_m})
        return data


if __name__ == "__main__":
    pipeline = TreeDataPipeline()
    result = pipeline.analyze_location("2214 Chisin St, San Jose, CA 95121", buffer_m=30)
    if result:
        b = result['bands']
        print(f"✓ NAIP {result['naip_date']}, grid {result['grid'].shape}, bands {list(b)}")
    else:
        print("✗ FAILED")
