"""Ground-truth label ingestion, join, and profile fitting tests."""

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1]
        / "custom_components" / "irk_enrollment"),
)

from ground_truth import (  # noqa: E402
    add_label,
    apply_suggestions,
    compare_labels,
    dwell_intervals,
    empty_store,
    fit_profiles,
    parse_label_text,
)

ROOMS = {
    "upstairs": "Upstairs",
    "upstairs_bedroom": "Upstairs Bedroom",
    "kitchen": "Kitchen",
    "office": "Office",
}


class ParseTest(unittest.TestCase):
    def test_phone_and_watch(self):
        parsed = parse_label_text(
            "I'm in the upstairs with my phone and watch", rooms=ROOMS)
        self.assertEqual(parsed["room"], "upstairs")
        self.assertEqual(parsed["devices"], ["phone", "watch"])

    def test_longest_room_name_wins(self):
        parsed = parse_label_text(
            "in the upstairs bedroom, phone only", rooms=ROOMS)
        self.assertEqual(parsed["room"], "upstairs_bedroom")

    def test_end_marker(self):
        parsed = parse_label_text("left the house", rooms=ROOMS)
        self.assertIsNone(parsed["room"])
        self.assertTrue(parsed["is_end"])

    def test_unknown_room_raises(self):
        with self.assertRaises(ValueError):
            parse_label_text("I'm in the conservatory", rooms=ROOMS)


class DwellTest(unittest.TestCase):
    def test_next_label_ends_dwell(self):
        labels = [
            {"ts": 1000, "room": "kitchen", "devices": ["phone"]},
            {"ts": 2000, "room": "office", "devices": ["phone", "watch"]},
            {"ts": 3000, "room": None, "devices": ["phone"]},
        ]
        intervals = dwell_intervals(labels)
        self.assertEqual(len(intervals), 2)
        self.assertEqual(intervals[0]["end_ts"], 2000)
        self.assertEqual(intervals[1]["end_ts"], 3000)


def _obs(ts, proxy_ft, top="upstairs", bermuda="office"):
    return {
        "ts": ts,
        "device_ref": "phone_ref",
        "proxies": {
            "tablet": {"debounced_ft": proxy_ft, "state": "heard",
                       "rssi_dbm": -70},
            "office_proxy": {"debounced_ft": 30.0, "state": "heard"},
        },
        "top_room": top,
        "bermuda_area": bermuda,
    }


class CompareFitTest(unittest.TestCase):
    def _comparison(self):
        labels = [
            {"ts": 0, "room": "upstairs", "devices": ["phone"]},
            {"ts": 3600, "room": None, "devices": ["phone"]},
        ]
        # Tablet below reports 4 ft through the floor (Pete's case).
        observations = [_obs(60 + i * 60, 4.0) for i in range(50)]
        return compare_labels(
            labels, observations,
            device_refs={"phone": "phone_ref"},
            proxy_rooms={"tablet": "living_room",
                         "office_proxy": "office"},
            room_floors={"upstairs": "floor_2"},
            proxy_floors={"tablet": "floor_1", "office_proxy": "floor_1"},
        )

    def test_join_and_accuracy(self):
        comparison = self._comparison()
        self.assertGreater(comparison["matched_samples"], 40)
        self.assertEqual(comparison["classifier_accuracy"], 1.0)
        self.assertEqual(comparison["bermuda_accuracy"], 0.0)
        tablet = comparison["per_proxy"]["tablet"]
        self.assertEqual(tablet["cross_floor_median_ft"], 4.0)

    def test_vertical_fit_matches_pete_case(self):
        suggestions = fit_profiles(self._comparison())
        tablet = next(s for s in suggestions if s["proxy_id"] == "tablet")
        expected = round(10 * 3.0 * math.log10(10.0 / 4.0), 1)
        self.assertEqual(
            tablet["suggested_vertical_attenuation_db"], expected)
        self.assertAlmostEqual(expected, 11.9, places=1)

    def test_apply_requires_approval(self):
        suggestions = fit_profiles(self._comparison())
        with self.assertRaises(ValueError):
            apply_suggestions({}, suggestions)
        config = apply_suggestions({}, suggestions, approved=True)
        row = next(r for r in config["proxy_adjustments"]
                   if r["proxy_id"] == "tablet")
        self.assertEqual(row["vertical_attenuation_override_db"], 11.9)

    def test_store_round_trip(self):
        store = add_label(empty_store(), {
            "ts": 100, "room": "kitchen", "devices": ["phone", "watch"],
            "source": "chat",
        })
        self.assertEqual(len(store["labels"]), 1)
        self.assertEqual(store["labels"][0]["source"], "chat")


if __name__ == "__main__":
    unittest.main()
