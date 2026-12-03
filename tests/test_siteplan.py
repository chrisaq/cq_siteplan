from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from siteplan_app.api import app

WRITE_HEADERS = {"X-Siteplan-Write": "1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SITEPLAN_DB", str(tmp_path / "siteplan.sqlite3"))
    monkeypatch.setenv("SITEPLAN_ADMIN_TOKEN", "admin-secret")
    monkeypatch.setenv("SITEPLAN_READ_TOKEN", "reader-secret")
    with TestClient(app, base_url="https://siteplan.test") as http:
        yield http


def _sample_plan(name: str = "Home Property") -> dict:
    return {
        "format": "siteplan",
        "version": 1,
        "unit": "m",
        "name": name,
        "site": {"width_m": 24, "height_m": 18, "north_deg": 0, "grid_m": 0.25},
        "buildings": [
            {
                "id": "bld:house",
                "name": "House",
                "origin_m": [2, 2],
                "rotation_deg": 0,
                "footprint": [[0, 0], [10, 0], [10, 8], [0, 8]],
            }
        ],
        "levels": [
            {
                "id": "lvl:site",
                "building_id": None,
                "name": "Outside",
                "ordinal": 0,
                "elevation_m": 0,
                "ceiling_height_m": None,
                "path_prefix": ["Garden"],
            },
            {
                "id": "lvl:house-0",
                "building_id": "bld:house",
                "name": "1st Floor",
                "ordinal": 0,
                "elevation_m": 0,
                "ceiling_height_m": 2.4,
                "path_prefix": ["House_ground"],
            },
            {
                "id": "lvl:house-1",
                "building_id": "bld:house",
                "name": "2nd Floor",
                "ordinal": 1,
                "elevation_m": 2.7,
                "ceiling_height_m": 2.4,
                "path_prefix": ["House_2nd"],
                "footprint": [[0, 0], [7, 0], [7, 6], [0, 6]],
            },
        ],
        "walls": [
            {
                "id": "w1",
                "level_id": "lvl:house-0",
                "a": [0, 0],
                "b": [10, 0],
                "thickness_m": 0.24,
                "kind": "exterior",
                "openings": [],
            }
        ],
        "zones": [
            {
                "id": "z1",
                "level_id": "lvl:house-0",
                "parent_id": None,
                "slug": "living",
                "name": "Living Room",
                "kind": "living",
                "polygon": [[0, 0], [5, 0], [5, 4], [0, 4]],
            }
        ],
        "fixtures": [],
    }


def test_multi_plan_crud_default_etag_history_and_auth(client):
    assert client.get("/health/live").status_code == 200
    assert client.get("/health/ready").status_code == 200

    # Unauthenticated access rejected
    assert client.get("/api/v1/plans").status_code == 401
    assert client.get("/api/v1/plan").status_code == 401

    read_auth = {"Authorization": "Bearer reader-secret"}
    admin_auth = {"Authorization": "Bearer admin-secret"}

    assert client.get("/api/v1/plans", headers=read_auth).json() == []
    assert client.get("/api/v1/plan", headers=read_auth).status_code == 404

    # Reader cannot write
    assert client.put("/api/v1/plans/home", headers=read_auth, json=_sample_plan()).status_code == 403

    # Admin creates first plan -> automatically default
    r1 = client.put("/api/v1/plans/home", headers=admin_auth, json=_sample_plan("Main Home"))
    assert r1.status_code == 200, r1.text
    env1 = r1.json()
    assert env1["id"] == "home"
    assert env1["is_default"] is True
    assert env1["revision"] == 1
    etag1 = r1.headers["etag"]

    # Default alias returns home + supports 304 Not Modified
    def_res = client.get("/api/v1/plan", headers=read_auth)
    assert def_res.status_code == 200
    assert def_res.json()["id"] == "home"
    assert client.get("/api/v1/plan", headers={**read_auth, "If-None-Match": etag1}).status_code == 304

    # Create second plan (cabin) -> not default unless requested
    r2 = client.put("/api/v1/plans/cabin", headers=admin_auth, json=_sample_plan("Mountain Cabin"))
    assert r2.status_code == 200
    assert r2.json()["is_default"] is False
    assert len(client.get("/api/v1/plans", headers=read_auth).json()) == 2

    # Switch default to cabin via admin cookie session
    assert client.post("/api/v1/session", headers=WRITE_HEADERS, json={"token": "wrong"}).status_code == 401
    assert client.post("/api/v1/session", headers=WRITE_HEADERS, json={"token": "admin-secret"}).status_code == 200
    assert client.get("/api/v1/session").json()["role"] == "admin"
    assert client.post("/api/v1/plans/cabin/default", headers=WRITE_HEADERS).status_code == 200
    assert client.get("/api/v1/plan", headers=read_auth).json()["id"] == "cabin"

    # Update cabin (revision 2) & restore revision 1
    updated = _sample_plan("Mountain Cabin v2")
    r2_v2 = client.put("/api/v1/plans/cabin", headers=WRITE_HEADERS, json=updated)
    assert r2_v2.status_code == 200
    assert r2_v2.json()["revision"] == 2
    hist = client.get("/api/v1/plans/cabin/history", headers=read_auth).json()
    assert [h["revision"] for h in hist] == [2, 1]
    restored = client.post("/api/v1/plans/cabin/restore/1", headers=WRITE_HEADERS)
    assert restored.status_code == 200
    assert restored.json()["revision"] == 3
    assert restored.json()["name"] == "Mountain Cabin"

    # Delete default plan -> promotes remaining plan (home) to default
    assert client.delete("/api/v1/plans/cabin", headers=WRITE_HEADERS).status_code == 200
    assert client.get("/api/v1/plan", headers=read_auth).json()["id"] == "home"

    # Reject invalid plan ID & duplicate zone path
    assert client.put("/api/v1/plans/Bad.ID", headers=WRITE_HEADERS, json=_sample_plan()).status_code == 422
    bad_plan = _sample_plan()
    bad_plan["zones"].append({**bad_plan["zones"][0], "id": "z2"})
    assert client.put("/api/v1/plans/home", headers=WRITE_HEADERS, json=bad_plan).status_code == 422
