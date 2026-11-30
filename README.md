# SmartCanopy — find where to plant a tree

SmartCanopy helps Bay Area residents find good spots to plant a tree near their home, pick a species that fits the space, see its environmental benefits, and get the tree from [Our City Forest](https://www.ourcityforest.org)'s Community Nursery.

**Live site:** https://smart-canopy.vercel.app

### How it works for a visitor
1. Enter a Bay Area address.
2. SmartCanopy analyzes recent satellite imagery around it (usually a few seconds) and marks open, green ground with enough room for a tree, away from existing trees, roads and buildings.
3. Tap a site to see recommended species, the tree's projected benefits, and how to get a tree from Our City Forest.

SmartCanopy is an independent tool; it is not operated by Our City Forest.

## Overview

SmartCanopy combines:
- **Computer Vision**: satellite imagery analysis (NAIP true NDVI, 1 m canopy height, 3DEP slope)
- **Geospatial Analysis**: OpenStreetMap integration for infrastructure filtering
- **Site guidance**: recommended species, environmental benefits, and how to get a tree from Our City Forest's Community Nursery

## Features

### CV Model
- Fetch satellite imagery from Google Earth Engine
- Separate existing tree canopy from lawn using a 1 m canopy-height model
- Calculate NDVI (vegetation health) and slope (terrain)
- Filter out unsuitable areas (roads, buildings, parking)
- Generate planting site recommendations with suitability scores

### Site Tabs
1. **Recommended Species** - Species ranked by fit for the site's available space
2. **Environmental Benefits** - CO2 sequestration, stormwater, and air quality projections
3. **Get Your Tree** - Our City Forest Community Nursery (tax-deductible donation program), visit info, and planting steps

## Architecture

```
CV Model → PostgreSQL Database → FastAPI Backend → Next.js Web UI
```

## Getting Started

### Prerequisites

- Python 3.13
- PostgreSQL 16
- Redis 7
- Google Earth Engine account (authenticated)

### 1. Environment Setup

```bash
# Clone repository
cd urban-tree-ai

# Create virtual environment
python3.13 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### 2. Google Earth Engine Authentication

**CRITICAL**: Must complete before running CV model

```bash
earthengine authenticate
```

This will open a browser for authentication. The project uses GEE project ID: `urban-tree-ai`

### 3. Database Setup

#### Option A: Using Docker (Recommended)

```bash
# Copy environment template
cp .env.example .env

# Edit .env and set your passwords and API keys
nano .env

# Start PostgreSQL and Redis
docker-compose up -d postgres redis

# Verify services are running
docker-compose ps
```

#### Option B: Manual Installation

Install PostgreSQL 16 and Redis 7, then:

```bash
# Create database
createdb smartcanopy

# Run schema
psql smartcanopy < database/schema.sql
```

### 4. Seed Plant Database

```bash
# Activate virtual environment
source venv/bin/activate

# Run seed script
python scripts/seed_plants.py
```

This populates a few sample species. To load Our City Forest's approved species list, also run `python scripts/seed_ocf_species.py`.

### 5. Configure API Keys

Edit `.env` file:

```bash
# Optional (for hardiness zone lookups)
USDA_HARDINESS_API_KEY=your-key-here

# Database (adjust if needed)
DATABASE_URL=postgresql+asyncpg://smartcanopy:your-password@localhost:5432/smartcanopy
DB_PASSWORD=your-password-here

# Redis
REDIS_URL=redis://localhost:6379/0
```

## Running the System

### Test CV Model

```bash
# Test Google Earth Engine connection
python test_gee.py

# Analyze an address and write a 4-panel debug image + timings to analysis_data/debug/
python scripts/cv_debug.py "1350 Cherry Ave, San Jose, CA 95125"

# Build the local OpenStreetMap cache (roads/buildings) used for fast analysis; refresh monthly
python scripts/refresh_osm_cache.py
```

### Start the API server

```bash
uvicorn api.main:app --reload
# API at http://localhost:8000 (interactive docs at /api/docs when DEBUG=true)
```

### Start the website

```bash
cd frontend
npm install
cp .env.example .env.local   # set NEXT_PUBLIC_MAPBOX_TOKEN
npm run dev                  # http://localhost:3000
```

The website's `/api/*` routes proxy to the backend at `BACKEND_URL` (defaults to the production server). Leave `NEXT_PUBLIC_API_URL` empty to use that proxy.

## Project Structure

```
urban-tree-ai/
├── agent/                      # Shared backend package (historical name)
│   ├── config.py              # Configuration management
│   └── services/              # Data services
│       ├── plant_database.py  # SQLAlchemy models
│       ├── cache_service.py   # Redis caching
│       └── ...
│
├── cv/                        # Land-cover classification + site placement
│
├── api/                       # FastAPI backend
│   ├── main.py               # API application
│   ├── routes/               # API endpoints
│   └── schemas/              # Pydantic schemas
│
├── database/                  # Database files
│   └── schema.sql            # PostgreSQL schema
│
├── scripts/                   # Utility scripts
│   └── seed_plants.py        # Database seeding
│
├── frontend/                  # Next.js website (Vercel)
├── docs/archive/              # Historical notes (not current)
│
├── data_pipeline.py          # Earth Engine imagery fetch (one computePixels call)
├── download_imagery.py       # Debug image writer
├── osm_filter.py            # OpenStreetMap infrastructure masks
├── planting_site_detector.py # Orchestrates the analysis
│
├── docker-compose.yml        # Docker services
├── requirements.txt          # Python dependencies
└── .env.example             # Environment template
```

## Data Sources

- **Our City Forest**: approved tree species list, Community Nursery information
- **USDA NAIP** (via Google Earth Engine): 0.6 m aerial imagery used for NDVI
- **Meta / WRI global canopy height** (via Google Earth Engine): existing tree detection
- **USGS 3DEP** (via Google Earth Engine): terrain slope
- **OpenStreetMap** (Geofabrik extract): roads, buildings, parking, sports surfaces
- **USDA PLANTS Database**: Plant species information
- **i-Tree Species Database**: Environmental benefits (CO2, stormwater, air quality)
- **USDA Hardiness Zone API**: Climate zone lookups

## Development

### Database Management

```bash
# Access PostgreSQL with pgAdmin (optional)
docker-compose --profile tools up pgadmin

# Visit http://localhost:5050
# Login: admin@smartcanopy.local / your-password

# Access Redis with Redis Commander (optional)
docker-compose --profile tools up redis-commander

# Visit http://localhost:8081
```

### Running Tests

```bash
pytest                         # full suite; no network, API keys, Postgres or Redis needed
pytest tests/test_site_analysis.py   # site-analysis unit tests only
```

## Key Parameters

All analysis thresholds are named constants at the top of `cv/site_analysis.py`:

| Parameter | Value |
|---|---|
| Analysis radius around the address | 30 m |
| Plantable ground | every pixel NDVI ≥ 0.20, site surroundings average ≥ 0.25 |
| Existing trees | canopy height ≥ 2.5 m, kept 2 m clear |
| Room needed | ≥ 0.9 m clearance (≈ 6 ft wide strip), sites ≥ 6 m apart, up to 8 sites |
| Max slope | 15° |
| Clearance from buildings | 3 m (OpenStreetMap footprints) |

## Deployment

- **Website:** Next.js on Vercel, deployed automatically from `main`.
- **Analysis server:** FastAPI in Docker on an Oracle Cloud VM (`Dockerfile`), configured with a `.env` file. `scripts/monthly_osm_refresh.sh` is meant to run from the server's crontab on the 1st of each month to refresh the OpenStreetMap cache (install line is in the script header).
- `POST /api/cv/analyze` is rate-limited per visitor (12 analyses / 10 min) and to 3 concurrent analyses.

## Troubleshooting

### Google Earth Engine Errors

```bash
# Re-authenticate
earthengine authenticate

# Verify project
earthengine ls
```

### Database Connection Errors

```bash
# Check if PostgreSQL is running
docker-compose ps

# View logs
docker-compose logs postgres

# Restart services
docker-compose restart postgres
```

### Redis Connection Errors

```bash
# Check Redis
docker-compose ps redis

# Test connection
redis-cli ping
```

## Contributing

This is an independent student project. For questions or suggestions, please open an issue.

## License

License to be determined. Map data © OpenStreetMap contributors (ODbL); basemap © Mapbox.

## Acknowledgments

- **Our City Forest**: species list and nursery program
- **Google Earth Engine**: Satellite imagery
- **Meta / World Resources Institute**: Global canopy height map
- **i-Tree**: Environmental benefits data
- **USDA**: Plant species and hardiness zone data
