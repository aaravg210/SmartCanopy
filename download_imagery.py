"""
Debug imagery writer.

The analysis no longer downloads PNG thumbnails (it fetches raw float bands via
computePixels in data_pipeline.py). This module only writes optional debug
images after analysis: true-colour RGB, NDVI and a land-cover map with the
chosen sites.
"""

import os
from typing import Dict, List

import numpy as np
from PIL import Image, ImageDraw

from cv.site_analysis import Classification, LandCover

# RGB colours for each land-cover class
CLASS_COLORS = {
    LandCover.NODATA: (0, 0, 0),
    LandCover.WATER: (40, 90, 200),
    LandCover.IMPERVIOUS: (150, 150, 150),
    LandCover.SHADOW: (60, 60, 80),
    LandCover.BARE: (205, 170, 110),
    LandCover.VEGETATION: (140, 210, 90),
    LandCover.CANOPY: (20, 100, 30),
    LandCover.INFRASTRUCTURE: (200, 60, 60),
}


def rgb_image(bands: Dict[str, np.ndarray]) -> Image.Image:
    rgb = np.dstack([bands["R"], bands["G"], bands["B"]])
    return Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8))


def ndvi_image(ndvi: np.ndarray) -> Image.Image:
    """NDVI -0.2..0.8 mapped to a brown→green ramp."""
    t = np.clip((np.nan_to_num(ndvi, nan=-0.2) + 0.2) / 1.0, 0, 1)
    r = (160 * (1 - t) + 20 * t).astype(np.uint8)
    g = (120 * (1 - t) + 180 * t).astype(np.uint8)
    b = (80 * (1 - t) + 30 * t).astype(np.uint8)
    return Image.fromarray(np.dstack([r, g, b]))


def class_image(cls: Classification, sites: List[dict]) -> Image.Image:
    out = np.zeros((*cls.classes.shape, 3), dtype=np.uint8)
    for k, color in CLASS_COLORS.items():
        out[cls.classes == k] = color
    # Plantable ground highlighted in bright yellow-green
    out[cls.plantable] = (190, 240, 60)
    img = Image.fromarray(out)
    draw = ImageDraw.Draw(img)
    for i, s in enumerate(sites, 1):
        x, y = s["location"]
        r = max(2, int(s["max_canopy_diameter_m"] / 2 / cls.pixel_m))
        draw.ellipse([x - r, y - r, x + r, y + r], outline=(255, 0, 255), width=1)
        draw.ellipse([x - 2, y - 2, x + 2, y + 2], fill=(255, 0, 255))
        draw.text((x + 3, y - 10), str(i), fill=(255, 255, 255))
    return img


def save_debug_images(address: str, bands: Dict[str, np.ndarray], cls: Classification,
                      sites: List[dict], output_dir: str = "analysis_data") -> Dict[str, str]:
    os.makedirs(output_dir, exist_ok=True)
    stem = address.replace(",", "").replace(" ", "_").replace("/", "_")[:50]
    paths = {
        "rgb_path": os.path.join(output_dir, f"{stem}_rgb.png"),
        "ndvi_path": os.path.join(output_dir, f"{stem}_ndvi.png"),
        "landcover_path": os.path.join(output_dir, f"{stem}_landcover.png"),
    }
    rgb_image(bands).save(paths["rgb_path"])
    ndvi_image(cls.ndvi).save(paths["ndvi_path"])
    class_image(cls, sites).save(paths["landcover_path"])
    return paths
