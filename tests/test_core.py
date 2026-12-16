"""Unit tests for the pure core logic. Run: python3 -m unittest discover tests"""

import base64
import sys
import unittest
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1] / "custom_components" / "irk_enrollment"),
)

from core import (  # noqa: E402
    CaptureError,
    ConsentRecord,
    Watchdog,
    irk_byte_variants,
    normalize_irk,
    location_rows,
    private_ble_error_summary,
    parse_capture_event,
    redact,
)

FAKE_IRK_HEX = "00112233445566778899aabbccddeeff"
FAKE_MAC = "AA:BB:CC:DD:EE:FF"


class TestParseCapture(unittest.TestCase):
    def test_valid_hex(self):
        capture = parse_capture_event(
            {
                "irk": FAKE_IRK_HEX.upper(),
                "mac": FAKE_MAC.lower(),
                "verification": "verified",
                "device_id": "abc123",
            }
        )
        self.assertEqual(capture.irk, FAKE_IRK_HEX)
        self.assertEqual(capture.mac, FAKE_MAC)
        self.assertEqual(capture.verification, "verified")

    def test_valid_base64(self):
        encoded = base64.b64encode(bytes(range(16))).decode()
        self.assertEqual(normalize_irk(encoded), encoded)

    def test_rejects_all_zero(self):
        with self.assertRaises(CaptureError):
            normalize_irk("00" * 16)
        with self.assertRaises(CaptureError):
            normalize_irk(base64.b64encode(bytes(16)).decode())

    def test_byte_variants_and_error_summary(self):
        variants = irk_byte_variants(FAKE_IRK_HEX)
        self.assertEqual(variants[0], FAKE_IRK_HEX)
        self.assertEqual(variants[1], bytes.fromhex(FAKE_IRK_HEX)[::-1].hex())
        summary, retryable = private_ble_error_summary({"irk": "not_found"})
        self.assertEqual(summary, "irk=not_found")
        self.assertTrue(retryable)
        summary, retryable = private_ble_error_summary({"irk": "invalid_irk"})
        self.assertFalse(retryable)

    def test_repr_hides_key(self):
        capture = parse_capture_event({"irk": FAKE_IRK_HEX, "mac": FAKE_MAC})
        self.assertNotIn(FAKE_IRK_HEX, repr(capture))
        self.assertNotIn(FAKE_MAC, repr(capture))
        self.assertNotIn(FAKE_IRK_HEX, str(capture.redacted()))

    def test_rejects_bad_payloads_without_echoing(self):
        for payload in (
            None,
            {},
            {"irk": "not-a-key-value-here!!", "mac": FAKE_MAC},
            {"irk": FAKE_IRK_HEX, "mac": "nope"},
            {"irk": base64.b64encode(b"short").decode(), "mac": FAKE_MAC},
        ):
            with self.assertRaises(CaptureError) as ctx:
                parse_capture_event(payload)
            self.assertNotIn(FAKE_IRK_HEX, str(ctx.exception))

    def test_unknown_verification_downgrades(self):
        capture = parse_capture_event(
            {"irk": FAKE_IRK_HEX, "mac": FAKE_MAC, "verification": "bogus"}
        )
        self.assertEqual(capture.verification, "unverified")


class TestRedact(unittest.TestCase):
    def test_redacts_keys_and_values(self):
        data = {
            "irk": FAKE_IRK_HEX,
            "nested": {"mac": FAKE_MAC, "note": FAKE_IRK_HEX, "ok": "idle"},
            "list": [FAKE_MAC, "Keyboard"],
        }
        out = redact(data)
        self.assertNotIn(FAKE_IRK_HEX, str(out))
        self.assertNotIn(FAKE_MAC, str(out))
        self.assertEqual(out["nested"]["ok"], "idle")


class TestConsentRecord(unittest.TestCase):
    def test_record_has_no_key_fields(self):
        record = ConsentRecord.start("Example Person", "Example Phone", "Keyboard")
        record.finish("enrolled", verification="verified")
        data = record.as_dict()
        self.assertEqual(data["outcome"], "enrolled")
        self.assertNotIn("irk", data)
        self.assertNotIn("mac", data)

    def test_requires_labels_and_profile(self):
        with self.assertRaises(ValueError):
            ConsentRecord.start("", "Phone", "Keyboard")
        with self.assertRaises(ValueError):
            ConsentRecord.start("Person", "Phone", "Bogus")


class TestWatchdog(unittest.TestCase):
    def test_expiry(self):
        dog = Watchdog(timeout_seconds=600)
        self.assertFalse(dog.expired(now=1000))
        dog.advertising_changed(True, now=100)
        self.assertFalse(dog.expired(now=699))
        self.assertTrue(dog.expired(now=700))
        dog.advertising_changed(False, now=700)
        self.assertFalse(dog.expired(now=5000))
        self.assertIsNone(dog.seconds_remaining(now=5000))


if __name__ == "__main__":
    unittest.main()


class TestFloorCorrectedPayload(unittest.TestCase):
    def test_location_rows_preserve_floor_correction(self):
        rows = location_rows([
            {
                "person_label": "Peter",
                "device_label": "Pixel",
                "area": "Upstairs",
                "debounced_distances": [{
                    "proxy": "Ble Proxy Tablet",
                    "distance_ft": 10.0,
                    "raw_distance_ft": 4.0,
                    "proxy_floor_id": "first_floor",
                    "distance_floor_id": "second_floor",
                    "vertical_attenuation_db": 12.0,
                    "mac": FAKE_MAC,
                }],
                "device_detection": [{
                    "proxy": "Ble Proxy Tablet",
                    "proxy_id": "proxy_tablet",
                    "detection": "heard",
                    "distance_available": True,
                    "raw_ft": 4.0,
                    "debounced_ft": 4.0,
                    "floor_corrected_ft": 10.0,
                    "proxy_floor_id": "first_floor",
                    "distance_floor_id": "second_floor",
                    "vertical_attenuation_db": 12.0,
                    "mac": FAKE_MAC,
                }],
            }
        ])
        self.assertEqual(rows[0]["debounced_distances"][0]["distance_ft"], 10.0)
        self.assertEqual(rows[0]["debounced_distances"][0]["raw_distance_ft"], 4.0)
        self.assertEqual(rows[0]["device_detection"][0]["floor_corrected_ft"], 10.0)
        self.assertEqual(rows[0]["device_detection"][0]["vertical_attenuation_db"], 12.0)
        self.assertNotIn(FAKE_MAC, str(rows))
