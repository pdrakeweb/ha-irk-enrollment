"""Floorplan-derived weak calibration priors.

Pure Python. A measured irk-house-map can seed the room classifier
before a room has measured calibration windows: for each mapped room
and proxy, representative room points (calibration spots when present,
otherwise deterministic interior polygon samples) give a physical
distance, wall/opening/floor-slab crossings give an explicit uncertain
attenuation estimate, and the result is a wide log-distance Gaussian
plus a detection probability in the same units as ``room_classifier``.

Placeholder geometry is never used as fact. A placeholder origin blocks
the whole map; placeholder floors, rooms, proxies, and spots block only
the affected rows. Placeholder walls/openings are ignored rather than
treated as measured barriers.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

try:  # package import inside HA; plain import in offline tests
    from .house_map import HouseMap, parse_house_map
    from .room_classifier import distance_feature
except ImportError:  # pragma: no cover
    import importlib.util as _ilu
    import sys as _sys
    from pathlib import Path as _Path

    def _sibling(name):
        if name in _sys.modules:
            return _sys.modules[name]
        spec = _ilu.spec_from_file_location(
            name, _Path(__file__).with_name(f"{name}.py")
        )
        module = _ilu.module_from_spec(spec)
        _sys.modules[name] = module
        spec.loader.exec_module(module)
        return module

    _house_map = _sibling("house_map")
    HouseMap = _house_map.HouseMap  # type: ignore[no-redef]
    parse_house_map = _house_map.parse_house_map  # type: ignore[no-redef]
    distance_feature = _sibling("room_classifier").distance_feature  # type: ignore[no-redef]

FEET_PER_METER = 3.280839895
MAX_PRIOR_WEIGHT = 0.35
ATTENUATION_CLASSES = (
    "open",
    "glass",
    "light_partition",
    "drywall",
    "insulated_drywall",
    "masonry",
    "concrete",
    "metal",
    "wood_floor",
    "concrete_floor",
    "unknown",
)
DEFAULT_ATTENUATION_DB = {
    "open": 0.0,
    "glass": 2.5,
    "light_partition": 2.5,
    "drywall": 3.0,
    "insulated_drywall": 4.5,
    "masonry": 8.0,
    "concrete": 14.0,
    "metal": 22.0,
    "wood_floor": 7.0,
    "concrete_floor": 15.0,
    "unknown": 4.0,
}


def default_geometry_settings() -> dict:
    return {
        "enabled": True,
        "strength_windows": 4.0,
        "distance_scale": 2.0,
        "path_loss_exponent": 3.0,
        "sigma_log10": 0.38,
        "attenuation_db": dict(DEFAULT_ATTENUATION_DB),
    }


def _number(value: Any, field: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"geometry prior {field} must be a number")
    number = float(value)
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError(
            f"geometry prior {field} must be between {low} and {high}"
        )
    return round(number, 4)


def validate_geometry_settings(data: Any) -> dict:
    """Validate/normalize settings; missing fields use labeled defaults."""
    defaults = default_geometry_settings()
    if data is None:
        return defaults
    if not isinstance(data, Mapping):
        raise ValueError("geometry prior settings must be a mapping")
    enabled = data.get("enabled", defaults["enabled"])
    if not isinstance(enabled, bool):
        raise ValueError("geometry prior enabled must be a boolean")
    attenuation_in = data.get("attenuation_db") or {}
    if not isinstance(attenuation_in, Mapping):
        raise ValueError("geometry prior attenuation_db must be a mapping")
    attenuation = {}
    for name in ATTENUATION_CLASSES:
        attenuation[name] = _number(
            attenuation_in.get(name, defaults["attenuation_db"][name]),
            f"attenuation_db.{name}",
            0.0,
            40.0,
        )
    return {
        "enabled": enabled,
        "strength_windows": _number(
            data.get("strength_windows", defaults["strength_windows"]),
            "strength_windows",
            0.5,
            12.0,
        ),
        "distance_scale": _number(
            data.get("distance_scale", defaults["distance_scale"]),
            "distance_scale",
            0.5,
            5.0,
        ),
        "path_loss_exponent": _number(
            data.get(
                "path_loss_exponent", defaults["path_loss_exponent"]
            ),
            "path_loss_exponent",
            1.5,
            5.0,
        ),
        "sigma_log10": _number(
            data.get("sigma_log10", defaults["sigma_log10"]),
            "sigma_log10",
            0.2,
            0.7,
        ),
        "attenuation_db": attenuation,
    }


def prior_weight(strength_windows: float, measured_windows: int) -> float:
    """Capped geometry influence beside measured calibration."""
    if measured_windows <= 0:
        return 1.0
    return min(
        MAX_PRIOR_WEIGHT,
        strength_windows / (strength_windows + measured_windows),
    )


def _point_in_ring(point: tuple[float, float], ring: Sequence) -> bool:
    x, y = point
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        if (y1 > y) != (y2 > y):
            if x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                inside = not inside
    return inside


def _centroid(ring: Sequence) -> tuple[float, float]:
    area2 = 0.0
    cx = 0.0
    cy = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        cross = x1 * y2 - x2 * y1
        area2 += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    if abs(area2) < 1e-12:
        points = list(ring[:-1]) or list(ring)
        return (
            sum(p[0] for p in points) / len(points),
            sum(p[1] for p in points) / len(points),
        )
    return cx / (3.0 * area2), cy / (3.0 * area2)


def polygon_sample_points(room: Any, z: float) -> list[tuple[float, float, float]]:
    """Deterministic interior samples, spread across the room polygon."""
    exterior = room.polygon_exterior
    holes = room.polygon_holes
    xs = [p[0] for p in exterior]
    ys = [p[1] for p in exterior]
    candidates: list[tuple[float, float]] = []
    centroid = _centroid(exterior)
    if _point_in_ring(centroid, exterior) and not any(
        _point_in_ring(centroid, hole) for hole in holes
    ):
        candidates.append(centroid)
    steps = 17
    for ix in range(steps):
        x = min(xs) + (max(xs) - min(xs)) * (ix + 0.5) / steps
        for iy in range(steps):
            y = min(ys) + (max(ys) - min(ys)) * (iy + 0.5) / steps
            point = (x, y)
            if _point_in_ring(point, exterior) and not any(
                _point_in_ring(point, hole) for hole in holes
            ):
                candidates.append(point)
    if not candidates:
        candidates = [centroid]
    # Farthest-point selection: deterministic spread, centroid first.
    selected = [candidates[0]]
    while len(selected) < min(9, len(candidates)):
        nxt = max(
            candidates,
            key=lambda p: min(
                (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 for q in selected
            ),
        )
        if nxt in selected:
            break
        selected.append(nxt)
    return [(x, y, z) for x, y in selected]


def _orientation(a, b, c) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segment_intersection(a, b, c, d) -> tuple[float, float] | None:
    """Intersection point of segments a-b and c-d, endpoints included."""
    r = (b[0] - a[0], b[1] - a[1])
    s = (d[0] - c[0], d[1] - c[1])
    denom = r[0] * s[1] - r[1] * s[0]
    qp = (c[0] - a[0], c[1] - a[1])
    if abs(denom) < 1e-12:
        # Parallel/collinear travel along a wall is not a crossing.
        return None
    t = (qp[0] * s[1] - qp[1] * s[0]) / denom
    u = (qp[0] * r[1] - qp[1] * r[0]) / denom
    if 0.0 < t < 1.0 and 0.0 <= u <= 1.0:
        return a[0] + t * r[0], a[1] + t * r[1]
    return None


def _attenuation_for(
    raw: Mapping, settings: Mapping, *, opening: bool = False
) -> tuple[float, str, str]:
    estimate = raw.get("attenuation_db_estimate")
    cls = str(raw.get("attenuation_class") or "unknown")
    if cls not in ATTENUATION_CLASSES:
        cls = "unknown"
    if opening and raw.get("normally_closed") and cls in ("open", "unknown"):
        cls = "light_partition"
    if isinstance(estimate, (int, float)) and not isinstance(estimate, bool):
        return max(0.0, min(40.0, float(estimate))), cls, "map_estimate"
    return float(settings["attenuation_db"][cls]), cls, "setting_estimate"


def _barrier_crossings(
    house: HouseMap,
    proxy: Any,
    point: tuple[float, float, float],
    room: Any,
    settings: Mapping,
) -> tuple[float, list[dict]]:
    start = (proxy.position[0], proxy.position[1])
    end = (point[0], point[1])
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-9:
        return 0.0, []
    raw = house.to_dict()
    openings: list[tuple[tuple[float, float], dict]] = []
    for opening in raw.get("openings") or []:
        if opening.get("placeholder"):
            continue
        hit = _segment_intersection(
            start, end, tuple(opening["start"]), tuple(opening["end"])
        )
        if hit:
            db, cls, source = _attenuation_for(
                opening, settings, opening=True
            )
            openings.append(
                (
                    hit,
                    {
                        "kind": "opening",
                        "id": opening.get("id"),
                        "class": cls,
                        "attenuation_db": round(db, 2),
                        "source": source,
                    },
                )
            )
    crossings: list[dict] = []
    used_openings: set[int] = set()
    for wall in raw.get("walls") or []:
        if wall.get("placeholder"):
            continue
        if wall.get("kind") == "virtual_boundary":
            continue
        hit = _segment_intersection(
            start, end, tuple(wall["start"]), tuple(wall["end"])
        )
        if not hit:
            continue
        # A doorway/opening in the same wall replaces that wall's loss.
        replacement = None
        for index, (opening_hit, row) in enumerate(openings):
            if index in used_openings:
                continue
            if math.hypot(
                hit[0] - opening_hit[0], hit[1] - opening_hit[1]
            ) <= 0.2:
                replacement = (index, row)
                break
        if replacement:
            used_openings.add(replacement[0])
            crossings.append(replacement[1])
        else:
            db, cls, source = _attenuation_for(wall, settings)
            crossings.append(
                {
                    "kind": "wall",
                    "id": wall.get("id"),
                    "class": cls,
                    "attenuation_db": round(db, 2),
                    "source": source,
                }
            )
    for index, (_hit, row) in enumerate(openings):
        if index not in used_openings:
            crossings.append(row)

    # Floor slabs between proxy and room levels. The slab class on a
    # floor describes the assembly above that floor.
    floors = {floor.id: floor for floor in house.floors}
    room_floor = floors.get(room.floor_id)
    proxy_floor = floors.get(proxy.floor_id or "")
    if room_floor and proxy_floor and not room_floor.placeholder \
            and not proxy_floor.placeholder:
        low = min(room_floor.level, proxy_floor.level)
        high = max(room_floor.level, proxy_floor.level)
        by_level = {floor.level: floor for floor in house.floors}
        for level in range(low, high):
            floor = by_level.get(level)
            if floor is None or floor.placeholder:
                db = float(settings["attenuation_db"]["unknown"])
                crossings.append(
                    {
                        "kind": "floor_slab",
                        "id": None,
                        "class": "unknown",
                        "attenuation_db": round(db, 2),
                        "source": "setting_estimate",
                    }
                )
            else:
                db, cls, source = _attenuation_for(floor.raw, settings)
                # _attenuation_for reads attenuation_class; floors use
                # slab_* field names.
                cls = str(floor.raw.get("slab_attenuation_class") or "unknown")
                if cls not in ATTENUATION_CLASSES:
                    cls = "unknown"
                estimate = floor.raw.get("slab_attenuation_db_estimate")
                if isinstance(estimate, (int, float)) and not isinstance(
                    estimate, bool
                ):
                    db = max(0.0, min(40.0, float(estimate)))
                    source = "map_estimate"
                else:
                    db = float(settings["attenuation_db"][cls])
                    source = "setting_estimate"
                crossings.append(
                    {
                        "kind": "floor_slab",
                        "id": floor.id,
                        "class": cls,
                        "attenuation_db": round(db, 2),
                        "source": source,
                    }
                )
    elif abs(point[2] - proxy.position[2]) >= 2.0:
        slabs = max(1, round(abs(point[2] - proxy.position[2]) / 2.7))
        for _ in range(slabs):
            db = float(settings["attenuation_db"]["unknown"])
            crossings.append(
                {
                    "kind": "floor_slab",
                    "id": None,
                    "class": "unknown",
                    "attenuation_db": round(db, 2),
                    "source": "setting_estimate",
                }
            )
    return sum(row["attenuation_db"] for row in crossings), crossings


def detection_probability(expected_ft: float) -> float:
    return 0.03 + 0.94 / (1.0 + math.exp((expected_ft - 70.0) / 18.0))


def compute_geometry_priors(
    house_map: HouseMap | Mapping | str | None,
    *,
    areas: Mapping[str, Mapping] | None = None,
    selected_area_ids: Sequence[str] | None = None,
    live_proxies: Mapping[str, str] | None = None,
    settings: Mapping | None = None,
    measured_windows_by_area: Mapping[str, int] | None = None,
) -> dict:
    """Compute prior rows and classifier-ready spot models.

    ``live_proxies`` maps live classifier proxy key -> display name.
    Matching is exact scanner id first, then exact unique display name.
    Returned ``models_by_room`` is keyed by HA area name because that is
    the measured calibration room key.
    """
    cfg = validate_geometry_settings(settings)
    result: dict[str, Any] = {
        "status": "no_map",
        "enabled": cfg["enabled"],
        "settings": cfg,
        "rows": [],
        "rooms": [],
        "models_by_room": {},
        "warnings": [],
        "placeholder_count": 0,
        "eligible_rooms": 0,
        "eligible_proxies": 0,
        "matched_proxies": 0,
        "blocked_rows": 0,
    }
    if house_map is None:
        result["warnings"].append(
            "No measured house map imported; geometry priors are inactive."
        )
        return result
    house = (
        house_map
        if isinstance(house_map, HouseMap)
        else parse_house_map(house_map)
    )
    result["placeholder_count"] = house.placeholder_count
    result["map_id"] = house.map_id
    result["frame_id"] = house.frame_id
    result["revision"] = house.revision
    if not cfg["enabled"]:
        result["status"] = "disabled"
        result["warnings"].append("Geometry priors are disabled in settings.")
        return result

    origin = (house.coordinate_system.get("origin") or {})
    origin_placeholder = bool(origin.get("placeholder"))
    areas = areas or {}
    area_by_name = {
        str(info.get("name")): area_id
        for area_id, info in areas.items()
        if info.get("name")
    }
    selected = set(selected_area_ids or ())
    live_proxies = dict(live_proxies or {})
    live_by_name: dict[str, list[str]] = {}
    for key, name in live_proxies.items():
        live_by_name.setdefault(name, []).append(key)

    floors = {floor.id: floor for floor in house.floors}
    spots_by_room: dict[str, list[Any]] = {}
    for spot in house.calibration_spots:
        spots_by_room.setdefault(spot.room_id, []).append(spot)

    room_rows: dict[str, dict] = {}
    models: dict[str, list[dict]] = {}
    eligible_proxy_ids: set[str] = set()
    matched_proxy_ids: set[str] = set()

    for room in house.rooms:
        area_id = room.ha_area_id
        if area_id and areas and area_id not in areas:
            area_id = None
        if not area_id:
            hint = room.raw.get("ha_area_name_hint") or room.name
            area_id = area_by_name.get(str(hint)) or area_by_name.get(room.name)
        if selected and area_id not in selected:
            continue
        area_name = (
            str((areas.get(area_id) or {}).get("name") or room.name)
            if area_id
            else room.name
        )
        floor = floors.get(room.floor_id)
        room_blocked: list[str] = []
        if origin_placeholder:
            room_blocked.append("placeholder_origin")
        if room.placeholder:
            room_blocked.append("placeholder_room")
        if floor is None or floor.placeholder:
            room_blocked.append("placeholder_floor")
        if not area_id:
            room_blocked.append("unmatched_area")

        measured = int((measured_windows_by_area or {}).get(area_id or "", 0))
        room_summary = room_rows.setdefault(
            area_id or room.id,
            {
                "area_id": area_id,
                "room": area_name,
                "map_room_id": room.id,
                "floor": floor.name if floor else None,
                "measured_windows": measured,
                "prior_strength_windows": cfg["strength_windows"],
                "prior_weight": round(
                    prior_weight(cfg["strength_windows"], measured), 4
                ),
                "geometry_only": measured == 0,
                "eligible": False,
                "blocked_reasons": list(room_blocked),
                "spots": 0,
                "proxies": 0,
            },
        )

        measured_spots = [
            spot
            for spot in spots_by_room.get(room.id, [])
            if not spot.placeholder
        ]
        if measured_spots:
            representative = [
                (spot.label, [tuple(float(c) for c in spot.position)])
                for spot in measured_spots
            ]
        elif floor is not None:
            representative = [
                (
                    "floorplan room",
                    polygon_sample_points(room, floor.elevation_m + 1.0),
                )
            ]
        else:
            representative = []

        for proxy in house.proxies:
            live_key = None
            match = "unmatched"
            if proxy.ha_scanner_id and proxy.ha_scanner_id in live_proxies:
                live_key = proxy.ha_scanner_id
                match = "scanner_id"
            elif len(live_by_name.get(proxy.name, [])) == 1:
                live_key = live_by_name[proxy.name][0]
                match = "exact_name"
            elif len(live_by_name.get(proxy.name, [])) > 1:
                match = "ambiguous_name"
            blocked = list(room_blocked)
            if proxy.placeholder:
                blocked.append("placeholder_proxy")
            proxy_floor = floors.get(proxy.floor_id or "")
            if proxy.floor_id and (
                proxy_floor is None or proxy_floor.placeholder
            ):
                blocked.append("placeholder_proxy_floor")
            for spot_label, points in representative:
                base_row = {
                    "area_id": area_id,
                    "room": area_name,
                    "map_room_id": room.id,
                    "floor": floor.name if floor else None,
                    "spot": spot_label,
                    "proxy": proxy.name,
                    "map_proxy_id": proxy.id,
                    "proxy_match": match,
                    "matched": live_key is not None,
                    "eligible": not blocked,
                    "blocked_reasons": blocked,
                    "measured_windows": measured,
                    "prior_weight": room_summary["prior_weight"],
                }
                if blocked:
                    result["rows"].append(
                        {
                            **base_row,
                            "physical_distance_ft": None,
                            "expected_distance_ft": None,
                            "detection_probability": None,
                            "attenuation_db": None,
                            "crossings": [],
                        }
                    )
                    result["blocked_rows"] += 1
                    continue

                physical_ft: list[float] = []
                expected_ft: list[float] = []
                attenuations: list[float] = []
                crossing_rows: list[dict] = []
                vertical_ft: list[float] = []
                for point in points:
                    distance_m = math.dist(proxy.position, point)
                    physical = max(distance_m * FEET_PER_METER, 1.0)
                    attenuation, crossings = _barrier_crossings(
                        house, proxy, point, room, cfg
                    )
                    expected = physical * cfg["distance_scale"] * (
                        10.0
                        ** (
                            attenuation
                            / (10.0 * cfg["path_loss_exponent"])
                        )
                    )
                    physical_ft.append(physical)
                    expected_ft.append(min(max(expected, 1.0), 150.0))
                    attenuations.append(attenuation)
                    crossing_rows.extend(crossings)
                    vertical_ft.append(
                        abs(point[2] - proxy.position[2]) * FEET_PER_METER
                    )
                # Representative value is the geometric mean: classifier
                # feature is log-distance, so average in that domain.
                log_expected = [
                    distance_feature(value) for value in expected_ft
                ]
                mean_log = sum(log_expected) / len(log_expected)
                spread = math.sqrt(
                    sum((value - mean_log) ** 2 for value in log_expected)
                    / len(log_expected)
                )
                attenuation_mean = sum(attenuations) / len(attenuations)
                sigma = min(
                    0.65,
                    max(
                        0.30,
                        math.sqrt(
                            cfg["sigma_log10"] ** 2
                            + spread**2
                            + (0.012 * attenuation_mean) ** 2
                        ),
                    ),
                )
                expected_rep = 10.0**mean_log
                detection = detection_probability(expected_rep)
                # Unique crossing summary; counts preserve repeated
                # sample-point evidence without a huge payload.
                crossing_counts: dict[tuple, dict] = {}
                for crossing in crossing_rows:
                    key = (
                        crossing["kind"],
                        crossing["id"],
                        crossing["class"],
                        crossing["attenuation_db"],
                    )
                    row = crossing_counts.setdefault(
                        key, {**crossing, "sample_count": 0}
                    )
                    row["sample_count"] += 1
                row = {
                    **base_row,
                    "sample_points": len(points),
                    "physical_distance_ft": round(
                        math.exp(
                            sum(math.log(v) for v in physical_ft)
                            / len(physical_ft)
                        ),
                        2,
                    ),
                    "physical_distance_min_ft": round(min(physical_ft), 2),
                    "physical_distance_max_ft": round(max(physical_ft), 2),
                    "vertical_distance_ft": round(
                        sum(vertical_ft) / len(vertical_ft), 2
                    ),
                    "attenuation_db": round(attenuation_mean, 2),
                    "crossings": sorted(
                        crossing_counts.values(),
                        key=lambda c: (c["kind"], str(c["id"])),
                    ),
                    "expected_distance_ft": round(expected_rep, 2),
                    "sigma_log10": round(sigma, 4),
                    "detection_probability": round(detection, 4),
                }
                result["rows"].append(row)
                eligible_proxy_ids.add(proxy.id)
                if live_key is not None:
                    matched_proxy_ids.add(proxy.id)
                    room_models = models.setdefault(area_name, [])
                    spot_model = next(
                        (s for s in room_models if s["spot"] == spot_label),
                        None,
                    )
                    if spot_model is None:
                        spot_model = {
                            "spot": spot_label,
                            "strength_windows": cfg["strength_windows"],
                            "proxies": {},
                        }
                        room_models.append(spot_model)
                    spot_model["proxies"][live_key] = {
                        "mean": mean_log,
                        "sigma": sigma,
                        "detection_rate": detection,
                        "expected_distance_ft": expected_rep,
                        "physical_distance_ft": row["physical_distance_ft"],
                        "attenuation_db": attenuation_mean,
                    }
                room_summary["eligible"] = True
                room_summary["spots"] = max(
                    room_summary["spots"], len(representative)
                )
                room_summary["proxies"] = len(
                    {
                        r["map_proxy_id"]
                        for r in result["rows"]
                        if r["area_id"] == area_id and r["eligible"]
                    }
                )

    result["rooms"] = sorted(
        room_rows.values(), key=lambda r: (r["room"].lower(), r["map_room_id"])
    )
    result["models_by_room"] = models
    result["eligible_rooms"] = sum(
        1 for room in result["rooms"] if room["eligible"]
    )
    result["eligible_proxies"] = len(eligible_proxy_ids)
    result["matched_proxies"] = len(matched_proxy_ids)
    if origin_placeholder:
        result["status"] = "placeholder_blocked"
        result["warnings"].append(
            "Placeholder map origin: geometry priors are blocked and no "
            "placeholder distance is used."
        )
    elif result["eligible_rooms"] and models:
        result["status"] = "ready"
    elif result["eligible_rooms"]:
        result["status"] = "unmatched_proxies"
        result["warnings"].append(
            "Geometry is measured, but no map proxy matches a live proxy "
            "by scanner id or unique exact name."
        )
    elif house.placeholder_count:
        result["status"] = "placeholder_blocked"
        result["warnings"].append(
            "Placeholder geometry is blocked; import measured geometry "
            "before priors can run."
        )
    else:
        result["status"] = "no_eligible_geometry"
    if result["blocked_rows"]:
        result["warnings"].append(
            f"{result['blocked_rows']} room/proxy/spot row(s) blocked; "
            "blocked rows do not seed the classifier."
        )
    return result


def public_geometry_payload(result: Mapping) -> dict:
    """Panel-safe payload: no live proxy keys or scanner addresses."""
    return {
        key: value
        for key, value in result.items()
        if key != "models_by_room"
    }
