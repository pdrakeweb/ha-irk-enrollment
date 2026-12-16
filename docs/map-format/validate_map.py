#!/usr/bin/env python3
"""Validate an irk-house-map file: JSON Schema (subset) + semantic checks.

Stdlib only. The schema check is a small interpreter for the JSON Schema
draft 2020-12 subset used by schema.json ($ref to local $defs, type, const,
enum, required, properties, patternProperties, additionalProperties, items,
prefixItems, min/maxItems, uniqueItems, min/maxLength, pattern,
minimum/maximum/exclusiveMinimum/exclusiveMaximum, allOf/anyOf/oneOf/not,
if/then/else, format: date-time). It is a prototype for emitter developers,
not a general JSON Schema implementation; use a real validator in CI too.

Semantic checks (things JSON Schema cannot express):
  duplicate ids, dangling references, polygon closure/winding/area/
  self-intersection, same-floor room overlap (warning), door/opening room
  pairing, transition/opening consistency, proxy inside its room (or an
  explicit boundary flag), calibration spot inside its room, floor/z sanity,
  transition-graph connectivity (warning).

Exit codes: 0 = valid (warnings allowed), 1 = validation errors
(or warnings under --strict), 2 = could not read/parse input or schema.

Usage:
  validate_map.py MAP.json [--schema schema.json] [--profile minimal|full]
                  [--strict]
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path

EPS = 1e-9
BOUNDARY_TOL_M = 0.05   # point this close to a polygon edge counts as on it
NEAR_TOL_M = 0.5        # opening/boundary proxy this close to a room is "at" it


# ---------------------------------------------------------------- schema ---
class SchemaValidator:
    def __init__(self, schema: dict):
        self.root = schema
        self.errors: list[str] = []

    def resolve(self, ref: str):
        if not ref.startswith("#/"):
            raise ValueError(f"unsupported $ref {ref!r} (local refs only)")
        node = self.root
        for part in ref[2:].split("/"):
            node = node[part.replace("~1", "/").replace("~0", "~")]
        return node

    def check(self, inst, schema, path: str) -> bool:
        """Return True if valid; append actionable errors to self.errors."""
        if schema is True:
            return True
        if schema is False:
            self.errors.append(f"{path}: value not allowed here")
            return False
        if "$ref" in schema:
            ok = self.check(inst, self.resolve(schema["$ref"]), path)
            rest = {k: v for k, v in schema.items() if k != "$ref"}
            return self.check(inst, rest, path) and ok if rest else ok

        ok = True

        def fail(msg):
            nonlocal ok
            ok = False
            self.errors.append(f"{path}: {msg}")

        if "const" in schema and inst != schema["const"]:
            fail(f"must be {schema['const']!r}, got {inst!r}")
        if "enum" in schema and inst not in schema["enum"]:
            fail(f"must be one of {schema['enum']}, got {inst!r}")

        types = schema.get("type")
        if types:
            types = [types] if isinstance(types, str) else types
            if not any(self._is_type(inst, t) for t in types):
                fail(f"expected type {'/'.join(types)}, got {type(inst).__name__} {inst!r:.60}")
                return False  # deeper checks would only add noise

        if isinstance(inst, (int, float)) and not isinstance(inst, bool):
            if "minimum" in schema and inst < schema["minimum"]:
                fail(f"must be >= {schema['minimum']}, got {inst}")
            if "maximum" in schema and inst > schema["maximum"]:
                fail(f"must be <= {schema['maximum']}, got {inst}")
            if "exclusiveMinimum" in schema and inst <= schema["exclusiveMinimum"]:
                fail(f"must be > {schema['exclusiveMinimum']}, got {inst}")
            if "exclusiveMaximum" in schema and inst >= schema["exclusiveMaximum"]:
                fail(f"must be < {schema['exclusiveMaximum']}, got {inst}")

        if isinstance(inst, str):
            if "minLength" in schema and len(inst) < schema["minLength"]:
                fail(f"string too short (min {schema['minLength']} chars)")
            if "maxLength" in schema and len(inst) > schema["maxLength"]:
                fail(f"string too long (max {schema['maxLength']} chars): {inst!r}")
            if "pattern" in schema and not re.search(schema["pattern"], inst):
                fail(f"{inst!r} does not match pattern {schema['pattern']!r}")
            if schema.get("format") == "date-time":
                try:
                    datetime.fromisoformat(inst.replace("Z", "+00:00"))
                except ValueError:
                    fail(f"{inst!r} is not an ISO 8601 date-time")

        if isinstance(inst, list):
            if "minItems" in schema and len(inst) < schema["minItems"]:
                fail(f"needs at least {schema['minItems']} items, has {len(inst)}")
            if "maxItems" in schema and len(inst) > schema["maxItems"]:
                fail(f"allows at most {schema['maxItems']} items, has {len(inst)}")
            if schema.get("uniqueItems"):
                seen = [json.dumps(x, sort_keys=True) for x in inst]
                if len(set(seen)) != len(seen):
                    fail(f"items must be unique, got {inst!r}")
            prefix = schema.get("prefixItems", [])
            for i, sub in enumerate(prefix):
                if i < len(inst):
                    ok = self.check(inst[i], sub, f"{path}[{i}]") and ok
            if "items" in schema:
                for i in range(len(prefix), len(inst)):
                    ok = self.check(inst[i], schema["items"], f"{path}[{i}]") and ok

        if isinstance(inst, dict):
            for req in schema.get("required", []):
                if req not in inst:
                    fail(f"missing required field {req!r}")
            props = schema.get("properties", {})
            patterns = [(re.compile(p), s) for p, s in
                        schema.get("patternProperties", {}).items()]
            for key, val in inst.items():
                matched = False
                if key in props:
                    matched = True
                    ok = self.check(val, props[key], f"{path}.{key}") and ok
                for rx, sub in patterns:
                    if rx.search(key):
                        matched = True
                        ok = self.check(val, sub, f"{path}.{key}") and ok
                if not matched:
                    addl = schema.get("additionalProperties", True)
                    if addl is False:
                        fail(f"unknown field {key!r} (typo? extensions must "
                             f"use an x- prefix, e.g. x-quest3-{key})")
                    elif isinstance(addl, dict):
                        ok = self.check(val, addl, f"{path}.{key}") and ok

        for sub in schema.get("allOf", []):
            ok = self.check(inst, sub, path) and ok
        if "anyOf" in schema:
            if not any(self._quiet(inst, s, path) for s in schema["anyOf"]):
                fail(f"does not match any allowed form: {inst!r:.80}")
        if "oneOf" in schema:
            n = sum(self._quiet(inst, s, path) for s in schema["oneOf"])
            if n != 1:
                fail(f"must match exactly one allowed form, matched {n}")
        if "not" in schema and self._quiet(inst, schema["not"], path):
            fail("matches a forbidden form")
        if "if" in schema:
            branch = "then" if self._quiet(inst, schema["if"], path) else "else"
            if branch in schema:
                ok = self.check(inst, schema[branch], path) and ok
        return ok

    def _quiet(self, inst, schema, path) -> bool:
        saved, self.errors = self.errors, []
        try:
            return self.check(inst, schema, path)
        finally:
            self.errors = saved

    @staticmethod
    def _is_type(inst, t) -> bool:
        return {
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "string": lambda v: isinstance(v, str),
            "boolean": lambda v: isinstance(v, bool),
            "null": lambda v: v is None,
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "integer": lambda v: (isinstance(v, int) and not isinstance(v, bool))
                                 or (isinstance(v, float) and v.is_integer()),
        }[t](inst)


# -------------------------------------------------------------- geometry ---
def signed_area(ring):
    return 0.5 * sum(x1 * y2 - x2 * y1
                     for (x1, y1), (x2, y2) in zip(ring, ring[1:]))


def dist_point_segment(p, a, b):
    px, py = p; ax, ay = a; bx, by = b
    dx, dy = bx - ax, by - ay
    if dx == dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def dist_to_ring(p, ring):
    return min(dist_point_segment(p, a, b) for a, b in zip(ring, ring[1:]))


def point_in_ring(p, ring):
    """Ray casting; boundary points may return either - check distance too."""
    x, y = p
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        if (y1 > y) != (y2 > y):
            if x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                inside = not inside
    return inside


def point_in_room(p, room):
    poly = room["polygon"]
    if dist_to_ring(p, poly["exterior"]) <= BOUNDARY_TOL_M:
        return True
    if not point_in_ring(p, poly["exterior"]):
        return False
    return not any(point_in_ring(p, h) and dist_to_ring(p, h) > BOUNDARY_TOL_M
                   for h in poly.get("holes", []))


def strictly_inside(p, room):
    return (point_in_ring(p, room["polygon"]["exterior"])
            and dist_to_ring(p, room["polygon"]["exterior"]) > 1e-6)


def _orient(a, b, c):
    v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    return 0 if abs(v) < EPS else (1 if v > 0 else -1)


def segments_properly_cross(a, b, c, d):
    """True if segments intersect at a point interior to both (not merely
    touching at endpoints or overlapping collinearly along a shared wall)."""
    return (_orient(a, b, c) * _orient(a, b, d) < 0
            and _orient(c, d, a) * _orient(c, d, b) < 0)


def ring_self_intersects(ring):
    segs = list(zip(ring, ring[1:]))
    for i, (a, b) in enumerate(segs):
        for j, (c, d) in enumerate(segs):
            if j <= i + 1 or (i == 0 and j == len(segs) - 1):
                continue
            if segments_properly_cross(a, b, c, d):
                return True
    return False


def ring_centroid(ring):
    a = signed_area(ring)
    if abs(a) < EPS:
        return ring[0]
    cx = sum((x1 + x2) * (x1 * y2 - x2 * y1)
             for (x1, y1), (x2, y2) in zip(ring, ring[1:])) / (6 * a)
    cy = sum((y1 + y2) * (x1 * y2 - x2 * y1)
             for (x1, y1), (x2, y2) in zip(ring, ring[1:])) / (6 * a)
    return [cx, cy]


def rooms_overlap(r1, r2):
    ring1, ring2 = r1["polygon"]["exterior"], r2["polygon"]["exterior"]
    # Vertices, edge midpoints, and centroids as probes: vertices alone miss
    # strip overlaps whose corners are edge crossings, and identical polygons.
    def probes(room, ring):
        pts = list(ring[:-1])
        pts += [[(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]
                for a, b in zip(ring, ring[1:])]
        c = ring_centroid(ring)
        if strictly_inside(c, room):  # concave rooms: centroid may sit in the notch
            pts.append(c)
        return pts
    if any(strictly_inside(p, r2) for p in probes(r1, ring1)):
        return True
    if any(strictly_inside(p, r1) for p in probes(r2, ring2)):
        return True
    return any(segments_properly_cross(a, b, c, d)
               for a, b in zip(ring1, ring1[1:])
               for c, d in zip(ring2, ring2[1:]))


# -------------------------------------------------------------- semantic ---
class Report:
    def __init__(self):
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, msg):
        self.errors.append(msg)

    def warn(self, msg):
        self.warnings.append(msg)


def index_by_id(items, kind, rep: Report):
    out = {}
    for it in items:
        i = it.get("id")
        if i in out:
            rep.error(f"{kind} id {i!r} is duplicated - ids must be unique "
                      f"within {kind}s; rename one (ids are stable identity)")
        out[i] = it
    return out


def check_ring(ring, label, want_ccw, rep: Report):
    if len(ring) < 4:
        rep.error(f"{label}: ring needs >= 4 points (triangle + closing point)")
        return
    if ring[0] != ring[-1]:
        rep.error(f"{label}: ring is not closed - first point {ring[0]} must be "
                  f"repeated as the last point, got {ring[-1]}")
    area = signed_area(ring)
    if abs(area) < 1e-6:
        rep.error(f"{label}: ring has ~zero area ({area:.4f} m^2) - degenerate polygon")
    elif (area > 0) != want_ccw:
        rep.warn(f"{label}: ring winding is {'CCW' if area > 0 else 'CW'}, spec "
                 f"wants {'CCW' if want_ccw else 'CW'} viewed from above - "
                 f"reverse the point order (consumers tolerate it, emitters must not rely on that)")
    if ring_self_intersects(ring):
        rep.error(f"{label}: ring self-intersects (bow-tie) - re-trace the outline "
                  f"so edges only meet at consecutive corners")


def semantic_checks(m: dict, profile: str, rep: Report):
    floors = index_by_id(m.get("floors", []), "floor", rep)
    rooms = index_by_id(m.get("rooms", []), "room", rep)
    walls = index_by_id(m.get("walls", []), "wall", rep)
    openings = index_by_id(m.get("openings", []), "opening", rep)
    transitions = index_by_id(m.get("transitions", []), "transition", rep)
    proxies = index_by_id(m.get("proxies", []), "proxy", rep)
    spots = index_by_id(m.get("calibration_spots", []), "calibration_spot", rep)

    if profile == "full":
        for key in ("walls", "openings", "transitions", "proxies", "calibration_spots"):
            if not m.get(key):
                rep.error(f"full profile: {key!r} is missing or empty - a full "
                          f"map needs walls, openings, transitions, proxies and "
                          f"calibration spots (or validate as --profile minimal)")

    # floors
    levels = {}
    for f in floors.values():
        if f["level"] in levels:
            rep.warn(f"floors {levels[f['level']]!r} and {f['id']!r} share level "
                     f"{f['level']} - level should sort floors uniquely")
        levels[f["level"]] = f["id"]
    ordered = sorted(floors.values(), key=lambda f: f["level"])
    for lo, hi in zip(ordered, ordered[1:]):
        if hi["elevation_m"] <= lo["elevation_m"]:
            rep.warn(f"floor {hi['id']!r} (level {hi['level']}, z={hi['elevation_m']}) "
                     f"is not above {lo['id']!r} (level {lo['level']}, "
                     f"z={lo['elevation_m']}) - check elevation_m signs")

    # rooms
    ha_areas = {}
    for r in rooms.values():
        if r["floor_id"] not in floors:
            rep.error(f"room {r['id']!r}: floor_id {r['floor_id']!r} does not exist")
        check_ring(r["polygon"]["exterior"], f"room {r['id']!r} exterior", True, rep)
        for n, hole in enumerate(r["polygon"].get("holes", [])):
            check_ring(hole, f"room {r['id']!r} hole[{n}]", False, rep)
            if hole and not point_in_ring(hole[0], r["polygon"]["exterior"]):
                rep.warn(f"room {r['id']!r} hole[{n}] starts outside the exterior ring")
        area = abs(signed_area(r["polygon"]["exterior"]))
        if 0 < area < 0.5:
            rep.warn(f"room {r['id']!r} area is only {area:.2f} m^2 - units are "
                     f"meters; did the emitter write feet or centimeters?")
        if r.get("ha_area_id"):
            if r["ha_area_id"] in ha_areas:
                rep.warn(f"rooms {ha_areas[r['ha_area_id']]!r} and {r['id']!r} both map "
                         f"to HA area {r['ha_area_id']!r} - allowed for open-plan "
                         f"splits, but classifier output will merge them in HA")
            ha_areas[r["ha_area_id"]] = r["id"]

    room_list = list(rooms.values())
    for i, r1 in enumerate(room_list):
        for r2 in room_list[i + 1:]:
            if r1["floor_id"] == r2["floor_id"] and rooms_overlap(r1, r2):
                rep.warn(f"rooms {r1['id']!r} and {r2['id']!r} overlap on floor "
                         f"{r1['floor_id']!r} - shared walls should share an edge, "
                         f"not area; a point in the overlap has two rooms")

    # walls
    for w in walls.values():
        if w["floor_id"] not in floors:
            rep.error(f"wall {w['id']!r}: floor_id {w['floor_id']!r} does not exist")
        if math.dist(w["start"], w["end"]) < EPS:
            rep.error(f"wall {w['id']!r}: start == end, zero-length segment")
        for side in ("side_a_room_id", "side_b_room_id"):
            if w.get(side) and w[side] not in rooms:
                rep.error(f"wall {w['id']!r}: {side} {w[side]!r} is not a room id")
        if w.get("side_a_room_id") and w.get("side_a_room_id") == w.get("side_b_room_id"):
            rep.error(f"wall {w['id']!r}: both sides are room {w['side_a_room_id']!r}")
        if w["kind"] == "virtual_boundary" and w["attenuation_class"] != "open":
            rep.warn(f"wall {w['id']!r}: virtual_boundary with attenuation "
                     f"{w['attenuation_class']!r} - a line with no wall should be 'open'")

    # openings
    for o in openings.values():
        if o["floor_id"] not in floors:
            rep.error(f"opening {o['id']!r}: floor_id {o['floor_id']!r} does not exist")
        if math.dist(o["start"], o["end"]) < EPS:
            rep.error(f"opening {o['id']!r}: start == end, zero-length segment")
        if o.get("wall_id") and o["wall_id"] not in walls:
            rep.error(f"opening {o['id']!r}: wall_id {o['wall_id']!r} does not exist")
        for rid in o["connects_room_ids"]:
            if rid not in rooms:
                rep.error(f"opening {o['id']!r}: connects unknown room {rid!r}")
        n = len(o["connects_room_ids"])
        if o["kind"] in ("door", "open", "archway", "gate", "hatch", "stair_opening"):
            if o["exterior"] and n != 1:
                rep.error(f"opening {o['id']!r}: exterior {o['kind']} must connect "
                          f"exactly 1 room (plus outside), connects {n}")
            if not o["exterior"] and n != 2:
                rep.error(f"opening {o['id']!r}: {o['kind']} must connect exactly "
                          f"2 rooms (or set exterior:true for a door to outside), "
                          f"connects {o['connects_room_ids']}")
        mid = [(o["start"][0] + o["end"][0]) / 2, (o["start"][1] + o["end"][1]) / 2]
        for rid in o["connects_room_ids"]:
            if rid in rooms and dist_to_ring(mid, rooms[rid]["polygon"]["exterior"]) > NEAR_TOL_M \
                    and not point_in_room(mid, rooms[rid]):
                rep.warn(f"opening {o['id']!r} midpoint {mid} is not on/near room "
                         f"{rid!r} - check the segment sits in the shared wall")

    # transitions
    adjacency = {rid: set() for rid in rooms}
    seen_edges = set()
    for t in transitions.values():
        a, b = t["from_room_id"], t["to_room_id"]
        for rid in (a, b):
            if rid not in rooms:
                rep.error(f"transition {t['id']!r}: unknown room {rid!r}")
        if a == b:
            rep.error(f"transition {t['id']!r}: from_room_id == to_room_id ({a!r})")
            continue
        key = (frozenset((a, b)), t["kind"])
        if key in seen_edges:
            rep.warn(f"transition {t['id']!r}: duplicate {t['kind']} edge {a!r}<->{b!r}")
        seen_edges.add(key)
        if a in rooms and b in rooms:
            adjacency[a].add(b)
            if t.get("bidirectional", True):
                adjacency[b].add(a)
            same_floor = rooms[a]["floor_id"] == rooms[b]["floor_id"]
            if t["kind"] in ("door", "open") and not same_floor:
                rep.warn(f"transition {t['id']!r}: {t['kind']} between different "
                         f"floors ({a!r} -> {b!r}) - use kind 'stair'/'hatch'")
            if t["kind"] in ("stair", "hatch", "elevator") and same_floor:
                rep.warn(f"transition {t['id']!r}: {t['kind']} within one floor "
                         f"({a!r} -> {b!r}) - check floor assignment")
        oid = t.get("opening_id")
        if oid:
            if oid not in openings:
                rep.error(f"transition {t['id']!r}: opening_id {oid!r} does not exist")
            else:
                o = openings[oid]
                if o["kind"] == "window":
                    rep.error(f"transition {t['id']!r}: opening {oid!r} is a window - "
                              f"people do not transition through windows")
                if set(o["connects_room_ids"]) != {a, b} and not o["exterior"]:
                    rep.warn(f"transition {t['id']!r} joins {a!r}<->{b!r} but opening "
                             f"{oid!r} connects {o['connects_room_ids']} - make them agree")

    real_rooms = [r for r in rooms.values() if r.get("kind") not in ("virtual", "exterior")]
    if transitions and real_rooms:
        start = real_rooms[0]["id"]
        reached, stack = set(), [start]
        while stack:
            cur = stack.pop()
            if cur not in reached:
                reached.add(cur)
                stack.extend(adjacency.get(cur, ()))
        for r in real_rooms:
            if r["id"] not in reached:
                rep.warn(f"room {r['id']!r} is not reachable from {start!r} via "
                         f"transitions - missing door/stair edge, or it is truly "
                         f"sealed (then say so in notes)")

    # proxies
    for p in proxies.values():
        pos2 = p["position"][:2]
        for field, table in (("room_id", rooms), ("floor_id", floors)):
            if p.get(field) and p[field] not in table:
                rep.error(f"proxy {p['id']!r}: {field} {p[field]!r} does not exist")
        for rid in p.get("boundary_room_ids", []):
            if rid not in rooms:
                rep.error(f"proxy {p['id']!r}: boundary room {rid!r} does not exist")
        if p.get("boundary"):
            brs = [r for r in p.get("boundary_room_ids", []) if r in rooms]
            if len(brs) < 2:
                rep.warn(f"proxy {p['id']!r}: boundary:true but boundary_room_ids "
                         f"lists {brs} - name both rooms it sits between")
            dists = [dist_to_ring(pos2, rooms[r]["polygon"]["exterior"]) for r in brs]
            if dists and min(dists) > NEAR_TOL_M:
                rep.error(f"proxy {p['id']!r} at {pos2} claims boundary of {brs} but "
                          f"is {min(dists):.2f} m from the nearest of them - move the "
                          f"point onto the shared edge or drop the boundary flag")
        elif p.get("room_id") in rooms:
            room = rooms[p["room_id"]]
            if not point_in_room(pos2, room):
                rep.error(f"proxy {p['id']!r} at {pos2} is outside its room "
                          f"{p['room_id']!r} - fix position/room_id, or set "
                          f"boundary:true with boundary_room_ids if it truly sits "
                          f"on the boundary")
            if p.get("floor_id") and p["floor_id"] != room["floor_id"]:
                rep.warn(f"proxy {p['id']!r}: floor_id {p['floor_id']!r} != room "
                         f"{p['room_id']!r} floor {room['floor_id']!r}")
            on_edge = [r["id"] for r in rooms.values()
                       if r["floor_id"] == room["floor_id"]
                       and dist_to_ring(pos2, r["polygon"]["exterior"]) <= BOUNDARY_TOL_M]
            if len(on_edge) >= 2:
                rep.error(f"proxy {p['id']!r} at {pos2} sits on the boundary of "
                          f"{on_edge} but boundary is not set - set boundary:true "
                          f"with boundary_room_ids={on_edge} (room_id may stay "
                          f"{p['room_id']!r} or become null)")
        else:
            same_floor = [r for r in rooms.values()
                          if not p.get("floor_id") or r["floor_id"] == p["floor_id"]]
            inside = [r["id"] for r in same_floor if point_in_room(pos2, r)]
            on_edge = [r["id"] for r in same_floor
                       if dist_to_ring(pos2, r["polygon"]["exterior"]) <= BOUNDARY_TOL_M]
            if len(on_edge) >= 2:
                rep.error(f"proxy {p['id']!r} at {pos2} sits on the boundary of "
                          f"{on_edge} but boundary is not set - set boundary:true "
                          f"with boundary_room_ids={on_edge}, or move it into one room")
            elif inside:
                rep.warn(f"proxy {p['id']!r} has no room_id but sits inside "
                         f"{inside} - set room_id (or boundary:true)")
            else:
                rep.error(f"proxy {p['id']!r} at {pos2} is inside no room and has "
                          f"no boundary flag - fix the position or flag the boundary")
        _check_z(p["position"][2], p.get("floor_id"), floors,
                 f"proxy {p['id']!r}", rep)

    # calibration spots
    for s in spots.values():
        if s["room_id"] not in rooms:
            rep.error(f"calibration_spot {s['id']!r}: unknown room {s['room_id']!r}")
            continue
        room = rooms[s["room_id"]]
        if not point_in_room(s["position"][:2], room):
            rep.error(f"calibration_spot {s['id']!r} ({s['label']!r}) at "
                      f"{s['position'][:2]} is outside room {s['room_id']!r} - "
                      f"a labeled dwell there would poison that room's model")
        if s.get("floor_id") and s["floor_id"] != room["floor_id"]:
            rep.warn(f"calibration_spot {s['id']!r}: floor_id {s['floor_id']!r} != "
                     f"room floor {room['floor_id']!r}")
        _check_z(s["position"][2], s.get("floor_id") or room["floor_id"], floors,
                 f"calibration_spot {s['id']!r}", rep)

    # aggregate placeholder / unmapped warnings (one line each, not per object)
    placeholders = [f"{kind}:{it['id']}" for kind, table in
                    (("floor", floors), ("room", rooms), ("wall", walls),
                     ("opening", openings), ("transition", transitions),
                     ("proxy", proxies), ("calibration_spot", spots))
                    for it in table.values() if it.get("placeholder")]
    if placeholders:
        rep.warn(f"{len(placeholders)} object(s) marked placeholder:true "
                 f"({', '.join(placeholders[:6])}"
                 f"{', ...' if len(placeholders) > 6 else ''}) - geometry is "
                 f"not measured; do not calibrate or classify against it as-is")
    unmapped_areas = [r["id"] for r in rooms.values() if not r.get("ha_area_id")]
    if unmapped_areas:
        rep.warn(f"{len(unmapped_areas)} room(s) have ha_area_id null "
                 f"({', '.join(unmapped_areas[:6])}) - resolve from the HA area "
                 f"registry before classifier output can name HA areas")
    unmapped_scanners = [p["id"] for p in proxies.values() if not p.get("ha_scanner_id")]
    if unmapped_scanners:
        rep.warn(f"{len(unmapped_scanners)} proxy(ies) have ha_scanner_id null "
                 f"({', '.join(unmapped_scanners)}) - live advertisements cannot "
                 f"be joined to these positions until the exact HA scanner "
                 f"source (MAC) is filled in")


def _check_z(z, floor_id, floors, label, rep: Report):
    if floor_id not in floors:
        return
    f = floors[floor_id]
    lo = f["elevation_m"] - 0.1
    hi = f["elevation_m"] + (f.get("ceiling_height_m") or 3.0) + 0.5
    if not lo <= z <= hi:
        rep.warn(f"{label}: z={z} is outside floor {floor_id!r} span "
                 f"[{lo:.2f}, {hi:.2f}] - z is absolute elevation in the map "
                 f"frame, not height above the floor")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("map", help="house map JSON file")
    ap.add_argument("--schema", default=str(Path(__file__).with_name("schema.json")),
                    help="JSON Schema file (default: schema.json beside this script)")
    ap.add_argument("--profile", choices=("minimal", "full"), default="minimal",
                    help="full also requires walls/openings/transitions/proxies/"
                         "calibration_spots to be present and non-empty")
    ap.add_argument("--strict", action="store_true",
                    help="treat warnings as failures (exit 1)")
    args = ap.parse_args(argv)

    try:
        data = json.loads(Path(args.map).read_text())
        schema = json.loads(Path(args.schema).read_text())
    except (OSError, json.JSONDecodeError) as e:
        print(f"cannot read/parse input: {e}", file=sys.stderr)
        return 2

    rep = Report()
    sv = SchemaValidator(schema)
    sv.check(data, schema, "$")
    rep.errors.extend(f"schema {e}" for e in sv.errors)
    if isinstance(data, dict) and not sv.errors:
        semantic_checks(data, args.profile, rep)
    elif isinstance(data, dict):
        print("note: semantic checks skipped until schema errors are fixed",
              file=sys.stderr)

    for e in rep.errors:
        print(f"ERROR {e}")
    for w in rep.warnings:
        print(f"WARN  {w}")
    counts = {k: len(data.get(k, [])) for k in
              ("floors", "rooms", "walls", "openings", "transitions",
               "proxies", "calibration_spots")} if isinstance(data, dict) else {}
    print(f"{args.map}: {len(rep.errors)} error(s), {len(rep.warnings)} warning(s); "
          + ", ".join(f"{v} {k}" for k, v in counts.items()))
    if rep.errors or (args.strict and rep.warnings):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
