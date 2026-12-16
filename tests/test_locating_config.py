"""Wizard locating config: validation, adjacency, map round-trip."""

import importlib.util
import sys
import unittest
from pathlib import Path

_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _BASE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_load("house_map")
lc = _load("locating_config")

AREAS = {"living_room", "kitchen", "basement", "bedroom"}
PROXIES = {"proxy_abc", "proxy_def"}


def _config():
    return lc.validate_locating_config(
        {
            "selected_area_ids": ["living_room", "kitchen", "basement"],
            "adjacency": [
                {"a": "kitchen", "b": "living_room", "type": "open",
                 "confirmed": True},
                {"a": "basement", "b": "kitchen", "type": "stairs",
                 "confirmed": False},
            ],
            "proxy_locations": [
                {"proxy_id": "proxy_abc", "mode": "intersection",
                 "room_ids": ["living_room", "kitchen"],
                 "x": 1.0, "y": 2.0, "z": 1.2},
                {"proxy_id": "proxy_def", "mode": "room",
                 "room_ids": ["basement"]},
            ],
        },
        known_area_ids=AREAS,
        known_proxy_ids=PROXIES,
    )


class LocatingConfigTest(unittest.TestCase):
    def test_validate_normalizes(self):
        config = _config()
        self.assertEqual(config["version"], 1)
        # Canonical endpoint order, stairs alias normalized.
        self.assertEqual(
            config["adjacency"][0],
            {"a": "basement", "b": "kitchen", "type": "stair",
             "confirmed": False},
        )
        self.assertIsNone(config["proxy_locations"][1]["x"])

    def test_unknown_area_and_proxy_rejected(self):
        with self.assertRaises(ValueError):
            lc.validate_locating_config(
                {"selected_area_ids": ["nope"]}, known_area_ids=AREAS
            )
        with self.assertRaises(ValueError):
            lc.validate_locating_config(
                {
                    "selected_area_ids": ["kitchen"],
                    "proxy_locations": [
                        {"proxy_id": "proxy_zzz", "mode": "room",
                         "room_ids": ["kitchen"]}
                    ],
                },
                known_area_ids=AREAS,
                known_proxy_ids=PROXIES,
            )

    def test_proxy_mode_room_counts(self):
        for mode, rooms in (("room", ["kitchen", "basement"]),
                            ("intersection", ["kitchen"]),
                            ("intersection", ["kitchen", "kitchen"])):
            with self.assertRaises(ValueError):
                lc.validate_locating_config(
                    {
                        "selected_area_ids": ["kitchen", "basement"],
                        "proxy_locations": [
                            {"proxy_id": "proxy_abc", "mode": mode,
                             "room_ids": rooms}
                        ],
                    },
                    known_area_ids=AREAS,
                    known_proxy_ids=PROXIES,
                )

    def test_edge_outside_selection_rejected(self):
        with self.assertRaises(ValueError):
            lc.validate_locating_config(
                {
                    "selected_area_ids": ["kitchen"],
                    "adjacency": [
                        {"a": "kitchen", "b": "bedroom", "type": "door",
                         "confirmed": True}
                    ],
                },
                known_area_ids=AREAS,
            )

    def test_adjacency_three_valued(self):
        config = _config()
        self.assertTrue(
            lc.adjacency_value(config, "living_room", "kitchen")
        )
        # Unconfirmed suggestion and absent pair are both unknown.
        self.assertIsNone(lc.adjacency_value(config, "kitchen", "basement"))
        self.assertIsNone(
            lc.adjacency_value(config, "living_room", "basement")
        )
        self.assertEqual(
            set(lc.unknown_pairs(config)),
            {("living_room", "basement"), ("kitchen", "basement")},
        )
        self.assertEqual(
            lc.confirmed_edges(config), [("kitchen", "living_room")]
        )

    def test_set_adjacency_remove_returns_to_unknown(self):
        config = lc.set_adjacency_edge(
            _config(), "living_room", "kitchen", adjacent=False
        )
        self.assertIsNone(
            lc.adjacency_value(config, "living_room", "kitchen")
        )
        config = lc.set_adjacency_edge(
            config, "kitchen", "basement", adjacent=True, edge_type="stair"
        )
        self.assertTrue(lc.adjacency_value(config, "kitchen", "basement"))

    def test_proxy_ref_hides_mac(self):
        ref = lc.proxy_ref("AA:BB:CC:DD:EE:FF")
        self.assertTrue(ref.startswith("proxy_"))
        self.assertNotIn("aa", ref[6:8].lower().replace(ref[6:8], ""))
        self.assertNotIn(":", ref)
        self.assertEqual(ref, lc.proxy_ref("aa:bb:cc:dd:ee:ff"))

    def test_map_export_import_round_trip(self):
        config = _config()
        document = lc.config_to_house_map(
            config,
            areas={
                "living_room": {"name": "Living Room"},
                "kitchen": {"name": "Kitchen"},
                "basement": {
                    "name": "Basement",
                    "floor_id": "basement_floor",
                    "floor_name": "Basement",
                    "floor_level": -1,
                },
            },
            proxies={
                "proxy_abc": {"name": "Tablet"},
                "proxy_def": {"name": "Basement adapter"},
            },
        )
        # Adjacency in map format: confirmed -> placeholder false.
        transitions = {
            (t["from_room_id"], t["to_room_id"]): t
            for t in document["transitions"]
        }
        self.assertFalse(
            transitions[("kitchen", "living_room")]["placeholder"]
        )
        self.assertTrue(transitions[("basement", "kitchen")]["placeholder"])
        # Intersection proxy carries boundary rooms + precise position.
        tablet = [p for p in document["proxies"] if p["name"] == "Tablet"][0]
        self.assertTrue(tablet["boundary"])
        self.assertEqual(
            set(tablet["boundary_room_ids"]), {"living_room", "kitchen"}
        )
        self.assertEqual(tablet["position"], [1.0, 2.0, 1.2])
        self.assertIsNone(tablet["ha_scanner_id"])

        restored, report = lc.house_map_to_config(
            document,
            areas={
                "living_room": {"name": "Living Room"},
                "kitchen": {"name": "Kitchen"},
                "basement": {"name": "Basement"},
            },
            proxies={
                "proxy_abc": {"name": "Tablet"},
                "proxy_def": {"name": "Basement adapter"},
            },
        )
        self.assertEqual(report["unmatched_rooms"], [])
        self.assertEqual(
            set(restored["selected_area_ids"]),
            {"living_room", "kitchen", "basement"},
        )
        self.assertTrue(
            lc.adjacency_value(restored, "living_room", "kitchen")
        )
        self.assertIsNone(lc.adjacency_value(restored, "kitchen", "basement"))
        location = lc.proxy_location_for(restored, "proxy_abc")
        self.assertEqual(location["mode"], "intersection")
        self.assertEqual(location["x"], 1.0)

    def test_merge_config_into_map_preserves_geometry(self):
        config = _config()
        document = lc.config_to_house_map(
            config,
            areas={
                "living_room": {"name": "Living Room"},
                "kitchen": {"name": "Kitchen"},
                "basement": {"name": "Basement"},
            },
            proxies={"proxy_abc": {"name": "Tablet"}},
        )
        changed = lc.set_adjacency_edge(
            config, "kitchen", "basement", adjacent=True, edge_type="stair"
        )
        merged = lc.merge_config_into_map(
            document, changed,
            proxies={"proxy_abc": {"name": "Tablet"}},
        )
        self.assertEqual(merged["rooms"], document["rooms"])
        kinds = {
            (t["from_room_id"], t["to_room_id"]): t["placeholder"]
            for t in merged["transitions"]
        }
        self.assertFalse(kinds[("basement", "kitchen")])

    def test_adjustment_profiles_effective_offset(self):
        config = lc.validate_locating_config(
            {
                "selected_area_ids": ["living_room"],
                "proxy_adjustment_profiles": [
                    {"id": "atom", "name": "ATOM proxy",
                     "rssi_offset_db": 34},
                ],
                "proxy_adjustments": [
                    {"proxy_id": "proxy_abc", "profile_id": "atom"},
                    {"proxy_id": "proxy_def", "profile_id": "atom",
                     "rssi_offset_override_db": 30},
                ],
            },
            known_area_ids=AREAS,
            known_proxy_ids=PROXIES,
        )
        self.assertEqual(
            lc.effective_proxy_offset_db(config, "proxy_abc"), 34.0
        )
        # Per-proxy override wins over the device-type profile.
        self.assertEqual(
            lc.effective_proxy_offset_db(config, "proxy_def"), 30.0
        )
        self.assertEqual(
            lc.effective_proxy_offset_db(config, "proxy_missing"), 0.0
        )

    def test_adjustment_validation(self):
        with self.assertRaises(ValueError):
            lc.validate_locating_config(
                {"proxy_adjustments": [
                    {"proxy_id": "proxy_abc", "profile_id": "nope"}]},
                known_proxy_ids=PROXIES,
            )
        with self.assertRaises(ValueError):
            lc.validate_locating_config(
                {"proxy_adjustment_profiles": [
                    {"id": "atom", "name": "ATOM",
                     "rssi_offset_db": 99}]},
            )
        # No-op adjustment rows are dropped, not stored.
        config = lc.validate_locating_config(
            {"proxy_adjustments": [{"proxy_id": "proxy_abc"}]},
            known_proxy_ids=PROXIES,
        )
        self.assertEqual(config["proxy_adjustments"], [])


if __name__ == "__main__":
    unittest.main()

class VerticalOffsetTests(unittest.TestCase):
    def test_vertical_profile_and_override(self):
        config = lc.validate_locating_config(
            {
                "selected_area_ids": ["living_room"],
                "proxy_adjustment_profiles": [
                    {"id": "tablet", "name": "Tablet",
                     "rssi_offset_db": 0,
                     "vertical_attenuation_db": 7},
                ],
                "proxy_adjustments": [
                    {"proxy_id": "proxy_abc", "profile_id": "tablet"},
                    {"proxy_id": "proxy_def",
                     "vertical_attenuation_override_db": 11},
                ],
            },
            known_area_ids=AREAS,
            known_proxy_ids=PROXIES,
        )
        self.assertEqual(
            lc.effective_proxy_vertical_attenuation_db(
                config, "proxy_abc"
            ),
            7.0,
        )
        self.assertEqual(
            lc.effective_proxy_vertical_attenuation_db(
                config, "proxy_def"
            ),
            11.0,
        )
        # 4 ft at 11 dB, exponent 3 -> about 9.3 ft cross-floor.
        corrected = lc.floor_corrected_distance_ft(
            4.0,
            proxy_floor_id="first_floor",
            room_floor_id="second_floor",
            vertical_attenuation_db=11.0,
        )
        self.assertAlmostEqual(corrected, 9.3, places=1)
        self.assertEqual(
            lc.floor_corrected_distance_ft(
                4.0,
                proxy_floor_id="first_floor",
                room_floor_id="first_floor",
                vertical_attenuation_db=11.0,
            ),
            4.0,
        )
