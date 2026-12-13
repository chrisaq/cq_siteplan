from __future__ import annotations

import io
import math
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from typing import Any

from .schema import (
    Building,
    Fixture,
    Level,
    Opening,
    Point2D,
    SiteBounds,
    SitePlan,
    Wall,
    Zone,
    _polygon_area,
    validate_plan,
)

MAX_IMPORT_BYTES = 20 * 1024 * 1024

UNIT_TO_METERS: dict[str, float] = {
    "mm": 0.001,
    "cm": 0.01,
    "m": 1.0,
    "in": 0.0254,
    "ft": 0.3048,
}

_FURNITURE_KEYWORDS: list[tuple[tuple[str, ...], str]] = [
    (("stair", "trapp"), "stairs"),
    (("fireplace", "stove_wood", "peis", "hearth"), "fireplace"),
    (("pillar", "column", "søyle"), "pillar"),
    (("sofa", "couch", "settee"), "sofa"),
    (("armchair", "chair", "stool", "puff", "stol"), "armchair"),
    (("tv", "television", "media"), "tv"),
    (("bed", "seng", "bunk", "crib"), "bed"),
    (("wardrobe", "closet", "garderobe", "armoire"), "wardrobe"),
    (("stove", "oven", "cooktop", "range", "komfyr"), "stove"),
    (("dishwasher", "oppvask"), "dishwasher"),
    (("washer", "washing", "dryer", "laundry", "vaskemaskin"), "washer"),
    (("fridge", "refrigerator", "freezer", "kjøleskap", "fryser"), "fridge"),
    (("vanity", "washbasin", "bathroom sink"), "vanity"),
    (("sink", "vask"), "sink"),
    (("toilet", "wc", "toalett"), "toilet"),
    (("shower", "dusj"), "shower"),
    (("bathtub", "bath", "tub", "badekar"), "bathtub"),
    (("counter", "worktop", "island", "benk"), "counter"),
    (("desk", "skrivebord"), "desk"),
    (("table", "bord"), "table"),
    (("shelf", "bookcase", "bookshelf", "hylle"), "shelf"),
    (("rack", "server", "network"), "rack"),
    (("panel", "breaker", "fuse", "sikring"), "panel"),
    (("heater", "radiator", "boiler", "heat pump", "varmepumpe"), "heater"),
    (("charger", "ev ", "lader"), "charger"),
    (("car", "vehicle", "auto", "bil"), "car"),
    (("tree", "bush", "plant", "shrub", "tre"), "tree"),
    (("grill", "bbq", "barbecue"), "grill"),
    (("pool", "hot tub", "jacuzzi", "spa"), "pool"),
]


@dataclass
class ImportResult:
    plan: SitePlan
    warnings: list[str]
    stats: dict[str, int]


def _round_cm(v: float) -> float:
    return round(v, 2)


def _slugify(raw: str, fallback: str = "zone") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "", re.sub(r"[\s.]+", "_", raw.strip()))
    return (cleaned[:64] or fallback)


def _unique_slug(base: str, used: set[str]) -> str:
    slug = _slugify(base)
    if slug not in used:
        used.add(slug)
        return slug
    idx = 2
    while f"{slug}_{idx}" in used:
        idx += 1
    out = f"{slug}_{idx}"
    used.add(out)
    return out


def _guess_fixture_kind(name: str) -> str:
    low = name.lower()
    for keywords, kind in _FURNITURE_KEYWORDS:
        if any(k in low for k in keywords):
            return kind
    return "cabinet"


def _guess_zone_kind(name: str) -> str:
    low = name.lower()
    mapping = [
        (("living", "stue", "lounge"), "living"),
        (("bed", "soverom"), "bedroom"),
        (("kitchen", "kjøkken"), "kitchen"),
        (("bath", "bad", "wc", "toilet"), "bath"),
        (("utility", "laundry", "tech", "vaskerom", "teknisk"), "utility"),
        (("office", "study", "kontor"), "office"),
        (("garage", "garasje"), "garage"),
        (("hall", "entry", "corridor", "gang", "vindfang"), "hallway"),
        (("storage", "bod", "closet"), "storage"),
        (("patio", "terrace", "veranda", "terrasse"), "patio"),
        (("deck", "balcony", "balkong"), "deck"),
        (("garden", "hage"), "garden"),
    ]
    for keys, kind in mapping:
        if any(k in low for k in keys):
            return kind
    return "custom"


def _floor_suffix(ordinal: int) -> str:
    if ordinal == -1:
        return "basement"
    if ordinal < -1:
        return f"basement_{abs(ordinal)}"
    n = ordinal + 1
    if 11 <= n % 100 <= 13:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def _project_point_on_segment(px: float, py: float, a: Point2D, b: Point2D) -> tuple[float, float, float]:
    vx = b[0] - a[0]
    vy = b[1] - a[1]
    len_sq = vx * vx + vy * vy
    if len_sq <= 1e-8:
        return 0.0, math.hypot(px - a[0], py - a[1]), 0.0
    length = math.sqrt(len_sq)
    t = max(0.0, min(1.0, ((px - a[0]) * vx + (py - a[1]) * vy) / len_sq))
    proj_x = a[0] + t * vx
    proj_y = a[1] + t * vy
    return t * length, math.hypot(px - proj_x, py - proj_y), length


def _build_single_building_plan(
    *,
    plan_name: str,
    levels: list[Level],
    walls: list[Wall],
    zones: list[Zone],
    fixtures: list[Fixture],
    width_m: float,
    height_m: float,
    warnings: list[str],
) -> ImportResult:
    w = max(1.0, _round_cm(width_m))
    h = max(1.0, _round_cm(height_m))
    margin = 2.0
    site_w = _round_cm(max(12.0, w + margin * 2))
    site_h = _round_cm(max(10.0, h + margin * 2))

    bld = Building(
        id="bld:house",
        name="House",
        origin_m=(_round_cm((site_w - w) / 2), _round_cm((site_h - h) / 2)),
        rotation_deg=0.0,
        footprint=[(0.0, 0.0), (w, 0.0), (w, h), (0.0, h)],
    )
    site_lvl = Level(
        id="lvl:site",
        building_id=None,
        name="Outside & Garden",
        ordinal=0,
        elevation_m=0.0,
        ceiling_height_m=None,
        path_prefix=[],
    )
    all_levels = [site_lvl, *levels]
    plan = validate_plan(
        SitePlan(
            name=plan_name[:160] or "Imported Plan",
            site=SiteBounds(width_m=site_w, height_m=site_h, north_deg=0.0, grid_m=0.25),
            buildings=[bld],
            levels=all_levels,
            walls=walls,
            zones=zones,
            fixtures=fixtures,
        )
    )
    return ImportResult(
        plan=plan,
        warnings=warnings,
        stats={
            "levels": len(levels),
            "walls": len(walls),
            "openings": sum(len(wl.openings) for wl in walls),
            "zones": len(zones),
            "fixtures": len(fixtures),
        },
    )


def import_sh3d(data: bytes, *, name: str | None = None) -> ImportResult:
    """Import a Sweet Home 3D (.sh3d ZIP or raw Home.xml) file into siteplan.v1."""
    xml_bytes: bytes
    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                target = next((n for n in zf.namelist() if n.lower().endswith("home.xml")), None)
                if not target:
                    raise ValueError("Sweet Home 3D archive does not contain Home.xml")
                with zf.open(target) as stream:
                    xml_bytes = stream.read(MAX_IMPORT_BYTES + 1)
                if len(xml_bytes) > MAX_IMPORT_BYTES:
                    raise ValueError("Expanded Home.xml exceeds 20 MiB")
        except zipfile.BadZipFile as exc:
            raise ValueError("Invalid .sh3d archive") from exc
    else:
        xml_bytes = data

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid Home.xml: {exc}") from exc

    if root.tag.split("}")[-1].lower() != "home":
        raise ValueError("Expected <home> root element in Sweet Home 3D XML")

    warnings: list[str] = []
    plan_name = (name or root.attrib.get("name") or "Imported Home").strip()

    # Parse levels (Sweet Home 3D stores elevation/height in cm)
    raw_levels: list[tuple[str, str, float, float]] = []
    for el in root.findall("level"):
        lid = el.attrib.get("id", f"sh3d_lvl_{len(raw_levels)}")
        lname = (el.attrib.get("name") or f"Level {len(raw_levels) + 1}").strip()
        elev_m = float(el.attrib.get("elevation", "0") or 0) * 0.01
        height_m = float(el.attrib.get("height", "240") or 240) * 0.01
        raw_levels.append((lid, lname, elev_m, max(0.5, min(20.0, height_m))))

    raw_levels.sort(key=lambda item: item[2])
    level_id_map: dict[str, str] = {}
    levels: list[Level] = []
    if not raw_levels:
        default_lvl_id = "lvl:house-0"
        levels.append(
            Level(
                id=default_lvl_id,
                building_id="bld:house",
                name="1st Floor",
                ordinal=0,
                elevation_m=0.0,
                ceiling_height_m=2.4,
                path_prefix=["House", "1st"],
            )
        )
    else:
        # Ground level = level closest to elevation 0 (or lowest non-negative)
        ground_idx = min(range(len(raw_levels)), key=lambda i: abs(raw_levels[i][2]))
        for idx, (orig_id, lname, elev_m, height_m) in enumerate(raw_levels):
            ordinal = idx - ground_idx
            mapped_id = f"lvl:house-{idx}"
            level_id_map[orig_id] = mapped_id
            levels.append(
                Level(
                    id=mapped_id,
                    building_id="bld:house",
                    name=lname,
                    ordinal=ordinal,
                    elevation_m=_round_cm(elev_m),
                    ceiling_height_m=_round_cm(height_m),
                    path_prefix=["House", _floor_suffix(ordinal)],
                )
            )
    default_level_id = levels[0].id

    # Collect raw coordinates (in meters) to normalize origin to (0, 0)
    raw_walls: list[dict[str, Any]] = []
    raw_rooms: list[dict[str, Any]] = []
    raw_openings: list[dict[str, Any]] = []
    raw_furniture: list[dict[str, Any]] = []
    all_xs: list[float] = []
    all_ys: list[float] = []

    for el in root.findall("wall"):
        try:
            x1 = float(el.attrib["xStart"]) * 0.01
            y1 = float(el.attrib["yStart"]) * 0.01
            x2 = float(el.attrib["xEnd"]) * 0.01
            y2 = float(el.attrib["yEnd"]) * 0.01
        except (KeyError, ValueError):
            continue
        if math.hypot(x2 - x1, y2 - y1) < 0.01:
            continue
        thick = max(0.01, min(2.0, float(el.attrib.get("thickness", "14") or 14) * 0.01))
        lvl_id = level_id_map.get(el.attrib.get("level", ""), default_level_id)
        all_xs.extend([x1, x2])
        all_ys.extend([y1, y2])
        raw_walls.append({"lvl": lvl_id, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "thick": thick})

    for el in root.findall("room"):
        pts: list[Point2D] = []
        for p in el.findall("point"):
            try:
                px = float(p.attrib["x"]) * 0.01
                py = float(p.attrib["y"]) * 0.01
                pts.append((px, py))
            except (KeyError, ValueError):
                continue
        if len(pts) >= 3 and _polygon_area(pts) > 1e-4:
            lvl_id = level_id_map.get(el.attrib.get("level", ""), default_level_id)
            rname = (el.attrib.get("name") or f"Room {len(raw_rooms) + 1}").strip()
            for px, py in pts:
                all_xs.append(px)
                all_ys.append(py)
            raw_rooms.append({"lvl": lvl_id, "name": rname, "pts": pts})

    for el in root.findall("doorOrWindow"):
        try:
            cx = float(el.attrib["x"]) * 0.01
            cy = float(el.attrib["y"]) * 0.01
            w = max(0.01, float(el.attrib.get("width", "90") or 90) * 0.01)
        except (KeyError, ValueError):
            continue
        lvl_id = level_id_map.get(el.attrib.get("level", ""), default_level_id)
        oname = (el.attrib.get("name") or "").lower()
        kind = "window" if ("window" in oname or "vindu" in oname) else "door"
        raw_openings.append({"lvl": lvl_id, "cx": cx, "cy": cy, "w": w, "kind": kind})

    for el in root.findall("pieceOfFurniture"):
        if el.attrib.get("visible", "true").lower() == "false":
            continue
        try:
            cx = float(el.attrib["x"]) * 0.01
            cy = float(el.attrib["y"]) * 0.01
            w = max(0.01, min(50.0, float(el.attrib.get("width", "80") or 80) * 0.01))
            d = max(0.01, min(50.0, float(el.attrib.get("depth", "60") or 60) * 0.01))
            angle_rad = float(el.attrib.get("angle", "0") or 0)
        except (KeyError, ValueError):
            continue
        lvl_id = level_id_map.get(el.attrib.get("level", ""), default_level_id)
        fname = (el.attrib.get("name") or "Item").strip()
        all_xs.extend([cx - w / 2, cx + w / 2])
        all_ys.extend([cy - d / 2, cy + d / 2])
        raw_furniture.append({
            "lvl": lvl_id,
            "name": fname,
            "cx": cx,
            "cy": cy,
            "w": w,
            "d": d,
            "rot": round(math.degrees(angle_rad) % 360, 1),
        })

    if not all_xs or not all_ys:
        raise ValueError("No walls, rooms, or furniture found in Sweet Home 3D file")

    min_x, max_x = min(all_xs), max(all_xs)
    min_y, max_y = min(all_ys), max(all_ys)

    walls: list[Wall] = []
    for idx, rw in enumerate(raw_walls):
        a = (_round_cm(rw["x1"] - min_x), _round_cm(rw["y1"] - min_y))
        b = (_round_cm(rw["x2"] - min_x), _round_cm(rw["y2"] - min_y))
        if math.hypot(b[0] - a[0], b[1] - a[1]) < 0.01:
            continue
        walls.append(
            Wall(
                id=f"w-sh3d-{idx + 1}",
                level_id=rw["lvl"],
                a=a,
                b=b,
                thickness_m=_round_cm(rw["thick"]),
                kind="exterior" if rw["thick"] >= 0.18 else "interior",
                openings=[],
            )
        )

    # Project doors/windows onto nearest wall on the same level
    unmatched_openings = 0
    for idx, ro in enumerate(raw_openings):
        ox = ro["cx"] - min_x
        oy = ro["cy"] - min_y
        best_wall: Wall | None = None
        best_dist = 0.6
        best_offset = 0.0
        best_len = 0.0
        for wl in walls:
            if wl.level_id != ro["lvl"]:
                continue
            off, dist, wlen = _project_point_on_segment(ox, oy, wl.a, wl.b)
            if dist < best_dist and wlen >= 0.05:
                best_dist = dist
                best_wall = wl
                best_offset = off
                best_len = wlen
        if best_wall is None:
            unmatched_openings += 1
            continue
        ow = _round_cm(min(ro["w"], best_len - 0.02))
        if ow < 0.01:
            continue
        start = _round_cm(max(0.0, min(best_len - ow, best_offset - ow / 2)))
        best_wall.openings.append(
            Opening(
                id=f"op-sh3d-{idx + 1}",
                kind=ro["kind"],
                offset_m=start,
                width_m=ow,
                swing="in-left" if ro["kind"] == "door" else "none",
            )
        )
    if unmatched_openings:
        warnings.append(f"Skipped {unmatched_openings} door/window item(s) not close to any wall.")

    zones: list[Zone] = []
    used_slugs_by_lvl: dict[str, set[str]] = {}
    for idx, rr in enumerate(raw_rooms):
        pts = [(_round_cm(x - min_x), _round_cm(y - min_y)) for x, y in rr["pts"]]
        if _polygon_area(pts) <= 1e-4:
            continue
        used = used_slugs_by_lvl.setdefault(rr["lvl"], set())
        slug = _unique_slug(rr["name"], used)
        zones.append(
            Zone(
                id=f"z-sh3d-{idx + 1}",
                level_id=rr["lvl"],
                parent_id=None,
                slug=slug,
                name=rr["name"][:160],
                kind=_guess_zone_kind(rr["name"]),  # type: ignore[arg-type]
                polygon=pts,
            )
        )

    fixtures: list[Fixture] = []
    for idx, rf in enumerate(raw_furniture):
        fixtures.append(
            Fixture(
                id=f"f-sh3d-{idx + 1}",
                level_id=rf["lvl"],
                kind=_guess_fixture_kind(rf["name"]),  # type: ignore[arg-type]
                label=rf["name"][:40],
                x_m=_round_cm(rf["cx"] - min_x - rf["w"] / 2),
                y_m=_round_cm(rf["cy"] - min_y - rf["d"] / 2),
                width_m=_round_cm(rf["w"]),
                height_m=_round_cm(rf["d"]),
                rotation_deg=rf["rot"],
            )
        )

    return _build_single_building_plan(
        plan_name=plan_name,
        levels=levels,
        walls=walls,
        zones=zones,
        fixtures=fixtures,
        width_m=max_x - min_x,
        height_m=max_y - min_y,
        warnings=warnings,
    )


def import_dxf(text: str, *, unit: str = "m", name: str | None = None) -> ImportResult:
    """Import an ASCII 2D DXF file (LINE, LWPOLYLINE, POLYLINE) into siteplan.v1."""
    scale = UNIT_TO_METERS.get(unit.lower(), 1.0)
    lines = [ln.strip() for ln in text.splitlines()]
    pairs: list[tuple[int, str]] = []
    i = 0
    while i + 1 < len(lines):
        try:
            code = int(lines[i])
        except ValueError:
            i += 1
            continue
        pairs.append((code, lines[i + 1]))
        i += 2

    in_entities = False
    raw_segments: list[tuple[Point2D, Point2D]] = []
    raw_polys: list[tuple[list[Point2D], bool]] = []

    idx = 0
    n = len(pairs)
    while idx < n:
        code, val = pairs[idx]
        if code == 0 and val == "SECTION":
            if idx + 1 < n and pairs[idx + 1] == (2, "ENTITIES"):
                in_entities = True
                idx += 2
                continue
        elif code == 0 and val == "ENDSEC":
            in_entities = False
            idx += 1
            continue

        if not in_entities or code != 0:
            idx += 1
            continue

        etype = val.upper()
        if etype == "LINE":
            x1 = y1 = x2 = y2 = None
            idx += 1
            while idx < n and pairs[idx][0] != 0:
                c, v = pairs[idx]
                try:
                    if c == 10:
                        x1 = float(v) * scale
                    elif c == 20:
                        y1 = -float(v) * scale
                    elif c == 11:
                        x2 = float(v) * scale
                    elif c == 21:
                        y2 = -float(v) * scale
                except ValueError:
                    pass
                idx += 1
            if x1 is not None and y1 is not None and x2 is not None and y2 is not None:
                if math.hypot(x2 - x1, y2 - y1) >= 0.01:
                    raw_segments.append(((x1, y1), (x2, y2)))
            continue

        if etype == "LWPOLYLINE":
            pts: list[Point2D] = []
            closed = False
            cur_x: float | None = None
            idx += 1
            while idx < n and pairs[idx][0] != 0:
                c, v = pairs[idx]
                try:
                    if c == 70:
                        closed = bool(int(float(v)) & 1)
                    elif c == 10:
                        cur_x = float(v) * scale
                    elif c == 20 and cur_x is not None:
                        pts.append((cur_x, -float(v) * scale))
                        cur_x = None
                except ValueError:
                    pass
                idx += 1
            if len(pts) >= 2:
                raw_polys.append((pts, closed))
            continue

        if etype == "POLYLINE":
            pts = []
            closed = False
            idx += 1
            while idx < n and pairs[idx][0] != 0:
                c, v = pairs[idx]
                if c == 70:
                    try:
                        closed = bool(int(float(v)) & 1)
                    except ValueError:
                        pass
                idx += 1
            while idx < n and pairs[idx] != (0, "SEQEND"):
                if pairs[idx] == (0, "VERTEX"):
                    vx = vy = None
                    idx += 1
                    while idx < n and pairs[idx][0] != 0:
                        c, v = pairs[idx]
                        try:
                            if c == 10:
                                vx = float(v) * scale
                            elif c == 20:
                                vy = -float(v) * scale
                        except ValueError:
                            pass
                        idx += 1
                    if vx is not None and vy is not None:
                        pts.append((vx, vy))
                else:
                    idx += 1
            if len(pts) >= 2:
                raw_polys.append((pts, closed))
            continue

        idx += 1

    all_xs: list[float] = []
    all_ys: list[float] = []
    for a, b in raw_segments:
        all_xs.extend([a[0], b[0]])
        all_ys.extend([a[1], b[1]])
    for pts, _ in raw_polys:
        for px, py in pts:
            all_xs.append(px)
            all_ys.append(py)

    if not all_xs or not all_ys:
        raise ValueError("No supported 2D entities (LINE, LWPOLYLINE, POLYLINE) found in DXF file")

    min_x, max_x = min(all_xs), max(all_xs)
    min_y, max_y = min(all_ys), max(all_ys)

    lvl = Level(
        id="lvl:house-0",
        building_id="bld:house",
        name="1st Floor",
        ordinal=0,
        elevation_m=0.0,
        ceiling_height_m=2.4,
        path_prefix=["House", "1st"],
    )
    walls: list[Wall] = []
    zones: list[Zone] = []
    used_slugs: set[str] = set()

    for a, b in raw_segments:
        pa = (_round_cm(a[0] - min_x), _round_cm(a[1] - min_y))
        pb = (_round_cm(b[0] - min_x), _round_cm(b[1] - min_y))
        if math.hypot(pb[0] - pa[0], pb[1] - pa[1]) >= 0.01:
            walls.append(
                Wall(
                    id=f"w-dxf-{len(walls) + 1}",
                    level_id=lvl.id,
                    a=pa,
                    b=pb,
                    thickness_m=0.14,
                    kind="interior",
                    openings=[],
                )
            )

    for pts, closed in raw_polys:
        norm = [(_round_cm(x - min_x), _round_cm(y - min_y)) for x, y in pts]
        if closed and len(norm) >= 3 and _polygon_area(norm) > 1e-4:
            slug = _unique_slug(f"zone_{len(zones) + 1}", used_slugs)
            zones.append(
                Zone(
                    id=f"z-dxf-{len(zones) + 1}",
                    level_id=lvl.id,
                    parent_id=None,
                    slug=slug,
                    name=f"Zone {len(zones) + 1}",
                    kind="custom",
                    polygon=norm,
                )
            )
            edge_count = len(norm)
        else:
            edge_count = len(norm) - 1
        for k in range(edge_count):
            pa = norm[k]
            pb = norm[(k + 1) % len(norm)]
            if math.hypot(pb[0] - pa[0], pb[1] - pa[1]) >= 0.01:
                walls.append(
                    Wall(
                        id=f"w-dxf-{len(walls) + 1}",
                        level_id=lvl.id,
                        a=pa,
                        b=pb,
                        thickness_m=0.14,
                        kind="interior",
                        openings=[],
                    )
                )

    return _build_single_building_plan(
        plan_name=(name or "Imported DXF").strip(),
        levels=[lvl],
        walls=walls,
        zones=zones,
        fixtures=[],
        width_m=max_x - min_x,
        height_m=max_y - min_y,
        warnings=[],
    )


def _parse_svg_points(raw: str, scale: float) -> list[Point2D]:
    nums = [float(m) for m in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", raw)]
    return [(nums[i] * scale, nums[i + 1] * scale) for i in range(0, len(nums) - 1, 2)]


def _svg_transform(raw: str):
    """Return the affine transform in SVG list order using a homogeneous matrix."""
    def compose(left, right):
        a,b,c,d,e,f = left
        x,y,u,v,w,z = right
        return (a*x+c*y, b*x+d*y, a*u+c*v, b*u+d*v, a*w+c*z+e, b*w+d*z+f)

    matrix = (1,0,0,1,0,0)
    while raw.strip(" ,\n\t\r"):
        match = re.match(r"[\s,]*([A-Za-z]+)\s*[(]([^()]*)[)]", raw)
        if not match:
            raise ValueError("Invalid SVG transform")
        op, args = match.groups()
        vals = [float(n) for n in re.split(r"[\s,]+", args.strip())]
        raw = raw[match.end():]
        if op == "matrix" and len(vals) == 6:
            step = tuple(vals)
        elif op == "scale" and len(vals) in (1,2):
            step = (vals[0],0,0,vals[-1],0,0)
        elif op == "translate" and len(vals) in (1,2):
            step = (1,0,0,1,vals[0],vals[1] if len(vals)==2 else 0)
        elif op == "rotate" and len(vals) in (1,3):
            angle = math.radians(vals[0])
            c, t = math.cos(angle), math.sin(angle)
            x, y = vals[1:] if len(vals)==3 else (0,0)
            step = (c,t,-t,c,x-c*x+t*y,y-t*x-c*y)
        elif op in ("skewX","skewY") and len(vals)==1:
            k = math.tan(math.radians(vals[0]))
            step = (1,0,k,1,0,0) if op=="skewX" else (1,k,0,1,0,0)
        else:
            raise ValueError(f"Unsupported SVG transform {op}")
        matrix = compose(matrix, step)
    return matrix


def _svg_elements(root, warnings):
    prefix = ""
    if root.get("viewBox"):
        x,y,w,h = map(float, re.split(r"[\s,]+", root.get("viewBox").strip()))
        if min(w,h) <= 0:
            raise ValueError("Invalid viewBox")
        try:
            sx = float(root.get("width",str(w)).removesuffix("px")) / w
            sy = float(root.get("height",str(h)).removesuffix("px")) / h
        except ValueError:
            warnings.append("Non-pixel viewport dimensions ignored. Check the scale.")
            sx = sy = 1
        aspect = root.get("preserveAspectRatio","xMidYMid meet")
        if aspect != "none":
            sx = sy = max(sx,sy) if "slice" in aspect else min(sx,sy)
        prefix = f"scale({sx} {sy}) translate({-x} {-y})"
    stack = [(root,prefix,0)]
    skipped = set()
    while stack:
        el, parent, depth = stack.pop()
        if depth > 64:
            raise ValueError("SVG nesting exceeds 64 levels")
        tag = el.tag.split("}")[-1].lower()
        if tag in {"defs","clippath","symbol","mask","metadata","pattern","marker","title","desc","style"}:
            continue
        transform = parent + " " + el.get("transform","")
        if tag in {"svg","g","a"}:
            stack.extend((child,transform,depth+1) for child in reversed(el))
        elif tag in {"line","polygon","polyline","rect"}:
            yield el, _svg_transform(transform)
        else:
            skipped.add(tag)
    if skipped:
        warnings.append("Skipped unsupported elements " + ", ".join(sorted(skipped)))


def import_svg(text: str, *, px_per_meter: float = 100.0, name: str | None = None) -> ImportResult:
    """Import basic 2D vector geometry (<line>, <rect>, <polygon>, <polyline>) from an SVG file."""
    if not math.isfinite(px_per_meter) or px_per_meter <= 0:
        raise ValueError("px_per_meter must be a positive number")
    scale = 1.0 / px_per_meter
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid SVG XML: {exc}") from exc

    raw_segments: list[tuple[Point2D, Point2D, float]] = []
    raw_zones: list[tuple[str, list[Point2D]]] = []

    warnings = []
    for el, (aa,bb,cc,dd,ee,ff) in _svg_elements(root, warnings):
        def project(point):
            x, y = point
            return (aa*x+cc*y+ee*scale, bb*x+dd*y+ff*scale)

        def segment(a,b,thickness):
            raw_segments.append((project(a),project(b),thickness))

        tag = el.tag.split("}")[-1].lower()
        if tag == "line":
            try:
                x1 = float(el.attrib.get("x1", "0")) * scale
                y1 = float(el.attrib.get("y1", "0")) * scale
                x2 = float(el.attrib.get("x2", "0")) * scale
                y2 = float(el.attrib.get("y2", "0")) * scale
            except ValueError:
                warnings.append(f"Skipped {tag} with non-numeric dimensions")
                continue
            if math.hypot(x2 - x1, y2 - y1) >= 0.01:
                segment((x1,y1),(x2,y2),0.14)
        elif tag == "polyline":
            pts = _parse_svg_points(el.attrib.get("points", ""), scale)
            for k in range(len(pts) - 1):
                if math.hypot(pts[k + 1][0] - pts[k][0], pts[k + 1][1] - pts[k][1]) >= 0.01:
                    segment(pts[k],pts[k+1],0.14)
        elif tag == "polygon":
            pts = _parse_svg_points(el.attrib.get("points", ""), scale)
            if len(pts) >= 3 and _polygon_area(pts) > 1e-4:
                raw_zones.append((el.attrib.get("id") or f"Zone {len(raw_zones) + 1}", list(map(project, pts))))
        elif tag == "rect":
            try:
                x = float(el.attrib.get("x", "0")) * scale
                y = float(el.attrib.get("y", "0")) * scale
                w = float(el.attrib.get("width", "0")) * scale
                h = float(el.attrib.get("height", "0")) * scale
            except ValueError:
                warnings.append(f"Skipped {tag} with non-numeric dimensions")
                continue
            if w <= 0.01 or h <= 0.01:
                continue
            # Thin elongated rects are commonly drawn as walls in SVG floor plans
            if min(w, h) <= 0.35 and max(w, h) >= min(w, h) * 3:
                if w >= h:
                    segment((x,y+h/2),(x+w,y+h/2),max(0.01,min(1.0,h*math.hypot(cc,dd))))
                else:
                    segment((x+w/2,y),(x+w/2,y+h),max(0.01,min(1.0,w*math.hypot(aa,bb))))
            else:
                pts = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
                raw_zones.append((el.attrib.get("id") or f"Zone {len(raw_zones) + 1}", list(map(project, pts))))

    all_xs: list[float] = []
    all_ys: list[float] = []
    for a, b, _ in raw_segments:
        all_xs.extend([a[0], b[0]])
        all_ys.extend([a[1], b[1]])
    for _, pts in raw_zones:
        for px, py in pts:
            all_xs.append(px)
            all_ys.append(py)

    if not all_xs or not all_ys:
        raise ValueError("No supported vector shapes (<line>, <rect>, <polygon>, <polyline>) found in SVG")

    min_x, max_x = min(all_xs), max(all_xs)
    min_y, max_y = min(all_ys), max(all_ys)

    lvl = Level(
        id="lvl:house-0",
        building_id="bld:house",
        name="1st Floor",
        ordinal=0,
        elevation_m=0.0,
        ceiling_height_m=2.4,
        path_prefix=["House", "1st"],
    )
    walls: list[Wall] = []
    for a, b, thick in raw_segments:
        pa = (_round_cm(a[0] - min_x), _round_cm(a[1] - min_y))
        pb = (_round_cm(b[0] - min_x), _round_cm(b[1] - min_y))
        if math.hypot(pb[0] - pa[0], pb[1] - pa[1]) >= 0.01:
            walls.append(
                Wall(
                    id=f"w-svg-{len(walls) + 1}",
                    level_id=lvl.id,
                    a=pa,
                    b=pb,
                    thickness_m=_round_cm(thick),
                    kind="exterior" if thick >= 0.18 else "interior",
                    openings=[],
                )
            )

    zones: list[Zone] = []
    used_slugs: set[str] = set()
    for zname, pts in raw_zones:
        norm = [(_round_cm(x - min_x), _round_cm(y - min_y)) for x, y in pts]
        if _polygon_area(norm) <= 1e-4:
            continue
        slug = _unique_slug(zname, used_slugs)
        zones.append(
            Zone(
                id=f"z-svg-{len(zones) + 1}",
                level_id=lvl.id,
                parent_id=None,
                slug=slug,
                name=zname[:160],
                kind=_guess_zone_kind(zname),  # type: ignore[arg-type]
                polygon=norm,
            )
        )

    return _build_single_building_plan(
        plan_name=(name or "Imported SVG").strip(),
        levels=[lvl],
        walls=walls,
        zones=zones,
        fixtures=[],
        width_m=max_x - min_x,
        height_m=max_y - min_y,
        warnings=warnings,
    )


def import_plan_bytes(
    data: bytes,
    *,
    filename: str,
    unit: str = "m",
    px_per_meter: float = 100.0,
    name: str | None = None,
) -> ImportResult:
    if len(data) > MAX_IMPORT_BYTES:
        raise ValueError("Import file exceeds 20 MB limit")
    if not data:
        raise ValueError("Uploaded file is empty")

    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext in {"sh3d", "xml"}:
        return import_sh3d(data, name=name)
    if ext == "dxf":
        return import_dxf(data.decode("utf-8", errors="replace"), unit=unit, name=name)
    if ext == "svg":
        return import_svg(data.decode("utf-8", errors="replace"), px_per_meter=px_per_meter, name=name)
    raise ValueError(f"Unsupported import format '.{ext}'. Supported formats: .sh3d, .xml (Home.xml), .dxf, .svg, .json")
