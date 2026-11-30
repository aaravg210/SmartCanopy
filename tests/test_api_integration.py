"""
Integration tests for the public FastAPI endpoints.

The app runs in-process (httpx ASGITransport) on the same event loop as the
fixtures, against the in-memory SQLite `db_manager` fixture. Redis is disabled
and the CV detector is replaced with a stub, so no network, GEE or Postgres is
needed.
"""

import pytest
import httpx

from api.main import app
from api.routes import cv_routes, species_routes

pytestmark = pytest.mark.integration

LAT, LON = 37.30195, -121.89617


class FakeDetector:
    """Stands in for PlantingSiteDetector; returns two canned sites."""

    def __init__(self, fail_with: Exception = None):
        self.fail_with = fail_with
        self.calls = 0

    def analyze_address(self, address, buffer_m=30, coords=None, save_images=False):
        self.calls += 1
        if self.fail_with:
            raise self.fail_with
        lat, lon = coords
        site = lambda dlat, score: {  # noqa: E731
            "location": (60, 70), "location_lat": lat + dlat, "location_lon": lon, "pixel_m": 0.6,
            "clearance_m": 3.0, "max_canopy_diameter_m": 6.0, "size_class": "small",
            "area_pixels": 400, "area_m2": 144.0, "avg_ndvi": 0.42, "avg_slope": 1.2,
            "surface": "vegetation", "distance_to_building_m": 5.0, "distance_to_road_m": 12.0,
            "distance_to_address_m": 4.0, "suitability_score": score,
        }
        return {
            "address": address, "coordinates": (lat, lon),
            "planting_sites": [site(0.0001, 0.9), site(-0.0001, 0.7)],
            "stats": {"canopy_cover_pct": 10.0}, "osm_available": True, "naip_date": "2022-05-19",
            "cv_version": "test", "timings": {"total": 0.1}, "imagery": {"coordinates": (lat, lon)},
        }


@pytest.fixture
async def client(db_manager, monkeypatch):
    async def no_cache():
        return None

    monkeypatch.setattr(species_routes, "_db_manager", db_manager)
    monkeypatch.setattr(cv_routes, "_db_manager", db_manager)
    monkeypatch.setattr(cv_routes, "get_cache", no_cache)
    monkeypatch.setattr(cv_routes, "_detector", FakeDetector())
    monkeypatch.setattr(cv_routes, "_memory_jobs", {})
    monkeypatch.setattr(cv_routes, "_client_hits", {})
    monkeypatch.setattr(cv_routes, "_jobs_in_flight", 0)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def error_message(response) -> str:
    body = response.json()
    if isinstance(body.get("error"), dict):
        return body["error"]["message"]
    return str(body.get("detail"))


async def analyze(client, ip="203.0.113.7", **overrides):
    payload = {"address": "Test address, San Jose", "latitude": LAT, "longitude": LON, "buffer_m": 30}
    payload.update(overrides)
    return await client.post("/api/cv/analyze", json=payload, headers={"X-Forwarded-For": ip})


class TestHealth:
    async def test_health_check(self, client):
        r = await client.get("/api/health")
        assert r.status_code == 200
        assert r.json()["status"] == "healthy"

    async def test_root_endpoint(self, client):
        r = await client.get("/")
        assert r.status_code == 200
        assert "SmartCanopy" in r.json()["name"]


class TestSpecies:
    async def test_search_all(self, client, sample_species):
        r = await client.get("/api/species/search")
        assert r.status_code == 200
        assert any(s["species_id"] == "PLAC" for s in r.json())

    async def test_search_by_name(self, client, sample_species):
        r = await client.get("/api/species/search", params={"query": "Sycamore"})
        assert r.status_code == 200
        assert any("Sycamore" in s["common_name"] for s in r.json())

    async def test_search_by_hardiness_zone(self, client, sample_species):
        r = await client.get("/api/species/search", params={"hardiness_zone": 7})
        assert r.status_code == 200
        for s in r.json():
            assert s["hardiness_zone_min"] <= 7 <= s["hardiness_zone_max"]

    async def test_search_frontend_params(self, client, sample_species):
        # Exactly what the site's species tab sends
        r = await client.get("/api/species/search",
                             params={"hardiness_zone": 7, "limit": 20, "max_height_ft": 100})
        assert r.status_code == 200
        assert isinstance(r.json(), list)

    async def test_detail(self, client, sample_species):
        r = await client.get("/api/species/PLAC")
        assert r.status_code == 200
        assert r.json()["common_name"] == "American Sycamore"

    async def test_detail_not_found(self, client):
        r = await client.get("/api/species/INVALID")
        assert r.status_code == 404

    async def test_list_pagination(self, client, sample_species):
        r = await client.get("/api/species/", params={"offset": 0, "limit": 10})
        assert r.status_code == 200
        assert len(r.json()["species"]) <= 10

    async def test_db_error_does_not_leak_details(self, client, monkeypatch):
        class Broken:
            def get_session(self):
                raise RuntimeError("password=hunter2 host=db.internal")

        monkeypatch.setattr(species_routes, "_db_manager", Broken())
        r = await client.get("/api/species/search")
        assert r.status_code == 500
        assert "hunter2" not in r.text and "db.internal" not in r.text
        assert "try again" in error_message(r)


class TestAnalysis:
    async def test_analyze_and_poll(self, client):
        r = await analyze(client)
        assert r.status_code == 200
        job_id = r.json()["job_id"]
        # ASGITransport runs background tasks before returning, so the job is done
        job = (await client.get(f"/api/cv/jobs/{job_id}")).json()
        assert job["status"] == "complete", job
        sites = job["result"]["planting_sites"]
        assert len(sites) == 2
        assert sites[0]["max_canopy_diameter_ft"] == 20
        assert sites[0]["has_nearby_buildings"] is True and sites[0]["has_nearby_roads"] is False

        # Stored analysis can be read back
        analysis_id = job["result"]["analysis_id"]
        stored = await client.get(f"/api/cv/analysis/{analysis_id}")
        assert stored.status_code == 200
        assert stored.json()["total_sites"] == 2

    async def test_validation(self, client):
        r = await client.post("/api/cv/analyze", json={"address": "", "buffer_m": 50})
        assert r.status_code == 422

    async def test_unknown_job(self, client):
        r = await client.get("/api/cv/jobs/does-not-exist")
        assert r.status_code == 404

    async def test_analysis_bad_id_is_404(self, client):
        assert (await client.get("/api/cv/analysis/not-a-uuid")).status_code == 404
        r = await client.get("/api/cv/analysis/550e8400-e29b-41d4-a716-446655440000")
        assert r.status_code == 404

    async def test_failure_message_is_generic(self, client, monkeypatch):
        monkeypatch.setattr(cv_routes, "_detector",
                            FakeDetector(fail_with=RuntimeError("INSERT INTO planting_sites secret")))
        job_id = (await analyze(client)).json()["job_id"]
        job = (await client.get(f"/api/cv/jobs/{job_id}")).json()
        assert job["status"] == "error"
        assert "INSERT" not in job["message"] and "secret" not in job["message"]
        assert cv_routes._jobs_in_flight == 0  # slot released after failure

    async def test_rate_limit_per_client(self, client, monkeypatch):
        monkeypatch.setattr(cv_routes, "RATE_LIMIT_PER_CLIENT", 3)
        for _ in range(3):
            assert (await analyze(client, ip="198.51.100.1")).status_code == 200
        r = await analyze(client, ip="198.51.100.1")
        assert r.status_code == 429
        assert "try again" in error_message(r)
        # A different visitor is unaffected
        assert (await analyze(client, ip="198.51.100.2")).status_code == 200

    async def test_global_busy_limit(self, client, monkeypatch):
        monkeypatch.setattr(cv_routes, "_jobs_in_flight", cv_routes.MAX_JOBS_IN_FLIGHT)
        r = await analyze(client, ip="198.51.100.9")
        assert r.status_code == 429
        assert "busy" in error_message(r)

    async def test_memory_jobs_are_pruned(self, client, monkeypatch):
        cv_routes._memory_jobs["old"] = (0.0, {"status": "complete"})
        monkeypatch.setattr(cv_routes, "_last_prune", 0.0)
        await analyze(client)
        assert "old" not in cv_routes._memory_jobs


class TestErrors:
    async def test_404_not_found(self, client):
        assert (await client.get("/api/nonexistent")).status_code == 404

    async def test_removed_endpoints_are_gone(self, client):
        assert (await client.get("/api/sites/x")).status_code == 404
        assert (await client.post("/api/agent/chat", json={"message": "hi"})).status_code == 404

    async def test_method_not_allowed(self, client):
        assert (await client.delete("/api/health")).status_code == 405
