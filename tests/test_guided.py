"""Tests for guided calibration/transition sequencing and scoring."""

import importlib.util
import sys
from pathlib import Path

_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _BASE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_guided = _load("guided")
_load("room_classifier")
_cal = _load("calibration")

AREAS = {
    "kitchen": "Kitchen",
    "living_room": "Living Room",
    "sunroom": "Sunroom",
    "master_bedroom": "Master Bedroom",
    "hall": "Hall",
}
EDGES = [
    ("kitchen", "living_room"),
    ("living_room", "sunroom"),
    ("living_room", "hall"),
    ("hall", "master_bedroom"),
]


def test_calibration_plan_sequences_rooms_then_spots_and_metadata():
    config = _guided.validate_calibration_request(
        {
            "area_ids": ["kitchen", "living_room"],
            "spots": ["center", "far corner", "occupied", "counter"],
            "duration_seconds": 60,
            "carry": "pocket",
            "door": "closed",
            "pass_label": "Pass A",
        },
        AREAS,
    )
    run = _guided.new_calibration_run(
        {"device_key": "entry-1", "person_label": "Peter", "device_label": "Pixel"},
        config,
        AREAS,
    )
    assert [(i["room"], i["spot"]) for i in run["items"][:5]] == [
        ("Kitchen", "center"),
        ("Kitchen", "far corner"),
        ("Kitchen", "occupied"),
        ("Kitchen", "counter"),
        ("Living Room", "center"),
    ]
    assert run["phase"] == "move"
    restored = _guided.validate_store(
        {"schema": 1, "runs": [run], "thresholds": _guided.DEFAULT_THRESHOLDS}
    )
    assert restored["runs"][0]["items"][0]["status"] == "current"


def test_calibration_request_rejects_unselected_room_and_bad_carry():
    for data in (
        {"area_ids": ["hall"]},
        {"area_ids": ["kitchen"], "carry": "hat"},
    ):
        try:
            _guided.validate_calibration_request(data, ["kitchen"])
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted {data}")


def test_transition_route_covers_each_edge_once_without_reverse():
    items = _guided.build_transition_items(EDGES, AREAS, "kitchen")
    legs = [item for item in items if item["kind"] == "leg"]
    covered = {tuple(item["edge"]) for item in legs}
    assert covered == {tuple(sorted(edge)) for edge in EDGES}
    # Route is continuous: each leg starts where the previous ended.
    for previous, current in zip(legs, legs[1:]):
        assert previous["to_area_id"] == current["from_area_id"]
    assert all(
        tuple(sorted((item["from_area_id"], item["to_area_id"])))
        in {tuple(sorted(edge)) for edge in EDGES}
        for item in legs
    )


def test_transition_route_reverse_and_disconnected_component():
    edges = EDGES + [("attic", "basement")]
    names = {**AREAS, "attic": "Attic", "basement": "Basement"}
    items = _guided.build_transition_items(
        edges, names, "kitchen", repeat_reverse=True
    )
    directed = {
        (item["from_area_id"], item["to_area_id"])
        for item in items if item["kind"] == "leg"
    }
    for a, b in edges:
        assert (a, b) in directed
        assert (b, a) in directed
    assert any(item["kind"] == "relocate" for item in items)


def test_transition_route_refuses_no_confirmed_edges():
    try:
        _guided.build_transition_items([], AREAS, "kitchen")
    except ValueError as err:
        assert "confirm room connections" in str(err)
    else:
        raise AssertionError("route invented without edges")


def _transition_run():
    config = _guided.validate_transition_request(
        {"start_area_id": "kitchen", "dwell_seconds": 30}, AREAS
    )
    run = _guided.new_transition_run(
        {"device_key": "entry-1", "person_label": "Peter", "device_label": "Pixel"},
        config,
        [("kitchen", "living_room")],
        AREAS,
    )
    item = run["items"][0]
    item["status"] = "done"
    item["threshold_at"] = 110.0
    item["arrival_at"] = 120.0
    run["samples"] = [
        {
            "ts": 100.0, "phase": "start_dwell", "item_id": item["id"],
            "truth_area_id": "kitchen", "confirmed_area_id": "kitchen",
            "belief": {"kitchen": 0.9, "living_room": 0.1},
            "credible_area_ids": ["kitchen"], "status": "known",
            "proxies_heard": 3, "nearest_proxy": "Tablet",
        },
        {
            "ts": 115.0, "phase": "walk", "item_id": item["id"],
            "truth_area_id": None, "confirmed_area_id": "kitchen",
            "belief": {"kitchen": 0.6, "living_room": 0.4},
            "credible_area_ids": ["kitchen", "living_room"],
            "status": "between", "proxies_heard": 3,
            "nearest_proxy": "Tablet",
        },
        {
            "ts": 125.0, "phase": "target_dwell", "item_id": item["id"],
            "truth_area_id": "living_room",
            "confirmed_area_id": "living_room",
            "belief": {"kitchen": 0.2, "living_room": 0.8},
            "credible_area_ids": ["living_room"], "status": "known",
            "proxies_heard": 3, "nearest_proxy": "Tablet",
        },
        {
            "ts": 130.0, "phase": "target_dwell", "item_id": item["id"],
            "truth_area_id": "living_room",
            "confirmed_area_id": "kitchen",
            "belief": {"kitchen": 0.7, "living_room": 0.3},
            "credible_area_ids": ["kitchen", "living_room"],
            "status": "between", "proxies_heard": 2,
            "nearest_proxy": "Tablet",
        },
    ]
    return run


def test_scoring_latency_accuracy_confusion_flap_and_gates():
    run = _transition_run()
    score = _guided.score_transition_run(
        run, [("kitchen", "living_room")], _guided.DEFAULT_THRESHOLDS
    )
    metrics = score["metrics"]
    assert metrics["dwell_samples"] == 3
    assert metrics["confirmed_accuracy_pct"] == 66.7
    assert metrics["belief_accuracy_pct"] == 66.7
    assert metrics["credible_coverage_pct"] == 100.0
    assert metrics["transition_latency_median_seconds"] == 15.0
    assert metrics["arrival_latency_median_seconds"] == 5.0
    assert metrics["flap_count"] == 1
    assert metrics["impossible_transitions"] == 0
    assert {
        (row["truth_area_id"], row["confirmed_area_id"]): row["samples"]
        for row in score["confusion"]
    }[("living_room", "kitchen")] == 1
    assert run["items"][0]["latency_seconds"] == 15.0


def test_readiness_missing_spots_passes_and_edge_coverage():
    sessions = [
        {
            "room": "Kitchen", "spot": "center",
            "windows": [{"ts": 1, "distances": {}}] * 12,
            "metadata": {"area_id": "kitchen", "pass_label": "Pass A"},
        },
        {
            "room": "Living Room", "spot": "couch arm",
            "windows": [{"ts": 1, "distances": {}}] * 12,
            "metadata": {"area_id": "living_room", "pass_label": "Pass B"},
        },
    ]
    run = _transition_run()
    summary = _guided.readiness_summary(
        sessions=sessions,
        runs=[run],
        selected_area_ids=["kitchen", "living_room"],
        area_names=AREAS,
        confirmed_edges=[("kitchen", "living_room")],
    )
    kitchen, living = summary["rooms"]
    assert kitchen["missing_spots"] == ["far corner", "occupied"]
    assert living["missing_spots"] == ["center", "far corner"]
    assert living["passes"][0]["pass"] == "Pass B"
    assert summary["edge_coverage_pct"] == 100.0
    assert summary["promotion"].startswith("manual decision")


def test_calibration_metadata_round_trip_and_smuggling_dropped():
    session = _cal.new_session(
        "entry-1",
        "Kitchen",
        "center",
        [{"ts": 1.0, "distances": {"tablet": 10}}],
        "2026-12-16T12:00:00+00:00",
        metadata={
            "guided_run_id": "run1",
            "guided_item_id": "item1",
            "area_id": "kitchen",
            "carry": "pocket",
            "door": "closed",
            "pass_label": "Pass A",
            "irk": "must-not-survive",
        },
    )
    assert session["metadata"]["carry"] == "pocket"
    assert "irk" not in session["metadata"]
    summaries = _cal.session_summaries(
        {"schema": 1, "sessions": [session]}, ["entry-1"]
    )
    assert summaries[0]["metadata"]["pass_label"] == "Pass A"
    assert "entry-1" not in str(summaries)


def test_multi_device_calibration_run_and_devices_result_round_trip():
    config = _guided.validate_calibration_request(
        {"area_ids": ["kitchen"], "spots": ["center"],
         "duration_seconds": 60},
        AREAS,
    )
    run = _guided.new_calibration_run(
        [
            {"device_key": "entry-1", "person_label": "Peter",
             "device_label": "Pixel"},
            {"device_key": "entry-2", "person_label": "Peter",
             "device_label": "Watch"},
        ],
        config,
        AREAS,
    )
    assert [d["device_label"] for d in run["devices"]] == ["Pixel", "Watch"]
    assert run["items"][0]["devices_result"] == []
    run["items"][0]["devices_result"] = [
        {"index": 0, "person_label": "Peter", "device_label": "Pixel",
         "heard_windows": 11, "windows": 12, "device_key": "smuggled"},
        {"index": 1, "person_label": "Peter", "device_label": "Watch",
         "heard_windows": 5, "windows": 12},
    ]
    restored = _guided.validate_store(
        {"schema": 1, "runs": [run], "thresholds": _guided.DEFAULT_THRESHOLDS}
    )
    result = restored["runs"][0]["items"][0]["devices_result"]
    assert [(r["device_label"], r["heard_windows"]) for r in result] == [
        ("Pixel", 11), ("Watch", 5),
    ]
    assert "smuggled" not in str(result)
