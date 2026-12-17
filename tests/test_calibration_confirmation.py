"""Calibration confirmation mode tests (offline stubs)."""

import asyncio
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]
                       / "custom_components" / "irk_enrollment"))

from calibration_confirmation import (  # noqa: E402
    ConfirmationManager, build_payload, parse_action, validate_settings)

NOON = datetime(2026, 12, 16, 12, 0).astimezone()


class FakeStore:
    def __init__(self):
        self.data = None

    async def async_load(self):
        return self.data

    async def async_save(self, data):
        self.data = data


class FakeTracker:
    def __init__(self, room="Kitchen", conf=0.6):
        self.room, self.conf = room, conf
        self.labels = []

    def get_room_state(self):
        return {"devices": [{
            "device_ref": "phone1", "person_label": "Peter",
            "device_label": "Pixel", "confirmed_room": self.room,
            "classifier_room": self.room,
            "classifier_confidence": self.conf,
            "bermuda_area": self.room, "data_age_seconds": 5}]}

    def _areas(self):
        return {"kitchen": {"name": "Kitchen"},
                "office": {"name": "Office"}}

    async def async_ground_truth_label(self, data):
        self.labels.append(data)
        return {}


def make_mgr(tracker, **settings):
    calls = []

    async def async_call(domain, service, data, blocking=False):
        calls.append((domain, service, data))

    hass = SimpleNamespace(
        services=SimpleNamespace(async_call=async_call),
        bus=SimpleNamespace(async_listen=lambda *a: (lambda: None)))
    mgr = ConfirmationManager(
        hass, lambda: SimpleNamespace(room_tracker=tracker),
        store=FakeStore(), now_fn=lambda: NOON,
        track_interval_fn=lambda *a: (lambda: None))
    base = {"enabled": True, "notify_targets": ["mobile_app_pixel"],
            "dwell_seconds": 0}
    base.update(settings)
    mgr.settings = validate_settings(base)
    return mgr, calls


class TestPure(unittest.TestCase):
    def test_default_off_no_targets(self):
        s = validate_settings(None)
        self.assertFalse(s["enabled"])
        self.assertEqual(s["notify_targets"], [])
        self.assertGreaterEqual(s["room_cooldown_minutes"], 60)

    def test_room_cooldown_minimum_60(self):
        with self.assertRaises(ValueError):
            validate_settings({"room_cooldown_minutes": 30})

    def test_payload_actions(self):
        p = build_payload("abc123", "Kitchen")
        self.assertEqual(p["message"], "Are you in Kitchen?")
        titles = [a["title"] for a in p["data"]["actions"]]
        self.assertEqual(titles, ["Center", "Corner", "Edge", "NA", "No"])
        self.assertEqual(parse_action(p["data"]["actions"][0]["action"]),
                         ("abc123", "center"))
        self.assertIsNone(parse_action("OTHER"))


class TestManager(unittest.TestCase):
    def run_async(self, coro):
        return asyncio.get_event_loop_policy().new_event_loop() \
            .run_until_complete(coro)

    def test_disabled_sends_nothing(self):
        mgr, calls = make_mgr(FakeTracker(), enabled=False)
        self.assertIsNone(self.run_async(mgr.async_tick(NOON)))
        self.assertEqual(calls, [])

    def test_prompt_then_center_records_label(self):
        tracker = FakeTracker()
        mgr, calls = make_mgr(tracker)
        # First tick starts stability clock; second prompts.
        self.run_async(mgr.async_tick(NOON))
        pid = self.run_async(mgr.async_tick(NOON + timedelta(seconds=1)))
        self.assertIsNotNone(pid)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][2]["message"], "Are you in Kitchen?")
        outcome = self.run_async(
            mgr.async_handle_action(f"IRK_CAL_{pid}_center", NOON))
        self.assertEqual(outcome, "confirmed:center")
        self.assertEqual(tracker.labels[0]["room"], "kitchen")
        self.assertIn("spot:center", tracker.labels[0]["note"])

    def test_na_and_timeout_discard_no_records_negative(self):
        tracker = FakeTracker()
        mgr, _ = make_mgr(tracker, cooldown_minutes=0)
        self.run_async(mgr.async_tick(NOON))
        pid = self.run_async(mgr.async_tick(NOON))
        self.assertEqual(self.run_async(
            mgr.async_handle_action(f"IRK_CAL_{pid}_na", NOON)), "discarded")
        self.assertEqual(tracker.labels, [])
        self.assertEqual(mgr.negatives, [])
        # Same room within 60m: per-room cooldown blocks re-ask.
        self.assertIsNone(self.run_async(
            mgr.async_tick(NOON + timedelta(minutes=30))))
        # After 61m it may ask again; timeout discards.
        pid2 = self.run_async(mgr.async_tick(NOON + timedelta(minutes=61)))
        self.assertIsNotNone(pid2)
        mgr._expire(NOON + timedelta(minutes=61 + 11))
        self.assertEqual(mgr.stats["timeout"], 1)
        self.assertEqual(tracker.labels, [])

    def test_no_records_negative(self):
        tracker = FakeTracker()
        mgr, _ = make_mgr(tracker)
        self.run_async(mgr.async_tick(NOON))
        pid = self.run_async(mgr.async_tick(NOON))
        self.assertEqual(self.run_async(
            mgr.async_handle_action(f"IRK_CAL_{pid}_no", NOON)), "negative")
        self.assertEqual(mgr.negatives[0]["room"], "Kitchen")
        self.assertEqual(tracker.labels, [])

    def test_quiet_hours_and_daily_cap(self):
        mgr, calls = make_mgr(FakeTracker())
        night = NOON.replace(hour=23)
        self.run_async(mgr.async_tick(night))
        self.assertIsNone(self.run_async(mgr.async_tick(night)))
        mgr2, calls2 = make_mgr(FakeTracker(), max_per_day=0)
        self.run_async(mgr2.async_tick(NOON))
        self.assertIsNone(self.run_async(mgr2.async_tick(NOON)))
        self.assertEqual(calls + calls2, [])


if __name__ == "__main__":
    unittest.main()
