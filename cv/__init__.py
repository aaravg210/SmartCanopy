"""SmartCanopy CV core: pure-numpy land-cover classification and planting-site placement."""

from cv.site_analysis import (  # noqa: F401
    CV_VERSION,
    Grid,
    LandCover,
    classify_land_cover,
    find_planting_sites,
)
