"""
Planting Site Detection

Orchestrates the CV pipeline for one address:

    GEE (one computePixels: R,G,B,N, slope, canopy height)  ─┐  in parallel
    OSM (local GeoPackage bbox read / capped live fallback) ─┘
        → classify_land_cover (true-NDVI classes, existing canopy, infrastructure)
        → find_planting_sites (clearance distance transform + spaced greedy placement)

Typical wall time is a few seconds; every network step has a hard budget.
"""

import logging
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from typing import Dict, Optional, Tuple

from cv.site_analysis import (
    CV_VERSION,
    Grid,
    classify_land_cover,
    find_planting_sites,
    radius_mask,
)
from data_pipeline import GRID_MARGIN_M, PIXEL_M, TreeDataPipeline
from osm_filter import OSMFilter

logger = logging.getLogger(__name__)

OSM_BUDGET_S = 15  # never wait longer than this for OSM; continue NDVI-only

_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cv")


class PlantingSiteDetector:
    """Identifies tree planting locations around an address."""

    def __init__(self):
        self.pipeline = TreeDataPipeline()
        self.osm_filter = OSMFilter()

    def analyze_address(self, address: str, buffer_m: int = 30,
                        coords: Optional[Tuple[float, float]] = None,
                        save_images: bool = False,
                        output_dir: str = "analysis_data") -> Optional[Dict]:
        """
        Run the full analysis.

        Args:
            address: Street address (geocoded with Nominatim only if coords is None)
            buffer_m: Analysis radius in metres around the address
            coords: Optional (lat, lon), e.g. from Mapbox
            save_images: Write RGB / NDVI / land-cover debug PNGs to output_dir

        Returns a dict with 'planting_sites', 'coordinates', 'stats', ... or None
        when the location cannot be resolved or has no imagery.
        """
        timings: Dict[str, float] = {}
        t_start = time.time()

        if coords is None:
            coords = self.pipeline.geocode_address(address)
            timings["geocode"] = time.time() - t_start
            if coords is None:
                return None
        lat, lon = coords

        # The grid is deterministic, so OSM can start before imagery arrives.
        grid = Grid.centered_on(lat, lon, buffer_m + GRID_MARGIN_M, PIXEL_M)

        t0 = time.time()
        osm_future = _executor.submit(self.osm_filter.get_infrastructure_data, grid)
        imagery = self.pipeline.analyze_location(address, buffer_m=buffer_m, coords=coords)
        timings["imagery"] = time.time() - t0
        if imagery is None:
            osm_future.cancel()
            return None
        if imagery["grid"] != grid:  # should never happen, but masks must align
            grid = imagery["grid"]

        remaining = max(0.5, OSM_BUDGET_S - (time.time() - t0))
        try:
            osm_data = osm_future.result(timeout=remaining)
        except FutureTimeout:
            logger.warning(f"OSM fetch exceeded {OSM_BUDGET_S}s budget — continuing NDVI-only")
            osm_data = None
        except Exception as e:
            logger.warning(f"OSM fetch failed: {e} — continuing NDVI-only")
            osm_data = None
        timings["osm_wait"] = time.time() - t0 - timings["imagery"]

        t1 = time.time()
        if osm_data is not None:
            masks = self.osm_filter.rasterize(osm_data, grid)
            osm_available = bool(osm_data.get("available"))
        else:
            masks = {"infra": None, "buildings": None, "roads": None}
            osm_available = False

        bands = imagery["bands"]
        area = radius_mask(grid, (lat, lon), buffer_m)
        classification = classify_land_cover(bands, grid.pixel_m,
                                             infra_mask=masks["infra"], radius_mask=area)
        sites = find_planting_sites(classification, grid, (lat, lon), buffer_m,
                                    slope=bands.get("slope"),
                                    building_mask=masks["buildings"],
                                    road_mask=masks["roads"])
        timings["analysis"] = time.time() - t1

        image_paths: Dict[str, Optional[str]] = {}
        if save_images:
            t2 = time.time()
            try:
                from download_imagery import save_debug_images
                image_paths = save_debug_images(address, bands, classification, sites, output_dir)
            except Exception as e:
                logger.warning(f"Could not save debug images: {e}")
            timings["save_images"] = time.time() - t2

        timings["total"] = time.time() - t_start
        logger.info(
            f"CV v{CV_VERSION} {address!r}: {len(sites)} sites | "
            + " ".join(f"{k}={v:.1f}s" for k, v in timings.items())
            + f" | osm={'yes' if osm_available else 'no'} canopy={classification.canopy_source}"
        )

        return {
            "address": address,
            "coordinates": (lat, lon),
            "planting_sites": sites,
            "existing_trees": [],
            "existing_trees_count": 0,
            "stats": classification.stats,
            "osm_available": osm_available,
            "osm_source": osm_data.get("source") if osm_data else "none",
            "naip_date": imagery.get("naip_date"),
            "canopy_source": classification.canopy_source,
            "cv_version": CV_VERSION,
            "timings": {k: round(v, 2) for k, v in timings.items()},
            "imagery": {"coordinates": (lat, lon), **image_paths},
            # Raw arrays, for scripts/cv_debug.py
            "_debug": {"grid": grid, "bands": bands, "classification": classification,
                       "masks": masks},
        }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    detector = PlantingSiteDetector()
    result = detector.analyze_address("2214 Chisin St, San Jose, CA 95121", buffer_m=30,
                                      save_images=True)
    if not result:
        print("✗ Analysis failed")
    else:
        print(f"✓ {len(result['planting_sites'])} sites in {result['timings']['total']}s")
        print(f"  stats: {result['stats']}")
        for i, s in enumerate(result["planting_sites"], 1):
            print(f"  {i}. ({s['location_lat']:.6f}, {s['location_lon']:.6f}) "
                  f"score={s['suitability_score']:.2f} ndvi={s['avg_ndvi']:.2f} "
                  f"canopy≤{s['max_canopy_diameter_m']}m ({s['size_class']}) {s['surface']}")
        print(f"  timings: {result['timings']}")
