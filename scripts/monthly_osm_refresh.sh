#!/bin/sh
# Monthly OpenStreetMap cache refresh for the SmartCanopy backend server.
# Installed in the server's crontab (see README "Deployment"):
#   0 11 1 * * /home/ubuntu/SmartCanopy/scripts/monthly_osm_refresh.sh >> /home/ubuntu/osm_cache.log 2>&1
# Rebuilds cache/osm_ocf.gpkg from Geofabrik using the same image as the live
# container, then restarts the backend so it loads the new file. If the refresh
# fails, the old cache file is left in place and the backend is not restarted.
set -eu
cd "$(dirname "$0")/.."

IMAGE=$(docker inspect smartcanopy --format '{{.Config.Image}}')
echo "=== $(date -u '+%Y-%m-%d %H:%M:%S UTC') refreshing OSM cache with $IMAGE"
docker run --rm -e OSM_CACHE_DIR=/app/cache -v "$PWD/cache:/app/cache" "$IMAGE" \
  python scripts/refresh_osm_cache.py
docker restart smartcanopy
echo "=== $(date -u '+%Y-%m-%d %H:%M:%S UTC') done"
