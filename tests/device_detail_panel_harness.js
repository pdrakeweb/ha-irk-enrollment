"use strict";
// Hybrid device detail: Signal default, Diagram, Details.
const fs = require("fs");
const path = require("path");
const assert = require("assert");
let PanelClass = null;
global.HTMLElement = class {
  attachShadow() {
    this.shadowRoot = { activeElement: null,
      getElementById: () => null, querySelectorAll: () => [] };
    return this.shadowRoot;
  }
};
global.customElements = { define: (_n, cls) => { PanelClass = cls; } };
global.window = { confirm: () => true };
eval(fs.readFileSync(path.join(__dirname, "..", "custom_components",
  "irk_enrollment", "www", "irk-enrollment-panel.js"), "utf8"));
const panel = new PanelClass();
panel._setup.areas = [
  { area_id: "office", name: "Office" },
  { area_id: "kitchen", name: "Kitchen" },
];
panel._setup.proxies = [
  { proxy_name: "Office Proxy", room_ids: ["office"] },
  { proxy_name: "Kitchen Gateway", room_ids: ["kitchen"] },
];
const device = {
  person_label: "Peter", device_label: "Pixel 10 Pro",
  confirmed_room: "Office", bermuda_area: "Office",
  classifier_room: "Office", classifier_confidence: 0.87,
  nearest_proxy: "Office Proxy", nearest_proxy_distance_ft: 2.95,
  proxies_heard: 2, data_age_seconds: 4,
  device_detection: [
    { proxy: "Office Proxy", detection: "heard", debounced_ft: 3.0,
      raw_ft: 2.9, rssi: -71, last_detected_age_s: 4 },
    { proxy: "Attic Gateway", detection: "heard", debounced_ft: 24,
      raw_ft: 25, rssi: -72, last_detected_age_s: 6 },
    { proxy: "Barn", detection: "not_heard", last_detected_age_s: 1800 },
  ],
};
let html = panel._deviceDetailHtml(device, 0);
assert(html.includes("device-detail-title"));
assert(html.includes("In the"));
assert(html.includes('aria-selected="true" tabindex="0">Signal'));
assert(html.includes('data-signal-pct="58"'));
assert(html.includes('data-signal-pct="56"'));
assert(html.includes('data-threshold-pct="40"'));
assert(html.includes("-80 weak"));
panel._deviceDetailTabs["Peter|Pixel 10 Pro"] = "diagram";
html = panel._deviceDetailHtml(device, 0);
assert(html.includes("Schematic room grouping"));
assert(html.includes("room-box current"));
assert(html.includes("Proxy room unknown"));
panel._deviceDetailTabs["Peter|Pixel 10 Pro"] = "details";
html = panel._deviceDetailHtml(device, 0);
assert(html.includes('data-gauge-pct="58"'));
assert(html.includes("stroke-dasharray=\"98.4 169.6\""));
assert(html.includes("+1 dB"));
assert(html.includes("8.0x"));
delete device.device_detection[0].rssi;
delete device.device_detection[1].rssi;
panel._deviceDetailTabs["Peter|Pixel 10 Pro"] = "signal";
html = panel._deviceDetailHtml(device, 0);
assert(html.includes("Distance by proxy"));
assert(!html.includes("dBm"));
assert(html.includes('data-signal-pct="76.1"')); // 3 ft log scale
console.log("device detail panel harness ok");
// Tab value embeds device key containing |; click must parse last segment.
global.CSS = { escape: (v) => v };
let rerendered = 0;
const container = { querySelector: () => null };
assert(panel._setDeviceDetailTab("Peter|Pixel 10 Pro|diagram", container,
  () => { rerendered += 1; }));
assert.strictEqual(panel._deviceDetailTabs["Peter|Pixel 10 Pro"], "diagram");
assert.strictEqual(rerendered, 1);
html = panel._deviceDetailHtml(device, 0);
assert(html.includes("Schematic room grouping"));
// Weak classifier: last confirmed is not current location.
const weak = { ...device, confirmed_room: "Upstairs Bedroom",
  classifier_room: "Upstairs Bedroom", classifier_confidence: 0.055,
  status: "unknown", bermuda_area: "Office" };
panel._deviceDetailTabs["Peter|Pixel 10 Pro"] = "signal";
html = panel._deviceDetailHtml(weak, 0);
assert(html.includes("Location uncertain"));
assert(html.includes("last confirmed, current uncertain"));
console.log("tab click + uncertain location ok");
// Uniform belief: top-5 bars + collapsed other, no credible narrative.
const uniform = { ...device, belief_by_room: {}, credible_rooms: [] };
for (let i = 0; i < 26; i++) {
  uniform.belief_by_room[`Room ${i}`] = 0.038;
  uniform.credible_rooms.push(`Room ${i}`);
}
panel._deviceDetailTabs["Peter|Pixel 10 Pro"] = "details";
html = panel._deviceDetailHtml(uniform, 0);
assert(html.includes("Room belief — top 5"));
assert(html.includes("No evidence — uniform belief across 26 rooms."));
assert(html.includes("Other 21 rooms · 79.8%"));
assert(!html.includes("Credible set"));
assert.strictEqual((html.match(/<td>3\.8%<\/td>/g) || []).length, 26);
console.log("uniform belief harness ok");
// Duplicated hostname/model label: title is short name + location only;
// person, device, and model move into the Details properties table.
const dup = { ...device,
  device_label: "Pixel 10 Pro (Google Pixel 10 Pro)",
  confirmed_room: "Kitchen", classifier_room: "Kitchen",
  classifier_confidence: 0.42, status: "between",
  bermuda_area: "Office" };
panel._deviceDetailTabs["Peter|Pixel 10 Pro (Google Pixel 10 Pro)"] =
  "signal";
html = panel._deviceDetailHtml(dup, 0);
const title = html.match(
  /<div class="device-detail-title">([\s\S]*?)<\/div>/)[1];
assert(title.includes("Pixel 10 Pro"));
assert(title.includes("Location uncertain"));
assert(!title.includes("Peter"));
assert(!title.includes("Google"));
panel._deviceDetailTabs["Peter|Pixel 10 Pro (Google Pixel 10 Pro)"] =
  "details";
html = panel._deviceDetailHtml(dup, 0);
assert(html.includes(
  '<tr><th scope="row">Person</th><td>Peter</td></tr>'));
assert(html.includes(
  '<tr><th scope="row">Device</th><td>Pixel 10 Pro</td></tr>'));
assert(html.includes(
  '<tr><th scope="row">Model</th><td>Google Pixel 10 Pro</td></tr>'));
const row = panel._deviceRowHtml(dup, 0, false, "data-loc-toggle");
assert(row.includes(
  '<span class="device-name" title="Peter / Pixel 10 Pro">' +
  "Peter / Pixel 10 Pro</span>"));
assert.deepStrictEqual(panel._deviceNameParts({
  person_label: "Peter",
  device_label: "Galaxy Watch Ultra (FCDP) (samsung SM-L705U)",
}), { person: "Peter", short: "Galaxy Watch Ultra",
  model: "FCDP · samsung SM-L705U" });
assert.deepStrictEqual(panel._deviceNameParts({
  person_label: "Kelly", device_label: "Phone",
}), { person: "Kelly", short: "Phone", model: "" });
console.log("device title properties harness ok");
