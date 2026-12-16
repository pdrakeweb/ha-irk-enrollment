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
    advertised_name,
    derive_ceremony_state,
    enrollment_rows,
    location_rows,
    status_payload,
    suggest_profile,
    verification_label,
    validate_calibration_start,
    validate_start_request,
    wizard_stage,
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
        # Poll path may read input values; it never assigns/replaces them.
        self.assertNotIn('getElementById("person").value =', update)
        self.assertNotIn('getElementById("device").value =', update)
        self.assertNotIn('getElementById("profile").value =', update)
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


class WizardLogicTest(unittest.TestCase):
    def test_stage_transitions(self):
        self.assertEqual(wizard_stage(ceremony_state="advertising",
                                      last_outcome=None,
                                      outcome_is_new=False), "wait")
        self.assertEqual(wizard_stage(ceremony_state="waiting_for_station",
                                      last_outcome="enrolled",
                                      outcome_is_new=True), "wait")
        self.assertEqual(wizard_stage(ceremony_state="idle",
                                      last_outcome="enrolled",
                                      outcome_is_new=True), "verify")
        self.assertEqual(
            wizard_stage(ceremony_state="idle",
                         last_outcome="private_ble_abort_already_configured",
                         outcome_is_new=True), "verify")
        for outcome in ("advertising_timeout", "station_unavailable",
                        "stopped", "mismatch_recapture"):
            self.assertEqual(wizard_stage(ceremony_state="idle",
                                          last_outcome=outcome,
                                          outcome_is_new=True), "retry")
        self.assertEqual(wizard_stage(ceremony_state="idle",
                                      last_outcome="enrolled",
                                      outcome_is_new=False), "select")

    def test_profile_suggestion_and_advertised_name(self):
        self.assertEqual(suggest_profile("Example iPhone"), "Heart Sensor")
        self.assertEqual(suggest_profile("Galaxy Watch"), "Heart Sensor")
        self.assertEqual(suggest_profile("Pixel Phone"), "Keyboard")
        self.assertEqual(advertised_name("Keyboard"), "Logitech K380")
        self.assertEqual(advertised_name("Heart Sensor"), "IRK Capture")
        self.assertIsNone(advertised_name("bogus"))

    def test_unverified_wording_not_failure(self):
        self.assertIn("not a failure", verification_label("unverified"))

    def test_panel_has_wizard_pages_and_locations(self):
        js = (pathlib.Path(__file__).resolve().parent.parent
              / "custom_components/irk_enrollment/www/irk-enrollment-panel.js"
              ).read_text()
        for marker in ('id="page-1"', 'id="page-2"', 'id="page-3"',
                       'id="page-4"', "Confirm authorization",
                       "Verify connection", "Device Locations",
                       "irk_enrollment/locations", "_autoAdvance",
                       "Awaiting Bermuda"):
            self.assertIn(marker, js)


class LocationRowsTest(unittest.TestCase):
    def test_grouping_sort_and_redaction(self):
        rows = location_rows([
            {"person_label": "B", "device_label": "Phone B", "area": None,
             "tracker_state": "home", "bermuda_present": False,
             "irk": FAKE_IRK_HEX, "mac": FAKE_MAC},
            {"person_label": "A", "device_label": "Phone A",
             "area": "Kitchen", "floor": "First Floor", "distance": 12.34,
             "distance_unit": "ft", "nearest_scanner": "Kitchen Gateway",
             "tracker_state": "home", "bermuda_present": True,
             "last_updated": "2026-01-01T00:00:00+00:00"},
            {"person_label": "C", "device_label": "Watch C",
             "area": "unknown", "distance": "bogus",
             "tracker_state": "bogus"},
            "garbage",
        ])
        self.assertEqual([r["person_label"] for r in rows], ["A", "B", "C"])
        self.assertEqual(rows[0]["distance"], 12.3)
        self.assertIsNone(rows[1]["area"])
        self.assertIsNone(rows[2]["distance"])
        self.assertIsNone(rows[2]["tracker_state"])
        self.assertNotIn(FAKE_IRK_HEX, str(rows))
        self.assertNotIn(FAKE_MAC, str(rows))

    def test_non_list(self):
        self.assertEqual(location_rows(None), [])


class AutoVerifyTest(unittest.TestCase):
    def _now(self):
        from datetime import datetime, timezone
        return datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    def test_bermuda_evidence_upgrades_unverified(self):
        from core import apply_tracking_verification
        records = [{"outcome": "enrolled", "verification": "unverified"}]
        devices = [{"bermuda_present": True, "area": "Living Room",
                    "tracker_state": "home",
                    "last_updated": "2026-01-01T11:59:00+00:00"}]
        self.assertEqual(
            apply_tracking_verification(records, devices, self._now()), 1)
        self.assertEqual(records[0]["verification"], "verified_by_tracking")
        self.assertEqual(records[0]["verification_evidence"], "bermuda")
        self.assertIn("2026-01-01", records[0]["verification_at"])

    def test_tracker_home_evidence_and_stale_rejected(self):
        from core import apply_tracking_verification
        records = [{"outcome": "enrolled", "verification": None}]
        stale = [{"bermuda_present": False, "area": None,
                  "tracker_state": "home",
                  "last_updated": "2026-01-01T10:00:00+00:00"}]
        self.assertEqual(
            apply_tracking_verification(records, stale, self._now()), 0)
        fresh = [dict(stale[0],
                      last_updated="2026-01-01T11:58:00+00:00")]
        self.assertEqual(
            apply_tracking_verification(records, fresh, self._now()), 1)
        self.assertEqual(
            records[0]["verification_evidence"], "tracker_home")

    def test_never_downgrades_or_touches_failures(self):
        from core import apply_tracking_verification
        device = {"bermuda_present": True, "area": "Kitchen",
                  "tracker_state": "home",
                  "last_updated": "2026-01-01T11:59:30+00:00"}
        for record in (
            {"outcome": "enrolled", "verification": "verified"},
            {"outcome": "enrolled", "verification": "verified_by_tracking"},
            {"outcome": "mismatch_recapture", "verification": "mismatch"},
            {"outcome": "stopped", "verification": None},
        ):
            before = dict(record)
            self.assertEqual(
                apply_tracking_verification([record], [device],
                                            self._now()), 0)
            self.assertEqual(record, before)

    def test_rows_and_label_carry_verified_by_tracking(self):
        rows = enrollment_rows([{
            "person_label": "A", "device_label": "Phone",
            "profile": "Keyboard", "outcome": "enrolled",
            "verification": "verified_by_tracking",
            "verification_evidence": "bermuda",
            "verification_at": "2026-01-01T12:00:00+00:00",
            "irk": FAKE_IRK_HEX,
        }])
        self.assertEqual(rows[0]["verification"], "verified_by_tracking")
        self.assertEqual(rows[0]["verification_evidence"], "bermuda")
        self.assertNotIn(FAKE_IRK_HEX, str(rows))
        locs = location_rows([{
            "person_label": "A", "device_label": "Phone",
            "area": "Living Room", "bermuda_present": True,
            "verification": "verified_by_tracking",
            "verification_evidence": "bermuda",
        }])
        self.assertEqual(locs[0]["verification"], "verified_by_tracking")
        self.assertIn("Verified by tracking",
                      verification_label("verified_by_tracking"))
        from core import VERIFICATION_HELP
        self.assertIn("identity", VERIFICATION_HELP)
        self.assertIn("forget the pairing", VERIFICATION_HELP)


class PanelTabsTest(unittest.TestCase):
    def test_tabs_present_locations_default_keyboard(self):
        js = (pathlib.Path(__file__).resolve().parent.parent
              / "custom_components/irk_enrollment/www/irk-enrollment-panel.js"
              ).read_text()
        for marker in ('role="tablist"', 'data-tab="locations"',
                       'data-tab="enrollments"', 'data-tab="wizard"',
                       "Device Locations", "Enrollments / History",
                       "New Enrollment", 'this._tab = "locations"',
                       "ArrowRight", "ArrowLeft", "aria-selected",
                       "Verified by tracking", "verification-help"):
            self.assertIn(marker, js)


class CalibrationPanelTest(unittest.TestCase):
    def test_validate_calibration_start(self):
        self.assertEqual(
            validate_calibration_start(
                {"device_index": 0, "room": " Living Room ",
                 "spot": "couch arm", "duration_seconds": 60}
            ),
            (0, "Living Room", "couch arm", 60),
        )
        for bad in (
            {"device_index": -1, "room": "Kitchen", "spot": "counter"},
            {"device_index": 0, "room": "", "spot": "counter"},
            {"device_index": 0, "room": "Kitchen", "spot": " "},
            {"device_index": 0, "room": "Kitchen", "spot": "counter",
             "duration_seconds": 5},
            {"device_index": 0, "room": "Kitchen", "spot": "counter",
             "duration_seconds": 999},
        ):
            with self.assertRaises(ValueError):
                validate_calibration_start(bad)

    def test_location_rows_carry_shadow_fields(self):
        rows = location_rows([{
            "person_label": "A", "device_label": "Phone",
            "area": "Kitchen", "bermuda_present": True,
            "classifier_room": "Living Room",
            "classifier_confidence": 0.9234,
            "classifier_runner_up": "Kitchen",
            "classifier_model": "bayes",
            "classifier_agrees": False,
            "calibration_windows": 36,
            "debounced_distances": [
                {"proxy": "Ble Proxy Tablet", "distance_ft": 12.34},
                {"proxy": "Kitchen Bluetooth Gateway", "distance_ft": 20.0},
                {"proxy": FAKE_MAC, "distance_ft": "bogus"},
            ],
            "irk": FAKE_IRK_HEX,
        }])
        row = rows[0]
        self.assertEqual(row["classifier_room"], "Living Room")
        self.assertEqual(row["classifier_confidence"], 0.923)
        self.assertEqual(row["classifier_agrees"], False)
        self.assertEqual(row["calibration_windows"], 36)
        self.assertEqual(
            [d["proxy"] for d in row["debounced_distances"]],
            ["Ble Proxy Tablet", "Kitchen Bluetooth Gateway"],
        )
        self.assertNotIn(FAKE_IRK_HEX, str(rows))

    def test_panel_has_calibration_and_shadow(self):
        js = (pathlib.Path(__file__).resolve().parent.parent
              / "custom_components/irk_enrollment/www/irk-enrollment-panel.js"
              ).read_text()
        for marker in ("Room calibration (shadow mode)",
                       "Classifier (shadow)", "Debounced per-proxy",
                       "irk_enrollment/calibration_start",
                       "irk_enrollment/calibration_export",
                       "irk_enrollment/calibration_import",
                       "Bermuda stays authoritative",
                       'id="cal-room"', 'id="cal-spot"'):
            self.assertIn(marker, js)


def _panel_js():
    return (
        pathlib.Path(__file__).resolve().parent.parent
        / "custom_components/irk_enrollment/www/irk-enrollment-panel.js"
    ).read_text()


class SetupWizardPanelTest(unittest.TestCase):
    def test_tab_order(self):
        js = _panel_js()
        order = [js.index(f'data-tab="{tab}"') for tab in (
            "locations", "calibration", "setup", "enrollments", "wizard")]
        self.assertEqual(order, sorted(order))
        for marker in ("Calibration", "Setup Wizard", 'id="tab-calibration"',
                       'id="tab-setup"'):
            self.assertIn(marker, js)

    def test_wizard_steps_and_contract_commands(self):
        js = _panel_js()
        for marker in (
            "Step 1: Locating areas", "Step 2: Room connections",
            "Step 3: Proxy locations", "Step 4: Review and save",
            "irk_enrollment/locating",
            "irk_enrollment/locating_save",
            "irk_enrollment/map_export",
            "irk_enrollment/map_import",
            "selected_area_ids", "proxy_locations", "adjacency",
            "dry_run: dryRun", "Import dry run", "Apply import",
            "Export map", "Save locating config", "Config version",
            'id="setup-search"', "Search areas",
            "In one room", "Intersection of two rooms",
            "Unsaved changes", "Discard changes",
            "Leave Setup Wizard?",
        ):
            self.assertIn(marker, js)

    def test_adjacency_types_and_validation(self):
        js = _panel_js()
        for marker in ('"door", "open", "stair"', "Add connection",
                       "Duplicate connection", "must differ",
                       "must be a number or empty"):
            self.assertIn(marker, js)

    def test_unknown_never_placeholder_as_fact(self):
        js = _panel_js()
        # Absence of an edge stays unknown; new edges start unconfirmed;
        # fallback selection starts empty; coordinates start unmeasured.
        self.assertIn("never treated as connected", js)
        self.assertIn("All pairs unknown.", js)
        self.assertIn(
            's.adjacency.push({ a: "", b: "", type: "door", '
            'confirmed: false })', js)
        self.assertIn("areas, selected: [], adjacency: []", js)
        self.assertIn("leave empty when", js)
        for banned in ("assumed adjacent", "default connection",
                       "placeholder room", "guessed"):
            self.assertNotIn(banned, js.lower())

    def test_poll_never_rerenders_setup_body(self):
        js = _panel_js()
        self.assertEqual(js.count("body.innerHTML = this._setupHtml()"), 1)
        update = js.split("  _update() {", 1)[1]
        self.assertIn("this._setupRenderedStep === 0", update)
        self.assertIn("[hidden] { display: none !important; }", js)


    def test_backend_contract_names_and_shapes(self):
        js = _panel_js()
        # Exact backend websocket names; the old guessed names are gone.
        for marker in (
            'type: "irk_enrollment/locating"',
            'type: "irk_enrollment/locating_save"',
            'type: "irk_enrollment/map_export"',
            'type: "irk_enrollment/map_import"',
            # locating payload: config + sibling areas/proxies/meta
            "effective_selected_area_ids", "selection_source",
            "unknown_pairs", "adjacency_placeholder", "has_house_map",
            "floor_name", "floor_level", "calibration_windows",
            "heartbeat_age_s", "row.location", "savedById",
            # save payload is exactly the stored config shape
            "selected_area_ids", "proxy_locations", "adjacency",
            "updated_at: s.updatedAt || null",
            "version: s.version == null ? 1 : s.version",
            # map export/import shapes
            "result.map_json", "result.source",
            "map_json: s.importMapJson", "dry_run: dryRun",
            "result.applied", "result.report", "result.config",
            "result.warnings", "Import applied",
        ):
            self.assertIn(marker, js)
        for banned in (
            "locating_config/get", "locating_config/save",
            "irk_enrollment/map/export", "irk_enrollment/map/import",
            "map: s.importMap", '"single"',
            "proxy_id: p.proxy_id, proxy_name:",
        ):
            self.assertNotIn(banned, js)

    def test_proxy_mode_room_not_single(self):
        js = _panel_js()
        # Backend proxy mode is room|intersection everywhere.
        self.assertIn('value="room"', js)
        self.assertIn('p.mode === "room"', js)
        self.assertIn('mode: "room"', js)
        self.assertIn('"intersection" : "room"', js)

    def test_empty_selection_warns_hmm_off_not_blocked(self):
        js = _panel_js()
        for marker in (
            "No locating areas selected. Saving this ",
            "turns the room HMM off",
            "saving turns ",
            "the room HMM off.",
            "Save anyway?",
            "Room HMM is off (no areas selected).",
            "placement is paused (HMM off)",
        ):
            self.assertIn(marker, js)
        # Empty selection must not be a hard validation error again.
        self.assertNotIn("Select at least one locating area.", js)


class ShadowLocationsPanelTest(unittest.TestCase):
    def test_shadow_status_credible_and_health(self):
        js = _panel_js()
        for marker in (
            "Shadow mode", "Classifier (shadow)", "Bermuda area",
            "Credible set", "credible_set", "credible_set_probs",
            "confirmed_room", "proxy_health", "Proxy health",
            "Debounced per-proxy", "Calibration windows",
            '"known"', '"between"', '"unknown"',
            "First-run checklist", "Select locating areas",
            "Calibrate 3 spots per room",
        ):
            self.assertIn(marker, js)

    def test_confidence_bar_width_matches_value(self):
        js = _panel_js()
        self.assertIn('data-confidence-pct="${pct}"', js)
        self.assertIn('style="width:${pct}%"', js)
        self.assertIn("Math.min(1, Math.max(0, frac))", js)

    def test_calibration_tab_extras(self):
        js = _panel_js()
        for marker in (
            "Windows per room", "Walk-test checklist",
            "Proxy health / debounce", "Accepted / rejected",
            "Stationary flap test", 'id="cal-counts"',
            'id="walk-checklist"', 'id="proxy-diagnostics"',
            "irk_enrollment/calibration_start",
        ):
            self.assertIn(marker, js)
