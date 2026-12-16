"""Floorplan geometry prior tests with hand-checked synthetic geometry."""

import copy
import importlib.util
import math
import sys
from pathlib import Path

_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _BASE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_load("house_map")
_rc = _load("room_classifier")
_gp = _load("geometry_priors")
_cal = _load("calibration")

AREAS = {
    "kitchen": {"name": "Kitchen"},
    "living_room": {"name": "Living Room"},
    "bedroom": {"name": "Bedroom"},
}
LIVE = {"proxy-kitchen": "Kitchen Proxy", "proxy-attic": "Attic Proxy"}


def synthetic_map():
    return {
        "format": "irk-house-map",
        "schema_version": "1.0.0",
        "metadata": {
            "map_id": "synthetic", "name": "Synthetic", "revision": 1,
            "created_at": "2026-12-16T00:00:00+00:00",
            "updated_at": "2026-12-16T00:00:00+00:00",
            "placeholder": False,
            "source": {"app": "test", "method": "manual"},
        },
        "coordinate_system": {
            "units": "m", "handedness": "right",
            "axes": {"x": "plan_right", "y": "plan_up", "z": "up"},
            "origin": {"description": "SW corner", "anchor_room_id": "kitchen"},
            "frame_id": "synthetic-frame", "north_offset_deg": None,
        },
        "floors": [
            {"id": "main", "name": "Main", "level": 0, "elevation_m": 0.0,
             "ha_floor_id": "main", "slab_attenuation_class": "wood_floor",
             "placeholder": False},
            {"id": "upper", "name": "Upper", "level": 1, "elevation_m": 3.0,
             "ha_floor_id": "upper", "slab_attenuation_class": "wood_floor",
             "placeholder": False},
        ],
        "rooms": [
            {"id": "kitchen", "name": "Kitchen", "floor_id": "main",
             "ha_area_id": "kitchen",
             "polygon": {"exterior": [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]]},
             "placeholder": False},
            {"id": "living", "name": "Living Room", "floor_id": "main",
             "ha_area_id": "living_room",
             "polygon": {"exterior": [[4, 0], [9, 0], [9, 4], [4, 4], [4, 0]]},
             "placeholder": False},
            {"id": "bedroom", "name": "Bedroom", "floor_id": "upper",
             "ha_area_id": "bedroom",
             "polygon": {"exterior": [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]]},
             "placeholder": False},
        ],
        "walls": [
            {"id": "wall_k_l", "floor_id": "main", "start": [4, 0],
             "end": [4, 4], "kind": "interior",
             "attenuation_class": "drywall", "placeholder": False,
             "side_a_room_id": "kitchen", "side_b_room_id": "living"},
        ],
        "openings": [
            {"id": "door_k_l", "floor_id": "main", "kind": "door",
             "start": [4, 1.5], "end": [4, 2.5],
             "connects_room_ids": ["kitchen", "living"],
             "exterior": False, "wall_id": "wall_k_l",
             "normally_closed": True, "attenuation_class": "open",
             "placeholder": False},
        ],
        "transitions": [
            {"id": "tr_k_l", "from_room_id": "kitchen",
             "to_room_id": "living", "kind": "door",
             "traversal_cost": 1.0, "placeholder": False},
        ],
        "proxies": [
            {"id": "kitchen_proxy", "name": "Kitchen Proxy",
             "ha_scanner_id": "proxy-kitchen", "room_id": "kitchen",
             "floor_id": "main", "position": [1, 2, 2], "boundary": False,
             "boundary_room_ids": [], "placeholder": False},
            {"id": "attic_proxy", "name": "Attic Proxy",
             "ha_scanner_id": "proxy-attic", "room_id": "bedroom",
             "floor_id": "upper", "position": [2, 2, 5], "boundary": False,
             "boundary_room_ids": [], "placeholder": False},
        ],
        "calibration_spots": [
            {"id": "kitchen_center", "room_id": "kitchen",
             "floor_id": "main", "position": [2, 2, 1], "label": "center",
             "kind": "center", "placeholder": False},
            {"id": "living_center", "room_id": "living",
             "floor_id": "main", "position": [7, 2, 1], "label": "center",
             "kind": "center", "placeholder": False},
            {"id": "bedroom_center", "room_id": "bedroom",
             "floor_id": "upper", "position": [2, 2, 4], "label": "center",
             "kind": "center", "placeholder": False},
        ],
    }


def compute(data=None, measured=None, settings=None):
    return _gp.compute_geometry_priors(
        data or synthetic_map(),
        areas=AREAS,
        selected_area_ids=list(AREAS),
        live_proxies=LIVE,
        settings=settings,
        measured_windows_by_area=measured or {},
    )


def row(result, room, proxy):
    return next(
        r for r in result["rows"]
        if r["room"] == room and r["proxy"] == proxy
    )


def test_hand_calculated_distances_and_attenuation():
    result = compute()
    assert result["status"] == "ready"
    # Kitchen center (2,2,1) to kitchen proxy (1,2,2): sqrt(2) m.
    kitchen = row(result, "Kitchen", "Kitchen Proxy")
    assert abs(kitchen["physical_distance_ft"] - math.sqrt(2) * 3.280839895) < 0.02
    assert kitchen["attenuation_db"] == 0
    # Default distance scale 2.
    assert abs(kitchen["expected_distance_ft"] - kitchen["physical_distance_ft"] * 2) < 0.05

    # Living center (7,2,1) to kitchen proxy (1,2,2): sqrt(37) m.
    # Path crosses the normally-closed door opening, so light_partition
    # 2.5 dB replaces drywall 3 dB.
    living = row(result, "Living Room", "Kitchen Proxy")
    assert abs(living["physical_distance_ft"] - math.sqrt(37) * 3.280839895) < 0.02
    assert living["attenuation_db"] == 2.5
    assert living["crossings"][0]["kind"] == "opening"
    expected = living["physical_distance_ft"] * 2 * 10 ** (2.5 / 30)
    assert abs(living["expected_distance_ft"] - expected) < 0.1

    # Bedroom center (2,2,4) to kitchen proxy (1,2,2): sqrt(5) m,
    # one wood-floor slab at 7 dB.
    bedroom = row(result, "Bedroom", "Kitchen Proxy")
    assert abs(bedroom["physical_distance_ft"] - math.sqrt(5) * 3.280839895) < 0.02
    assert bedroom["attenuation_db"] == 7.0
    assert bedroom["crossings"][0]["kind"] == "floor_slab"
    assert bedroom["vertical_distance_ft"] == round(2 * 3.280839895, 2)


def test_wall_without_opening_and_editable_attenuation():
    data = synthetic_map()
    data["openings"] = []
    result = compute(data, settings={
        "attenuation_db": {"drywall": 6.0},
        "distance_scale": 1.0,
    })
    living = row(result, "Living Room", "Kitchen Proxy")
    assert living["attenuation_db"] == 6.0
    assert living["crossings"][0]["kind"] == "wall"
    expected = living["physical_distance_ft"] * 10 ** (6 / 30)
    assert abs(living["expected_distance_ft"] - expected) < 0.1


def test_polygon_samples_when_no_spots():
    data = synthetic_map()
    data["calibration_spots"] = []
    result = compute(data)
    kitchen = row(result, "Kitchen", "Kitchen Proxy")
    assert kitchen["spot"] == "floorplan room"
    assert kitchen["sample_points"] == 9
    assert kitchen["physical_distance_min_ft"] < kitchen["physical_distance_ft"]
    assert kitchen["physical_distance_ft"] < kitchen["physical_distance_max_ft"]
    assert kitchen["sigma_log10"] >= 0.38


def test_placeholder_geometry_blocked_never_seeds():
    data = synthetic_map()
    data["metadata"]["placeholder"] = True
    data["coordinate_system"]["origin"]["placeholder"] = True
    for room in data["rooms"]:
        room["placeholder"] = True
    result = compute(data)
    assert result["status"] == "placeholder_blocked"
    assert result["models_by_room"] == {}
    assert all(not r["eligible"] for r in result["rows"])
    assert all(r["expected_distance_ft"] is None for r in result["rows"])


def test_one_placeholder_room_does_not_block_measured_rooms():
    data = synthetic_map()
    data["rooms"][1]["placeholder"] = True
    data["metadata"]["placeholder"] = True
    result = compute(data)
    assert result["status"] == "ready"
    assert "Living Room" not in result["models_by_room"]
    assert "Kitchen" in result["models_by_room"]


def test_no_geometry_is_current_behavior():
    result = _gp.compute_geometry_priors(None)
    assert result["status"] == "no_map"
    assert result["models_by_room"] == {}
    store = {"schema": 1, "sessions": []}
    classifier = _cal.fit_classifier(store, "device", known_proxies=LIVE)
    assert classifier.model_used() == "none"
    assert classifier.models == []


def test_geometry_only_room_classifies_but_gate_caps():
    result = compute()
    store = {"schema": 1, "sessions": []}
    classifier = _cal.fit_classifier(
        store, "device", known_proxies=LIVE,
        geometry_priors=result["models_by_room"],
    )
    assert classifier.model_used() == "geometry"
    obs = _rc.observation_from_distances(
        {"proxy-kitchen": 9.3, "proxy-attic": 80}
    )
    classification = classifier.update(obs, active_proxies=set(LIVE))
    assert classification.room == "Kitchen"
    assert _rc.evidence_gate_reason(
        3, "geometry_prior", "geometry", measured_windows=0
    ) == "geometry_prior_only"
    capped = _rc.cap_belief(classification.posteriors)
    assert max(capped.values()) <= 0.5 + 1e-9


def test_measured_calibration_dominates_prior():
    result = compute(measured={"kitchen": 22, "living_room": 13})
    kitchen = next(r for r in result["rooms"] if r["room"] == "Kitchen")
    assert kitchen["prior_weight"] == round(4 / 26, 4)
    assert kitchen["prior_weight"] < 0.16

    windows = [
        {"ts": float(i), "distances": {"proxy-kitchen": 12.0, "proxy-attic": 70.0}}
        for i in range(22)
    ]
    store = {"schema": 1, "sessions": [{
        "id": "s1", "device_key": "device", "room": "Kitchen",
        "spot": "center", "started_at": "", "finished_at": "",
        "windows": windows,
    }]}
    classifier = _cal.fit_classifier(
        store, "device", known_proxies=LIVE,
        geometry_priors=result["models_by_room"],
    )
    model = next(m for m in classifier.models if m.room == "Kitchen")
    assert model.measured_samples == 22
    assert model.geometry_weight == 4 / 26
    # Geometry expected ~9.3 ft; measured mean 12 ft dominates the
    # matched center spot (log mean stays much closer to measured).
    center = next(s for s in model.spots if s.spot == "center")
    blended_ft = 10 ** center.proxies["proxy-kitchen"].mean
    assert 11.0 < blended_ft < 12.0
    bedroom = next(m for m in classifier.models if m.room == "Bedroom")
    assert bedroom.geometry_only is True


def test_settings_validation_and_disable():
    settings = _gp.validate_geometry_settings({"enabled": False})
    result = compute(settings=settings)
    assert result["status"] == "disabled"
    assert result["models_by_room"] == {}
    try:
        _gp.validate_geometry_settings({"distance_scale": 99})
    except ValueError:
        pass
    else:
        raise AssertionError("out-of-range distance scale accepted")


def test_dec15_false_confidence_fixture_still_gated():
    assert _rc.evidence_gate_reason(1, "not_calibrated", "none")
    assert _rc.evidence_gate_reason(
        4, "collecting", "bayes", measured_windows=50
    ) is None
    capped = _rc.cap_belief({"living_room": 1.0, "outside_or_unseen": 0.0})
    assert max(capped.values()) <= 0.5 + 1e-9
