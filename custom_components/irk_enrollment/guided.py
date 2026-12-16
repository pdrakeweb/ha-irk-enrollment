"""Guided calibration and transition wizard state. Pure Python.

The panel drives one persisted run at a time. Calibration captures use
the existing calibration store; this module owns sequencing, route
planning, ground-truth labels, scoring, and readiness summaries.
No device key, proxy address, or key material is included in panel or
export payloads: the tracker replaces ``device_key`` with an index.
"""

from __future__ import annotations

import copy
import math
import statistics
import uuid
from collections import Counter, deque
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

SCHEMA_VERSION = 1
MAX_RUNS = 100
MAX_ITEMS = 500
MAX_EVENTS = 2000
MAX_SAMPLES = 10000
CARRY_POSITIONS = ("pocket", "hand", "desk", "charger", "other")
DOOR_STATES = ("as_found", "open", "closed", "not_applicable")
DEFAULT_SPOTS = ("center", "far corner", "occupied")
DEFAULT_THRESHOLDS = {
    "windows_per_room_min": 8,
    "confirmed_accuracy_min_pct": 90.0,
    "credible_coverage_min_pct": 90.0,
    "credible_coverage_max_pct": 95.0,
    "confident_wrong_max_pct": 5.0,
    "flap_per_hour_max": 1.0,
    "transition_latency_median_max_seconds": 45.0,
    "transition_latency_p90_max_seconds": 90.0,
    "impossible_transitions_max": 0,
    "edge_coverage_min_pct": 100.0,
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any, field: str, *, max_len: int = 120, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError(f"{field} is required")
    text = value.strip()
    if len(text) > max_len:
        raise ValueError(f"{field} is too long")
    return text


def _number(value: Any, field: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a number")
    number = float(value)
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError(f"{field} is out of range")
    return number


def _int(value: Any, field: str, low: int, high: int) -> int:
    return int(_number(value, field, low, high))


def validate_thresholds(data: Any) -> dict:
    if data is None:
        return dict(DEFAULT_THRESHOLDS)
    if not isinstance(data, Mapping):
        raise ValueError("thresholds must be a mapping")
    out = dict(DEFAULT_THRESHOLDS)
    ranges = {
        "windows_per_room_min": (0, 1000),
        "confirmed_accuracy_min_pct": (0, 100),
        "credible_coverage_min_pct": (0, 100),
        "credible_coverage_max_pct": (0, 100),
        "confident_wrong_max_pct": (0, 100),
        "flap_per_hour_max": (0, 1000),
        "transition_latency_median_max_seconds": (0, 3600),
        "transition_latency_p90_max_seconds": (0, 3600),
        "impossible_transitions_max": (0, 1000),
        "edge_coverage_min_pct": (0, 100),
    }
    for key, (low, high) in ranges.items():
        if key in data:
            value = _number(data[key], key, low, high)
            out[key] = int(value) if key.endswith(("_min", "_max")) and "pct" not in key and "hour" not in key and "seconds" not in key else value
    if out["credible_coverage_min_pct"] > out["credible_coverage_max_pct"]:
        raise ValueError("credible coverage minimum exceeds maximum")
    return out


def empty_store() -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "runs": [],
        "thresholds": dict(DEFAULT_THRESHOLDS),
    }


def _clean_sample(raw: Any) -> dict:
    if not isinstance(raw, Mapping):
        raise ValueError("guided sample must be a mapping")
    belief_in = raw.get("belief") or {}
    if not isinstance(belief_in, Mapping) or len(belief_in) > 200:
        raise ValueError("guided sample belief invalid")
    belief = {}
    for area_id, prob in belief_in.items():
        belief[_text(area_id, "belief area", max_len=128)] = round(
            _number(prob, "belief probability", 0, 1), 4
        )
    credible_in = raw.get("credible_area_ids") or []
    if not isinstance(credible_in, list) or len(credible_in) > 200:
        raise ValueError("guided sample credible set invalid")
    return {
        "ts": _number(raw.get("ts"), "sample ts", 0, 4102444800),
        "phase": _text(raw.get("phase"), "sample phase", max_len=40),
        "item_id": _text(raw.get("item_id"), "sample item", required=False),
        "truth_area_id": _text(raw.get("truth_area_id"), "truth area", required=False) or None,
        "confirmed_area_id": _text(raw.get("confirmed_area_id"), "confirmed area", required=False) or None,
        "belief": belief,
        "credible_area_ids": [
            _text(v, "credible area", max_len=128) for v in credible_in
        ],
        "status": _text(raw.get("status"), "sample status", max_len=40, required=False) or "unknown",
        "proxies_heard": _int(raw.get("proxies_heard", 0), "proxies heard", 0, 100),
        "nearest_proxy": _text(raw.get("nearest_proxy"), "nearest proxy", required=False) or None,
    }


def _clean_item(raw: Any) -> dict:
    if not isinstance(raw, Mapping):
        raise ValueError("guided item must be a mapping")
    allowed = {
        "id", "kind", "status", "area_id", "room", "spot", "session_id", "session_ids",
        "windows", "heard_windows", "proxies_heard", "error", "devices_result",
        "from_area_id", "to_area_id", "from_room", "to_room", "edge",
        "repeat", "threshold_at", "arrival_at", "latency_seconds",
        "arrival_latency_seconds", "started_at", "finished_at",
    }
    item = {k: copy.deepcopy(v) for k, v in raw.items() if k in allowed}
    item["id"] = _text(item.get("id"), "item id")
    item["kind"] = _text(item.get("kind"), "item kind", max_len=30)
    if item["kind"] not in ("spot", "leg", "relocate"):
        raise ValueError("guided item kind invalid")
    item["status"] = _text(item.get("status"), "item status", max_len=30)
    session_ids = item.get("session_ids") or []
    if not isinstance(session_ids, list) or len(session_ids) > 50:
        raise ValueError("guided item session ids invalid")
    item["session_ids"] = [_text(v, "session id") for v in session_ids]
    devices_result_in = item.get("devices_result") or []
    if not isinstance(devices_result_in, list) or len(devices_result_in) > 50:
        raise ValueError("guided item devices result invalid")
    devices_result = []
    for row in devices_result_in:
        if not isinstance(row, Mapping):
            raise ValueError("guided item devices result invalid")
        index = row.get("index")
        devices_result.append({
            "index": (
                _int(index, "device index", 0, 1000)
                if index is not None else None
            ),
            "person_label": _text(
                row.get("person_label"), "person label", required=False
            ),
            "device_label": _text(
                row.get("device_label"), "device label", required=False
            ),
            "heard_windows": _int(
                row.get("heard_windows", 0), "heard windows", 0, 100000
            ),
            "windows": _int(row.get("windows", 0), "windows", 0, 100000),
        })
    item["devices_result"] = devices_result
    if item["status"] not in ("pending", "current", "done", "skipped", "error"):
        raise ValueError("guided item status invalid")
    return item


def _clean_run(raw: Any) -> dict:
    if not isinstance(raw, Mapping):
        raise ValueError("guided run must be a mapping")
    run_type = _text(raw.get("type"), "run type", max_len=30)
    if run_type not in ("calibration", "transition"):
        raise ValueError("guided run type invalid")
    status = _text(raw.get("status"), "run status", max_len=30)
    if status not in ("active", "paused", "completed", "abandoned"):
        raise ValueError("guided run status invalid")
    items_in = raw.get("items") or []
    events_in = raw.get("events") or []
    samples_in = raw.get("samples") or []
    if not isinstance(items_in, list) or len(items_in) > MAX_ITEMS:
        raise ValueError("guided items invalid")
    if not isinstance(events_in, list) or len(events_in) > MAX_EVENTS:
        raise ValueError("guided events invalid")
    if not isinstance(samples_in, list) or len(samples_in) > MAX_SAMPLES:
        raise ValueError("guided samples invalid")
    config = raw.get("config") or {}
    if not isinstance(config, Mapping):
        raise ValueError("guided config invalid")
    events = []
    for event in events_in:
        if not isinstance(event, Mapping):
            raise ValueError("guided event invalid")
        events.append({
            "ts": _number(event.get("ts"), "event ts", 0, 4102444800),
            "kind": _text(event.get("kind"), "event kind", max_len=60),
            "item_id": _text(event.get("item_id"), "event item", required=False) or None,
            "detail": _text(event.get("detail"), "event detail", max_len=240, required=False),
        })
    devices_in = raw.get("devices") or []
    if not isinstance(devices_in, list) or len(devices_in) > 50:
        raise ValueError("guided devices invalid")
    devices = []
    for row in devices_in:
        if not isinstance(row, Mapping):
            raise ValueError("guided device invalid")
        devices.append({
            "device_key": _text(row.get("device_key"), "device key", max_len=256),
            "person_label": _text(row.get("person_label"), "person label", required=False),
            "device_label": _text(row.get("device_label"), "device label", required=False),
        })
    if not devices and raw.get("device_key"):
        devices = [{
            "device_key": _text(raw.get("device_key"), "device key", max_len=256),
            "person_label": _text(raw.get("person_label"), "person label", required=False),
            "device_label": _text(raw.get("device_label"), "device label", required=False),
        }]
    return {
        "id": _text(raw.get("id"), "run id"),
        "type": run_type,
        "status": status,
        "phase": _text(raw.get("phase"), "run phase", max_len=40),
        "device_key": devices[0]["device_key"] if devices else _text(raw.get("device_key"), "device key", max_len=256),
        "devices": devices,
        "person_label": devices[0]["person_label"] if devices else _text(raw.get("person_label"), "person label", required=False),
        "device_label": devices[0]["device_label"] if devices else _text(raw.get("device_label"), "device label", required=False),
        "created_at": _text(raw.get("created_at"), "created at", required=False),
        "updated_at": _text(raw.get("updated_at"), "updated at", required=False),
        "current_index": _int(raw.get("current_index", 0), "current index", 0, MAX_ITEMS),
        "config": copy.deepcopy(dict(config)),
        "items": [_clean_item(item) for item in items_in],
        "events": events,
        "samples": [_clean_sample(sample) for sample in samples_in],
        "paused_from": _text(raw.get("paused_from"), "paused phase", max_len=40, required=False) or None,
        "phase_deadline_epoch": (
            _number(raw["phase_deadline_epoch"], "phase deadline", 0, 4102444800)
            if raw.get("phase_deadline_epoch") is not None else None
        ),
        "phase_remaining_seconds": (
            _number(raw["phase_remaining_seconds"], "phase remaining", 0, 3600)
            if raw.get("phase_remaining_seconds") is not None else None
        ),
        "last_result": copy.deepcopy(raw.get("last_result")) if isinstance(raw.get("last_result"), Mapping) else None,
        "error": _text(raw.get("error"), "run error", max_len=300, required=False) or None,
        "score": copy.deepcopy(raw.get("score")) if isinstance(raw.get("score"), Mapping) else None,
    }


def validate_store(data: Any) -> dict:
    if not isinstance(data, Mapping) or data.get("schema") != SCHEMA_VERSION:
        raise ValueError("unsupported guided schema")
    runs = data.get("runs") or []
    if not isinstance(runs, list) or len(runs) > MAX_RUNS:
        raise ValueError("guided runs invalid")
    return {
        "schema": SCHEMA_VERSION,
        "runs": [_clean_run(run) for run in runs],
        "thresholds": validate_thresholds(data.get("thresholds")),
    }


def validate_calibration_request(data: Mapping, selected_area_ids: Iterable[str]) -> dict:
    selected = list(dict.fromkeys(selected_area_ids))
    if not selected:
        raise ValueError("select locating areas in Setup Wizard first")
    area_ids_in = data.get("area_ids") or selected
    if not isinstance(area_ids_in, list) or not area_ids_in:
        raise ValueError("choose at least one room")
    area_ids = []
    for raw in area_ids_in:
        area_id = _text(raw, "area id", max_len=128)
        if area_id not in selected:
            raise ValueError(f"room is not in selected locating areas: {area_id}")
        if area_id not in area_ids:
            area_ids.append(area_id)
    spots_in = data.get("spots") or list(DEFAULT_SPOTS)
    if not isinstance(spots_in, list) or not spots_in or len(spots_in) > 12:
        raise ValueError("choose at least one spot")
    spots = []
    for raw in spots_in:
        spot = _text(raw, "spot", max_len=80)
        if spot.lower() not in [s.lower() for s in spots]:
            spots.append(spot)
    carry = _text(data.get("carry") or "pocket", "carry", max_len=30)
    door = _text(data.get("door") or "as_found", "door", max_len=30)
    if carry not in CARRY_POSITIONS:
        raise ValueError("carry position invalid")
    if door not in DOOR_STATES:
        raise ValueError("door state invalid")
    return {
        "area_ids": area_ids,
        "spots": spots,
        "duration_seconds": _int(data.get("duration_seconds", 30), "duration", 15, 300),
        "settle_seconds": _int(data.get("settle_seconds", 10), "settle", 0, 60),
        "carry": carry,
        "door": door,
        "pass_label": _text(data.get("pass_label") or "Pass A", "pass label", max_len=80),
    }


def validate_transition_request(data: Mapping, selected_area_ids: Iterable[str]) -> dict:
    selected = list(dict.fromkeys(selected_area_ids))
    if len(selected) < 2:
        raise ValueError("select at least two locating areas in Setup Wizard first")
    start = _text(data.get("start_area_id") or selected[0], "start area", max_len=128)
    if start not in selected:
        raise ValueError("start room is not in selected locating areas")
    carry = _text(data.get("carry") or "pocket", "carry", max_len=30)
    door = _text(data.get("door") or "as_found", "door", max_len=30)
    if carry not in CARRY_POSITIONS or door not in DOOR_STATES:
        raise ValueError("carry or door state invalid")
    return {
        "start_area_id": start,
        "dwell_seconds": _int(data.get("dwell_seconds", 30), "dwell", 10, 180),
        "carry": carry,
        "door": door,
        "pass_label": _text(data.get("pass_label") or "Pass A", "pass label", max_len=80),
        "repeat_reverse": bool(data.get("repeat_reverse", False)),
    }


def new_calibration_run(device: Mapping, config: Mapping, area_names: Mapping[str, str]) -> dict:
    items = []
    for area_id in config["area_ids"]:
        for spot in config["spots"]:
            items.append({
                "id": uuid.uuid4().hex,
                "kind": "spot",
                "status": "pending",
                "area_id": area_id,
                "room": area_names.get(area_id, area_id),
                "spot": spot,
                "session_id": None,
                "session_ids": [],
                "devices_result": [],
                "windows": 0,
                "heard_windows": 0,
                "proxies_heard": 0,
                "error": None,
            })
    return _new_run("calibration", device, config, items, "move")


def _new_run(run_type: str, device: Mapping | list[Mapping], config: Mapping, items: list[dict], phase: str) -> dict:
    devices = list(device) if isinstance(device, list) else [device]
    device = devices[0]
    now = _now_iso()
    if items:
        items[0]["status"] = "current"
    return {
        "id": uuid.uuid4().hex,
        "type": run_type,
        "status": "active",
        "phase": phase,
        "device_key": device["device_key"],
        "devices": [{
            "device_key": row["device_key"],
            "person_label": row.get("person_label", ""),
            "device_label": row.get("device_label", ""),
        } for row in devices],
        "person_label": device.get("person_label", ""),
        "device_label": device.get("device_label", ""),
        "created_at": now,
        "updated_at": now,
        "current_index": 0,
        "config": copy.deepcopy(dict(config)),
        "items": items,
        "events": [],
        "samples": [],
        "paused_from": None,
        "phase_deadline_epoch": None,
        "phase_remaining_seconds": None,
        "last_result": None,
        "error": None,
        "score": None,
    }


def _adjacency(edges: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    graph: dict[str, list[str]] = {}
    for a, b in edges:
        graph.setdefault(a, []).append(b)
        graph.setdefault(b, []).append(a)
    for neighbors in graph.values():
        neighbors.sort()
    return graph


def _path(graph: Mapping[str, list[str]], start: str, goal: str) -> list[str] | None:
    if start == goal:
        return [start]
    queue = deque([start])
    parent: dict[str, str | None] = {start: None}
    while queue:
        node = queue.popleft()
        for neighbor in graph.get(node, []):
            if neighbor in parent:
                continue
            parent[neighbor] = node
            if neighbor == goal:
                path = [goal]
                while parent[path[-1]] is not None:
                    path.append(parent[path[-1]])  # type: ignore[arg-type]
                return list(reversed(path))
            queue.append(neighbor)
    return None


def build_transition_items(
    edges: Iterable[tuple[str, str]],
    area_names: Mapping[str, str],
    start_area_id: str,
    *,
    repeat_reverse: bool = False,
) -> list[dict]:
    """Route covering every confirmed edge at least once where possible.

    Desired directed traversals are visited greedily by shortest path.
    Path legs are real scored legs and can satisfy desired traversals.
    Disconnected components get an unscored relocate item; no connection
    is invented between components.
    """
    edge_list = sorted({tuple(sorted(edge)) for edge in edges if edge[0] != edge[1]})
    if not edge_list:
        raise ValueError("confirm room connections in Setup Wizard first")
    graph = _adjacency(edge_list)
    desired: set[tuple[str, str]] = set()
    for a, b in edge_list:
        desired.add((a, b))
        if repeat_reverse:
            desired.add((b, a))
    # Without reverse repeats, either direction satisfies the edge.
    covered_undirected: set[tuple[str, str]] = set()
    items: list[dict] = []
    current = start_area_id
    if current not in graph:
        # Start room has no confirmed connection: relocate to the first
        # connected room rather than inventing a leg from it.
        target = edge_list[0][0]
        items.append(_relocate_item(current, target, area_names))
        current = target

    def satisfied(a: str, b: str) -> bool:
        if repeat_reverse:
            return (a, b) in desired and (a, b) not in remaining
        return tuple(sorted((a, b))) in covered_undirected

    remaining = set(desired)
    guard = 0
    while remaining:
        guard += 1
        if guard > 10000:
            raise ValueError("transition route could not be built")
        candidates = []
        for a, b in remaining:
            path = _path(graph, current, a)
            if path is not None:
                candidates.append((len(path) - 1, a, b, path))
        if not candidates:
            # Next disconnected component.
            a, b = sorted(remaining)[0]
            items.append(_relocate_item(current, a, area_names))
            current = a
            continue
        candidates.sort()
        _, _, _, path = candidates[0]
        # Walk the shortest path, then the desired leg itself. If the
        # path already traverses a desired leg, it is scored once.
        route_nodes = list(path)
        # Append target of the chosen desired traversal.
        chosen_a, chosen_b = candidates[0][1], candidates[0][2]
        if route_nodes[-1] != chosen_a:
            route_nodes.append(chosen_a)
        route_nodes.append(chosen_b)
        for a, b in zip(route_nodes, route_nodes[1:]):
            if a == b:
                continue
            repeat = satisfied(a, b)
            items.append(_leg_item(a, b, area_names, repeat=repeat))
            if repeat_reverse:
                remaining.discard((a, b))
            else:
                covered_undirected.add(tuple(sorted((a, b))))
                remaining = {
                    pair for pair in remaining
                    if tuple(sorted(pair)) not in covered_undirected
                }
            current = b
    return items


def _leg_item(a: str, b: str, area_names: Mapping[str, str], *, repeat: bool) -> dict:
    return {
        "id": uuid.uuid4().hex,
        "kind": "leg",
        "status": "pending",
        "from_area_id": a,
        "to_area_id": b,
        "from_room": area_names.get(a, a),
        "to_room": area_names.get(b, b),
        "edge": sorted((a, b)),
        "repeat": repeat,
        "threshold_at": None,
        "arrival_at": None,
        "latency_seconds": None,
        "arrival_latency_seconds": None,
        "started_at": None,
        "finished_at": None,
        "error": None,
    }


def _relocate_item(a: str, b: str, area_names: Mapping[str, str]) -> dict:
    item = _leg_item(a, b, area_names, repeat=False)
    item["kind"] = "relocate"
    item["edge"] = None
    return item


def new_transition_run(
    device: Mapping,
    config: Mapping,
    edges: Iterable[tuple[str, str]],
    area_names: Mapping[str, str],
) -> dict:
    items = build_transition_items(
        edges,
        area_names,
        config["start_area_id"],
        repeat_reverse=bool(config.get("repeat_reverse")),
    )
    phase = "relocate" if items and items[0]["kind"] == "relocate" else "start_dwell"
    return _new_run("transition", device, config, items, phase)


def _pct(numerator: float, denominator: float) -> float | None:
    if not denominator:
        return None
    return round(100.0 * numerator / denominator, 1)


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(pct / 100 * len(ordered)) - 1))
    return round(float(ordered[index]), 1)


def score_transition_run(
    run: Mapping,
    confirmed_edges: Iterable[tuple[str, str]],
    thresholds: Mapping | None = None,
) -> dict:
    thresholds = validate_thresholds(thresholds)
    edge_set = {tuple(sorted(edge)) for edge in confirmed_edges}
    samples = list(run.get("samples") or [])
    dwell = [s for s in samples if s.get("truth_area_id")]
    confirmed_correct = sum(
        1 for s in dwell if s.get("confirmed_area_id") == s["truth_area_id"]
    )
    belief_correct = 0
    credible_hits = 0
    confident_wrong = 0
    confusion: Counter[tuple[str, str]] = Counter()
    per_room: dict[str, dict] = {}
    for sample in dwell:
        truth = sample["truth_area_id"]
        confirmed = sample.get("confirmed_area_id") or "unknown"
        confusion[(truth, confirmed)] += 1
        row = per_room.setdefault(truth, {
            "area_id": truth, "samples": 0, "confirmed_correct": 0,
            "belief_correct": 0, "credible_hits": 0,
        })
        row["samples"] += 1
        if confirmed == truth:
            row["confirmed_correct"] += 1
        belief = sample.get("belief") or {}
        best = max(belief, key=belief.get) if belief else None
        if best == truth:
            belief_correct += 1
            row["belief_correct"] += 1
        if truth in (sample.get("credible_area_ids") or []):
            credible_hits += 1
            row["credible_hits"] += 1
        if sample.get("status") == "known" and best and best != truth:
            confident_wrong += 1
    for row in per_room.values():
        row["confirmed_accuracy_pct"] = _pct(row["confirmed_correct"], row["samples"])
        row["belief_accuracy_pct"] = _pct(row["belief_correct"], row["samples"])
        row["credible_coverage_pct"] = _pct(row["credible_hits"], row["samples"])

    # Flap: confirmed changes inside one dwell item.
    flap = 0
    dwell_seconds = 0.0
    by_item: dict[str, list[dict]] = {}
    for sample in dwell:
        by_item.setdefault((sample.get("item_id") or "", sample["truth_area_id"]), []).append(sample)
    for item_samples in by_item.values():
        item_samples.sort(key=lambda s: s["ts"])
        if item_samples:
            dwell_seconds += max(5.0, item_samples[-1]["ts"] - item_samples[0]["ts"] + 5.0)
        previous = None
        for sample in item_samples:
            current = sample.get("confirmed_area_id")
            if previous and current and current != previous:
                flap += 1
            if current:
                previous = current

    impossible = 0
    previous = None
    for sample in sorted(samples, key=lambda s: s["ts"]):
        current = sample.get("confirmed_area_id")
        if previous and current and current != previous:
            if tuple(sorted((previous, current))) not in edge_set:
                impossible += 1
        if current:
            previous = current

    latencies: list[float] = []
    arrival_latencies: list[float] = []
    per_edge: dict[tuple[str, str], dict] = {}
    for item in run.get("items") or []:
        if item.get("kind") != "leg":
            continue
        edge = tuple(sorted(item.get("edge") or (item["from_area_id"], item["to_area_id"])))
        row = per_edge.setdefault(edge, {
            "edge": list(edge), "legs": 0, "completed": 0,
            "latencies_seconds": [],
        })
        row["legs"] += 1
        if item.get("status") == "done":
            row["completed"] += 1
        threshold = item.get("threshold_at")
        arrival = item.get("arrival_at")
        latency = None
        arrival_latency = None
        if threshold is not None:
            for sample in sorted(samples, key=lambda s: s["ts"]):
                if sample.get("item_id") != item["id"] or sample["ts"] < threshold:
                    continue
                if sample.get("confirmed_area_id") == item["to_area_id"]:
                    latency = round(sample["ts"] - threshold, 1)
                    if arrival is not None:
                        arrival_latency = round(sample["ts"] - arrival, 1)
                    break
        item["latency_seconds"] = latency
        item["arrival_latency_seconds"] = arrival_latency
        if latency is not None:
            latencies.append(latency)
            row["latencies_seconds"].append(latency)
        if arrival_latency is not None:
            arrival_latencies.append(arrival_latency)
    for row in per_edge.values():
        values = row.pop("latencies_seconds")
        row["median_latency_seconds"] = (
            round(statistics.median(values), 1) if values else None
        )
        row["latency_samples"] = len(values)

    metrics = {
        "dwell_samples": len(dwell),
        "confirmed_accuracy_pct": _pct(confirmed_correct, len(dwell)),
        "belief_accuracy_pct": _pct(belief_correct, len(dwell)),
        "credible_coverage_pct": _pct(credible_hits, len(dwell)),
        "confident_wrong_pct": _pct(confident_wrong, len(dwell)),
        "flap_count": flap,
        "flap_per_hour": round(flap * 3600 / dwell_seconds, 2) if dwell_seconds else None,
        "impossible_transitions": impossible,
        "transition_latency_median_seconds": (
            round(statistics.median(latencies), 1) if latencies else None
        ),
        "transition_latency_p90_seconds": _percentile(latencies, 90),
        "arrival_latency_median_seconds": (
            round(statistics.median(arrival_latencies), 1)
            if arrival_latencies else None
        ),
        "latency_samples": len(latencies),
    }
    gates = [
        _gate("Confirmed accuracy", metrics["confirmed_accuracy_pct"], ">=", thresholds["confirmed_accuracy_min_pct"], "%"),
        _gate("Credible coverage", metrics["credible_coverage_pct"], ">=", thresholds["credible_coverage_min_pct"], "%"),
        _gate("Credible coverage upper", metrics["credible_coverage_pct"], "<=", thresholds["credible_coverage_max_pct"], "%"),
        _gate("Confident wrong", metrics["confident_wrong_pct"], "<=", thresholds["confident_wrong_max_pct"], "%"),
        _gate("Flap rate", metrics["flap_per_hour"], "<=", thresholds["flap_per_hour_max"], "/hour"),
        _gate("Transition latency median", metrics["transition_latency_median_seconds"], "<=", thresholds["transition_latency_median_max_seconds"], "s"),
        _gate("Transition latency p90", metrics["transition_latency_p90_seconds"], "<=", thresholds["transition_latency_p90_max_seconds"], "s"),
        _gate("Impossible transitions", metrics["impossible_transitions"], "<=", thresholds["impossible_transitions_max"], ""),
    ]
    return {
        "metrics": metrics,
        "per_room": sorted(per_room.values(), key=lambda r: r["area_id"]),
        "per_edge": sorted(per_edge.values(), key=lambda r: r["edge"]),
        "confusion": [
            {"truth_area_id": truth, "confirmed_area_id": confirmed, "samples": count}
            for (truth, confirmed), count in sorted(confusion.items())
        ],
        "gates": gates,
        "thresholds": thresholds,
    }


def _gate(label: str, value: Any, operator: str, threshold: Any, unit: str) -> dict:
    if value is None:
        passed = None
    elif operator == ">=":
        passed = value >= threshold
    else:
        passed = value <= threshold
    return {
        "label": label,
        "value": value,
        "operator": operator,
        "threshold": threshold,
        "unit": unit,
        "pass": passed,
    }


def _spot_category(spot: str) -> str | None:
    text = spot.strip().lower()
    if text.startswith("center"):
        return "center"
    if text.startswith("far corner") or text == "far":
        return "far corner"
    if any(word in text for word in ("occupied", "bedside", "couch", "desk", "counter", "chair")):
        return "occupied"
    return None


def _room_quality(room_sessions, categories, last_calibrated_at):
    """Calibration quality from measured data only.

    Components (0-100): signal samples vs 18, spot coverage /3,
    proxy coverage/diversity, signal stability (log-distance
    spread), freshness. Classifier confidence/confusion is not
    per-room until a walk test scores it, so it stays None and
    its weight is redistributed, never fabricated.
    """
    samples = [w for s in room_sessions for w in (s.get("windows") or [])]
    total = len(samples)
    if not total:
        return {"score": None, "grade": None, "components": {
            "samples": 0, "spots": 0, "proxy_coverage": None,
            "signal_stability": None, "freshness": None,
            "classifier": None},
            "proxies_heard": 0, "avg_proxies_per_sample": 0,
            "hearing_rate_pct": None, "mean_log_stddev": None}
    per_proxy: dict[str, list[float]] = {}
    heard_counts = []
    for sample in samples:
        distances = sample.get("distances") or {}
        heard = {k: v for k, v in distances.items()
                 if isinstance(v, (int, float)) and v > 0}
        heard_counts.append(len(heard))
        for proxy, dist in heard.items():
            per_proxy.setdefault(proxy, []).append(math.log(dist))
    hearing_rate = sum(1 for c in heard_counts if c > 0) / total
    diversity = min(1.0, len(per_proxy) / 4)
    proxy_coverage = round(100 * (0.5 * hearing_rate + 0.5 * diversity))
    stddevs = [statistics.pstdev(v) for v in per_proxy.values()
               if len(v) >= 2]
    mean_std = statistics.fmean(stddevs) if stddevs else None
    stability = (round(100 * max(0.0, 1 - mean_std / 0.8))
                 if mean_std is not None else None)
    freshness = None
    if last_calibrated_at:
        try:
            when = datetime.fromisoformat(
                str(last_calibrated_at).replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            age_days = max(0.0, (datetime.now(timezone.utc) - when)
                           .total_seconds() / 86400)
            freshness = round(100 if age_days <= 30 else
                              max(0.0, 100 * (180 - age_days) / 150))
        except ValueError:
            freshness = None
    components = {
        "samples": round(100 * min(1.0, total / 18)),
        "spots": round(100 * sum(1 for c in categories.values()
                                 if c > 0) / 3),
        "proxy_coverage": proxy_coverage,
        "signal_stability": stability,
        "freshness": freshness,
        "classifier": None,
    }
    weights = {"samples": 25, "spots": 25, "proxy_coverage": 20,
               "signal_stability": 15, "freshness": 15}
    available = {k: v for k, v in components.items()
                 if k in weights and v is not None}
    score = round(sum(available[k] * weights[k] for k in available)
                  / sum(weights[k] for k in available))
    grade = ("A" if score >= 85 else "B" if score >= 70 else
             "C" if score >= 55 else "D" if score >= 40 else "F")
    return {"score": score, "grade": grade, "components": components,
            "proxies_heard": len(per_proxy),
            "avg_proxies_per_sample": round(
                sum(heard_counts) / total, 2),
            "hearing_rate_pct": round(100 * hearing_rate),
            "mean_log_stddev": (round(mean_std, 3)
                                if mean_std is not None else None)}


def readiness_summary(
    *,
    sessions: Iterable[Mapping],
    runs: Iterable[Mapping],
    selected_area_ids: Iterable[str],
    area_names: Mapping[str, str],
    confirmed_edges: Iterable[tuple[str, str]],
    thresholds: Mapping | None = None,
) -> dict:
    thresholds = validate_thresholds(thresholds)
    sessions = list(sessions)
    runs = list(runs)
    room_rows = []
    for area_id in selected_area_ids:
        room_name = area_names.get(area_id, area_id)
        room_sessions = [
            s for s in sessions
            if s.get("room") == room_name
            or (s.get("metadata") or {}).get("area_id") == area_id
        ]
        spots: dict[str, dict] = {}
        passes: dict[str, dict] = {}
        categories = {spot: 0 for spot in DEFAULT_SPOTS}
        for session in room_sessions:
            windows = len(session.get("windows") or [])
            spot = session.get("spot") or "spot"
            row = spots.setdefault(spot, {"spot": spot, "windows": 0, "sessions": 0})
            row["windows"] += windows
            row["sessions"] += 1
            metadata = session.get("metadata") or {}
            pass_label = metadata.get("pass_label") or "existing/manual"
            prow = passes.setdefault(pass_label, {"pass": pass_label, "windows": 0, "sessions": 0})
            prow["windows"] += windows
            prow["sessions"] += 1
            category = _spot_category(spot)
            if category:
                categories[category] += windows
        windows_total = sum(len(s.get("windows") or []) for s in room_sessions)
        room_rows.append({
            "area_id": area_id,
            "room": room_name,
            "windows": windows_total,
            "sessions": len(room_sessions),
            "windows_target": thresholds["windows_per_room_min"],
            "windows_pct_of_target": _pct(
                min(windows_total, thresholds["windows_per_room_min"]),
                thresholds["windows_per_room_min"],
            ) if thresholds["windows_per_room_min"] else 100.0,
            "spots": sorted(spots.values(), key=lambda r: r["spot"].lower()),
            "passes": sorted(passes.values(), key=lambda r: r["pass"].lower()),
            "spot_categories": categories,
            "missing_spots": [spot for spot, count in categories.items() if count == 0],
            "last_calibrated_at": (last_calibrated := max(
                (str(s.get("finished_at") or s.get("started_at") or "")
                 for s in room_sessions),
                default="",
            ) or None),
            "quality": _room_quality(
                room_sessions, categories, last_calibrated),
        })

    edges = sorted({tuple(sorted(edge)) for edge in confirmed_edges})
    covered: set[tuple[str, str]] = set()
    directed: set[tuple[str, str]] = set()
    for run in runs:
        if run.get("type") != "transition":
            continue
        for item in run.get("items") or []:
            if item.get("kind") == "leg" and item.get("status") == "done":
                covered.add(tuple(sorted((item["from_area_id"], item["to_area_id"]))))
                directed.add((item["from_area_id"], item["to_area_id"]))
    edge_rows = [{
        "edge": list(edge),
        "from_room": area_names.get(edge[0], edge[0]),
        "to_room": area_names.get(edge[1], edge[1]),
        "covered": edge in covered,
        "directions_covered": sum(1 for pair in directed if tuple(sorted(pair)) == edge),
    } for edge in edges]
    return {
        "rooms": room_rows,
        "edges": edge_rows,
        "edge_coverage_pct": _pct(len(covered & set(edges)), len(edges)),
        "thresholds": thresholds,
        "gates": [
            _gate(
                "Windows per room",
                min((row["windows"] for row in room_rows), default=None),
                ">=",
                thresholds["windows_per_room_min"],
                " windows",
            ),
            _gate(
                "Transition edge coverage",
                _pct(len(covered & set(edges)), len(edges)),
                ">=",
                thresholds["edge_coverage_min_pct"],
                "%",
            ),
        ],
        "promotion": "manual decision required; no automatic promotion",
    }
