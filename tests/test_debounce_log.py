"""Log-domain debounce: noise trace, censoring, warm-up, step, stale."""

import importlib.util
import sys
import unittest
from pathlib import Path

_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"
_spec = importlib.util.spec_from_file_location(
    "distance_debounce", _BASE / "distance_debounce.py"
)
_dd = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _dd
_spec.loader.exec_module(_dd)
DebounceBank = _dd.DebounceBank
DebounceConfig = _dd.DebounceConfig
DistanceDebouncer = _dd.DistanceDebouncer


class DebounceLogTest(unittest.TestCase):
    def test_phase1_noise_trace_peak_under_20(self):
        d = DistanceDebouncer()
        for i in range(6):
            out = d.add(i * 10.0, 15.0)
        self.assertAlmostEqual(out, 15.0, delta=1.0)
        self.assertLess(d.add(60.0, 67.0), 20.0)   # pending step
        self.assertLess(d.add(70.0, 131.0), 20.0)  # censored-far
        self.assertEqual(d.censored_far, 1)
        self.assertEqual(d.last_decision, "censored_far")
        out = d.add(80.0, 16.0)
        self.assertTrue(12.0 < out < 20.0)
        self.assertGreaterEqual(d.rejected, 2)

    def test_censor_over_90_and_far_absent(self):
        d = DistanceDebouncer()
        for i in range(5):
            d.add(i * 10.0, 20.0)
        self.assertEqual(d.add(50.0, 95.0), 20.0)
        d.add(60.0, 120.0)
        # Third consecutive censored sample: proxy far/absent.
        self.assertIsNone(d.add(70.0, 200.0))
        self.assertTrue(d.diagnostics(70.0)["far_absent"])
        # A normal sample clears far/absent.
        self.assertIsNotNone(d.add(80.0, 21.0))

    def test_warmup_q35_seed_low_confidence(self):
        d = DistanceDebouncer()
        out = d.add(0.0, 56.0)
        self.assertEqual(out, 56.0)  # provisional, gate disarmed
        self.assertLess(d.confidence(0.0), 0.6)
        self.assertFalse(d.seeded)
        for i, value in enumerate([30.0, 28.0, 32.0, 29.0], start=1):
            out = d.add(i * 10.0, value)
        self.assertTrue(d.seeded)
        # q35 seed ignores the 56 ft anchor: settles near 29-30.
        self.assertTrue(25.0 < out < 34.0, out)

    def test_step_confirm_level_agree_and_midpoint(self):
        d = DistanceDebouncer()
        for i in range(6):
            d.add(i * 10.0, 40.0)
        self.assertGreater(d.add(60.0, 9.0), 30.0)   # pending 1
        self.assertGreater(d.add(70.0, 10.0), 30.0)  # pending 2
        out = d.add(80.0, 9.0)                       # pending 3: step
        self.assertEqual(d.last_decision, "step_confirmed")
        # 65% of the log gap: crosses the log midpoint (~19 ft) at
        # confirm, +20 s after the first step sample.
        self.assertLess(out, 19.0)
        for i in range(9, 13):
            out = d.add(i * 10.0, 9.5)
        self.assertLess(out, 11.0)

    def test_disagreeing_pending_cleared_as_noise(self):
        d = DistanceDebouncer()
        for i in range(6):
            d.add(i * 10.0, 15.0)
        d.add(60.0, 40.0)   # pending (ratio 2.67)
        out = d.add(70.0, 85.0)  # disagrees with 40 and with 15
        self.assertLess(out, 20.0)
        self.assertEqual(d.last_decision, "cleared_as_noise")

    def test_log_rate_cap(self):
        d = DistanceDebouncer(
            DebounceConfig(outlier_ratio=100.0, ema_alpha=1.0)
        )
        for i in range(5):
            d.add(i * 10.0, 10.0)
        # Window q35 jumps, but output moves at most 0.035 dex in 1 s
        # (plus the one-second minimum allowance).
        out = d.add(41.0, 80.0)
        self.assertLessEqual(out, 10.0 * 10**0.071)

    def test_stale_decay_and_absent(self):
        d = DistanceDebouncer()
        for i in range(5):
            d.add(i * 10.0, 20.0)
        self.assertEqual(d.value(65.0), 20.0)  # 25 s after last
        self.assertLess(d.confidence(80.0), d.confidence(50.0))
        self.assertIsNone(d.value(101.0))  # > 60 s stale: absent
        # Abbreviated re-warm-up after 60-180 s absence.
        out = d.add(150.0, 60.0)
        self.assertIsNotNone(out)
        self.assertFalse(d.seeded)

    def test_sanity_and_clamp(self):
        d = DistanceDebouncer()
        self.assertEqual(d.add(0.0, 20.0), 20.0)
        for bad in (0.0, -5.0, float("inf"), float("nan")):
            self.assertEqual(d.add(10.0, bad), 20.0)
        self.assertEqual(d.rejected, 4)
        # Below-floor accepted values clamp to 1.5 ft, not reject.
        d2 = DistanceDebouncer()
        self.assertEqual(d2.add(0.0, 0.2), 1.5)

    def test_bank_snapshot_and_stats(self):
        bank = DebounceBank()
        bank.add("tablet", 0.0, 12.0)
        bank.add("attic", 0.0, 35.0)
        bank.add("tablet", 50.0, 13.0)
        snap = bank.snapshot(70.0)
        self.assertIn("tablet", snap)
        self.assertNotIn("attic", snap)
        self.assertEqual(bank.stats()["tablet"]["accepted"], 2)
        self.assertIn("censored_far", bank.stats()["tablet"])


if __name__ == "__main__":
    unittest.main()
