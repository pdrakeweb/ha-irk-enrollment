import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent /
                       "custom_components" / "irk_enrollment"))

from locating_config import (  # noqa: E402
    client_corrected_distance_ft,
    client_raw_distance_ft,
    client_seed_suggestions,
    effective_client_transform,
    effective_client_tx_offset_db,
    empty_config,
    infer_client_kind,
    validate_locating_config,
)
from ground_truth import (  # noqa: E402
    apply_client_suggestions,
    fit_client_formula,
    fit_client_profiles,
)
from distance_debounce import DebounceBank  # noqa: E402


def config_with_watch():
    cfg = empty_config()
    cfg["client_adjustment_profiles"] = [
        {"id": "watch", "name": "Watch", "kind": "watch",
         "model": "", "tx_offset_db": 20},
        {"id": "galaxy-watch", "name": "Galaxy Watch", "kind": "watch",
         "model": "Galaxy Watch Ultra", "tx_offset_db": 33.6},
    ]
    return validate_locating_config(cfg)


class ClientProfiles(unittest.TestCase):
    def test_seed_math(self):
        seed = client_seed_suggestions()[0]
        self.assertEqual(seed["tx_offset_db"], 33.0)
        self.assertEqual(seed["formula"], "constant_db")
        self.assertTrue(seed["review_only"])
        corrected = client_corrected_distance_ft(
            264.0, tx_offset_db=seed["tx_offset_db"])
        self.assertAlmostEqual(corrected, 21.0, delta=0.5)
        # Master Bedroom overnight medians land at phone scale.
        self.assertAlmostEqual(client_corrected_distance_ft(
            130.6, tx_offset_db=33.0), 10.4, delta=0.3)
        self.assertAlmostEqual(client_corrected_distance_ft(
            354.3, tx_offset_db=33.0), 28.1, delta=0.5)

    def test_correction_before_censor_keeps_watch_sightings(self):
        # Raw 131 ft is far-censored by the debouncer; corrected
        # at feed time it is accepted evidence.
        raw_bank = DebounceBank()
        for i in range(5):
            raw_bank.add("tablet", float(i * 10), 131.0)
        self.assertEqual(raw_bank.snapshot(40.0), {})
        transform = {"formula": "constant_db", "tx_offset_db": 33.0}
        bank = DebounceBank()
        for i in range(5):
            bank.add("tablet", float(i * 10),
                     client_corrected_distance_ft(
                         131.0, transform=transform))
        snap = bank.snapshot(40.0)
        self.assertAlmostEqual(snap["tablet"], 10.4, delta=0.5)
        # Capture stores raw scale again.
        self.assertAlmostEqual(client_raw_distance_ft(
            snap["tablet"], transform=transform), 131.0, delta=1.0)

    def test_power_law_formula_round_trip_and_validation(self):
        cfg = empty_config()
        cfg["client_adjustment_profiles"] = [{
            "id": "w", "name": "W", "kind": "watch", "model": "",
            "formula": "power_law", "scale": 0.5, "exponent": 0.8}]
        cfg = validate_locating_config(cfg)
        transform = effective_client_transform(
            cfg, device_label="Galaxy Watch Ultra")
        self.assertEqual(transform["formula"], "power_law")
        corrected = client_corrected_distance_ft(
            100.0, transform=transform)
        self.assertAlmostEqual(corrected, 0.5 * 100.0 ** 0.8)
        self.assertAlmostEqual(client_raw_distance_ft(
            corrected, transform=transform), 100.0, delta=0.01)
        cfg["client_adjustment_profiles"][0]["exponent"] = 3.0
        with self.assertRaises(ValueError):
            validate_locating_config(cfg)

    def test_fit_formula_watch_pairs_recommends_constant(self):
        # Paired medians Dec 16-17, 2026 (watch, phone).
        pairs = [(32.8, 4.1), (128.2, 7.6), (481.6, 52.0),
                 (39.8, 2.8), (76.3, 6.1), (191.7, 15.2),
                 (446.0, 35.4), (130.6, 9.6), (130.6, 13.1),
                 (354.3, 35.4), (264.0, 20.0)]
        fit = fit_client_formula(pairs)
        self.assertEqual(fit["recommended_formula"], "constant_db")
        self.assertAlmostEqual(fit["tx_offset_db"], 33.0, delta=0.2)
        self.assertAlmostEqual(fit["power_exponent"], 1.0, delta=0.05)

    def test_model_beats_kind_and_override_wins(self):
        cfg = config_with_watch()
        self.assertEqual(effective_client_tx_offset_db(
            cfg, device_label="Galaxy Watch Ultra (samsung SM-L705U)"),
            33.6)
        self.assertEqual(effective_client_tx_offset_db(
            cfg, device_label="Apple Watch"), 20.0)
        self.assertEqual(effective_client_tx_offset_db(
            cfg, device_label="Pixel 10 Pro"), 0.0)
        cfg["client_adjustments"] = [{
            "device_ref": "abc123", "profile_id": None,
            "tx_offset_override_db": 5}]
        cfg = validate_locating_config(cfg)
        self.assertEqual(effective_client_tx_offset_db(
            cfg, device_label="Galaxy Watch Ultra",
            device_ref_value="abc123"), 5.0)

    def test_kind_inference_and_validation(self):
        self.assertEqual(infer_client_kind("Galaxy Watch Ultra"), "watch")
        self.assertEqual(infer_client_kind("Pixel 10 Pro"), "phone")
        cfg = empty_config()
        cfg["client_adjustment_profiles"] = [{
            "id": "x", "name": "X", "kind": "", "model": "",
            "tx_offset_db": 1}]
        with self.assertRaises(ValueError):
            validate_locating_config(cfg)

    def test_fit_and_apply_review_only(self):
        comparison = {"per_device": {"ref1": {
            "same_room_median_ft": 120.0, "same_room_samples": 50}}}
        suggestions = fit_client_profiles(
            comparison, settings={"max_delta_db": 40})
        self.assertEqual(len(suggestions), 1)
        expected = round(30 * math.log10(120.0 / 12.0), 1)
        self.assertEqual(suggestions[0]["suggested_tx_offset_db"], expected)
        with self.assertRaises(ValueError):
            apply_client_suggestions(empty_config(), suggestions)
        applied = apply_client_suggestions(
            empty_config(), suggestions, approved=True)
        self.assertEqual(
            applied["client_adjustments"][0]["tx_offset_override_db"],
            expected)
        validate_locating_config(applied)


if __name__ == "__main__":
    unittest.main()
