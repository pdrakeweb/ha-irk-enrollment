"""Unit tests for admin panel payload shaping and start validation.

Run: python3 -m unittest discover tests
"""

import re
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
                       "Classifier (shadow)",                        "irk_enrollment/calibration_start",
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
        # Top-level sections group the views; subviews follow
        # section order: Devices, Enrollment, Calibration, Setup,
        # Notifications.
        js = _panel_js()
        order = [js.index(f'data-tab="{tab}"') for tab in (
            "locations", "find-devices", "wizard", "enrollments",
            "guided", "calibration", "setup", "notifications")]
        self.assertEqual(order, sorted(order))
        sections = [js.index(f'id="section-btn-{section}"')
                    for section in ("devices", "enrollment",
                                    "calibration", "setup",
                                    "notifications")]
        self.assertEqual(sections, sorted(sections))
        for marker in ('class="sections"', "_sectionForTab",
                       "_sectionTab", "subtabs.hidden"):
            self.assertIn(marker, js)

    def test_dashboard_style_top_tab_bar(self):
        # Section tabs live in a full-width sticky top bar like an
        # HA dashboard, not inside a card; subviews are a second
        # full-width row. Content cards start below the bar.
        js = _panel_js()
        for marker in ('<header class="topbar">',
                       '<main class="content">',
                       ".topbar { position: sticky; top: 0;",
                       "width: 100%;",
                       "flex: 1 1 0; min-width: 118px;",
                       "overflow-x: auto;",
                       "var(--app-header-background-color",
                       "border-bottom: 3px solid transparent;"):
            self.assertIn(marker, js)
        topbar = js.index('<header class="topbar">')
        sections = js.index('class="sections"')
        subtabs = js.index('id="subtabs"')
        content = js.index('<main class="content">')
        first_card = js.index('<div class="card">', content)
        self.assertLess(topbar, sections)
        self.assertLess(sections, subtabs)
        self.assertLess(subtabs, content)
        self.assertLess(content, first_card)
        # No card wraps the tab bars.
        self.assertNotIn('<div class="card">',
                         js[topbar:content])

    def test_watch_pairing_instructions(self):
        js = _panel_js()
        for marker in ("Gear Tracker II", "Health Devices",
                       "watches do not show HID keyboards",
                       "_pairingInstructions", "_deviceKind",
                       "apple-watch", "android-watch"):
            self.assertIn(marker, js)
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

    def test_setup_ha_native_step_strip_and_preservation(self):
        js = _panel_js()
        for marker in (
            # HA-native step strip: clickable steps with real
            # per-step counts, done pill, progress bar, step count.
            'class="setup-steps"', "data-setup-detail",
            'id="setup-done-pill"', "of 4 done",
            'role="progressbar"', "_setupProgressPct",
            "_setupStepStates", "_setupGoto", 'aria-current", "step"',
            "pairs confirmed", "placed`", "No map imported",
            "Step ${s.step} of 4",
            # Honest status/placement/offset text, never dot-only.
            "Saved, not discovered", "Status unknown",
            "Heartbeat unknown", "Partially placed", "Unplaced",
            "Unmeasured", "Effective offset",
            "No horizontal offset managed",
            "Horizontal dB", "Vertical dB",
            "Vertical attenuation override dB",
            "vertical_attenuation_db",
            "vertical_attenuation_override_db",
            # Unknown profile is shown and named in validation.
            "Unknown profile", "no longer exists. Pick a profile or None.",
            # Adjustment-only saved proxies are kept for round-trip.
            "profile/override adjustments", "discovered: null",
            # Keyboard/mobile: focus lands after re-render, labels
            # associated, tables scroll inside their wrap.
            "data-setup-title", "data-setup-errors", 'role="alert"',
            'for="${fieldId("mode")}"', "setup-table-wrap",
            'id="setup-no-match"', "min-height: 44px",
            # Save validates geometry ranges too (through step 4).
            "s.errors = this._setupValidate(4);",
        ):
            self.assertIn(marker, js)

    def test_empty_selection_warns_hmm_off_not_blocked(self):
        js = _panel_js()
        for marker in (
            "No locating areas selected. Saving this ",
            "turns the room HMM off",
            "saving turns ",
            "the room HMM off.",
            "Save anyway?",
            "Room HMM is off (no areas selected).",
            "leave it unplaced",
        ):
            self.assertIn(marker, js)
        # Empty selection must not be a hard validation error again.
        self.assertNotIn("Select at least one locating area.", js)


class ShadowLocationsPanelTest(unittest.TestCase):
    def test_shadow_status_credible_and_health(self):
        js = _panel_js()
        for marker in (
            "Shadow mode", "Classifier (shadow)", "Bermuda area",
            "Room belief", "No evidence — uniform belief", "Other ${beliefOther.length} rooms",
            "confirmed_room", "device_detection", "Device detection by proxy",
            "Proxy Health", "tab-proxy-health", "Bermuda active proxies",
            "Connected proxies", "Last BLE advertisement",
            "Last tracked device", "Devices heard${",
            "Calibration signal samples",
            '"known"', '"between"', '"unknown"',
            "First-run checklist", "Select locating areas",
            "Calibrate 3 spots per room",
        ):
            self.assertIn(marker, js)

    def test_proxy_health_signals_stay_separate(self):
        js = _panel_js()
        section = js.split("_proxyHealthHtml() {", 1)[1].split(
            "_areaName(areaId)", 1)[0]
        # Connected tile counts registration only, never the
        # legacy online/BLE fallback.
        self.assertIn("r.connected === true", section)
        self.assertNotIn("r.connected || r.online", section)
        for marker in (
            "What each column means", "No record", "Not placed",
            "Tracked heard now", "ble_devices_window_s",
            'tabindex="0" role="region"', "col-secondary",
            "proxy-table-wrap",
        ):
            self.assertIn(marker, js)
        self.assertNotIn("Online basis", js)

    def test_no_proxy_health_on_device_rows(self):
        js = _panel_js()
        self.assertNotIn("Device visibility by proxy", js)
        self.assertNotIn("Proxy sightings / debounce", js)
        self.assertNotIn("_healthDots", js)
        locations = js.split("_locationsHtml() {", 1)[1].split(
            "// ---- map view", 1)[0]
        self.assertNotIn("heartbeat", locations)
        self.assertNotIn("online", locations)

    def test_confidence_bar_width_matches_value(self):
        js = _panel_js()
        self.assertIn('data-confidence-pct="${pct}"', js)
        self.assertIn('style="width:${pct}%"', js)
        self.assertIn("Math.min(1, Math.max(0, frac))", js)

    def test_calibration_tab_extras(self):
        js = _panel_js()
        for marker in (
            "Windows per room", "Walk-test checklist",
            "Accepted / rejected / censored",
            "Stationary flap test", 'id="cal-counts"',
            'id="walk-checklist"',
            "irk_enrollment/calibration_start",
        ):
            self.assertIn(marker, js)


class MapViewPanelTest(unittest.TestCase):
    def test_only_backend_websocket_names(self):
        js = _panel_js()
        # Every irk_enrollment/* name the panel mentions must be a
        # real backend command (const.py WS_* values).
        backend = {
            "status", "start_ceremony", "stop_ceremony", "retry_validation", "enrollments",
            "locations", "calibration", "calibration_start",
            "calibration_cancel", "calibration_delete",
            "calibration_export", "calibration_import", "locating",
            "locating_save", "map_export", "map_import", "room_state",
            "proxy_health", "find_devices", "notifications",
            "notifications_save", "guided", "guided_start",
            "guided_action", "guided_thresholds", "guided_export",
            "self_calibration", "self_calibration_save",
            "self_calibration_batch", "self_calibration_promote",
            "self_calibration_clear", "calibration_confirmation",
            "calibration_confirmation_save", "ota_status", "ota_preflight",
            "ota_start", "ota_fetch_release",
        }
        used = set(re.findall(r"irk_enrollment/([a-z_]+)", js))
        self.assertLessEqual(used, backend)
        for banned in ("locating_config/", "map/export", "map/import"):
            self.assertNotIn(banned, js)

    def test_map_view_toggle_lazy_fetch_and_cache(self):
        js = _panel_js()
        for marker in (
            'data-loc-view="list"', 'data-loc-view="map"',
            'id="map-view"', 'aria-pressed',
            "this._locView = \"list\"",
            "_loadMap(false)", "_loadMap(true)",
            "map.loading || (map.loaded && !force)",
            'type: "irk_enrollment/map_export"',
            "result.map_json", "result.source",
            "this._map.loaded = false",
            'data-map-action="refresh"', "Refresh map",
            # Poll redraw never replaces a focused floor selector.
            'focused.id === "map-floor"',
        ):
            self.assertIn(marker, js)
        # Map export is fetched from the map view / export button,
        # never from the 3 s poll.
        refresh = js.split("async _refresh() {", 1)[1].split(
            "_autoAdvance", 1)[0]
        self.assertNotIn("map_export", refresh)

    def test_map_svg_geometry_only_from_real_polygons(self):
        js = _panel_js()
        for marker in (
            'data-map-svg="floor-plan"', "<svg", "viewBox=",
            'data-map-room="${this._esc(room.id)}"',
            'data-map-proxy="${this._esc(p.name || p.id)}"',
            'data-map-device="${this._esc(device.who)}"',
            "room.placeholder !== true",
            "p.placeholder !== true",
            "distinct.size >= 3",
            "_centroid(room.points)",
            'id="map-floor"', "floors.length > 1",
            "(no geometry)",
            "confirmed_area_id", "best_area_id", "ha_area_id",
            "ha_area_name_hint",
        ):
            self.assertIn(marker, js)

    def test_map_no_geometry_empty_state_and_tiles(self):
        js = _panel_js()
        for marker in (
            'data-map-empty="no-geometry"',
            "No floor-plan ",
            "geometry",
            'data-map-tiles="rooms"',
            "_mapTilesHtml(rooms)",
            "_mapTilesHtml([])",
            "not drawn",
            "Map unavailable: ",
        ):
            self.assertIn(marker, js)
        # Placeholder geometry is a normal state, not a warning.
        empty = js.split('data-map-empty="no-geometry"', 1)[0]
        self.assertTrue(empty.rstrip().endswith('class="hint"'))

    def test_uncertainty_radius_and_confidence_width_formulas(self):
        js = _panel_js()
        # Ring radius is exactly (1 - confidence) x half the room's
        # smaller span; unknown confidence draws the full ring.
        self.assertIn("(1 - conf) * roomSpan / 2", js)
        self.assertIn("conf == null", js)
        self.assertIn('data-uncertainty-r="${num(uncertaintyR)}"', js)
        # Confidence bar width is the exact percentage of the value:
        # fraction clamped to [0, 1], scaled by 100 (0.1% steps).
        self.assertIn(
            "Math.round(Math.min(1, Math.max(0, frac)) * 1000) / 10", js)
        self.assertIn('style="width:${pct}%"', js)
        self.assertIn('data-confidence-pct="${pct}"', js)

    def test_locations_shadow_names_not_area_ids(self):
        js = _panel_js()
        # belief is keyed by area id; panel displays belief_by_room names.
        for marker in ("belief_by_room", "Room belief — top"):
            self.assertIn(marker, js)

    def test_adjacency_all_backend_types_and_unplaced_proxy(self):
        js = _panel_js()
        for marker in (
            '"hatch", "elevator", "exterior"',
            '"virtual", "unknown"',
            "leave both empty to leave it unplaced",
            "unknownPairCount",
        ):
            self.assertIn(marker, js)


def _refresh_segment(js):
    return js.split("async _refresh() {", 1)[1].split(
        "// Mirror of core.wizard_stage", 1)[0]


class FindDevicesPanelTest(unittest.TestCase):
    def test_tab_search_and_contract(self):
        js = _panel_js()
        for marker in (
            'data-tab="find-devices"', 'id="tab-find-devices"',
            'id="tab-btn-find-devices"', "Find Devices",
            'type: "irk_enrollment/find_devices"',
            'id="find-search"', "Search person, device, room, or proxy",
            'id="find-results"', 'id="find-status"',
            "this._find.query = event.target.value",
            "_findMatches(device, find.query)",
            "No devices match",
            # HA-native searchable list, not a table.
            'class="find-list"', "find-row", "data-find-clear",
            'id="find-clear"', "aria-controls=\"find-detail-",
            "_findDeviceItemHtml(device, index",
        ):
            self.assertIn(marker, js)

    def test_room_fallback_fields_and_honest_unknown(self):
        js = _panel_js()
        for marker in (
            "confirmed_room", '"confirmed"',
            "classifier_room", "classifier, unconfirmed",
            "bermuda_area", '"Bermuda"',
            '"Unknown"', "no room reported",
            "classifier_confidence", "nearest_proxy",
            "nearest_proxy_distance_ft", "toFixed(1)} ft",
            "None heard", "distance unknown",
            "last_seen", "data_age_seconds",
            "proxies_heard", "Proxies heard",
            "tracker_state", "verification", "guidance",
            "stale: seconds > 900", 'badge">stale</span>',
            "Shadow mode",
            # Number(null) is 0: missing confidence/age/distance
            # must read Unknown, never 0% / just now / 0.0 ft.
            "missing data must read Unknown, never 0%",
            "missing age must stay unknown",
            "device.nearest_proxy_distance_ft == null",
        ):
            self.assertIn(marker, js)
        # Confidence bar width is the exact percentage (shared _bar).
        self.assertIn("this._bar(pct, \"Confidence\")", js)
        self.assertIn('Confidence ${pct == null ? "-" : pct + "%"}', js)

    def test_ring_button_only_when_supported(self):
        js = _panel_js()
        self.assertIn("device.ring_supported === true", js)
        self.assertIn("data-find-ring=", js)
        # No ring websocket command is invented.
        self.assertNotIn("irk_enrollment/ring", js)
        self.assertIn("no ring command is", js)

    def test_locations_and_find_share_identical_detail(self):
        js = _panel_js()
        # One shared detail renderer for both tabs; Locations keeps
        # the shared table row, Find Devices uses list items.
        self.assertEqual(js.count("_deviceDetailHtml(raw, index = 0) {"), 1)
        self.assertGreaterEqual(js.count("_deviceRowHtml(device, index"), 2)
        self.assertIn("this._deviceDetailHtml(device, index)", js)
        self.assertIn('"data-loc-toggle"', js)
        self.assertIn("data-find-toggle=", js)
        # Locations groups devices under rooms with counts.
        locations = js.split("_locationsHtml() {", 1)[1].split(
            "// ---- map view", 1)[0]
        self.assertIn("groups", locations)
        self.assertIn("device${items.length === 1", locations)
        # Detection table: heard rows with data, quiet proxies
        # collapsed, no empty-row table.
        self.assertIn("Not heard by ${quiet.length}", js)
        self.assertIn("Not heard by any proxy recently.", js)
        self.assertIn("Last detected", js)

    def test_poll_only_when_active_and_focus_safe(self):
        js = _panel_js()
        refresh = _refresh_segment(js)
        self.assertIn(
            'if (this._tab === "find-devices") this._loadFindDevices();',
            refresh)
        self.assertIn(
            'if (tab === "find-devices") this._loadFindDevices();', js)
        # The poll update touches only the results container; the
        # shell search input is never assigned or replaced, and a
        # focused control inside the results defers the redraw.
        update = js.split("_updateFindDevices(force) {", 1)[1].split(
            "_normalizeRule", 1)[0]
        self.assertNotIn('getElementById("find-search").value =', update)
        self.assertIn("results.contains(focused)", update)
        self.assertIn("find.pendingRender = true", update)
        self.assertIn("Showing last loaded data.", update)


class LocationsRoomCardsPanelTest(unittest.TestCase):
    def test_room_cards_empty_selected_bottom(self):
        js = _panel_js()
        locations = js.split("_locationsHtml() {", 1)[1].split(
            "// ---- map view", 1)[0]
        for marker in (
            'data-locations-layout="room-cards"',
            "data-room-section=", "data-room-kind=", "data-room-empty=",
            "effectiveSelected", "empty-chip",
            'data-selected-rooms="loading"',
            'data-selected-rooms="unavailable"',
            "aria-labelledby=", "room-section-heading-",
        ):
            self.assertIn(marker, locations)
        # Empty cards follow the selection in effect, not the
        # unsaved Setup draft.
        self.assertNotIn("this._setup.selected", locations)
        self.assertNotIn("setup.selected", locations)
        # Shared hybrid detail + toggle wiring survive grouping.
        self.assertIn("aria-controls=", js)
        self.assertIn("-device-detail-${index}", js)
        self.assertIn("min-height: 40px", js)

    def test_behavioral_harness(self):
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        result = subprocess.run(
            [node, str(Path(__file__).resolve().parent /
                       "locations_panel_harness.js")],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("locations panel harness ok", result.stdout)


class NotificationsPanelTest(unittest.TestCase):
    def test_tab_contract_and_form(self):
        js = _panel_js()
        for marker in (
            'data-tab="notifications"', 'id="tab-notifications"',
            'id="tab-btn-notifications"', "Notifications",
            'type: "irk_enrollment/notifications"',
            'type: "irk_enrollment/notifications_save"',
            "rules: snapshot", "notify_services", "default_off",
            'id="notif-rules"', 'id="notif-name"', 'id="notif-person"',
            'id="notif-device"', 'id="notif-room"',
            'id="notif-trigger"', 'value="enter"', 'value="exit"',
            'value="dwell"', 'id="notif-dwell"', 'id="notif-quiet-start"',
            'id="notif-quiet-end"', 'id="notif-target"',
            'id="notif-cooldown"', 'id="notif-add"', 'id="notif-save"',
            "Add rule", "Save rules", "Delete",
            "data-rule-toggle=", "data-rule-delete=",
            "No target (rule stays unarmed)",
        ):
            self.assertIn(marker, js)

    def test_default_off_and_example_unarmed(self):
        js = _panel_js()
        for marker in (
            "Notifications are off until a rule is enabled.",
            "Default off", "New rules are created off",
            "enabled: false",
            "Example - unarmed", "example_kitchen_enter",
            "Example: entered Kitchen", "not saved",
            "never send", "Any person", "Any device",
        ):
            self.assertIn(marker, js)
        # The empty-state example toggle is disabled: it cannot arm.
        self.assertIn('aria-label="Example rule (unarmed)"', js)

    def test_add_toggle_delete_save_paths(self):
        js = _panel_js()
        for marker in (
            "_addRule()", "_toggleRule(input)", "_deleteRule(btn)",
            "_saveNotifications(", "quiet_start: quietStart",
            "notify_targets: target ? [target] : []",
            "Room is required.",
            "Quiet start and end must be set together.",
            "Dwell minutes must be 1-1440.",
            "Cooldown minutes must be 0-1440.",
            "Rule added off and saved",
            "use Save rules to retry",
        ):
            self.assertIn(marker, js)

    def test_poll_only_when_active_and_focus_safe(self):
        js = _panel_js()
        refresh = _refresh_segment(js)
        self.assertIn(
            'if (this._tab === "notifications") '
            "this._loadNotifications();",
            refresh)
        self.assertIn(
            'if (tab === "notifications") this._loadNotifications();', js)
        # Poll updates never rewrite add-rule inputs; option lists
        # refresh only when none of those controls is focused, and
        # a focused toggle/delete defers the rule-list redraw.
        update = js.split("_updateNotifications(force) {", 1)[1].split(
            "_toggleRule", 1)[0]
        for field in ("notif-name", "notif-person", "notif-device",
                      "notif-room", "notif-quiet-start",
                      "notif-quiet-end", "notif-cooldown"):
            self.assertNotIn(f'getElementById("{field}").value =', update)
        self.assertIn("rulesEl.contains(focused)", update)
        self.assertIn("n.pendingRender = true", update)
        options = js.split("_updateRuleFormOptions(root) {", 1)[1].split(
            "_updateNotifications", 1)[0]
        self.assertIn('"notif-target"', options)
        self.assertIn("optionsSignature", options)


class GuidedWizardPanelTest(unittest.TestCase):
    def test_tab_views_and_contract(self):
        js = _panel_js()
        for marker in (
            'data-tab="guided"', 'id="tab-guided"',
            'id="tab-btn-guided"', "Guided Calibration",
            'data-guided-view="calibration"',
            'data-guided-view="transition"',
            'data-guided-view="readiness"',
            'type: "irk_enrollment/guided"',
            'type: "irk_enrollment/guided_start"',
            'type: "irk_enrollment/guided_action"',
            'type: "irk_enrollment/guided_thresholds"',
            'type: "irk_enrollment/guided_export"',
            "Start guided calibration",
            "Start guided transitions",
            "Threshold crossed",
            "I am at the spot",
            "Readiness and results",
            "Promotion is a manual decision",
            "no connections will be invented",
        ):
            self.assertIn(marker, js)

    def test_poll_only_when_active_and_focus_safe(self):
        js = _panel_js()
        refresh = _refresh_segment(js)
        self.assertIn(
            'if (this._tab === "guided") this._loadGuided();', refresh)
        self.assertIn(
            'if (tab === "guided") this._loadGuided();', js)
        update = js.split("_updateGuided(force) {", 1)[1].split(
            "// ---- calibration tab extras", 1)[0]
        self.assertIn('["INPUT", "SELECT", "TEXTAREA"]', update)
        self.assertIn("pendingRender = true", update)
        self.assertIn("guided-countdown", update)
        self.assertIn("data-guided-progress-pct", js)
        self.assertIn("min-height: 56px", js)

    def test_behavioral_harness(self):
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        result = subprocess.run(
            [node, str(Path(__file__).resolve().parent / "guided_panel_harness.js")],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("guided panel harness ok", result.stdout)
        result = subprocess.run(
            [node, str(Path(__file__).resolve().parent /
                       "device_detail_panel_harness.js")],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("device detail panel harness ok", result.stdout)
        result = subprocess.run(
            [node, str(Path(__file__).resolve().parent /
                       "find_devices_panel_harness.js")],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("find devices panel harness ok", result.stdout)

class EnrollmentWizardHistoryTest(unittest.TestCase):
    """HA-native wizard/history: kind instructions, honest unknown,
    keyboard focus, mobile targets."""

    def test_wizard_keyboard_and_blockers(self):
        js = _panel_js()
        for marker in (
            'aria-label="Enrollment progress"',
            'id="wizard-status" role="status"',
            'aria-current", "step"',
            'id="page-1-title" tabindex="-1"',
            'id="page-2-title" tabindex="-1"',
            'id="wait-title" tabindex="-1"',
            'id="verify-title" tabindex="-1"',
            'aria-describedby="next-hint profile-hint"',
            'aria-describedby="start-hint"',
            'aria-describedby="consent-scope"',
            'id="error" role="alert"',
            "Still needed:",
            "Watches do not show HID keyboards. Switch the profile",
            "min-height: 44px",
        ):
            self.assertIn(marker, js)

    def test_checklist_focus_safe_and_kind_preserved(self):
        js = _panel_js()
        # Checklist rebuilds only on kind change; checking an item
        # must not replace the focused checkbox.
        self.assertIn('this._checklistKind !== (kind || "")', js)
        self.assertIn('"setup-check-" + kind + "-" + index', js)
        self.assertIn('label for=', js)
        self.assertIn("of ${setupItems.length} done", js)
        # Selected kind, not the label guess, drives wait-page steps.
        self.assertIn("this._ceremonyKind", js)
        self.assertIn("waitKind", js)
        for marker in ("Gear Tracker II by LimeGreenV", "Health Devices",
                       "Logitech K380", "Native attempt first",
                       "Do not use Samsung Health"):
            self.assertIn(marker, js)

    def test_honest_unknown_and_history(self):
        js = _panel_js()
        for marker in (
            "No result yet",
            "Ceremony not running",
            "Capture recorded",
            "Unknown (not recorded)",
            "_outcomeLabel",
            "_enrollmentSummary",
            'id="enrollments-summary"',
            'class="history-wrap"',
            "<caption>Enrollment history, newest first</caption>",
            '<th scope="col">Finished</th>',
            "Newest first. Unknown means not recorded",
        ):
            self.assertIn(marker, js)
        # No outcome must never read as enrolled.
        self.assertNotIn(
            'failed ? "Capture did not complete" : "Device enrolled"', js)

    def test_behavioral_harness(self):
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        result = subprocess.run(
            [node, str(Path(__file__).resolve().parent
                       / "enrollment_panel_harness.js")],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("enrollment_panel_harness: all assertions passed",
                      result.stdout)


class PanelCacheBustingTest(unittest.TestCase):
    def test_module_url_content_hash_versioned(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        panel = (root / "custom_components/irk_enrollment/panel.py").read_text()
        self.assertIn("hashlib.sha256(js_path.read_bytes())", panel)
        self.assertIn('module_url = f"{PANEL_JS_URL}?v={js_hash}"', panel)
        self.assertIn("module_url=module_url", panel)
        self.assertNotIn("module_url=PANEL_JS_URL", panel)
