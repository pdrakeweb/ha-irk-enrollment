"""Unit tests for admin panel payload shaping and start validation.

Run: python3 -m unittest discover tests
"""

import sys
import pathlib
import unittest
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1] / "custom_components" / "irk_enrollment"),
)

from core import (  # noqa: E402
    CONSENT_CHECKBOX_LABEL,
    CONSENT_SCOPE,
    derive_ceremony_state,
    enrollment_rows,
    status_payload,
    validate_start_request,
)

FAKE_IRK_HEX = "00112233445566778899aabbccddeeff"
FAKE_MAC = "AA:BB:CC:DD:EE:FF"


class TestValidateStart(unittest.TestCase):
    def test_valid(self):
        person, device, profile = validate_start_request(
            {
                "person_label": " Example Person ",
                "device_label": "Example Phone",
                "profile": "Keyboard",
                "consent_confirmed": True,
            }
        )
        self.assertEqual((person, device, profile),
                         ("Example Person", "Example Phone", "Keyboard"))

    def test_consent_must_be_explicit_true(self):
        for consent in (False, None, "true", 1):
            with self.assertRaises(ValueError):
                validate_start_request(
                    {
                        "person_label": "Person",
                        "device_label": "Phone",
                        "profile": "Keyboard",
                        "consent_confirmed": consent,
                    }
                )

    def test_rejects_bad_labels_and_profile(self):
        base = {"consent_confirmed": True, "profile": "Keyboard",
                "person_label": "Person", "device_label": "Phone"}
        for patch in (
            {"person_label": ""},
            {"device_label": "  "},
            {"person_label": "x" * 81},
            {"profile": "Bogus"},
            {"person_label": 42},
        ):
            with self.assertRaises(ValueError):
                validate_start_request({**base, **patch})
        with self.assertRaises(ValueError):
            validate_start_request("not a mapping")


class TestStatusPayload(unittest.TestCase):
    def test_shape_and_no_key_material(self):
        payload = status_payload(
            ceremony_state="waiting_for_station",
            advertising=None,
            profile="Keyboard",
            station_available=False,
            pending_person="Example Person",
            pending_device="Example Phone",
            last_outcome="enrolled",
            timeout_seconds_remaining=599.6,
        )
        self.assertEqual(payload["ceremony_state"], "waiting_for_station")
        self.assertIsNone(payload["advertising"])
        self.assertEqual(payload["timeout_seconds_remaining"], 600)
        self.assertIn("Keyboard", payload["profiles"])
        self.assertNotIn(FAKE_IRK_HEX, str(payload))
        self.assertNotIn(FAKE_MAC, str(payload))

    def test_unknown_profile_dropped(self):
        payload = status_payload(
            ceremony_state="idle", advertising=False, profile=FAKE_IRK_HEX,
            station_available=True, pending_person=None, pending_device=None,
            last_outcome=None, timeout_seconds_remaining=None,
        )
        self.assertIsNone(payload["profile"])

    def test_derive_state(self):
        self.assertEqual(derive_ceremony_state(False, False, False), "idle")
        self.assertEqual(
            derive_ceremony_state(True, True, None), "waiting_for_station")
        self.assertEqual(
            derive_ceremony_state(True, False, True), "advertising")
        self.assertEqual(
            derive_ceremony_state(False, False, True), "advertising")


class TestEnrollmentRows(unittest.TestCase):
    def test_rows_drop_unknown_fields_and_reverse(self):
        records = [
            {
                "person_label": "First", "device_label": "Phone A",
                "profile": "Keyboard", "started_at": "2026-01-01T00:00:00+00:00",
                "finished_at": "2026-01-01T00:01:00+00:00",
                "outcome": "enrolled", "verification": "verified",
                "scope": "text", "irk": FAKE_IRK_HEX, "mac": FAKE_MAC,
            },
            {
                "person_label": "Second", "device_label": "Watch B",
                "profile": "Heart Sensor",
                "started_at": "2026-01-02T00:00:00+00:00",
                "finished_at": None, "outcome": "stopped",
                "verification": "bogus",
            },
            "garbage",
        ]
        rows = enrollment_rows(records)
        self.assertEqual([r["person_label"] for r in rows], ["Second", "First"])
        self.assertNotIn(FAKE_IRK_HEX, str(rows))
        self.assertNotIn(FAKE_MAC, str(rows))
        self.assertNotIn("scope", rows[1])
        self.assertIsNone(rows[0]["verification"])

    def test_non_list(self):
        self.assertEqual(enrollment_rows(None), [])
        self.assertEqual(enrollment_rows({}), [])


class PanelFocusRegressionTest(unittest.TestCase):
    """Poll refresh must never replace form inputs (focus-loss bug)."""

    def test_shell_rendered_once_and_update_is_targeted(self):
        js = (
            pathlib.Path(__file__).resolve().parent.parent
            / "custom_components/irk_enrollment/www/irk-enrollment-panel.js"
        ).read_text()
        # innerHTML assigned exactly once, inside the one-time shell render.
        self.assertEqual(js.count("root.innerHTML"), 1)
        self.assertIn("_renderShell", js)
        self.assertIn("_shellRendered", js)
        # Poll path updates by id, never re-renders the form.
        self.assertNotIn("this._render()", js)
        update = js.split("_update() {", 1)[1]
        self.assertNotIn('getElementById("person")', update)
        self.assertNotIn('getElementById("device")', update)
        # Consent checked state may be read to gate Start; the input
        # itself is never replaced or rewritten by the poll path.
        self.assertIn("consentEl.checked", update)
        self.assertNotIn('getElementById("consent").checked =', update)

    def test_pickers_searchable_with_manual_fallback(self):
        js = (
            pathlib.Path(__file__).resolve().parent.parent
            / "custom_components/irk_enrollment/www/irk-enrollment-panel.js"
        ).read_text()
        self.assertIn('list="person-options"', js)
        self.assertIn('list="device-options"', js)
        self.assertIn("person.", js)
        self.assertIn("config/device_registry/list", js)
        self.assertIn("mobile_app", js)
        self.assertIn("type manually", js)
        # Picker refresh never runs while a picker input is focused.
        self.assertIn('focused.id === "person"', js)


class ConsentCopyTest(unittest.TestCase):
    def test_consent_copy_clear_and_start_gated(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        js = (root / "custom_components/irk_enrollment/www/irk-enrollment-panel.js").read_text()
        self.assertIn("Owner consent (required)", js)
        self.assertIn("The device owner agreed to this enrollment.", js)
        self.assertIn("Start stays disabled until consent is checked.", js)
        self.assertIn("consentEl && consentEl.checked", js)
        self.assertEqual(CONSENT_CHECKBOX_LABEL,
                         "The device owner agreed to this enrollment.")
        for phrase in ("Identity Resolving", "Private BLE Device",
                       "which room", "admins and", "backups can recover",
                       "stops tracking", "does not rotate"):
            self.assertIn(phrase, CONSENT_SCOPE)


if __name__ == "__main__":
    unittest.main()
