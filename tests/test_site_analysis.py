"""
Unit tests for cv.site_analysis on synthetic scenes (no network, no GEE).

Scenes are built on a 0.6 m grid. Surfaces use realistic NAIP digital numbers:
    concrete  R=170 N=180  -> NDVI ≈ 0.03
    lawn      R=60  N=200  -> NDVI ≈ 0.54   (irrigated, high NDVI but NOT a tree)
    dry lawn  R=120 N=170  -> NDVI ≈ 0.17
"""

import math

import numpy as np
import pytest

from cv.site_analysis import (
    MIN_SPACING_M,
    Grid,
    LandCover,
    classify_land_cover,
    clearance_map,
    find_planting_sites,
)

pytestmark = pytest.mark.unit

PIX = 0.6
LAT, LON = 37.3115, -121.8085
CONCRETE = dict(R=170, G=170, B=165, N=180)
LAWN = dict(R=60, G=110, B=50, N=200)
DRY_LAWN = dict(R=120, G=120, B=90, N=170)


def make_scene(size_px=134, base=CONCRETE):
    grid = Grid.centered_on(LAT, LON, size_px * PIX / 2, PIX)
    bands = {k: np.full(grid.shape, float(v)) for k, v in base.items()}
    return grid, bands


def paint(bands, mask, surface):
    for k, v in surface.items():
        bands[k][mask] = v


def rect(shape, r0, r1, c0, c1):
    m = np.zeros(shape, dtype=bool)
    m[r0:r1, c0:c1] = True
    return m


def run(grid, bands, buffer_m=35.0, **kw):
    cls = classify_land_cover(bands, PIX)
    sites = find_planting_sites(cls, grid, (LAT, LON), buffer_m, **kw)
    return cls, sites


def site_rc(site):
    x, y = site["location"]
    return y, x


def test_all_concrete_yields_no_sites():
    grid, bands = make_scene()
    cls, sites = run(grid, bands)
    assert sites == []
    assert not cls.plantable.any()
    assert (cls.classes == LandCover.IMPERVIOUS).all()


def test_high_ndvi_lawn_is_plantable():
    """Irrigated lawn (NDVI ~0.54) must be plantable — the old pipeline excluded it as canopy."""
    grid, bands = make_scene()
    lawn = rect(grid.shape, 40, 90, 40, 90)
    paint(bands, lawn, LAWN)
    cls, sites = run(grid, bands)
    assert np.nanmean(cls.ndvi[lawn]) > 0.5
    assert cls.plantable[lawn].mean() > 0.9
    assert len(sites) >= 1
    for s in sites:
        assert lawn[site_rc(s)]
        assert s["surface"] == "vegetation"


def test_l_shaped_lawn_sites_never_land_on_concrete():
    """The centroid of an L-shape lies on concrete; distance-transform placement must not."""
    grid, bands = make_scene()
    l_shape = rect(grid.shape, 20, 110, 20, 35) | rect(grid.shape, 95, 110, 20, 110)
    paint(bands, l_shape, LAWN)
    # Old approach: centroid of the region
    rr, cc = np.nonzero(l_shape)
    assert not l_shape[int(rr.mean()), int(cc.mean())]

    cls, sites = run(grid, bands, buffer_m=60)
    assert sites
    for s in sites:
        r, c = site_rc(s)
        assert cls.classes[r, c] == LandCover.VEGETATION
        assert s["clearance_m"] >= 0.9


def test_narrow_strip_rejected():
    grid, bands = make_scene()
    strip = rect(grid.shape, 30, 100, 60, 62)  # 2 px = 1.2 m wide
    paint(bands, strip, LAWN)
    _, sites = run(grid, bands)
    assert sites == []


def test_parkway_strip_accepted():
    grid, bands = make_scene()
    strip = rect(grid.shape, 10, 124, 60, 65)  # 5 px = 3 m wide
    paint(bands, strip, LAWN)
    _, sites = run(grid, bands)
    assert sites
    for s in sites:
        assert strip[site_rc(s)]


def test_existing_canopy_and_buffer_excluded_with_chm():
    grid, bands = make_scene(base=LAWN)
    yy, xx = np.indices(grid.shape)
    crown = np.hypot(yy - 67, xx - 67) <= 10  # 6 m radius tree in the middle of a lawn
    bands["canopy_h"] = np.where(crown, 9.0, 0.0)
    cls, sites = run(grid, bands)
    assert cls.canopy_source == "canopy_height"
    assert (cls.classes[crown] == LandCover.CANOPY).all()
    # 2 m buffer around the crown is not plantable either
    ring = (np.hypot(yy - 67, xx - 67) <= 12) & ~crown
    assert not cls.plantable[ring].any()
    for s in sites:
        r, c = site_rc(s)
        assert math.hypot(r - 67, c - 67) * PIX > 6.0 + 2.0


def test_textured_canopy_detected_without_chm():
    grid, bands = make_scene(base=LAWN)
    rng = np.random.default_rng(0)
    crown = rect(grid.shape, 50, 80, 50, 80)
    # Tree crowns: rough NIR (sunlit leaves vs. gaps/shadow), darker visible
    bands["N"][crown] = rng.uniform(110, 210, crown.sum())
    bands["R"][crown] = 40
    bands["G"][crown] = 70
    bands["B"][crown] = 40
    cls, _ = run(grid, bands)
    assert cls.canopy_source == "texture"
    assert cls.canopy[crown].mean() > 0.9
    # Smooth lawn well away from the crown is not mistaken for canopy
    assert not cls.canopy[:30, :30].any()


def test_low_ndvi_ground_is_never_recommended():
    """NDVI 0.10-0.20 (weathered concrete, mixed pixels, dry dirt) must not get sites."""
    grid, bands = make_scene()
    dry = rect(grid.shape, 30, 110, 30, 110)
    paint(bands, dry, DRY_LAWN)  # NDVI ≈ 0.17
    cls, sites = run(grid, bands, buffer_m=60)
    assert (cls.classes[dry] == LandCover.BARE).all()
    assert not cls.plantable.any()
    assert sites == []


def test_concrete_with_ndvi_012_is_never_recommended():
    grid, bands = make_scene()
    patch = rect(grid.shape, 30, 110, 30, 110)
    paint(bands, patch, dict(R=150, G=150, B=140, N=190))  # NDVI ≈ 0.12
    _, sites = run(grid, bands, buffer_m=60)
    assert sites == []


def test_reported_site_ndvi_meets_minimum():
    grid, bands = make_scene()
    lawn = rect(grid.shape, 30, 100, 30, 100)
    paint(bands, lawn, LAWN)
    # Ring of marginal (NDVI ~0.22) pixels around the lawn
    edge = rect(grid.shape, 26, 104, 26, 104) & ~lawn
    paint(bands, edge, dict(R=100, G=110, B=80, N=157))
    _, sites = run(grid, bands, buffer_m=60)
    assert sites
    for s in sites:
        assert s["avg_ndvi"] >= 0.25


def test_spacing_respected():
    grid, bands = make_scene(base=LAWN)
    _, sites = run(grid, bands, buffer_m=35)
    assert len(sites) >= 3
    for i, a in enumerate(sites):
        for b in sites[i + 1:]:
            (ra, ca), (rb, cb) = site_rc(a), site_rc(b)
            assert math.hypot(ra - rb, ca - cb) * PIX >= MIN_SPACING_M - 1e-6


def test_sites_stay_within_buffer():
    grid, bands = make_scene(base=LAWN)
    _, sites = run(grid, bands, buffer_m=10)
    assert sites
    for s in sites:
        assert s["distance_to_address_m"] <= 10


def test_nodata_is_not_plantable():
    grid, bands = make_scene(base=LAWN)
    for k in ("R", "G", "B", "N"):
        bands[k][:, :40] = 0
    cls, sites = run(grid, bands)
    assert (cls.classes[:, :40] == LandCover.NODATA).all()
    for s in sites:
        assert site_rc(s)[1] >= 40


def test_infrastructure_mask_excludes_and_building_distance_scored():
    grid, bands = make_scene(base=LAWN)
    infra = rect(grid.shape, 0, 134, 60, 74)
    building = rect(grid.shape, 0, 134, 62, 72)
    cls = classify_land_cover(bands, PIX, infra_mask=infra)
    assert not cls.plantable[infra].any()
    sites = find_planting_sites(cls, grid, (LAT, LON), 35, building_mask=building,
                                road_mask=np.zeros(grid.shape, dtype=bool))
    assert sites
    for s in sites:
        assert not infra[site_rc(s)]
        assert s["distance_to_building_m"] is not None
        assert s["distance_to_road_m"] is None  # no roads -> infinite -> None


def test_steep_slope_excluded():
    grid, bands = make_scene(base=LAWN)
    slope = np.full(grid.shape, 25.0)
    _, sites = run(grid, bands, slope=slope)
    assert sites == []


def test_clearance_map_strip_width():
    m = np.zeros((20, 20), dtype=bool)
    m[:, 5:10] = True  # 5 px = 3 m wide
    c = clearance_map(m, PIX)
    assert c[10, 7] == pytest.approx(1.5, abs=0.01)  # half width
    assert c[0, 0] == 0


def test_grid_roundtrip():
    grid = Grid.centered_on(LAT, LON, 40, PIX)
    assert grid.crs == "EPSG:32610"
    r, c = grid.latlon_to_pixel(LAT, LON)
    lat, lon = grid.pixel_to_latlon(r, c)
    assert lat == pytest.approx(LAT, abs=1e-7)
    assert lon == pytest.approx(LON, abs=1e-7)
    # Centre of the address lands near the middle of the grid
    assert abs(r - grid.height / 2) < 2 and abs(c - grid.width / 2) < 2


def test_invalid_slope_values_do_not_break_scoring():
    grid, bands = make_scene(base=LAWN)
    slope = np.full(grid.shape, -np.inf)
    slope[:10] = np.nan
    _, sites = run(grid, bands, slope=slope)
    assert sites
    for s in sites:
        assert math.isfinite(s["avg_slope"])
        assert math.isfinite(s["suitability_score"])


def test_lawn_enclosed_by_tree_ring_stays_plantable():
    grid, bands = make_scene(base=LAWN)
    yy, xx = np.indices(grid.shape)
    d = np.hypot(yy - 67, xx - 67)
    ring = (d >= 40) & (d <= 50)  # ring of trees around a 24 m-radius yard
    bands["canopy_h"] = np.where(ring, 8.0, 0.0)
    cls, sites = run(grid, bands)
    assert cls.canopy[ring].all()
    assert not cls.canopy[d < 30].any()
    assert sites
