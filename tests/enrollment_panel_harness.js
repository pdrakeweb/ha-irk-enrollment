"use strict";
// Behavioral harness for the enrollment wizard/history helpers.
// Minimal DOM stubs; no server and no browser. Run:
//   node tests/enrollment_panel_harness.js
const fs = require("fs");
const path = require("path");
const assert = require("assert");

let PanelClass = null;
global.HTMLElement = class {
  attachShadow() {
    this.shadowRoot = {
      activeElement: null,
      getElementById: () => null,
      querySelectorAll: () => [],
    };
    return this.shadowRoot;
  }
};
global.customElements = {
  define: (_name, cls) => { PanelClass = cls; },
};
global.window = { confirm: () => true };

const panelPath = path.join(
  __dirname, "..", "custom_components", "irk_enrollment", "www",
  "irk-enrollment-panel.js"
);
const js = fs.readFileSync(panelPath, "utf8");
eval(js);
assert(PanelClass, "panel class registered");
const panel = new PanelClass();

// Device-kind setup instructions preserved per kind.
const kinds = panel._deviceKinds().map(([id]) => id);
assert.deepStrictEqual(kinds, [
  "android-phone", "iphone", "wearos-watch", "apple-watch", "other",
]);
const wear = panel._setupChecklist("wearos-watch").join("\n");
assert.match(wear, /Native attempt first/);
assert.match(wear, /Gear Tracker II by LimeGreenV/);
assert.match(wear, /Do not use Samsung Health/);
assert.match(wear, /stale/);
assert.match(panel._setupChecklist("apple-watch").join("\n"),
  /Health Devices/);
assert.match(panel._setupChecklist("iphone").join("\n"), /IRK Capture/);
assert.match(panel._setupChecklist("android-phone").join("\n"),
  /Logitech K380/);
for (const kind of kinds) {
  const items = panel._setupChecklist(kind);
  assert(items.length >= 4, `${kind} checklist present`);
  assert.match(items[items.length - 1], /Bluetooth proxy/,
    `${kind} keeps near-proxy step`);
}
// Pairing instructions follow the selected kind, not the label.
assert.match(
  panel._pairingInstructions("Generic Ultra", "Heart Sensor",
    "wearos-watch"),
  /Gear Tracker II/);
assert.match(
  panel._pairingInstructions("Generic Ultra", "Heart Sensor",
    "apple-watch"),
  /Health Devices/);
assert.match(
  panel._pairingInstructions("Watch", "Keyboard", "wearos-watch"),
  /watches do not show HID keyboards/);

// Honest unknown outcomes; raw value preserved for unknown codes.
assert.strictEqual(panel._outcomeLabel(""), "Unknown (not recorded)");
assert.strictEqual(panel._outcomeLabel(null), "Unknown (not recorded)");
assert.strictEqual(panel._outcomeLabel("enrolled"), "Enrolled");
assert.strictEqual(panel._outcomeLabel("captured"),
  "Captured (Private BLE not created)");
assert.strictEqual(
  panel._outcomeLabel("private_ble_validation_failed:irk_not_found"),
  "Private BLE validation failed");
assert.strictEqual(panel._outcomeLabel("future_code"), "future_code");
assert.strictEqual(panel._historyDate(""), "Unknown");
assert.strictEqual(panel._historyDate("not-a-date"), "Unknown");
assert.notStrictEqual(
  panel._historyDate("2026-12-16T12:00:00+00:00"), "Unknown");

// History counts from real rows; verified + not verified = records.
const rows = [
  { outcome: "enrolled", verification: "verified" },
  { outcome: "enrolled", verification: "verified_by_tracking" },
  { outcome: "private_ble_abort_already_configured",
    verification: "unverified" },
  { outcome: "stopped", verification: null },
  { outcome: "captured", verification: "mismatch" },
];
const counts = panel._enrollmentSummary(rows);
assert.deepStrictEqual(counts,
  { records: 5, enrolled: 3, verified: 2, notVerified: 3 });
assert.strictEqual(counts.verified + counts.notVerified, counts.records);
assert.deepStrictEqual(panel._enrollmentSummary(null),
  { records: 0, enrolled: 0, verified: 0, notVerified: 0 });

// Focus/keyboard/mobile contract (static, mirrors test_panel.py).
for (const marker of [
  'aria-current", "step"',
  'id="wizard-status" role="status"',
  'id="error" role="alert"',
  'this._checklistKind !== (kind || "")',
  '"setup-check-" + kind + "-" + index',
  'aria-describedby="next-hint profile-hint"',
  'aria-describedby="start-hint"',
  "min-height: 44px",
  'class="history-wrap"',
  "No result yet",
  "Ceremony not running",
  "this._ceremonyKind",
]) assert(js.includes(marker), `missing marker: ${marker}`);

console.log("enrollment_panel_harness: all assertions passed");
