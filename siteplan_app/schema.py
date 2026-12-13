from __future__ import annotations

import math
import re
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat

Point2D = tuple[FiniteFloat, FiniteFloat]
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
PLAN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def validate_plan_id(plan_id: str) -> str:
    if not PLAN_ID_RE.match(plan_id):
        raise ValueError("Plan ID must be 1-64 lowercase letters, digits, '-' or '_' starting with a letter or digit")
    return plan_id


def validate_segment(segment: str) -> str:
    if (
        not segment
        or segment.strip() != segment
        or len(segment.encode("utf-8")) > 128
        or "." in segment
        or segment in {"*", "**"}
        or CONTROL_RE.search(segment)
    ):
        raise ValueError(f"Invalid location segment {segment!r}")
    return segment


def validate_segments(segments: list[str], *, allow_empty: bool = False) -> list[str]:
    if not allow_empty and not segments:
        raise ValueError("Location path must have at least one segment")
    if len(segments) > 32:
        raise ValueError("Location path supports at most 32 segments")
    return [validate_segment(seg) for seg in segments]


def _polygon_area(points: list[Point2D]) -> float:
    area = 0.0
    n = len(points)
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return abs(area) * 0.5


class SiteBounds(BaseModel):
    width_m: float = Field(gt=0, le=5000)
    height_m: float = Field(gt=0, le=5000)
    north_deg: float = Field(default=0.0, ge=-360, le=360)
    grid_m: float = Field(default=0.5, gt=0, le=50)


class Building(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=160)
    origin_m: Point2D = (0.0, 0.0)
    rotation_deg: float = Field(default=0.0, ge=-360, le=360)
    footprint: list[Point2D] = Field(min_length=3, max_length=256)


class Level(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    building_id: str | None = Field(default=None, max_length=120)
    name: str = Field(min_length=1, max_length=160)
    ordinal: int = Field(default=0, ge=-20, le=100)
    elevation_m: float = Field(default=0.0, ge=-100, le=500)
    ceiling_height_m: float | None = Field(default=2.4, gt=0, le=50)
    path_prefix: list[str] = Field(default_factory=list, max_length=16)
    footprint: list[Point2D] | None = Field(default=None, min_length=3, max_length=256)


class Opening(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    kind: Literal["door", "window", "passage"]
    offset_m: float = Field(ge=0)
    width_m: float = Field(gt=0, le=50)
    swing: Literal["in-left", "in-right", "out-left", "out-right", "sliding", "none"] = "in-left"


class Wall(BaseModel):
    material: str | None = Field(default=None, max_length=64)
    id: str = Field(min_length=1, max_length=120)
    level_id: str = Field(min_length=1, max_length=120)
    a: Point2D
    b: Point2D
    thickness_m: float = Field(default=0.14, ge=0.01, le=2.0)
    kind: Literal["exterior", "interior", "fence", "retaining"] = "interior"
    openings: list[Opening] = Field(default_factory=list, max_length=64)


class Zone(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    level_id: str = Field(min_length=1, max_length=120)
    parent_id: str | None = Field(default=None, max_length=120)
    slug: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=160)
    kind: Literal[
        "living", "bedroom", "kitchen", "bath", "utility", "office",
        "garage", "hallway", "storage", "furniture", "rack",
        "lawn", "garden", "patio", "driveway", "deck", "outdoor", "custom",
    ] = "custom"
    color: str | None = Field(default=None, max_length=32)
    polygon: list[Point2D] = Field(min_length=3, max_length=256)


class Fixture(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    level_id: str = Field(min_length=1, max_length=120)
    kind: Literal[
        "stairs", "fireplace", "pillar",
        "sofa", "armchair", "tv", "table", "bed", "wardrobe",
        "counter", "stove", "sink", "fridge", "dishwasher", "washer",
        "toilet", "shower", "bathtub", "vanity",
        "desk", "shelf", "cabinet",
        "rack", "panel", "heater", "charger",
        "car", "tree", "grill", "pool",
    ]
    label: str = Field(default="", max_length=120)
    x_m: FiniteFloat
    y_m: FiniteFloat
    width_m: float = Field(gt=0, le=100)
    height_m: float = Field(gt=0, le=100)
    rotation_deg: float = Field(default=0.0, ge=-360, le=360)
    connects_level_id: str | None = Field(default=None, max_length=120)


class SitePlan(BaseModel):
    format: Literal["siteplan"] = "siteplan"
    version: Literal[1] = 1
    unit: Literal["m"] = "m"
    name: str = Field(default="Property Floor Plan", min_length=1, max_length=160)
    site: SiteBounds
    buildings: list[Building] = Field(default_factory=list, max_length=100)
    levels: list[Level] = Field(default_factory=list, max_length=200)
    walls: list[Wall] = Field(default_factory=list, max_length=5000)
    zones: list[Zone] = Field(default_factory=list, max_length=2000)
    fixtures: list[Fixture] = Field(default_factory=list, max_length=2000)


class PlanSummary(BaseModel):
    id: str
    name: str
    is_default: bool
    revision: int
    etag: str
    updated_at: str
    updated_by: str


class PlanEnvelope(PlanSummary):
    plan: SitePlan


class RevisionSummary(BaseModel):
    revision: int
    updated_at: str
    updated_by: str


def check_polygon(points: list[Point2D], label: str):
    def cross(a, b, c):
        return (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0])

    edges = list(zip(points, points[1:] + points[:1]))
    for i, (a,b) in enumerate(edges):
        for c,d in edges[i+2:]:
            if cross(a,b,c)*cross(a,b,d) < 0 and cross(c,d,a)*cross(c,d,b) < 0:
                raise ValueError(f"{label} intersects itself")


def validate_plan(plan: SitePlan) -> SitePlan:
    buildings: dict[str, Building] = {}
    for bld in plan.buildings:
        if bld.id in buildings:
            raise ValueError(f"Duplicate building ID {bld.id}")
        if _polygon_area(bld.footprint) <= 1e-6:
            raise ValueError(f"Building {bld.name} footprint must have non-zero area")
        check_polygon(bld.footprint, bld.name)
        buildings[bld.id] = bld

    levels: dict[str, Level] = {}
    for lvl in plan.levels:
        if lvl.id in levels:
            raise ValueError(f"Duplicate level ID {lvl.id}")
        if lvl.building_id is not None and lvl.building_id not in buildings:
            raise ValueError(f"Level {lvl.id} references unknown building {lvl.building_id}")
        if lvl.footprint is not None and _polygon_area(lvl.footprint) <= 1e-6:
            raise ValueError(f"Level {lvl.name} footprint must have non-zero area")
        if lvl.footprint:
            check_polygon(lvl.footprint, lvl.name)
        if any(other.building_id == lvl.building_id and
               (lvl.building_id is None or other.ordinal == lvl.ordinal) for other in levels.values()):
            raise ValueError("Only one outdoor level and one level per building floor are supported")
        validate_segments(lvl.path_prefix, allow_empty=True)
        levels[lvl.id] = lvl

    wall_ids: set[str] = set()
    for wall in plan.walls:
        if wall.id in wall_ids:
            raise ValueError(f"Duplicate wall ID {wall.id}")
        wall_ids.add(wall.id)
        if wall.level_id not in levels:
            raise ValueError(f"Wall {wall.id} references unknown level {wall.level_id}")
        length = math.hypot(wall.b[0] - wall.a[0], wall.b[1] - wall.a[1])
        if length <= 1e-4:
            raise ValueError(f"Wall {wall.id} must have non-zero length")
        opening_ids: set[str] = set()
        end = 0.0
        for op in sorted(wall.openings, key=lambda item: item.offset_m):
            if op.offset_m < end - 0.001:
                raise ValueError(f"Overlapping openings on wall {wall.id}")
            end = op.offset_m + op.width_m
            if op.id in opening_ids:
                raise ValueError(f"Duplicate opening ID {op.id} on wall {wall.id}")
            opening_ids.add(op.id)
            if op.offset_m + op.width_m > length + 1e-3:
                raise ValueError(f"Opening {op.id} extends past end of wall {wall.id}")

    zones_by_id: dict[str, Zone] = {}
    for zone in plan.zones:
        if zone.id in zones_by_id:
            raise ValueError(f"Duplicate zone ID {zone.id}")
        if zone.level_id not in levels:
            raise ValueError(f"Zone {zone.id} references unknown level {zone.level_id}")
        validate_segment(zone.slug)
        if _polygon_area(zone.polygon) <= 1e-6:
            raise ValueError(f"Zone {zone.name} polygon must have non-zero area")
        check_polygon(zone.polygon, zone.name)
        if zone.color and not re.fullmatch(r"#[0-9a-fA-F]{3,4}|#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?|[a-zA-Z]+|rgba?[(][0-9., %]+[)]", zone.color):
            raise ValueError(f"Invalid color for {zone.name}")
        zones_by_id[zone.id] = zone

    resolved_paths: dict[str, str] = {}
    for zone in plan.zones:
        seen: set[str] = set()
        chain: list[str] = []
        cursor: Zone | None = zone
        while cursor is not None:
            if cursor.id in seen:
                raise ValueError(f"Cyclic parent chain involving zone {cursor.id}")
            seen.add(cursor.id)
            chain.append(cursor.slug)
            if cursor.parent_id is not None:
                parent = zones_by_id.get(cursor.parent_id)
                if parent is None:
                    raise ValueError(f"Zone {cursor.id} references unknown parent {cursor.parent_id}")
                if parent.level_id != cursor.level_id:
                    raise ValueError(f"Zone {cursor.id} parent must belong to the same level")
                cursor = parent
            else:
                cursor = None
        chain.reverse()
        segments = [*levels[zone.level_id].path_prefix, *chain]
        validate_segments(segments)
        dotted = ".".join(segments)
        if dotted in resolved_paths:
            raise ValueError(f"Duplicate location path {dotted!r} (zones {resolved_paths[dotted]} and {zone.id})")
        resolved_paths[dotted] = zone.id

    fixture_ids: set[str] = set()
    for fix in plan.fixtures:
        if fix.id in fixture_ids:
            raise ValueError(f"Duplicate fixture ID {fix.id}")
        fixture_ids.add(fix.id)
        if fix.level_id not in levels:
            raise ValueError(f"Fixture {fix.id} references unknown level {fix.level_id}")
        if fix.connects_level_id is not None and fix.connects_level_id not in levels:
            raise ValueError(f"Fixture {fix.id} connects to unknown level {fix.connects_level_id}")

    return plan
