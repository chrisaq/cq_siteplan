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


def test_one_cm_measurements_accepted(client):
    admin_auth = {"Authorization": "Bearer admin-secret"}
    plan = _sample_plan("Precision Plan")
    plan["site"]["grid_m"] = 0.01
    plan["walls"].append({
        "id": "w-tiny",
        "level_id": "lvl:house-0",
        "a": [1.01, 1.02],
        "b": [1.02, 1.02],
        "thickness_m": 0.01,
        "kind": "interior",
        "openings": [
            {"id": "op-tiny", "kind": "passage", "offset_m": 0.0, "width_m": 0.01, "swing": "none"}
        ],
    })
    plan["zones"].append({
        "id": "z-tiny",
        "level_id": "lvl:house-0",
        "parent_id": None,
        "slug": "tiny",
        "name": "Tiny",
        "kind": "custom",
        "polygon": [[2.0, 2.0], [2.01, 2.0], [2.01, 2.01], [2.0, 2.01]],
    })
    plan["fixtures"].append({
        "id": "f-tiny",
        "level_id": "lvl:house-0",
        "kind": "panel",
        "label": "P",
        "x_m": 3.01,
        "y_m": 3.02,
        "width_m": 0.01,
        "height_m": 0.01,
        "rotation_deg": 0,
    })
    res = client.put("/api/v1/plans/precision", headers=admin_auth, json=plan)
    assert res.status_code == 200, res.text


def test_import_sh3d_dxf_and_svg(client):
    import io
    import zipfile

    admin_auth = {"Authorization": "Bearer admin-secret"}

    # 1. Sweet Home 3D (.sh3d ZIP containing Home.xml)
    home_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <home name="Nordic Cabin">
      <level id="l1" name="Ground" elevation="0" height="240" />
      <level id="l2" name="Loft" elevation="260" height="220" />
      <wall id="w1" level="l1" xStart="0" yStart="0" xEnd="800" yEnd="0" thickness="24" />
      <wall id="w2" level="l1" xStart="800" yStart="0" xEnd="800" yEnd="600" thickness="24" />
      <wall id="w3" level="l1" xStart="800" yStart="600" xEnd="0" yEnd="600" thickness="24" />
      <wall id="w4" level="l1" xStart="0" yStart="600" xEnd="0" yEnd="0" thickness="24" />
      <doorOrWindow id="d1" level="l1" name="Front Door" x="400" y="600" width="90" depth="20" />
      <doorOrWindow id="win1" level="l1" name="South Window" x="200" y="0" width="140" depth="20" />
      <room id="r1" level="l1" name="Living Room">
        <point x="0" y="0" /><point x="800" y="0" /><point x="800" y="600" /><point x="0" y="600" />
      </room>
      <pieceOfFurniture id="p1" level="l1" name="Sofa" x="300" y="250" width="220" depth="90" angle="0" />
      <pieceOfFurniture id="p2" level="l1" name="Toilet" x="700" y="100" width="40" depth="65" angle="1.5708" />
    </home>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Home.xml", home_xml)
    r_sh3d = client.post(
        "/api/v1/import?filename=cabin.sh3d",
        headers={**admin_auth, "Content-Type": "application/octet-stream"},
        content=buf.getvalue(),
    )
    assert r_sh3d.status_code == 200, r_sh3d.text
    sh3d_data = r_sh3d.json()
    assert sh3d_data["plan"]["name"] == "Nordic Cabin"
    assert sh3d_data["stats"]["levels"] == 2
    assert sh3d_data["stats"]["walls"] == 4
    assert sh3d_data["stats"]["openings"] == 2
    assert sh3d_data["stats"]["zones"] == 1
    assert sh3d_data["stats"]["fixtures"] == 2
    assert {f["kind"] for f in sh3d_data["plan"]["fixtures"]} == {"sofa", "toilet"}

    # 2. ASCII DXF in millimeters
    dxf_text = "\n".join([
        "0", "SECTION", "2", "ENTITIES",
        "0", "LINE", "10", "0", "20", "0", "11", "6000", "21", "0",
        "0", "LWPOLYLINE", "70", "1",
        "10", "0", "20", "0",
        "10", "6000", "20", "0",
        "10", "6000", "20", "4000",
        "10", "0", "20", "4000",
        "0", "ENDSEC", "0", "EOF",
    ])
    r_dxf = client.post(
        "/api/v1/import?filename=garage.dxf&unit=mm&name=Garage+CAD",
        headers={**admin_auth, "Content-Type": "application/octet-stream"},
        content=dxf_text.encode("utf-8"),
    )
    assert r_dxf.status_code == 200, r_dxf.text
    dxf_data = r_dxf.json()
    assert dxf_data["plan"]["name"] == "Garage CAD"
    assert dxf_data["stats"]["zones"] == 1
    assert dxf_data["stats"]["walls"] >= 4

    # 3. SVG vector floor plan
    svg_text = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 600">
      <rect id="kitchen" x="0" y="0" width="400" height="300" />
      <line x1="0" y1="0" x2="400" y2="0" />
      <rect x="0" y="300" width="400" height="20" />
    </svg>"""
    r_svg = client.post(
        "/api/v1/import?filename=floor.svg&px_per_meter=100",
        headers={**admin_auth, "Content-Type": "application/octet-stream"},
        content=svg_text.encode("utf-8"),
    )
    assert r_svg.status_code == 200, r_svg.text
    svg_data = r_svg.json()
    assert svg_data["stats"]["zones"] == 1
    assert svg_data["stats"]["walls"] == 2

    # 4. Unsupported extension rejected with 422
    r_bad = client.post(
        "/api/v1/import?filename=photo.png",
        headers={**admin_auth, "Content-Type": "application/octet-stream"},
        content=b"not-a-plan",
    )
    assert r_bad.status_code == 422


def test_draft_publication_and_conflicts(client):
    path = "/api/v1/plans/home"
    admin = {"Authorization": "Bearer admin-secret"}
    reader = {"Authorization": "Bearer reader-secret"}
    create = {**admin, "If-None-Match": "*"}
    first = client.put(path, headers=create, json=_sample_plan("Live")).json()
    assert client.put(path, headers=create, json=_sample_plan()).status_code == 412
    match = {**admin, "If-Match": first["etag"]}
    draft = client.put(path + "/draft", headers=match, json=_sample_plan("New")).json()
    assert client.get(path + "/draft", headers=reader).status_code == 403
    assert client.get(path, headers=reader).json() == first
    assert client.put(path + "/draft", headers=match, json=_sample_plan()).status_code == 412
    current = {**admin, "If-Match": draft["etag"]}
    assert client.post(path + "/publish", headers=match).status_code == 412
    assert client.post(path + "/publish", headers=current).json()["name"] == "New"
    assert client.get(path + "/draft", headers=admin).json() is None
    assert client.get(path + "/history/1", headers=reader).json()["name"] == "Live"
    assert client.put(path, headers=match, json=_sample_plan()).status_code == 412
    assert client.delete(path, headers=match).status_code == 412


def test_read_only_configuration(client, monkeypatch):
    monkeypatch.delenv("SITEPLAN_ADMIN_TOKEN")
    assert client.get("/api/v1/session").status_code == 401
    assert client.post("/api/v1/session", headers=WRITE_HEADERS, json={"token": ""}).status_code == 401
    assert client.put("/api/v1/plans/home", headers=WRITE_HEADERS, json=_sample_plan()).status_code == 401


def test_history_and_default(client):
    path = "/api/v1/plans/home"
    headers = {"Authorization": "Bearer admin-secret"}
    for i in range(51):
        old = client.put(path, headers=headers, json=_sample_plan(str(i))).json()
    assert len(client.get(path + "/history", headers=headers).json()) == 50
    assert client.get(path + "/history/1", headers=headers).status_code == 404
    client.put("/api/v1/plans/other?set_default=true", headers=headers, json=_sample_plan())
    assert client.get(path, headers=headers).json()["etag"] != old["etag"]


def test_svg_transform_and_skipped_elements():
    from siteplan_app.importers import import_svg
    result = import_svg("""<svg width="400" height="400" viewBox="0 0 200 200">
        <defs><line x2="900"/></defs>
        <g transform="translate(10,20) rotate(90)"><g transform="scale(2)">
        <line x2="100"/><path d="M0 0"/></g></g></svg>""")
    assert len(result.plan.walls) == 1
    assert result.plan.walls[0].b == (0, 4)
    assert "path" in result.warnings[0]


def test_legacy_write_conflict_and_draft_recovery(client):
    admin = {"Authorization": "Bearer admin-secret"}
    path = "/api/v1/plans/home"
    first = client.put(path, headers=admin, json=_sample_plan()).json()
    draft = client.put(path + "/draft", headers={**admin, "If-Match": first["etag"]},
                       json=_sample_plan("Unpublished")).json()
    client.put(path, headers=admin, json=_sample_plan("External"))
    match = {**admin, "If-Match": draft["etag"]}
    assert client.post(path + "/publish", headers=match).status_code == 412
    assert client.get(path + "/draft", headers=admin).json()["plan"]["name"] == "Unpublished"
    assert client.delete(path + "/draft", headers=admin).status_code == 412
    assert client.delete(path + "/draft", headers=match).status_code == 200
    assert client.get(path, headers=admin).json()["name"] == "External"


def test_consumer_check_requires_matching_etag(client):
    admin = {"Authorization": "Bearer admin-secret"}
    reader = {"Authorization": "Bearer reader-secret", "X-Siteplan-Consumer": "cq_homenet"}
    client.put("/api/v1/plans/home", headers=admin, json=_sample_plan())
    response = client.get("/api/v1/plan", headers=reader)
    assert client.get("/api/v1/consumers", headers=reader).status_code == 403
    assert not client.get("/api/v1/consumers", headers=admin).json()[0]["confirmed"]
    assert client.get("/api/v1/plan", headers={**reader, "If-None-Match": response.headers["etag"]}).status_code == 304
    assert client.get("/api/v1/consumers", headers=admin).json()[0]["confirmed"]


def test_reject_geometry_errors(client):
    headers = {"Authorization": "Bearer admin-secret"}
    for kind in ("story", "color", "polygon", "overlap"):
        plan = _sample_plan()
        if kind == "story":
            plan["levels"][-1]["ordinal"] = 0
        if kind == "color":
            plan["zones"][0]["color"] = 'red" data-test="extra'
        if kind == "polygon":
            plan["zones"][0]["polygon"] = [[0, 0], [4, 3], [0, 3], [2, 0]]
        if kind == "overlap":
            plan["walls"][0]["openings"] = [
                dict(id=str(i), kind="door", offset_m=i/2, width_m=1) for i in range(2)
            ]
        assert client.post("/api/v1/validate", headers=headers, json=plan).status_code == 422, kind
