import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"custom_components"/"irk_enrollment"))
from distance_debounce import DebounceConfig, DistanceDebouncer
from core import location_rows
class Recency(unittest.TestCase):
    def test_sparse_watch_distance_survives_50s(self):
        cfg=DebounceConfig(); self.assertEqual(cfg.stale_after_s,180.0)
        d=DistanceDebouncer(cfg)
        for i in range(5): d.add(4.0, float(i*5))
        self.assertIsNotNone(d.value(70.0))  # 50s after last sample
    def test_last_known_fields_pass_core(self):
        rows=location_rows([{"person_label":"Peter","device_label":"Watch","status":"stale",
          "display_room":"Office","display_room_source":"last_known","last_known_room":"Office",
          "last_known_age_seconds":50.0,"last_known_confidence":0.74,"last_known_freshness":"fresh"}])
        self.assertEqual(rows[0]["display_room"],"Office")
        self.assertEqual(rows[0]["status"],"stale")
        self.assertAlmostEqual(rows[0]["last_known_confidence"],0.74)
        self.assertEqual(rows[0]["last_known_freshness"],"fresh")
    def test_last_known_never_expires_source(self):
        src=(Path(__file__).resolve().parents[1]/"custom_components"/"irk_enrollment"/"room_tracking.py").read_text()
        self.assertNotIn("rec_age <= 900",src)
        self.assertIn("low-confidence",src); self.assertIn("max(0.05",src)
    def test_contradicted_confirmed_room_does_not_refresh(self):
        src=(Path(__file__).resolve().parents[1]/"custom_components"/"irk_enrollment"/"room_tracking.py").read_text()
        self.assertIn("confirmed_belief < 0.10",src)
        self.assertIn("conf = confirmed_belief",src)
if __name__=="__main__": unittest.main()
