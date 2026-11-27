"""HTTP transport contract tests for v3 static maps and campus-v3 templates."""
import httpx
import pytest_asyncio

from app.api.experiments import experiments
from app.api.main import create_app
from app.application.experiments import ExperimentService


class DummyExperimentStore:
    async def list(self):
        raise NotImplementedError

    async def get(self, experiment_id):
        raise NotImplementedError

    async def create(self, experiment_id, name, config):
        raise NotImplementedError

    async def replace(self, experiment_id, name, config):
        raise NotImplementedError


@pytest_asyncio.fixture
async def client():
    app = create_app(start_consumers=False)
    app.dependency_overrides[experiments] = lambda: ExperimentService(DummyExperimentStore())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def test_maps_list_and_lightweight_manifest_endpoint(client):
    listing = await client.get("/maps")
    assert listing.status_code == 200
    items = listing.json()["items"]
    assert any(
        item["map_id"] == "campus-grid-v1"
        and item["width_tiles"] == 60
        and item["height_tiles"] == 40
        and item["tile_size_px"] == 32
        for item in items
    )

    detail = await client.get("/maps/campus-grid-v1")
    assert detail.status_code == 200
    body = detail.json()
    assert body["map_id"] == "campus-grid-v1"
    assert body["tiled_map_url"] == "/maps/campus-grid-v1/tiled.json"
    assert len(body["sectors"]) == 6
    assert len(body["arenas"]) == 11
    assert len(body["spots"]) == 26
    assert "collision_grid" not in body
    assert "arena_grid" not in body

    missing = await client.get("/maps/no-such-map")
    assert missing.status_code == 404


async def test_v3_template_endpoint_and_w2_template_preserved(client):
    v3 = await client.get("/templates/campus-v3")
    assert v3.status_code == 200
    body = v3.json()
    assert body["template_id"] == "campus-v3"
    assert body["config"]["schema_version"] == 3
    assert body["config"]["map_id"] == "campus-grid-v1"
    assert body["config"]["routes"] == []
    assert "collision_grid" not in body["config"]
    assert "arena_grid" not in body["config"]

    bad_preset = await client.get("/templates/campus-v3?preset=invalid")
    assert bad_preset.status_code == 422

    w2 = await client.get("/templates/campus-w2")
    assert w2.status_code == 200
    assert w2.json()["config"]["schema_version"] == 2
