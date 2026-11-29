# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

SmartCanopy is an urban tree planting tool for the Our City Forest (OCF) service area that:
1. Identifies optimal planting locations using satellite imagery (NAIP from Google Earth Engine)
2. Classifies ground cover from true NDVI, separating existing tree canopy (1 m canopy-height model, texture fallback) from lawn
3. Places sites by clearance (distance transform) so every point sits inside open plantable ground
4. Filters infrastructure (roads, buildings, parking, hard-surface leisure) using OpenStreetMap
5. Serves results through a Next.js frontend with Mapbox GL. Each site has three tabs: Recommended Species, Environmental Benefits, and Get Your Tree (OCF Community Nursery donation program)

There is deliberately **no AI chat assistant and no LLM API usage** in the product. A Claude-powered agent existed earlier and was removed; the three site tabs replace it. Do not reintroduce it. OCF currently has **no free-tree/grant program**, so don't describe trees as free or mention grant zones, and don't hard-code donation amounts.

## Environment Setup

### Quick Start
```bash
source venv/bin/activate   # Python 3.13 venv
earthengine authenticate    # Required for GEE (project ID: urban-tree-ai)
docker-compose up -d postgres redis  # Start databases
cp .env.example .env        # Configure API keys
```

### Required Environment Variables
- `DATABASE_URL` - PostgreSQL (default: `postgresql+asyncpg://smartcanopy:password@localhost:5432/smartcanopy`)
- `REDIS_URL` - Redis cache (default: `redis://localhost:6379/0`)
- `GEE_PROJECT` / `GOOGLE_APPLICATION_CREDENTIALS_JSON` - Earth Engine (service-account JSON in production)
- `OSM_CACHE_DIR` - where `osm_ocf.gpkg` lives (default `cache/`)

### Optional Management UIs
```bash
docker-compose --profile tools up -d  # pgAdmin at :5050, Redis Commander at :8081
```

## Common Commands

### Backend
```bash
# CV Pipeline
python test_gee.py                # Test GEE connection
python planting_site_detector.py  # Full analysis for the default address
python scripts/cv_debug.py "<address>"   # 4-panel debug PNG + timings (analysis_data/debug/)
python scripts/refresh_osm_cache.py      # Build cache/osm_ocf.gpkg from Geofabrik extract (needs ogr2ogr; run monthly)

# API Server
uvicorn api.main:app --reload     # Start FastAPI at :8000

# Database
python scripts/seed_plants.py     # Seed plant species data
```

### Frontend (Next.js + Tailwind + Mapbox GL)
```bash
cd frontend
npm run dev                       # Start dev server
npm run build                     # Production build
# (no ESLint config is set up; `npx tsc --noEmit` is the type check)
```

### Tests
```bash
pytest                            # Run all tests
pytest -m unit                    # Unit tests only
pytest -m integration             # Integration tests
pytest tests/test_site_analysis.py                     # CV unit tests (synthetic, no network)
pytest tests/test_site_analysis.py::test_spacing_respected  # Single test
pytest --cov=agent --cov=api      # With coverage
```

### Linting / Formatting
```bash
black .                           # Format Python code
flake8                            # Lint Python code
mypy agent/ api/                  # Type checking
```

## Architecture

```
coords ─┬─ [data_pipeline.py] GEE: ONE computePixels → float R,G,B,N + 3DEP slope + canopy height (UTM, 0.6 m)
        └─ [osm_filter.py] local GeoPackage bbox read (capped live Overpass fallback)   [parallel]
                ↓
        [cv/site_analysis.py] classify_land_cover → plantable mask → find_planting_sites
                ↓
        [planting_site_detector.py] orchestration → api/routes/cv_routes.py (async job) → PostgreSQL
                ↓
        FastAPI (Oracle VM, Docker) ← Next.js on Vercel (route handlers proxy /api/*)
```

### CV Pipeline
- `cv/site_analysis.py` - Pure numpy/scipy, no network: `Grid` (UTM grid ↔ lat/lon), `classify_land_cover`, `find_planting_sites`. All thresholds and score weights are named constants at the top; bump `CV_VERSION` when changing them (it is part of the 24 h Redis result-cache key)
- `data_pipeline.py` - `TreeDataPipeline`: GEE init/fetch. NDVI is computed locally on raw values (never from PNG thumbnails)
- `osm_filter.py` - `OSMFilter`: reads `cache/osm_ocf.gpkg`; live Overpass is a 10 s single-query fallback, and analysis continues NDVI-only (`osm_available: false`) if it fails. Public Overpass routinely takes 60-90 s per query, so never put it on the request path
- `planting_site_detector.py` - `PlantingSiteDetector`: runs GEE ‖ OSM, then analysis; logs per-stage timings
- `download_imagery.py` - debug PNG writer only (RGB / NDVI / land cover)
- `test_deepforest.py` - legacy, not used by the pipeline

### Shared backend package (`agent/` — historical name, no AI code)
- `config.py` - Pydantic settings from environment
- `utils/geo_utils.py` - Shared geographic utility functions
- `services/plant_database.py` - SQLAlchemy models (`PlantSpecies`, `PlantingSite`, etc.); uses cross-database-compatible `GUID`/`JSONType` wrappers so tests run on SQLite while production uses PostgreSQL JSONB/UUID
- `services/cache_service.py` - Redis caching with TTL
- `services/hardiness_zone_api.py` - USDA hardiness zone lookups
- `services/itree_integration.py` - iTree Tools API integration for species data
- `services/site_data_loader.py` - Loads site data for `site_routes`

### API (`api/`)
- `main.py` - FastAPI app with async context managers
- `routes/` - Endpoints for species, sites, CV operations
- `schemas/` - Pydantic request/response schemas

### Frontend (`frontend/`)
- Next.js 14 app with TypeScript, Tailwind CSS, Mapbox GL
- State management via Zustand (`src/stores/`)
- Components in `src/components/`; the site tabs live in `src/components/panels/SiteDetailPanel.tsx` (OCF nursery address/hours/emails are constants at its top)
- The backend IP is hard-coded in `next.config.js` and the route handlers under `src/app/api/`

### Database Schema
Core tables in `database/schema.sql`: `plant_species`, `planting_sites`. (`conversations`, `recommendations`, `tool_executions` are unused leftovers from the removed chat agent.)

## Testing

Tests in `tests/` use pytest with markers defined in `pytest.ini`:
- `@pytest.mark.unit`, `@pytest.mark.integration`, `@pytest.mark.e2e`
- `@pytest.mark.requires_api_key`, `@pytest.mark.requires_gee`, `@pytest.mark.requires_redis`

Fixtures in `tests/conftest.py` provide:
- `db_manager` - In-memory SQLite for tests
- `cache_service` - Isolated Redis DB 15
- `sample_species`, `sample_planting_site` - Test data

Async mode: `asyncio_mode = auto` (no need for `@pytest.mark.asyncio`)

## Key Parameters

| Parameter | Default | Location |
|-----------|---------|----------|
| Plantable NDVI | every pixel ≥0.20, site average ≥0.25 (true NDVI, no upper cap) | `cv/site_analysis.py` |
| Existing canopy | CHM ≥2.5 m (texture fallback), +2 m buffer | `cv/site_analysis.py` |
| Min clearance / spacing | 0.9 m / 6 m, max 8 sites | `cv/site_analysis.py` |
| Slope max | 15° (3DEP 10 m collection, slope computed at 10 m) | `cv/site_analysis.py` |
| OSM buffers | buildings 3 m, roads per-class half width, parking/leisure 1 m | `osm_filter.py` |
| Analysis buffer | 30 m (API/frontend default) | `buffer_m` |
| Grid | 0.6 m UTM, buffer + 10 m margin | `data_pipeline.py` |
| Job timeout | 60 s backend, 90 s frontend poll | `cv_routes.py`, `frontend/src/lib/api/cv.ts` |

## Important Notes

- **Coordinate Systems**: WGS84 (EPSG:4326) for I/O; analysis grid and OSM buffering in UTM (EPSG:32610 for the Bay Area)
- **GEE Rate Limits**: `cache/` directory stores API responses to avoid repeated requests
- **CV tests**: `pytest tests/test_site_analysis.py` runs on synthetic scenes; real-imagery tuning is done by eye with `scripts/cv_debug.py`
- **All GEE scripts** call `ee.Initialize(project='urban-tree-ai')` - auth required first
- **Deploy**: backend is the `smartcanopy` Docker container on the Oracle VM (`--env-file .env`, `cache/` mounted); frontend auto-deploys from `main` on Vercel
