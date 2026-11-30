"""
Computer Vision Model Integration Routes
Bridges the existing CV model with the database and API
"""

from fastapi import APIRouter, HTTPException, BackgroundTasks, Request
from pydantic import BaseModel, Field
from typing import List, Dict, Any, Optional, Tuple
from collections import deque
import logging
import uuid
import json
import asyncio
import threading
import time
from datetime import datetime
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../..')))

from planting_site_detector import PlantingSiteDetector
from agent.services.plant_database import DatabaseManager, PlantingSite
from agent.services.cache_service import CacheService
from agent.config import settings
from cv.site_analysis import CV_VERSION

logger = logging.getLogger(__name__)

router = APIRouter()

_db_manager: Optional[DatabaseManager] = None
_cache_service: Optional[CacheService] = None
_detector: Optional[PlantingSiteDetector] = None
_detector_lock = threading.Lock()

JOB_TTL_SECONDS = 3600
JOB_TIMEOUT_SECONDS = 60
ANALYSIS_CACHE_TTL = 86400  # 24 hours

SQ_FT_PER_M2 = 10.7639
FT_PER_M = 3.28084
NEARBY_ROAD_M = 8.0       # site counts as "near a road" within this distance
NEARBY_BUILDING_M = 6.0   # ...and "near a building"

# Abuse protection for the public POST /analyze endpoint (single worker → in-memory is fine)
RATE_LIMIT_PER_CLIENT = int(os.environ.get("CV_RATE_LIMIT_PER_CLIENT", "12"))
RATE_LIMIT_WINDOW_S = int(os.environ.get("CV_RATE_LIMIT_WINDOW_S", "600"))
MAX_RUNNING_JOBS = int(os.environ.get("CV_MAX_RUNNING_JOBS", "3"))
MAX_JOBS_IN_FLIGHT = int(os.environ.get("CV_MAX_JOBS_IN_FLIGHT", "20"))  # running + waiting
REDIS_RETRY_S = 300


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class AnalysisRequest(BaseModel):
    address: str = Field(..., min_length=3, description="Street address to analyze")
    latitude: Optional[float] = Field(None, description="Pre-geocoded latitude from Mapbox. Skips Nominatim when provided.")
    longitude: Optional[float] = Field(None, description="Pre-geocoded longitude from Mapbox. Skips Nominatim when provided.")
    buffer_m: int = Field(30, ge=20, le=500, description="Analysis radius in meters")
    save_images: bool = Field(True)


class JobSubmitResponse(BaseModel):
    job_id: str
    status: str = "pending"
    message: str = "Analysis queued. Poll /cv/jobs/{job_id} for results."


class JobStatusResponse(BaseModel):
    job_id: str
    status: str  # pending | running | complete | error
    message: Optional[str] = None
    result: Optional[Dict[str, Any]] = None


class PlantingSiteResponse(BaseModel):
    site_id: str
    location_lat: float
    location_lon: float
    avg_ndvi: float
    ndvi_category: str
    avg_slope: float
    slope_category: str
    area_sq_ft: int
    suitability_score: float
    has_nearby_roads: bool
    has_nearby_buildings: bool
    max_canopy_diameter_ft: Optional[int] = None
    size_class: Optional[str] = None  # small | medium | large
    surface: Optional[str] = None     # vegetation | bare_soil


class ExistingTreeResponse(BaseModel):
    lat: float
    lon: float
    confidence: float
    bbox_width: int
    bbox_height: int


class AnalysisResponse(BaseModel):
    analysis_id: str
    address: str
    latitude: float
    longitude: float
    planting_sites: List[PlantingSiteResponse]
    existing_trees: List[ExistingTreeResponse]
    existing_trees_count: int
    imagery_saved: bool
    timestamp: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def get_detector() -> PlantingSiteDetector:
    global _detector
    if _detector is None:
        with _detector_lock:
            if _detector is None:
                logger.info("Initializing PlantingSiteDetector (one-time startup)…")
                _detector = PlantingSiteDetector()
    return _detector


def get_db_manager() -> DatabaseManager:
    global _db_manager
    if _db_manager is None:
        _db_manager = DatabaseManager(settings.database_url)
    return _db_manager


_cache_retry_at = 0.0


async def get_cache() -> Optional[CacheService]:
    """Redis if reachable; otherwise None (re-checked every REDIS_RETRY_S seconds)."""
    global _cache_service, _cache_retry_at
    if _cache_service is not None:
        return _cache_service
    if not settings.redis_url or time.time() < _cache_retry_at:
        return None
    try:
        svc = CacheService(settings.redis_url)
        await svc.connect()
        await asyncio.wait_for(svc.client.ping(), timeout=3)  # connect() is lazy; prove it works
        _cache_service = svc
    except Exception as e:
        logger.warning(f"Redis unavailable ({type(e).__name__}) — using in-memory job storage; "
                       f"retrying in {REDIS_RETRY_S}s")
        _cache_retry_at = time.time() + REDIS_RETRY_S
    return _cache_service


# In-memory job status (always written; Redis is optional). job_id -> (timestamp, payload)
_memory_jobs: Dict[str, Tuple[float, dict]] = {}
_last_prune = 0.0


def _prune_memory_jobs(now: float):
    global _last_prune
    if now - _last_prune < 60:
        return
    _last_prune = now
    expired = [k for k, (ts, _) in _memory_jobs.items() if now - ts > JOB_TTL_SECONDS]
    for k in expired:
        _memory_jobs.pop(k, None)


async def _set_job(job_id: str, payload: dict):
    now = time.time()
    _memory_jobs[job_id] = (now, payload)
    _prune_memory_jobs(now)
    cache = await get_cache()
    if cache:
        await cache.set(f"job:{job_id}", json.dumps(payload), ttl=JOB_TTL_SECONDS)


async def _get_job(job_id: str) -> Optional[dict]:
    # Try Redis first, fall back to memory
    cache = await get_cache()
    if cache:
        try:
            raw = await cache.get(f"job:{job_id}")
            if raw:
                return json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            pass
    entry = _memory_jobs.get(job_id)
    return entry[1] if entry else None


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------

_client_hits: Dict[str, deque] = {}
_jobs_in_flight = 0
_run_slots: Optional[Tuple[asyncio.AbstractEventLoop, asyncio.Semaphore]] = None


def _client_key(http_request: Request) -> str:
    """Visitor IP. Requests arrive via the Vercel proxy, which forwards X-Forwarded-For."""
    xff = http_request.headers.get("x-forwarded-for", "")
    if xff.strip():
        return xff.split(",")[0].strip()
    return http_request.client.host if http_request.client else "unknown"


def _check_rate_limit(key: str):
    now = time.time()
    hits = _client_hits.setdefault(key, deque())
    while hits and hits[0] <= now - RATE_LIMIT_WINDOW_S:
        hits.popleft()
    if len(hits) >= RATE_LIMIT_PER_CLIENT:
        raise HTTPException(
            status_code=429,
            detail="You've run a lot of analyses in a short time. Please wait a few minutes and try again.",
        )
    if _jobs_in_flight >= MAX_JOBS_IN_FLIGHT:
        raise HTTPException(
            status_code=429,
            detail="SmartCanopy is busy right now. Please try again in a minute.",
        )
    hits.append(now)
    if len(_client_hits) > 5000:  # drop idle clients
        for k in [k for k, d in _client_hits.items() if not d or d[-1] <= now - RATE_LIMIT_WINDOW_S]:
            _client_hits.pop(k, None)


def _get_run_slots() -> asyncio.Semaphore:
    """Semaphore limiting concurrent analyses, bound to the current event loop."""
    global _run_slots
    loop = asyncio.get_running_loop()
    if _run_slots is None or _run_slots[0] is not loop:
        _run_slots = (loop, asyncio.Semaphore(MAX_RUNNING_JOBS))
    return _run_slots[1]


def _ndvi_category(v: float) -> str:
    if v < 0.1:
        return "bare_soil_or_pavement"
    if v < 0.3:
        return "sparse_vegetation"
    if v < 0.6:
        return "moderate_vegetation"
    return "dense_vegetation"


def _slope_category(v: float) -> str:
    if v < 5:
        return "flat"
    if v < 10:
        return "gentle"
    if v < 15:
        return "moderate"
    return "steep"


def _finite(v, default: float, lo: float, hi: float) -> float:
    """Clamp to [lo, hi]; NaN/inf become default (the DB has CHECK constraints)."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    if v != v or v in (float("inf"), float("-inf")):
        return default
    return min(max(v, lo), hi)


def _analysis_cache_key(request: AnalysisRequest) -> str:
    # Includes the algorithm version so results from an older pipeline are never served.
    return (f"analysis:v{CV_VERSION}:{request.latitude:.5f}:{request.longitude:.5f}"
            f":{request.buffer_m}")


# ---------------------------------------------------------------------------
# Background job
# ---------------------------------------------------------------------------

async def _run_analysis_job(job_id: str, request: AnalysisRequest):
    """Run one analysis, at most MAX_RUNNING_JOBS at a time."""
    global _jobs_in_flight
    try:
        async with _get_run_slots():
            await _analysis_job_body(job_id, request)
    finally:
        _jobs_in_flight -= 1


async def _analysis_job_body(job_id: str, request: AnalysisRequest):
    """Run the full CV pipeline and persist results."""
    await _set_job(job_id, {"status": "running", "message": "Fetching satellite imagery and analyzing ground cover…"})

    try:
        detector = get_detector()

        coords = None
        if request.latitude is not None and request.longitude is not None:
            coords = (request.latitude, request.longitude)

        # Run the blocking CV pipeline in a thread so we don't block the event loop,
        # with a hard cap so a hung network call becomes an error instead of an endless poll.
        loop = asyncio.get_running_loop()
        try:
            result = await asyncio.wait_for(
                loop.run_in_executor(
                    None,
                    lambda: detector.analyze_address(
                        address=request.address,
                        buffer_m=request.buffer_m,
                        coords=coords,
                        save_images=request.save_images,
                    ),
                ),
                timeout=JOB_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            await _set_job(job_id, {
                "status": "error",
                "message": f"Analysis took longer than {JOB_TIMEOUT_SECONDS}s — please try again.",
            })
            return

        if result is None:
            await _set_job(job_id, {
                "status": "error",
                "message": "Analysis failed — could not geocode the address or no satellite imagery is available here.",
            })
            return

        analysis_id = str(uuid.uuid4())
        imagery = result["imagery"]
        center_lat, center_lon = result["coordinates"]

        db_manager = get_db_manager()
        site_responses = []
        site_records = []

        for site_data in result["planting_sites"]:
            site_id = str(uuid.uuid4())
            avg_ndvi = _finite(site_data["avg_ndvi"], 0.0, lo=-1.0, hi=1.0)
            avg_slope = _finite(site_data["avg_slope"], 0.0, lo=0.0, hi=90.0)
            area_sq_ft = int(site_data["area_m2"] * SQ_FT_PER_M2)
            d_road = site_data.get("distance_to_road_m")
            d_bldg = site_data.get("distance_to_building_m")
            near_road = d_road is not None and d_road <= NEARBY_ROAD_M
            near_building = d_bldg is not None and d_bldg <= NEARBY_BUILDING_M
            px, py = site_data["location"]

            site_records.append(PlantingSite(
                site_id=site_id,
                analysis_id=analysis_id,
                address=result["address"],
                latitude=site_data["location_lat"],
                longitude=site_data["location_lon"],
                location_pixels={"x": int(px), "y": int(py), "pixel_m": site_data["pixel_m"]},
                avg_ndvi=round(avg_ndvi, 3),
                avg_slope=round(avg_slope, 2),
                area_pixels=int(site_data["area_pixels"]),
                suitability_score=round(site_data["suitability_score"], 3),
                osm_data={
                    "roads": near_road,
                    "buildings": near_building,
                    "distance_to_road_m": d_road,
                    "distance_to_building_m": d_bldg,
                    "osm_available": result["osm_available"],
                },
                exclusion_warnings={
                    "max_canopy_diameter_m": site_data["max_canopy_diameter_m"],
                    "size_class": site_data["size_class"],
                    "surface": site_data["surface"],
                },
                rgb_image_path=imagery.get("rgb_path"),
                ndvi_image_path=imagery.get("ndvi_path"),
                slope_image_path=imagery.get("landcover_path"),
            ))

            site_responses.append({
                "site_id": site_id,
                "location_lat": site_data["location_lat"],
                "location_lon": site_data["location_lon"],
                "avg_ndvi": round(avg_ndvi, 3),
                "ndvi_category": _ndvi_category(avg_ndvi),
                "avg_slope": round(avg_slope, 2),
                "slope_category": _slope_category(avg_slope),
                "area_sq_ft": area_sq_ft,
                "suitability_score": round(site_data["suitability_score"], 3),
                "has_nearby_roads": near_road,
                "has_nearby_buildings": near_building,
                "max_canopy_diameter_ft": round(site_data["max_canopy_diameter_m"] * FT_PER_M),
                "size_class": site_data["size_class"],
                "surface": site_data["surface"],
            })

        if site_records:
            try:
                async with db_manager.get_session() as session:
                    session.add_all(site_records)
                    await session.commit()
            except Exception as e:
                # Still return results to the user; the sites just aren't persisted.
                logger.error(f"[job {job_id}] could not save sites to database: {e}", exc_info=True)

        final = {
            "analysis_id": analysis_id,
            "address": result["address"],
            "latitude": center_lat,
            "longitude": center_lon,
            "planting_sites": site_responses,
            "existing_trees": [],
            "existing_trees_count": 0,
            "imagery_saved": bool(imagery.get("rgb_path")),
            "timestamp": datetime.utcnow().isoformat(),
            "stats": result["stats"],
            "osm_available": result["osm_available"],
            "naip_date": result["naip_date"],
            "cv_version": result["cv_version"],
        }

        # Cache result by location so the same address returns instantly next time
        if request.latitude is not None and request.longitude is not None:
            cache = await get_cache()
            if cache:
                await cache.set(_analysis_cache_key(request), json.dumps(final), ttl=ANALYSIS_CACHE_TTL)

        message = (f"Found {len(site_responses)} planting sites." if site_responses
                   else "No open ground with enough room for a tree was found near this address.")
        await _set_job(job_id, {"status": "complete", "message": message, "result": final})
        logger.info(f"[job {job_id}] complete — {len(site_responses)} sites in {result['timings'].get('total')}s")

    except Exception as e:
        logger.error(f"[job {job_id}] failed: {e}", exc_info=True)
        await _set_job(job_id, {"status": "error",
                                "message": "Something went wrong analyzing this address. Please try again."})


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/analyze", response_model=JobSubmitResponse)
async def analyze_address(request: AnalysisRequest, background_tasks: BackgroundTasks,
                          http_request: Request):
    """
    Start a CV analysis for an address (async).

    Returns a `job_id` immediately. Poll `GET /cv/jobs/{job_id}` every 3 seconds
    until `status` is `complete` or `error`.

    Pass `latitude`/`longitude` from a Mapbox geocoding call to get accurate
    results — this bypasses the Nominatim fallback geocoder.
    """
    # Return cached result instantly if this location was analyzed within 24 hours
    if request.latitude is not None and request.longitude is not None:
        cache = await get_cache()
        if cache:
            cached = await cache.get(_analysis_cache_key(request))
            if cached:
                job_id = str(uuid.uuid4())
                await _set_job(job_id, {"status": "complete", "message": "Served from cache.", "result": json.loads(cached)})
                return JobSubmitResponse(job_id=job_id, status="complete", message="Results loaded from cache.")

    global _jobs_in_flight
    _check_rate_limit(_client_key(http_request))  # cache hits above don't count

    job_id = str(uuid.uuid4())
    _jobs_in_flight += 1
    await _set_job(job_id, {"status": "pending", "message": "Queued"})
    background_tasks.add_task(_run_analysis_job, job_id, request)
    return JobSubmitResponse(job_id=job_id)


@router.get("/jobs/{job_id}", response_model=JobStatusResponse)
async def get_job_status(job_id: str):
    """
    Poll the status of an async CV analysis job.

    `status` values:
    - `pending` — queued, not yet started
    - `running` — analysis in progress (typically 5–15 s)
    - `complete` — finished; `result` contains the full analysis
    - `error` — failed; `message` explains why
    """
    payload = await _get_job(job_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="This analysis has expired. Please search the address again.")
    return JobStatusResponse(job_id=job_id, **payload)


@router.get("/analysis/{analysis_id}")
async def get_analysis(analysis_id: str):
    """Get stored CV analysis results by analysis ID."""
    try:
        uuid.UUID(analysis_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="No analysis found with this ID.")
    try:
        db_manager = get_db_manager()

        async with db_manager.get_session() as session:
            from sqlalchemy import select
            stmt = select(PlantingSite).where(PlantingSite.analysis_id == analysis_id)
            result = await session.execute(stmt)
            sites = result.scalars().all()

            if not sites:
                raise HTTPException(status_code=404, detail="No analysis found with this ID.")

            def _area_sq_ft(site) -> int:
                px = site.location_pixels or {}
                if "pixel_m" in px:
                    return int(site.area_pixels * px["pixel_m"] ** 2 * SQ_FT_PER_M2)
                return int(site.area_pixels * ((2 * 100 / 512) ** 2) * 10.76)  # pre-v2 rows

            return {
                "analysis_id": analysis_id,
                "address": sites[0].address,
                "latitude": sites[0].latitude,
                "longitude": sites[0].longitude,
                "planting_sites": [
                    {
                        "site_id": str(s.site_id),
                        "address": s.address,
                        "latitude": s.latitude,
                        "longitude": s.longitude,
                        "avg_ndvi": round(s.avg_ndvi, 3),
                        "avg_slope": round(s.avg_slope, 2),
                        "area_sq_ft": _area_sq_ft(s),
                        "suitability_score": round(s.suitability_score, 3),
                    }
                    for s in sites
                ],
                "total_sites": len(sites),
            }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving analysis: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Could not load this analysis right now. Please try again.")
