"""Parse, validate, diff, and extract adjacency from an irk-house-map v1.

Pure Python, standard library only, no Home Assistant imports: this module
is the HA-runtime port of the subset of ``docs/map-format/SPEC.md`` /
``schema.json`` / ``validate_map.py`` needed for room triangulation tonight
(metadata, coordinate system, floors, rooms, transitions, proxies,
calibration spots; walls/openings are field-checked and preserved but not
modelled). It is self-contained on purpose -- no ``jsonschema`` dependency
inside HA.

Semantics that matter (SPEC sections 6, 9, 10; research-ha-surface D7):

* ``placeholder: true`` means invented/unverified. A transition is
  *confirmed* exactly when ``placeholder`` is false; there is no separate
  ``confirmed`` field in the format.
* Transitions are explicit and authoritative. The absence of a transition
  between two rooms means adjacency is **unknown** (``None``), never
  "confirmed not adjacent" and never a guessed edge.
* Unknown non-``x-`` fields are errors (typo-catching). ``x-`` extension
  fields are ignored semantically and preserved verbatim on export, at
  every nesting level, because the parsed map keeps the raw document.
* Unknown enum values are errors in a 1.0 file and warnings (treated as
  unknown) in a later 1.x file, per SPEC section 10 forward compatibility.
  Unknown major versions are rejected.
"""

from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from itertools import combinations
from typing import Any, Iterable, Mapping, Optional, Sequence

__all__ = [
    "FORMAT_NAME",
    "HouseMap",
    "HouseMapError",
    "Floor",
    "Room",
    "Transition",
    "Proxy",
    "CalibrationSpot",
    "parse_house_map",
    "validate_house_map",
    "diff_house_maps",
    "build_placeholder_adjacency",
    "default_placeholder_adjacency",
]

FORMAT_NAME = "irk-house-map"

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_EPS = 1e-9
_BOUNDARY_TOL_M = 0.05

# Allowed core fields per object (schema.json). Anything else must use an
# x- prefix or it is rejected as a probable typo.
_TOP_FIELDS = {
    "format", "schema_version", "metadata", "coordinate_system",
    "floors", "rooms", "walls", "openings", "transitions", "proxies",
    "calibration_spots",
}
_METADATA_FIELDS = {
    "map_id", "name", "revision", "created_at", "updated_at", "source",
    "placeholder", "notes",
}
_SOURCE_FIELDS = {"app", "app_version", "device", "method"}
_COORD_FIELDS = {
    "units", "handedness", "axes", "origin", "frame_id",
    "north_offset_deg", "notes",
}
_AXES_FIELDS = {"x", "y", "z"}
_ORIGIN_FIELDS = {"description", "anchor_room_id", "placeholder"}
_FLOOR_FIELDS = {
    "id", "name", "level", "elevation_m", "ceiling_height_m",
    "ha_floor_id", "slab_attenuation_class",
    "slab_attenuation_db_estimate", "placeholder", "notes",
}
_ROOM_FIELDS = {
    "id", "name", "floor_id", "kind", "function", "ha_area_id",
    "ha_area_name_hint", "polygon", "ceiling_height_m", "label_position",
    "placeholder", "notes",
}
_POLYGON_FIELDS = {"exterior", "holes"}
_TRANSITION_FIELDS = {
    "id", "from_room_id", "to_room_id", "kind", "bidirectional",
    "opening_id", "traversal_cost", "distance_m", "typical_seconds",
    "waypoints", "placeholder", "notes",
}
_PROXY_FIELDS = {
    "id", "name", "aliases", "ha_scanner_id", "ha_device_id",
    "ha_area_id", "room_id", "floor_id", "position", "boundary",
    "boundary_room_ids", "orientation", "mount", "antenna",
    "placeholder", "notes",
}
_ORIENTATION_FIELDS = {"yaw_deg", "pitch_deg", "notes"}
_ANTENNA_FIELDS = {"type", "gain_dbi", "notes"}
_SPOT_FIELDS = {
    "id", "room_id", "floor_id", "position", "label", "kind",
    "dwell_seconds", "placeholder", "notes",
}
_WALL_FIELDS = {
    "id", "floor_id", "start", "end", "kind", "attenuation_class",
    "attenuation_db_estimate", "thickness_m", "z_bottom_m", "z_top_m",
    "side_a_room_id", "side_b_room_id", "material", "placeholder",
    "notes",
}
_OPENING_FIELDS = {
    "id", "floor_id", "kind", "start", "end", "connects_room_ids",
    "exterior", "wall_id", "sill_height_m", "header_height_m",
    "normally_closed", "attenuation_class", "placeholder", "notes",
}

_ATTENUATION_CLASSES = {
    "open", "glass", "light_partition", "drywall", "insulated_drywall",
    "masonry", "concrete", "metal", "wood_floor", "concrete_floor",
    "unknown",
}
_SOURCE_METHODS = {"scan", "manual", "import", "placeholder", "mixed"}
_ROOM_KINDS = {
    "enclosed", "open_area", "corridor", "stairwell", "closet", "garage",
    "exterior", "virtual",
}
_TRANSITION_KINDS = {
    "door", "open", "stair", "hatch", "elevator", "exterior", "virtual",
}
_PROXY_MOUNTS = {
    "ceiling", "wall", "shelf", "counter", "floor", "usb_host", "unknown",
}
_SPOT_KINDS = {"center", "corner", "occupied", "boundary", "doorway", "other"}
_WALL_KINDS = {"exterior", "interior", "partition", "virtual_boundary"}
_OPENING_KINDS = {
    "door", "open", "archway", "window", "gate", "hatch", "stair_opening",
}

_COLLECTIONS = (
    "floors", "rooms", "walls", "openings", "transitions", "proxies",
    "calibration_spots",
)


class HouseMapError(ValueError):
    """A house map failed validation. Carries every error found."""

    def __init__(self, errors: Sequence[str], warnings: Sequence[str] = ()):
        self.errors = list(errors)
        self.warnings = list(warnings)
        super().__init__(
            "invalid irk-house-map (%d error(s)): %s"
            % (len(self.errors), "; ".join(self.errors))
        )


# --------------------------------------------------------------------------
# Typed views. ``raw`` is the object's own dict (deep-copied from the input)
# so x- extensions and fields outside tonight's subset survive round-trip.
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Floor:
    id: str
    name: str
    level: int
    elevation_m: float
    ha_floor_id: Optional[str]
    placeholder: bool
    raw: Mapping[str, Any] = field(repr=False)


@dataclass(frozen=True)
class Room:
    id: str
    name: str
    floor_id: str
    ha_area_id: Optional[str]
    kind: str
    polygon_exterior: tuple  # tuple[tuple[float, float], ...], closed ring
    polygon_holes: tuple
    placeholder: bool
    raw: Mapping[str, Any] = field(repr=False)

    @property
    def floor(self) -> str:  # task-shorthand alias for floor_id
        return self.floor_id


@dataclass(frozen=True)
class Transition:
    id: str
    from_room_id: str
    to_room_id: str
    kind: str
    traversal_cost: float
    bidirectional: bool
    opening_id: Optional[str]
    placeholder: bool
    raw: Mapping[str, Any] = field(repr=False)

    @property
    def confirmed(self) -> bool:
        """Confirmed == measured/verified == not placeholder (SPEC s.9)."""
        return not self.placeholder

    @property
    def edge_type(self) -> str:
        return self.kind


@dataclass(frozen=True)
class Proxy:
    id: str
    name: str
    ha_scanner_id: Optional[str]
    room_id: Optional[str]
    floor_id: Optional[str]
    boundary: bool
    boundary_room_ids: tuple
    position: tuple  # (x, y, z), z absolute in the map frame
    placeholder: bool
    raw: Mapping[str, Any] = field(repr=False)


@dataclass(frozen=True)
class CalibrationSpot:
    id: str
    room_id: str
    floor_id: Optional[str]
    position: tuple
    label: str
    placeholder: bool
    raw: Mapping[str, Any] = field(repr=False)


# --------------------------------------------------------------------------
# Small validation helpers. Errors/warnings accumulate so a dry-run import
# can show every problem at once instead of failing on the first.
# --------------------------------------------------------------------------

class _Report:
    def __init__(self, minor_version: int = 0):
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.minor_version = minor_version

    def error(self, msg: str) -> None:
        self.errors.append(msg)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)

    def enum(self, value: Any, allowed: set, label: str) -> None:
        if value in allowed:
            return
        if self.minor_version > 0:
            self.warn(
                f"{label}: unknown value {value!r} in a 1.{self.minor_version} "
                f"file - treated as unknown (SPEC s.10)"
            )
        else:
            self.error(
                f"{label}: must be one of {sorted(allowed)}, got {value!r}"
            )


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) \
        and math.isfinite(v)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _check_object(obj: Any, allowed: set, required: set, label: str,
                  rep: _Report) -> bool:
    """Object shape + unknown-core-field (typo) check. x- always allowed."""
    if not isinstance(obj, dict):
        rep.error(f"{label}: must be an object, got {type(obj).__name__}")
        return False
    for key in obj:
        if key not in allowed and not key.startswith("x-"):
            rep.error(
                f"{label}: unknown field {key!r} (typo? extensions must "
                f"use an x- prefix, e.g. x-quest3-{key})"
            )
    for key in sorted(required):
        if key not in obj:
            rep.error(f"{label}: missing required field {key!r}")
    return True


def _check_id(value: Any, label: str, rep: _Report) -> bool:
    if not isinstance(value, str) or not _ID_RE.match(value) \
            or len(value) > 80:
        rep.error(
            f"{label}: id must be a slug matching ^[a-z0-9][a-z0-9_-]*$, "
            f"got {value!r}"
        )
        return False
    return True


def _check_nullable_string(obj: dict, key: str, label: str,
                           rep: _Report) -> None:
    if key in obj and obj[key] is not None and not isinstance(obj[key], str):
        rep.error(f"{label}.{key}: must be a string or null, got {obj[key]!r}")


def _check_bool(obj: dict, key: str, label: str, rep: _Report,
                required: bool = False) -> None:
    if key in obj:
        if not isinstance(obj[key], bool):
            rep.error(f"{label}.{key}: must be a boolean, got {obj[key]!r}")
    elif required:
        pass  # missing-required already reported by _check_object


def _check_point(value: Any, dims: int, label: str, rep: _Report) -> bool:
    if not isinstance(value, (list, tuple)) or len(value) != dims \
            or not all(_is_number(c) for c in value):
        rep.error(
            f"{label}: must be a {dims}-number point in meters, got {value!r}"
        )
        return False
    return True


def _index(items: list, kind: str, rep: _Report) -> dict:
    out: dict[str, dict] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        iid = it.get("id")
        if not isinstance(iid, str):
            continue
        if iid in out:
            rep.error(
                f"{kind} id {iid!r} is duplicated - ids must be unique "
                f"within {kind}s; rename one (ids are stable identity)"
            )
        else:
            out[iid] = it
    return out


# Geometry (adapted from validate_map.py; stdlib only).

def _signed_area(ring: Sequence) -> float:
    return 0.5 * sum(
        x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:])
    )


def _dist_point_segment(p, a, b) -> float:
    px, py = p
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    if dx == dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy)
                     / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _dist_to_ring(p, ring) -> float:
    return min(_dist_point_segment(p, a, b) for a, b in zip(ring, ring[1:]))


def _point_in_ring(p, ring) -> bool:
    x, y = p
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        if (y1 > y) != (y2 > y):
            if x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                inside = not inside
    return inside


def _strictly_inside(p, ring) -> bool:
    return _point_in_ring(p, ring) and _dist_to_ring(p, ring) > 1e-6


def _orient(a, b, c) -> int:
    v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    return 0 if abs(v) < _EPS else (1 if v > 0 else -1)


def _segments_properly_cross(a, b, c, d) -> bool:
    return (_orient(a, b, c) * _orient(a, b, d) < 0
            and _orient(c, d, a) * _orient(c, d, b) < 0)


def _ring_self_intersects(ring) -> bool:
    segs = list(zip(ring, ring[1:]))
    for i, (a, b) in enumerate(segs):
        for j, (c, d) in enumerate(segs):
            if j <= i + 1 or (i == 0 and j == len(segs) - 1):
                continue
            if _segments_properly_cross(a, b, c, d):
                return True
    return False


def _rooms_overlap(ring1, ring2) -> bool:
    """Cheap same-floor overlap probe: vertices/midpoints inside the other
    ring, or edges properly crossing. Shared edges/corners are fine."""
    def probes(ring):
        pts = [tuple(p) for p in ring[:-1]]
        pts += [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                for a, b in zip(ring, ring[1:])]
        return pts

    if any(_strictly_inside(p, ring2) for p in probes(ring1)):
        return True
    if any(_strictly_inside(p, ring1) for p in probes(ring2)):
        return True
    return any(
        _segments_properly_cross(a, b, c, d)
        for a, b in zip(ring1, ring1[1:])
        for c, d in zip(ring2, ring2[1:])
    )


def _check_ring(ring: Any, label: str, want_ccw: bool, rep: _Report) -> bool:
    if not isinstance(ring, list) or len(ring) < 4:
        rep.error(
            f"{label}: ring needs >= 4 points (triangle + closing point), "
            f"got {ring!r:.80}"
        )
        return False
    ok = True
    for i, pt in enumerate(ring):
        ok = _check_point(pt, 2, f"{label}[{i}]", rep) and ok
    if not ok:
        return False
    if list(ring[0]) != list(ring[-1]):
        rep.error(
            f"{label}: ring is not closed - first point {ring[0]} must be "
            f"repeated as the last point, got {ring[-1]}"
        )
        return False
    area = _signed_area(ring)
    if abs(area) < 1e-6:
        rep.error(f"{label}: ring has ~zero area - degenerate polygon")
        return False
    if (area > 0) != want_ccw:
        rep.warn(
            f"{label}: ring winding is {'CCW' if area > 0 else 'CW'}, spec "
            f"wants {'CCW' if want_ccw else 'CW'} viewed from above"
        )
    if _ring_self_intersects(ring):
        rep.error(f"{label}: ring self-intersects (bow-tie)")
        return False
    return True


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _validate(data: Any) -> _Report:
    rep = _Report()
    if not isinstance(data, dict):
        rep.error(f"$: house map must be a JSON object, got "
                  f"{type(data).__name__}")
        return rep

    _check_object(
        data, _TOP_FIELDS,
        {"format", "schema_version", "metadata", "coordinate_system",
         "floors", "rooms"},
        "$", rep,
    )
    if data.get("format") != FORMAT_NAME:
        rep.error(f"$.format: must be {FORMAT_NAME!r}, "
                  f"got {data.get('format')!r}")
    version = data.get("schema_version")
    match = _VERSION_RE.match(version) if isinstance(version, str) else None
    if not match:
        rep.error(f"$.schema_version: must be semver like '1.0.0', "
                  f"got {version!r}")
    elif int(match.group(1)) != 1:
        rep.error(
            f"$.schema_version: major version {match.group(1)} is not "
            f"supported by this reader (major 1 only); refusing to silently "
            f"reinterpret it"
        )
    else:
        rep.minor_version = int(match.group(2))

    # ---- metadata ----
    meta = data.get("metadata")
    if _check_object(meta, _METADATA_FIELDS,
                     {"map_id", "name", "revision", "created_at",
                      "updated_at", "source", "placeholder"},
                     "$.metadata", rep):
        for key in ("map_id", "name"):
            if key in meta and (not isinstance(meta[key], str)
                                or not meta[key]):
                rep.error(f"$.metadata.{key}: must be a non-empty string")
        if "revision" in meta and (not _is_int(meta["revision"])
                                   or meta["revision"] < 1):
            rep.error("$.metadata.revision: must be an integer >= 1, got "
                      f"{meta['revision']!r}")
        _check_bool(meta, "placeholder", "$.metadata", rep)
        for key in ("created_at", "updated_at"):
            if key in meta:
                try:
                    datetime.fromisoformat(
                        str(meta[key]).replace("Z", "+00:00"))
                except ValueError:
                    rep.error(f"$.metadata.{key}: {meta[key]!r} is not an "
                              f"ISO 8601 date-time")
        source = meta.get("source")
        if _check_object(source, _SOURCE_FIELDS, {"app", "method"},
                         "$.metadata.source", rep):
            if "method" in source:
                rep.enum(source["method"], _SOURCE_METHODS,
                         "$.metadata.source.method")
            _check_nullable_string(source, "app_version",
                                   "$.metadata.source", rep)
            _check_nullable_string(source, "device",
                                   "$.metadata.source", rep)

    # ---- coordinate system ----
    coord = data.get("coordinate_system")
    anchor_room_id = None
    if _check_object(coord, _COORD_FIELDS,
                     {"units", "handedness", "axes", "origin", "frame_id"},
                     "$.coordinate_system", rep):
        if coord.get("units") != "m":
            rep.error("$.coordinate_system.units: must be 'm' in v1, got "
                      f"{coord.get('units')!r}")
        if coord.get("handedness") != "right":
            rep.error("$.coordinate_system.handedness: must be 'right' in "
                      f"v1, got {coord.get('handedness')!r}")
        axes = coord.get("axes")
        if _check_object(axes, _AXES_FIELDS, {"x", "y", "z"},
                         "$.coordinate_system.axes", rep):
            expected = {"x": "plan_right", "y": "plan_up", "z": "up"}
            for axis, want in expected.items():
                if axes.get(axis) != want:
                    rep.error(f"$.coordinate_system.axes.{axis}: must be "
                              f"{want!r} in v1, got {axes.get(axis)!r}")
        origin = coord.get("origin")
        if _check_object(origin, _ORIGIN_FIELDS, {"description"},
                         "$.coordinate_system.origin", rep):
            if not isinstance(origin.get("description"), str) \
                    or not origin.get("description"):
                rep.error("$.coordinate_system.origin.description: must "
                          "describe (0,0,0) precisely enough to re-find it")
            anchor_room_id = origin.get("anchor_room_id")
            _check_bool(origin, "placeholder",
                        "$.coordinate_system.origin", rep)
        if not isinstance(coord.get("frame_id"), str) \
                or not coord.get("frame_id"):
            rep.error("$.coordinate_system.frame_id: must be a non-empty "
                      "string (UUID identifying this origin/orientation)")
        north = coord.get("north_offset_deg")
        if north is not None and (not _is_number(north)
                                  or not -180 <= north <= 180):
            rep.error("$.coordinate_system.north_offset_deg: must be null "
                      f"or -180..180, got {north!r}")

    # ---- collections: shape first, so reference checks can run ----
    raw_collections: dict[str, list] = {}
    for name in _COLLECTIONS:
        value = data.get(name, [])
        if not isinstance(value, list):
            rep.error(f"$.{name}: must be an array")
            value = []
        raw_collections[name] = value
    if not raw_collections["floors"]:
        rep.error("$.floors: at least one floor is required")
    if not raw_collections["rooms"]:
        rep.error("$.rooms: at least one room is required")

    floors = _index(raw_collections["floors"], "floor", rep)
    rooms = _index(raw_collections["rooms"], "room", rep)
    walls = _index(raw_collections["walls"], "wall", rep)
    openings = _index(raw_collections["openings"], "opening", rep)
    transitions = _index(raw_collections["transitions"], "transition", rep)
    proxies = _index(raw_collections["proxies"], "proxy", rep)
    spots = _index(raw_collections["calibration_spots"],
                   "calibration_spot", rep)

    if anchor_room_id is not None and anchor_room_id not in rooms:
        rep.error(f"$.coordinate_system.origin.anchor_room_id: "
                  f"{anchor_room_id!r} is not a room id")

    # ---- floors ----
    levels: dict[int, str] = {}
    for f in raw_collections["floors"]:
        if not _check_object(f, _FLOOR_FIELDS,
                             {"id", "name", "level", "elevation_m",
                              "placeholder"}, "$.floors[]", rep):
            continue
        label = f"floor {f.get('id')!r}"
        _check_id(f.get("id"), label, rep)
        if not isinstance(f.get("name"), str) or not f.get("name"):
            rep.error(f"{label}.name: must be a non-empty string")
        if not _is_int(f.get("level")):
            rep.error(f"{label}.level: must be an integer (basement -1, "
                      f"main 0, ...), got {f.get('level')!r}")
        elif f["level"] in levels:
            rep.warn(f"floors {levels[f['level']]!r} and {f['id']!r} share "
                     f"level {f['level']} - level should sort floors "
                     f"uniquely")
        else:
            levels[f["level"]] = f.get("id")
        if not _is_number(f.get("elevation_m")):
            rep.error(f"{label}.elevation_m: must be a number (meters)")
        _check_bool(f, "placeholder", label, rep)
        _check_nullable_string(f, "ha_floor_id", label, rep)
        if "slab_attenuation_class" in f:
            rep.enum(f["slab_attenuation_class"], _ATTENUATION_CLASSES,
                     f"{label}.slab_attenuation_class")

    # ---- rooms ----
    ha_areas: dict[str, str] = {}
    valid_rings: dict[str, list] = {}
    for r in raw_collections["rooms"]:
        if not _check_object(r, _ROOM_FIELDS,
                             {"id", "name", "floor_id", "polygon",
                              "placeholder"}, "$.rooms[]", rep):
            continue
        label = f"room {r.get('id')!r}"
        _check_id(r.get("id"), label, rep)
        if not isinstance(r.get("name"), str) or not r.get("name"):
            rep.error(f"{label}.name: must be a non-empty string")
        if r.get("floor_id") not in floors:
            rep.error(f"{label}: floor_id {r.get('floor_id')!r} does not "
                      f"exist (dangling reference)")
        _check_bool(r, "placeholder", label, rep)
        _check_nullable_string(r, "ha_area_id", label, rep)
        _check_nullable_string(r, "ha_area_name_hint", label, rep)
        if "kind" in r:
            rep.enum(r["kind"], _ROOM_KINDS, f"{label}.kind")
        if "label_position" in r:
            _check_point(r["label_position"], 2,
                         f"{label}.label_position", rep)
        polygon = r.get("polygon")
        if _check_object(polygon, _POLYGON_FIELDS, {"exterior"},
                         f"{label}.polygon", rep):
            if _check_ring(polygon.get("exterior"),
                           f"{label} exterior", True, rep):
                if isinstance(r.get("id"), str):
                    valid_rings[r["id"]] = polygon["exterior"]
                area = abs(_signed_area(polygon["exterior"]))
                if 0 < area < 0.5:
                    rep.warn(f"{label} area is only {area:.2f} m^2 - units "
                             f"are meters; did the emitter write feet?")
            holes = polygon.get("holes", [])
            if not isinstance(holes, list):
                rep.error(f"{label}.polygon.holes: must be an array of rings")
            else:
                for n, hole in enumerate(holes):
                    _check_ring(hole, f"{label} hole[{n}]", False, rep)
        if r.get("ha_area_id"):
            if r["ha_area_id"] in ha_areas:
                rep.warn(f"rooms {ha_areas[r['ha_area_id']]!r} and "
                         f"{r['id']!r} both map to HA area "
                         f"{r['ha_area_id']!r} - allowed for open-plan "
                         f"splits, but classifier output merges them in HA")
            ha_areas[r["ha_area_id"]] = r.get("id")

    room_list = [r for r in raw_collections["rooms"] if isinstance(r, dict)]
    for r1, r2 in combinations(room_list, 2):
        if r1.get("floor_id") != r2.get("floor_id"):
            continue
        ring1 = valid_rings.get(r1.get("id"))
        ring2 = valid_rings.get(r2.get("id"))
        if ring1 and ring2 and _rooms_overlap(ring1, ring2):
            rep.warn(f"rooms {r1.get('id')!r} and {r2.get('id')!r} overlap "
                     f"on floor {r1.get('floor_id')!r} - shared walls "
                     f"should share an edge, not area")

    # ---- walls / openings: field + reference checks, not modelled ----
    for w in raw_collections["walls"]:
        if not _check_object(w, _WALL_FIELDS,
                             {"id", "floor_id", "start", "end", "kind",
                              "attenuation_class", "placeholder"},
                             "$.walls[]", rep):
            continue
        label = f"wall {w.get('id')!r}"
        _check_id(w.get("id"), label, rep)
        if w.get("floor_id") not in floors:
            rep.error(f"{label}: floor_id {w.get('floor_id')!r} does not "
                      f"exist (dangling reference)")
        _check_point(w.get("start"), 2, f"{label}.start", rep)
        _check_point(w.get("end"), 2, f"{label}.end", rep)
        rep.enum(w.get("kind"), _WALL_KINDS, f"{label}.kind")
        rep.enum(w.get("attenuation_class"), _ATTENUATION_CLASSES,
                 f"{label}.attenuation_class")
        _check_bool(w, "placeholder", label, rep)
        for side in ("side_a_room_id", "side_b_room_id"):
            if w.get(side) is not None and w[side] not in rooms:
                rep.error(f"{label}: {side} {w[side]!r} is not a room id "
                          f"(dangling reference)")
        if w.get("side_a_room_id") is not None \
                and w.get("side_a_room_id") == w.get("side_b_room_id"):
            rep.error(f"{label}: both sides are room "
                      f"{w['side_a_room_id']!r}")

    for o in raw_collections["openings"]:
        if not _check_object(o, _OPENING_FIELDS,
                             {"id", "floor_id", "kind", "start", "end",
                              "connects_room_ids", "exterior",
                              "placeholder"}, "$.openings[]", rep):
            continue
        label = f"opening {o.get('id')!r}"
        _check_id(o.get("id"), label, rep)
        if o.get("floor_id") not in floors:
            rep.error(f"{label}: floor_id {o.get('floor_id')!r} does not "
                      f"exist (dangling reference)")
        _check_point(o.get("start"), 2, f"{label}.start", rep)
        _check_point(o.get("end"), 2, f"{label}.end", rep)
        rep.enum(o.get("kind"), _OPENING_KINDS, f"{label}.kind")
        _check_bool(o, "exterior", label, rep)
        _check_bool(o, "placeholder", label, rep)
        if o.get("wall_id") is not None and o["wall_id"] not in walls:
            rep.error(f"{label}: wall_id {o['wall_id']!r} does not exist "
                      f"(dangling reference)")
        connects = o.get("connects_room_ids")
        if not isinstance(connects, list) or not 1 <= len(connects) <= 2 \
                or len(set(connects)) != len(connects):
            rep.error(f"{label}.connects_room_ids: must list 1 or 2 "
                      f"distinct room ids, got {connects!r}")
        else:
            for rid in connects:
                if rid not in rooms:
                    rep.error(f"{label}: connects unknown room {rid!r} "
                              f"(dangling reference)")

    # ---- transitions (the adjacency graph) ----
    seen_edges: set = set()
    for t in raw_collections["transitions"]:
        if not _check_object(t, _TRANSITION_FIELDS,
                             {"id", "from_room_id", "to_room_id", "kind",
                              "traversal_cost", "placeholder"},
                             "$.transitions[]", rep):
            continue
        label = f"transition {t.get('id')!r}"
        _check_id(t.get("id"), label, rep)
        _check_bool(t, "placeholder", label, rep)
        if "bidirectional" in t:
            _check_bool(t, "bidirectional", label, rep)
        rep.enum(t.get("kind"), _TRANSITION_KINDS, f"{label}.kind")
        cost = t.get("traversal_cost")
        if not _is_number(cost) or cost < 0:
            rep.error(f"{label}.traversal_cost: must be a number >= 0 "
                      f"(dimensionless prior penalty), got {cost!r}")
        a, b = t.get("from_room_id"), t.get("to_room_id")
        for rid in (a, b):
            if rid not in rooms:
                rep.error(f"{label}: unknown room {rid!r} (dangling "
                          f"reference)")
        if a is not None and a == b:
            rep.error(f"{label}: from_room_id == to_room_id ({a!r})")
        elif a in rooms and b in rooms:
            key = (frozenset((a, b)), t.get("kind"))
            if key in seen_edges:
                rep.warn(f"{label}: duplicate {t.get('kind')} edge "
                         f"{a!r}<->{b!r}")
            seen_edges.add(key)
            same_floor = rooms[a].get("floor_id") == rooms[b].get("floor_id")
            if t.get("kind") in ("door", "open") and not same_floor:
                rep.warn(f"{label}: {t['kind']} between different floors "
                         f"({a!r} -> {b!r}) - use kind 'stair'/'hatch'")
            if t.get("kind") in ("stair", "hatch", "elevator") and same_floor:
                rep.warn(f"{label}: {t['kind']} within one floor "
                         f"({a!r} -> {b!r}) - check floor assignment")
        oid = t.get("opening_id")
        if oid is not None:
            if oid not in openings:
                rep.error(f"{label}: opening_id {oid!r} does not exist "
                          f"(dangling reference)")
            elif openings[oid].get("kind") == "window":
                rep.error(f"{label}: opening {oid!r} is a window - people "
                          f"do not transition through windows")
            elif set(openings[oid].get("connects_room_ids") or []) != {a, b} \
                    and not openings[oid].get("exterior"):
                rep.warn(f"{label} joins {a!r}<->{b!r} but opening {oid!r} "
                         f"connects "
                         f"{openings[oid].get('connects_room_ids')}")

    # ---- proxies ----
    for p in raw_collections["proxies"]:
        if not _check_object(p, _PROXY_FIELDS,
                             {"id", "name", "position", "placeholder"},
                             "$.proxies[]", rep):
            continue
        label = f"proxy {p.get('id')!r}"
        _check_id(p.get("id"), label, rep)
        if not isinstance(p.get("name"), str) or not p.get("name"):
            rep.error(f"{label}.name: must be a non-empty string")
        _check_point(p.get("position"), 3, f"{label}.position", rep)
        _check_bool(p, "placeholder", label, rep)
        for key in ("ha_scanner_id", "ha_device_id", "ha_area_id"):
            _check_nullable_string(p, key, label, rep)
        if p.get("room_id") is not None and p["room_id"] not in rooms:
            rep.error(f"{label}: room_id {p['room_id']!r} does not exist "
                      f"(dangling reference)")
        if p.get("floor_id") is not None and p["floor_id"] not in floors:
            rep.error(f"{label}: floor_id {p['floor_id']!r} does not exist "
                      f"(dangling reference)")
        if "boundary" in p:
            _check_bool(p, "boundary", label, rep)
        boundary_ids = p.get("boundary_room_ids", [])
        if not isinstance(boundary_ids, list):
            rep.error(f"{label}.boundary_room_ids: must be an array of "
                      f"room ids")
            boundary_ids = []
        for rid in boundary_ids:
            if rid not in rooms:
                rep.error(f"{label}: boundary room {rid!r} does not exist "
                          f"(dangling reference)")
        if p.get("boundary") and len(boundary_ids) < 2:
            rep.warn(f"{label}: boundary:true but boundary_room_ids lists "
                     f"{boundary_ids} - name both rooms it sits between")
        if "mount" in p:
            rep.enum(p["mount"], _PROXY_MOUNTS, f"{label}.mount")
        if "orientation" in p:
            _check_object(p["orientation"], _ORIENTATION_FIELDS, set(),
                          f"{label}.orientation", rep)
        if "antenna" in p:
            _check_object(p["antenna"], _ANTENNA_FIELDS, set(),
                          f"{label}.antenna", rep)
        if "aliases" in p and (not isinstance(p["aliases"], list)
                               or not all(isinstance(x, str)
                                          for x in p["aliases"])):
            rep.error(f"{label}.aliases: must be an array of strings")

    # ---- calibration spots ----
    for s in raw_collections["calibration_spots"]:
        if not _check_object(s, _SPOT_FIELDS,
                             {"id", "room_id", "position", "label",
                              "placeholder"}, "$.calibration_spots[]", rep):
            continue
        label = f"calibration_spot {s.get('id')!r}"
        _check_id(s.get("id"), label, rep)
        if s.get("room_id") not in rooms:
            rep.error(f"{label}: unknown room {s.get('room_id')!r} "
                      f"(dangling reference)")
        if s.get("floor_id") is not None and s["floor_id"] not in floors:
            rep.error(f"{label}: floor_id {s['floor_id']!r} does not exist "
                      f"(dangling reference)")
        _check_point(s.get("position"), 3, f"{label}.position", rep)
        if not isinstance(s.get("label"), str) or not s.get("label"):
            rep.error(f"{label}.label: must be a non-empty string")
        _check_bool(s, "placeholder", label, rep)
        if "kind" in s:
            rep.enum(s["kind"], _SPOT_KINDS, f"{label}.kind")
        dwell = s.get("dwell_seconds")
        if dwell is not None and (not _is_number(dwell) or dwell <= 0):
            rep.error(f"{label}.dwell_seconds: must be > 0 or null, got "
                      f"{dwell!r}")

    # ---- aggregate warnings: placeholder + unmapped HA ids ----
    placeholders = [
        f"{kind}:{it['id']}"
        for kind, table in (("floor", floors), ("room", rooms),
                            ("wall", walls), ("opening", openings),
                            ("transition", transitions), ("proxy", proxies),
                            ("calibration_spot", spots))
        for it in table.values() if it.get("placeholder")
    ]
    if placeholders:
        rep.warn(
            f"{len(placeholders)} object(s) marked placeholder:true "
            f"({', '.join(placeholders[:6])}"
            f"{', ...' if len(placeholders) > 6 else ''}) - geometry is "
            f"not measured; do not calibrate or classify against it as-is"
        )
    if isinstance(meta, dict) and placeholders and not meta.get("placeholder"):
        rep.warn("$.metadata.placeholder is false but placeholder objects "
                 "exist - it must be true if any geometry is placeholder")
    unmapped_areas = [r["id"] for r in rooms.values()
                      if not r.get("ha_area_id")]
    if unmapped_areas:
        rep.warn(f"{len(unmapped_areas)} room(s) have ha_area_id null "
                 f"({', '.join(unmapped_areas[:6])}) - resolve from the HA "
                 f"area registry; never synthesize one from the name")
    unmapped_scanners = [p["id"] for p in proxies.values()
                         if not p.get("ha_scanner_id")]
    if unmapped_scanners:
        rep.warn(f"{len(unmapped_scanners)} proxy(ies) have ha_scanner_id "
                 f"null ({', '.join(unmapped_scanners)}) - live "
                 f"advertisements cannot be joined to these positions "
                 f"until the exact HA scanner source is filled in")
    unmapped_floors = [f["id"] for f in floors.values()
                       if not f.get("ha_floor_id")]
    if unmapped_floors:
        rep.warn(f"{len(unmapped_floors)} floor(s) have ha_floor_id null "
                 f"({', '.join(unmapped_floors)})")

    return rep


def validate_house_map(data: Any) -> dict:
    """Non-raising validation for a dry-run import UI.

    Accepts a dict, JSON string, or bytes. Returns a JSON-serializable
    summary: ``{valid, errors, warnings, counts, placeholder_count}``.
    """
    try:
        parsed = _coerce_to_dict(data)
    except HouseMapError as err:
        return {"valid": False, "errors": err.errors,
                "warnings": err.warnings, "counts": {},
                "placeholder_count": 0}
    rep = _validate(parsed)
    counts = {
        name: len(parsed.get(name) or [])
        for name in _COLLECTIONS
        if isinstance(parsed.get(name), list)
    }
    return {
        "valid": not rep.errors,
        "errors": rep.errors,
        "warnings": rep.warnings,
        "counts": counts,
        "placeholder_count": _placeholder_count(parsed),
    }


def _placeholder_count(data: Mapping) -> int:
    total = 0
    for name in _COLLECTIONS:
        for it in data.get(name) or []:
            if isinstance(it, dict) and it.get("placeholder"):
                total += 1
    return total


def _coerce_to_dict(data: Any) -> dict:
    if isinstance(data, HouseMap):
        return data.to_dict()
    if isinstance(data, (str, bytes, bytearray)):
        try:
            data = json.loads(data)
        except (ValueError, UnicodeDecodeError) as err:
            raise HouseMapError([f"unparseable JSON: {err}"]) from err
    if not isinstance(data, dict):
        raise HouseMapError(
            [f"house map must be a JSON object, got {type(data).__name__}"])
    return data


# --------------------------------------------------------------------------
# The parsed map
# --------------------------------------------------------------------------

class HouseMap:
    """A validated irk-house-map v1 document with typed views.

    The raw document is retained (deep-copied) so :meth:`to_dict` /
    :meth:`to_json` round-trip every field, including ``x-`` extensions
    and walls/openings, exactly as imported.
    """

    def __init__(self, data: Mapping, warnings: Sequence[str] = ()):
        self._raw = copy.deepcopy(dict(data))
        self.warnings: tuple = tuple(warnings)
        self.metadata: Mapping = self._raw.get("metadata") or {}
        self.coordinate_system: Mapping = \
            self._raw.get("coordinate_system") or {}
        self.schema_version: str = self._raw.get("schema_version", "")
        self.floors: tuple = tuple(
            Floor(id=f["id"], name=f["name"], level=f["level"],
                  elevation_m=float(f["elevation_m"]),
                  ha_floor_id=f.get("ha_floor_id"),
                  placeholder=bool(f["placeholder"]), raw=f)
            for f in self._raw.get("floors") or []
        )
        self.rooms: tuple = tuple(
            Room(
                id=r["id"], name=r["name"], floor_id=r["floor_id"],
                ha_area_id=r.get("ha_area_id"),
                kind=r.get("kind", "enclosed"),
                polygon_exterior=tuple(
                    (float(x), float(y))
                    for x, y in r["polygon"]["exterior"]),
                polygon_holes=tuple(
                    tuple((float(x), float(y)) for x, y in hole)
                    for hole in r["polygon"].get("holes") or []),
                placeholder=bool(r["placeholder"]), raw=r,
            )
            for r in self._raw.get("rooms") or []
        )
        self.transitions: tuple = tuple(
            Transition(
                id=t["id"], from_room_id=t["from_room_id"],
                to_room_id=t["to_room_id"], kind=t["kind"],
                traversal_cost=float(t["traversal_cost"]),
                bidirectional=bool(t.get("bidirectional", True)),
                opening_id=t.get("opening_id"),
                placeholder=bool(t["placeholder"]), raw=t,
            )
            for t in self._raw.get("transitions") or []
        )
        self.proxies: tuple = tuple(
            Proxy(
                id=p["id"], name=p["name"],
                ha_scanner_id=p.get("ha_scanner_id"),
                room_id=p.get("room_id"), floor_id=p.get("floor_id"),
                boundary=bool(p.get("boundary", False)),
                boundary_room_ids=tuple(p.get("boundary_room_ids") or []),
                position=tuple(float(c) for c in p["position"]),
                placeholder=bool(p["placeholder"]), raw=p,
            )
            for p in self._raw.get("proxies") or []
        )
        self.calibration_spots: tuple = tuple(
            CalibrationSpot(
                id=s["id"], room_id=s["room_id"],
                floor_id=s.get("floor_id"),
                position=tuple(float(c) for c in s["position"]),
                label=s["label"], placeholder=bool(s["placeholder"]), raw=s,
            )
            for s in self._raw.get("calibration_spots") or []
        )
        self._rooms_by_id = {r.id: r for r in self.rooms}
        self._floors_by_id = {f.id: f for f in self.floors}
        self._proxies_by_id = {p.id: p for p in self.proxies}

    # -- construction / export -------------------------------------------
    @classmethod
    def from_dict(cls, data: Mapping) -> "HouseMap":
        return parse_house_map(data)

    @classmethod
    def from_json(cls, text: str) -> "HouseMap":
        return parse_house_map(text)

    def to_dict(self) -> dict:
        """Export the map, preserving x- extension fields verbatim."""
        return copy.deepcopy(self._raw)

    def to_json(self, **kwargs: Any) -> str:
        kwargs.setdefault("indent", 2)
        return json.dumps(self.to_dict(), **kwargs)

    # -- lookups ----------------------------------------------------------
    @property
    def map_id(self) -> Optional[str]:
        return self.metadata.get("map_id")

    @property
    def frame_id(self) -> Optional[str]:
        return self.coordinate_system.get("frame_id")

    @property
    def revision(self) -> Optional[int]:
        return self.metadata.get("revision")

    @property
    def placeholder(self) -> bool:
        return bool(self.metadata.get("placeholder")) \
            or self.placeholder_count > 0

    @property
    def placeholder_count(self) -> int:
        return _placeholder_count(self._raw)

    @property
    def room_ids(self) -> list:
        return [r.id for r in self.rooms]

    def room(self, room_id: str) -> Optional[Room]:
        return self._rooms_by_id.get(room_id)

    def floor(self, floor_id: str) -> Optional[Floor]:
        return self._floors_by_id.get(floor_id)

    def proxy(self, proxy_id: str) -> Optional[Proxy]:
        return self._proxies_by_id.get(proxy_id)

    def proxy_by_scanner_id(self, ha_scanner_id: str) -> Optional[Proxy]:
        """Join live data to a map proxy by exact scanner source only."""
        if not ha_scanner_id:
            return None
        for p in self.proxies:
            if p.ha_scanner_id == ha_scanner_id:
                return p
        return None

    def counts(self) -> dict:
        return {name: len(self._raw.get(name) or [])
                for name in _COLLECTIONS}

    # -- adjacency --------------------------------------------------------
    @staticmethod
    def _edge_dict(t: Transition) -> dict:
        return {
            "id": t.id,
            "from_room_id": t.from_room_id,
            "to_room_id": t.to_room_id,
            "from": t.from_room_id,
            "to": t.to_room_id,
            "kind": t.kind,
            "edge_type": t.kind,
            "traversal_cost": t.traversal_cost,
            "bidirectional": t.bidirectional,
            "placeholder": t.placeholder,
            "confirmed": t.confirmed,
        }

    def confirmed_edges(self) -> list:
        return [self._edge_dict(t) for t in self.transitions
                if t.confirmed]

    def placeholder_edges(self) -> list:
        return [self._edge_dict(t) for t in self.transitions
                if t.placeholder]

    def _adjacency_dict(self, *, confirmed: bool) -> dict:
        """{room: {neighbour: min traversal_cost}} for one edge class.

        Bidirectional edges expand both ways; one-way edges do not.
        Every room is a key, even with no edges of this class.
        """
        out: dict[str, dict[str, float]] = {rid: {} for rid in self.room_ids}
        for t in self.transitions:
            if t.confirmed != confirmed:
                continue
            directions = [(t.from_room_id, t.to_room_id)]
            if t.bidirectional:
                directions.append((t.to_room_id, t.from_room_id))
            for a, b in directions:
                current = out[a].get(b)
                if current is None or t.traversal_cost < current:
                    out[a][b] = t.traversal_cost
        return out

    def confirmed_adjacency(self) -> dict:
        """HMM-ready adjacency from confirmed edges only."""
        return self._adjacency_dict(confirmed=True)

    def placeholder_adjacency(self) -> dict:
        """Adjacency from placeholder edges only. Never feed an HMM as
        fact; kept separate so a UI can show what is merely suggested."""
        return self._adjacency_dict(confirmed=False)

    def pair_status(self, a: str, b: str) -> str:
        """'confirmed' | 'placeholder' | 'unknown' for a room pair.

        Absence of a transition is 'unknown' -- the format has no
        confirmed-not-adjacent state, so this never returns False-ish
        certainty the map does not contain.
        """
        if a == b:
            return "same_room"
        status = "unknown"
        for t in self.transitions:
            if {t.from_room_id, t.to_room_id} == {a, b}:
                if t.confirmed:
                    return "confirmed"
                status = "placeholder"
        return status

    def adjacency_value(self, a: str, b: str) -> Optional[bool]:
        """True if confirmed-adjacent, else None (unknown/placeholder)."""
        return True if self.pair_status(a, b) == "confirmed" else None

    def unknown_pairs(self) -> list:
        """Unordered room pairs with no transition at all, as [a, b]."""
        known = {frozenset((t.from_room_id, t.to_room_id))
                 for t in self.transitions}
        return [[a, b] for a, b in combinations(self.room_ids, 2)
                if frozenset((a, b)) not in known]

    def adjacency_matrix(self, include_placeholder: bool = False) -> dict:
        """{a: {b: traversal_cost or None}} for every ordered pair.

        Diagonal is 0.0 (staying put). Unknown pairs are None, not a
        large cost and not False: an HMM must treat them with its
        generic/teleport term, not as confirmed walls. Placeholder
        edges are None too unless ``include_placeholder`` is set.
        """
        confirmed = self.confirmed_adjacency()
        placeholder = self.placeholder_adjacency()
        matrix: dict[str, dict[str, Optional[float]]] = {}
        for a in self.room_ids:
            row: dict[str, Optional[float]] = {}
            for b in self.room_ids:
                if a == b:
                    row[b] = 0.0
                elif b in confirmed[a]:
                    row[b] = confirmed[a][b]
                elif include_placeholder and b in placeholder[a]:
                    row[b] = placeholder[a][b]
                else:
                    row[b] = None
            matrix[a] = row
        return matrix

    def adjacency(self) -> dict:
        """Full adjacency extraction for HMM + UI, JSON-serializable."""
        return {
            "rooms": self.room_ids,
            "confirmed_edges": self.confirmed_edges(),
            "placeholder_edges": self.placeholder_edges(),
            "confirmed": self.confirmed_adjacency(),
            "placeholder": self.placeholder_adjacency(),
            "adjacency": self.adjacency_matrix(),
            "unknown_pairs": self.unknown_pairs(),
            "placeholder_count": self.placeholder_count,
        }

    # -- diff -------------------------------------------------------------
    def diff(self, other: Any) -> dict:
        """Diff ``other`` (the incoming map) against this stored map."""
        return diff_house_maps(self, other)


def parse_house_map(data: Any) -> HouseMap:
    """Parse + validate a house map (dict, JSON string, or bytes).

    Raises :class:`HouseMapError` carrying every error found; warnings
    (placeholder objects, unmapped HA ids, overlap, winding) ride on the
    returned map's ``warnings``.
    """
    parsed = _coerce_to_dict(data)
    rep = _validate(parsed)
    if rep.errors:
        raise HouseMapError(rep.errors, rep.warnings)
    return HouseMap(parsed, rep.warnings)


# --------------------------------------------------------------------------
# Import diff (dry-run summary)
# --------------------------------------------------------------------------

def _collection_diff(old_items: list, new_items: list) -> dict:
    old = {it["id"]: it for it in old_items if isinstance(it, dict)
           and isinstance(it.get("id"), str)}
    new = {it["id"]: it for it in new_items if isinstance(it, dict)
           and isinstance(it.get("id"), str)}
    changed = []
    for iid in sorted(old.keys() & new.keys()):
        if old[iid] != new[iid]:
            fields = sorted(
                k for k in set(old[iid]) | set(new[iid])
                if old[iid].get(k) != new[iid].get(k)
            )
            changed.append({"id": iid, "fields": fields})
    return {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "changed": changed,
    }


def diff_house_maps(old: Any, new: Any) -> dict:
    """Compare an incoming map against the stored one for a dry-run UI.

    Either side may be a HouseMap, dict, or JSON text; ``old`` may be
    None (first import: everything is added). The incoming map is
    validated by the caller / parse; this function only summarizes, so
    it also works on a map that parses with warnings. Returns a
    JSON-serializable dict.
    """
    new_map = new if isinstance(new, HouseMap) else parse_house_map(new)
    new_raw = new_map.to_dict()
    if old is None:
        old_raw: dict = {}
        old_map = None
    else:
        old_map = old if isinstance(old, HouseMap) else parse_house_map(old)
        old_raw = old_map.to_dict()

    diffs = {
        name: _collection_diff(old_raw.get(name) or [],
                               new_raw.get(name) or [])
        for name in _COLLECTIONS
    }
    rooms = diffs["rooms"]
    edges = diffs["transitions"]
    proxies = diffs["proxies"]
    return {
        "rooms_added": rooms["added"],
        "rooms_removed": rooms["removed"],
        "rooms_changed": rooms["changed"],
        "floors_added": diffs["floors"]["added"],
        "floors_removed": diffs["floors"]["removed"],
        "floors_changed": diffs["floors"]["changed"],
        "edges_added": edges["added"],
        "edges_removed": edges["removed"],
        "edges_changed": edges["changed"],
        "proxies_added": proxies["added"],
        "proxies_removed": proxies["removed"],
        "proxies_changed": proxies["changed"],
        "calibration_spots_added": diffs["calibration_spots"]["added"],
        "calibration_spots_removed": diffs["calibration_spots"]["removed"],
        "calibration_spots_changed": diffs["calibration_spots"]["changed"],
        "walls_changed": bool(diffs["walls"]["added"]
                              or diffs["walls"]["removed"]
                              or diffs["walls"]["changed"]),
        "openings_changed": bool(diffs["openings"]["added"]
                                 or diffs["openings"]["removed"]
                                 or diffs["openings"]["changed"]),
        "placeholder_count": new_map.placeholder_count,
        "placeholder_count_before": (
            old_map.placeholder_count if old_map else 0),
        "placeholder_delta": new_map.placeholder_count
        - (old_map.placeholder_count if old_map else 0),
        "counts": new_map.counts(),
        "counts_before": old_map.counts() if old_map else {},
        "map_id_changed": bool(old_map and old_map.map_id != new_map.map_id),
        "frame_id_changed": bool(
            old_map and old_map.frame_id != new_map.frame_id),
        "revision": {
            "from": old_map.revision if old_map else None,
            "to": new_map.revision,
        },
        "warnings": list(new_map.warnings),
    }


# --------------------------------------------------------------------------
# Default placeholder adjacency: all pairs unknown, no guessed edges.
# --------------------------------------------------------------------------

def build_placeholder_adjacency(rooms: Iterable[Any]) -> dict:
    """Placeholder adjacency for a bare room list (D7 default).

    ``rooms`` may be room ids, room dicts with an ``id``, or Room
    objects. Every pair is unknown (None); there are no edges at all,
    confirmed or placeholder, because a room list contains no adjacency
    evidence and shared-wall guessing is exactly what D7 forbids storing
    as fact.
    """
    room_ids: list[str] = []
    for room in rooms:
        if isinstance(room, str):
            rid = room
        elif isinstance(room, Mapping):
            rid = room.get("id")
        else:
            rid = getattr(room, "id", None)
        if not isinstance(rid, str) or not rid:
            raise ValueError(f"room entry has no usable id: {room!r}")
        if rid in room_ids:
            raise ValueError(f"duplicate room id {rid!r}")
        room_ids.append(rid)
    if not room_ids:
        raise ValueError("at least one room is required")
    return {
        "placeholder": True,
        "label": "placeholder: adjacency unknown for all pairs; "
                 "no edges guessed",
        "rooms": room_ids,
        "edges": [],
        "confirmed_edges": [],
        "placeholder_edges": [],
        "confirmed": {rid: {} for rid in room_ids},
        "placeholder_adjacency": {rid: {} for rid in room_ids},
        "adjacency": {
            a: {b: (0.0 if a == b else None) for b in room_ids}
            for a in room_ids
        },
        "unknown_pairs": [[a, b] for a, b in combinations(room_ids, 2)],
    }


# Alias matching the "default placeholder adjacency builder" wording.
default_placeholder_adjacency = build_placeholder_adjacency
