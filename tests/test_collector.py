import sys
import unittest
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1]
        / "custom_components" / "irk_enrollment"),
)

from collector import SnapshotCollector, estimate_rssi_dbm  # noqa: E402


class CollectorTest(unittest.TestCase):
    def test_rssi_estimate_inverts_bermuda_model(self):
        # 1 m at ref -45 dBm.
        self.assertAlmostEqual(estimate_rssi_dbm(3.28084), -45.0, places=1)
        self.assertLess(estimate_rssi_dbm(32.8084), -70)

    def test_retention_pruning(self):
        collector = SnapshotCollector(retention_s=100,
                                      max_rows_per_device=1000)
        for ts in range(0, 201, 5):
            collector.add(ts=ts, device_ref="phone", proxies={
                "tablet": {"debounced_ft": 4.0, "state": "heard"}})
        rows = collector.rows("phone")
        self.assertTrue(all(row["ts"] >= 100 for row in rows))
        self.assertEqual(rows[-1]["proxies"]["tablet"]["debounced_ft"], 4.0)
        self.assertTrue(rows[-1]["proxies"]["tablet"]["rssi_estimated"])

    def test_store_round_trip_and_export(self):
        collector = SnapshotCollector()
        collector.add(ts=1000, device_ref="phone", area="Kitchen",
                      room="kitchen", confidence=0.9, proxies={
                          "tablet": {"debounced_ft": 10.0,
                                     "state": "heard"}})
        restored = SnapshotCollector.from_store(collector.to_store())
        self.assertEqual(restored.stats()["total_rows"], 1)
        self.assertIn('"bermuda_area": "Kitchen"',
                      restored.export_jsonl())


if __name__ == "__main__":
    unittest.main()
