"""Tests for house_map: irk-house-map v1 parsing/validation, adjacency
extraction (confirmed vs placeholder vs unknown), import diff, x-
round-trip, and the default placeholder adjacency builder.

The sample map is all-placeholder geometry: it must parse, and it must
warn loudly that it is placeholder and unmapped -- never silently seed
priors.
"""

import copy
import importlib.util
import json
import sys
from pathlib import Path

_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"
_SAMPLE = (Path(__file__).resolve().parents[1]
           / "docs/map-format/sample-house.json")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _BASE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_hm = _load("house_map")
HouseMapError = _hm.HouseMapError
parse_house_map = _hm.parse_house_map
validate_house_map = _hm.validate_house_map
diff_house_maps = _hm.diff_house_maps
build_placeholder_adjacency = _hm.build_placeholder_adjacency


def sample():
    return json.loads(_SAMPLE.read_text())


def minimal_map():
    """Smallest valid map: 2 rooms, 1 confirmed door, 1 proxy, 1 spot."""
    return {
        "format": "irk-house-map",
        "schema_version": "1.0.0",
        "metadata": {
            "map_id": "map-1", "name": "Test", "revision": 1,
            "created_at": "2026-12-15T22:00:00-05:00",
            "updated_at": "2026-12-15T22:00:00-05:00",
            "placeholder": False,
            "source": {"app": "test", "method": "manual"},
        },
        "coordinate_system": {
            "units": "m", "handedness": "right",
            "axes": {"x": "plan_right", "y": "plan_up", "z": "up"},
            "origin": {"description": "SW corner", "anchor_room_id": "a"},
            "frame_id": "frame-1", "north_offset_deg": None,
        },
        "floors": [{
            "id": "main", "name": "Main", "level": 0, "elevation_m": 0.0,
            "ha_floor_id": "floor_main", "placeholder": False,
        }],
        "rooms": [
            {"id": "a", "name": "A", "floor_id": "main",
             "ha_area_id": "area_a",
             "polygon": {"exterior": [[0, 0], [4, 0], [4, 4], [0, 4],
                                      [0, 0]]},
             "placeholder": False},
            {"id": "b", "name": "B", "floor_id": "main",
             "ha_area_id": "area_b",
             "polygon": {"exterior": [[4, 0], [8, 0], [8, 4], [4, 4],
                                      [4, 0]]},
             "placeholder": False},
            {"id": "c", "name": "C", "floor_id": "main",
             "ha_area_id": None,
             "polygon": {"exterior": [[0, 4], [4, 4], [4, 8], [0, 8],
                                      [0, 4]]},
             "placeholder": False},
        ],
        "transitions": [{
            "id": "tr_a_b", "from_room_id": "a", "to_room_id": "b",
            "kind": "door", "traversal_cost": 1.0, "placeholder": False,
        }, {
            "id": "tr_a_c", "from_room_id": "a", "to_room_id": "c",
            "kind": "door", "traversal_cost": 1.0, "placeholder": True,
        }],
        "proxies": [{
            "id": "proxy_a", "name": "Proxy A",
            "ha_scanner_id": "AA:BB:CC:DD:EE:FF",
            "room_id": "a", "floor_id": "main",
            "position": [2, 2, 2.2], "boundary": False,
            "boundary_room_ids": [], "placeholder": False,
        }],
        "calibration_spots": [{
            "id": "spot_a", "room_id": "a", "floor_id": "main",
            "position": [2, 2, 1.0], "label": "A center",
            "placeholder": False,
        }],
    }


def expect_error(data, needle):
    try:
        parse_house_map(data)
    except HouseMapError as err:
        assert any(needle in e for e in err.errors), err.errors
        return err
    raise AssertionError(f"expected HouseMapError containing {needle!r}")


# -- sample map -------------------------------------------------------------

def test_sample_house_parses_with_placeholder_warnings():
    house = parse_house_map(sample())
    assert house.counts()["rooms"] == 10
    assert house.counts()["proxies"] == 5
    assert house.placeholder is True
    assert house.placeholder_count > 0
    joined = "\n".join(house.warnings)
    assert "placeholder:true" in joined
    assert "ha_area_id null" in joined
    assert "ha_scanner_id null" in joined
    # Boundary tablet proxy survives as boundary, not assigned a room.
    tablet = house.proxy("ble_proxy_tablet")
    assert tablet.boundary is True
    assert tablet.room_id is None
    assert set(tablet.boundary_room_ids) == {"living_room", "kitchen"}


def test_sample_all_transitions_placeholder_none_confirmed():
    house = parse_house_map(sample())
    assert house.confirmed_edges() == []
    assert len(house.placeholder_edges()) == 10
    assert house.confirmed_adjacency()["living_room"] == {}
    # Placeholder adjacency is available separately, labelled as such.
    assert house.placeholder_adjacency()["living_room"]["kitchen"] == 0.5
    # For the HMM matrix, placeholder edges are unknown (None).
    matrix = house.adjacency_matrix()
    assert matrix["living_room"]["kitchen"] is None
    assert matrix["living_room"]["living_room"] == 0.0
    assert house.adjacency_matrix(include_placeholder=True)[
        "living_room"]["kitchen"] == 0.5
    assert house.pair_status("living_room", "kitchen") == "placeholder"
    assert house.adjacency_value("living_room", "kitchen") is None


def test_validate_house_map_non_raising_summary():
    result = validate_house_map(sample())
    assert result["valid"] is True
    assert result["errors"] == []
    assert result["counts"]["rooms"] == 10
    assert result["placeholder_count"] > 0
    bad = validate_house_map("{not json")
    assert bad["valid"] is False and bad["errors"]


# -- mutated invalid maps -----------------------------------------------------

def test_dangling_transition_room_rejected():
    data = minimal_map()
    data["transitions"][0]["to_room_id"] = "nope"
    expect_error(data, "unknown room 'nope'")


def test_dangling_room_floor_and_proxy_room_rejected():
    data = minimal_map()
    data["rooms"][0]["floor_id"] = "attic"
    expect_error(data, "floor_id 'attic' does not exist")
    data = minimal_map()
    data["proxies"][0]["room_id"] = "ghost"
    expect_error(data, "room_id 'ghost' does not exist")
    data = minimal_map()
    data["calibration_spots"][0]["room_id"] = "ghost"
    expect_error(data, "unknown room 'ghost'")


def test_duplicate_ids_rejected():
    data = minimal_map()
    data["rooms"].append(copy.deepcopy(data["rooms"][0]))
    expect_error(data, "room id 'a' is duplicated")
    data = minimal_map()
    data["proxies"].append(copy.deepcopy(data["proxies"][0]))
    expect_error(data, "proxy id 'proxy_a' is duplicated")


def test_unclosed_polygon_rejected():
    data = minimal_map()
    data["rooms"][0]["polygon"]["exterior"] = [[0, 0], [4, 0], [4, 4],
                                               [0, 4]]
    expect_error(data, "ring is not closed")


def test_typo_field_rejected_but_x_extension_allowed():
    data = minimal_map()
    data["rooms"][0]["ha_area"] = "area_a"  # typo of ha_area_id
    expect_error(data, "unknown field 'ha_area'")
    data = minimal_map()
    data["transitions"][0]["confirmed"] = True  # not a format field
    expect_error(data, "unknown field 'confirmed'")
    data = minimal_map()
    data["rooms"][0]["x-quest3-room-uuid"] = "abc"
    parse_house_map(data)  # must not raise


def test_wrong_format_and_major_version_rejected():
    data = minimal_map()
    data["format"] = "geojson"
    expect_error(data, "must be 'irk-house-map'")
    data = minimal_map()
    data["schema_version"] = "2.0.0"
    expect_error(data, "major version 2 is not supported")


def test_unknown_enum_rejected_in_1_0_warned_in_1_1():
    data = minimal_map()
    data["transitions"][0]["kind"] = "portal"
    expect_error(data, "must be one of")
    data["schema_version"] = "1.1.0"
    house = parse_house_map(data)
    assert any("treated as unknown" in w for w in house.warnings)


def test_self_transition_and_bad_cost_rejected():
    data = minimal_map()
    data["transitions"][0]["to_room_id"] = "a"
    expect_error(data, "from_room_id == to_room_id")
    data = minimal_map()
    data["transitions"][0]["traversal_cost"] = -1
    expect_error(data, "traversal_cost")


def test_multiple_errors_collected_at_once():
    data = minimal_map()
    data["rooms"][0]["floor_id"] = "nope"
    data["transitions"][0]["to_room_id"] = "also_nope"
    err = expect_error(data, "does not exist")
    assert len(err.errors) >= 2


def test_overlap_is_warning_not_error():
    data = minimal_map()
    # Room c moved to overlap room a on the same floor.
    data["rooms"][2]["polygon"]["exterior"] = [[2, 2], [6, 2], [6, 6],
                                               [2, 6], [2, 2]]
    house = parse_house_map(data)
    assert any("overlap" in w for w in house.warnings)


# -- adjacency ----------------------------------------------------------------

def test_adjacency_confirmed_vs_placeholder_separation():
    house = parse_house_map(minimal_map())
    adj = house.adjacency()
    assert [e["id"] for e in adj["confirmed_edges"]] == ["tr_a_b"]
    assert [e["id"] for e in adj["placeholder_edges"]] == ["tr_a_c"]
    assert adj["confirmed"]["a"] == {"b": 1.0}
    assert adj["confirmed"]["b"] == {"a": 1.0}  # bidirectional expands
    assert adj["placeholder"]["a"] == {"c": 1.0}
    # Unknown pair b-c: None in the matrix, listed as unknown, never False.
    assert adj["adjacency"]["b"]["c"] is None
    assert ["b", "c"] in adj["unknown_pairs"]
    assert house.pair_status("a", "b") == "confirmed"
    assert house.adjacency_value("a", "b") is True
    assert house.pair_status("b", "c") == "unknown"
    assert house.adjacency_value("b", "c") is None


def test_one_way_transition_not_expanded():
    data = minimal_map()
    data["transitions"][0]["bidirectional"] = False
    house = parse_house_map(data)
    assert house.confirmed_adjacency()["a"] == {"b": 1.0}
    assert house.confirmed_adjacency()["b"] == {}


def test_default_placeholder_adjacency_all_unknown_no_edges():
    adj = build_placeholder_adjacency(["kitchen", "living_room", "attic"])
    assert adj["placeholder"] is True
    assert adj["edges"] == []
    assert adj["confirmed_edges"] == []
    assert adj["placeholder_edges"] == []
    assert len(adj["unknown_pairs"]) == 3
    assert adj["adjacency"]["kitchen"]["attic"] is None
    assert adj["adjacency"]["kitchen"]["kitchen"] == 0.0
    # Accepts room dicts / Room objects too.
    adj2 = build_placeholder_adjacency([{"id": "a"}, {"id": "b"}])
    assert adj2["unknown_pairs"] == [["a", "b"]]
    try:
        build_placeholder_adjacency(["a", "a"])
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate room ids must raise")


# -- diff ---------------------------------------------------------------------

def test_diff_first_import_everything_added():
    diff = diff_house_maps(None, minimal_map())
    assert diff["rooms_added"] == ["a", "b", "c"]
    assert diff["rooms_removed"] == []
    assert diff["edges_added"] == ["tr_a_b", "tr_a_c"]
    assert diff["proxies_added"] == ["proxy_a"]
    assert diff["placeholder_count"] == 1  # only tr_a_c
    assert diff["placeholder_count_before"] == 0
    assert diff["frame_id_changed"] is False
    json.dumps(diff)  # dry-run summary must be JSON-serializable


def test_diff_rooms_edges_proxies_changed():
    old = parse_house_map(minimal_map())
    new_data = minimal_map()
    new_data["metadata"]["revision"] = 2
    new_data["rooms"] = [r for r in new_data["rooms"] if r["id"] != "c"]
    new_data["rooms"][0]["name"] = "A renamed"
    new_data["transitions"] = [t for t in new_data["transitions"]
                               if t["id"] != "tr_a_c"]
    new_data["transitions"][0]["traversal_cost"] = 2.0
    new_data["proxies"][0]["ha_scanner_id"] = "11:22:33:44:55:66"
    new_data["proxies"].append({
        "id": "proxy_b", "name": "Proxy B", "ha_scanner_id": None,
        "room_id": "b", "floor_id": "main", "position": [6, 2, 2.2],
        "boundary": False, "boundary_room_ids": [], "placeholder": True,
    })
    diff = diff_house_maps(old, new_data)
    assert diff["rooms_removed"] == ["c"]
    assert diff["rooms_added"] == []
    assert diff["rooms_changed"] == [{"id": "a", "fields": ["name"]}]
    assert diff["edges_removed"] == ["tr_a_c"]
    assert diff["edges_changed"] == [
        {"id": "tr_a_b", "fields": ["traversal_cost"]}]
    assert diff["proxies_added"] == ["proxy_b"]
    assert diff["proxies_changed"] == [
        {"id": "proxy_a", "fields": ["ha_scanner_id"]}]
    assert diff["revision"] == {"from": 1, "to": 2}
    assert diff["placeholder_count"] == 1  # proxy_b; tr_a_c is gone
    assert diff["placeholder_delta"] == 0


def test_diff_frame_change_flagged():
    new_data = minimal_map()
    new_data["coordinate_system"]["frame_id"] = "frame-2"
    diff = diff_house_maps(minimal_map(), new_data)
    assert diff["frame_id_changed"] is True
    assert diff["map_id_changed"] is False


# -- round-trip -----------------------------------------------------------------

def test_round_trip_preserves_x_extensions_everywhere():
    data = sample()
    data["x-quest3-scan-id"] = "scan-42"
    data["metadata"]["x-ha-import-note"] = "keep me"
    data["rooms"][0]["x-quest3-room-uuid"] = "room-uuid"
    data["rooms"][0]["polygon"]["x-quest3-confidence"] = 0.9
    data["transitions"][0]["x-quest3-door-uuid"] = "door-uuid"
    data["proxies"][0]["x-ha-note"] = {"nested": [1, 2]}
    house = parse_house_map(data)
    assert house.to_dict() == data
    assert parse_house_map(house.to_json()).to_dict() == data


def test_round_trip_sample_exact_and_input_not_mutated():
    data = sample()
    snapshot = copy.deepcopy(data)
    house = parse_house_map(data)
    exported = house.to_dict()
    exported["rooms"][0]["name"] = "mutated export"
    assert data == snapshot
    assert house.to_dict() == snapshot


def test_proxy_lookup_by_scanner_id_only():
    house = parse_house_map(minimal_map())
    assert house.proxy_by_scanner_id("AA:BB:CC:DD:EE:FF").id == "proxy_a"
    assert house.proxy_by_scanner_id("Proxy A") is None  # never join on name
    assert house.proxy_by_scanner_id(None) is None
