"""
CV debug / calibration tool.

Runs the planting-site analysis for one location and writes a 4-panel PNG:
    RGB | NDVI | land-cover classes + OSM | clearance heatmap + chosen sites
and prints stage timings, land-cover stats and the chosen sites.

Usage:
    python scripts/cv_debug.py "2214 Chisin St, San Jose, CA 95121"
    python scripts/cv_debug.py --lat 37.3115 --lon -121.8085 --buffer 30
    python scripts/cv_debug.py --batch addresses.txt     # one address per line

Requires Earth Engine auth (`earthengine authenticate`).
"""

import argparse
import logging
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import matplotlib  # noqa: E402
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from cv.site_analysis import clearance_map  # noqa: E402
from download_imagery import CLASS_COLORS, class_image, rgb_image  # noqa: E402
from planting_site_detector import PlantingSiteDetector  # noqa: E402


def render(result: dict, out_path: str):
    dbg = result["_debug"]
    bands, cls, masks = dbg["bands"], dbg["classification"], dbg["masks"]
    sites = result["planting_sites"]

    fig, axes = plt.subplots(1, 4, figsize=(22, 6))
    axes[0].imshow(rgb_image(bands))
    axes[0].set_title(f"NAIP RGB ({result['naip_date']})")

    im = axes[1].imshow(cls.ndvi, cmap="RdYlGn", vmin=-0.2, vmax=0.8)
    axes[1].set_title("NDVI (true scale)")
    fig.colorbar(im, ax=axes[1], fraction=0.046)

    axes[2].imshow(class_image(cls, sites))
    if masks.get("infra") is not None and masks["infra"].any():
        axes[2].contour(masks["infra"], levels=[0.5], colors="red", linewidths=0.6)
    legend = ", ".join(k.name.lower() for k in CLASS_COLORS)
    axes[2].set_title(f"Land cover (canopy: {cls.canopy_source}, "
                      f"OSM: {'yes' if result['osm_available'] else 'no'})")
    axes[2].set_xlabel(legend, fontsize=7)

    im = axes[3].imshow(clearance_map(cls.plantable, cls.pixel_m), cmap="viridis", vmax=6)
    fig.colorbar(im, ax=axes[3], fraction=0.046, label="clearance (m)")
    for i, s in enumerate(sites, 1):
        x, y = s["location"]
        axes[3].plot(x, y, "o", color="magenta", ms=6)
        axes[3].text(x + 2, y - 2, str(i), color="white", fontsize=9, weight="bold")
    axes[3].set_title(f"Clearance + {len(sites)} sites")

    for ax in axes:
        ax.set_xticks([])
        ax.set_yticks([])
    fig.suptitle(f"{result['address']}  —  {result['timings'].get('total')}s  —  {result['stats']}",
                 fontsize=9)
    fig.tight_layout()
    fig.savefig(out_path, dpi=110)
    plt.close(fig)


def run_one(detector, address, lat, lon, buffer_m, out_dir):
    coords = (lat, lon) if lat is not None and lon is not None else None
    result = detector.analyze_address(address, buffer_m=buffer_m, coords=coords)
    if result is None:
        print(f"✗ {address}: analysis failed (geocode or no imagery)")
        return
    stem = address.replace(",", "").replace(" ", "_").replace("/", "_")[:50]
    out_path = os.path.join(out_dir, f"{stem}_debug.png")
    render(result, out_path)

    print(f"\n=== {address} ===")
    print(f"timings: {result['timings']}")
    print(f"stats:   {result['stats']}")
    print(f"osm:     available={result['osm_available']} source={result['osm_source']}")
    for i, s in enumerate(result["planting_sites"], 1):
        print(f"  {i}. {s['location_lat']:.6f},{s['location_lon']:.6f} "
              f"score={s['suitability_score']:.2f} ndvi={s['avg_ndvi']:.2f} "
              f"clear={s['clearance_m']}m canopy≤{s['max_canopy_diameter_m']}m "
              f"({s['size_class']}, {s['surface']}) bldg={s['distance_to_building_m']}m")
    print(f"→ {out_path}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("address", nargs="?", default="2214 Chisin St, San Jose, CA 95121")
    ap.add_argument("--lat", type=float)
    ap.add_argument("--lon", type=float)
    ap.add_argument("--buffer", type=int, default=30)
    ap.add_argument("--batch", help="file with one address per line")
    ap.add_argument("--out-dir", default="analysis_data/debug")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    os.makedirs(args.out_dir, exist_ok=True)
    detector = PlantingSiteDetector()

    if args.batch:
        with open(args.batch) as f:
            for line in f:
                if line.strip():
                    run_one(detector, line.strip(), None, None, args.buffer, args.out_dir)
    else:
        run_one(detector, args.address, args.lat, args.lon, args.buffer, args.out_dir)


if __name__ == "__main__":
    np.seterr(all="ignore")
    main()
