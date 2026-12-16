"use strict";
// Find Devices HA-native searchable list + shared hybrid detail.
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

const devices = [
  { person_label: "Zoë", device_label: "Watch <b>",
    confirmed_room: null, classifier_room: null, bermuda_area: null,
    nearest_proxy: null, nearest_proxy_distance_ft: null,
    data_age_seconds: null, ring_supported: false },
  { person_label: "Peter", device_label: "Pixel 10 Pro",
    confirmed_room: "Office", bermuda_area: "Office",
    classifier_room: "Office", classifier_confidence: 0.87,
    nearest_proxy: "Office Proxy", nearest_proxy_distance_ft: 2.95,
    proxies_heard: 2, data_age_seconds: 4, ring_supported: true,
    device_detection: [
      { proxy: "Office Proxy", detection: "heard", debounced_ft: 3.0,
        raw_ft: 2.9, rssi: -71, last_detected_age_s: 4 },
      { proxy: "Attic Gateway", detection: "heard", debounced_ft: 24,
        raw_ft: 25, rssi: -80, last_detected_age_s: 6 },
    ] },
  { person_label: "Kelly", device_label: "Phone",
    confirmed_room: "Kitchen", nearest_proxy: "Kitchen Gateway",
    nearest_proxy_distance_ft: null, data_age_seconds: 3600,
    ring_supported: false },
];
panel._find = { devices, shadow: true, loaded: true, loading: false,
  error: null, query: "", signature: "", pendingRender: false,
  message: null, expanded: {} };

let html = panel._findDevicesHtml();
// HA-native list, not a table; alphabetical by person/device.
assert(html.startsWith('<ul class="find-list"'));
assert(!html.includes("<table"));
assert(html.indexOf("Kelly / Phone") < html.indexOf("Peter / Pixel"));
assert(html.indexOf("Peter / Pixel") < html.indexOf("Zoë"));
// Honest unknown / not heard / stale in the collapsed row.
assert(html.includes("Unknown · no room reported · seen Unknown"));
assert(html.includes("Not heard"));
assert(html.includes("Kitchen · confirmed · seen 1h ago"));
assert(html.includes('<span class="badge">stale</span>'));
// Heard with no distance never invents feet.
assert(html.includes(">heard<"));
// Trailing RSSI comes from the nearest proxy's real detection row;
// status dot: online fresh, stale amber, offline not heard.
assert(html.includes("-71 dBm · 3.0 ft"));
assert(html.includes('class="dot online"'));
assert(html.includes('class="dot stale"'));
assert(html.includes('class="dot offline"'));
// Labels are escaped.
assert(html.includes("Watch &lt;b&gt;") && !html.includes("Watch <b>"));
// Row is a real button with expanded state + detail target.
assert(html.includes('data-find-toggle="Peter|Pixel 10 Pro"'));
assert(html.includes('aria-expanded="false"'));
assert(html.includes('aria-controls="find-detail-1"'));
// Ring only in expanded detail, only when supported.
assert(!html.includes("data-find-ring"));
panel._find.expanded["Peter|Pixel 10 Pro"] = true;
html = panel._findDevicesHtml();
assert(html.includes('aria-expanded="true"'));
assert(html.includes('id="find-detail-1"'));
assert(html.includes('data-find-ring="1"'));
// Shared hybrid detail, chart values exact: -71 dBm on -100..-50
// scale = 58%; -80 dBm = 40%, on the -80 weak threshold line.
assert(html.includes("device-detail-title"));
assert(html.includes('data-signal-pct="58"'));
assert(html.includes('data-signal-pct="40"'));
assert(html.includes('data-threshold-pct="40"'));
panel._find.expanded = {};

// Search: multi-term AND, diacritic-insensitive, derived labels.
panel._find.query = "peter office";
html = panel._findDevicesHtml();
assert(html.includes("Peter / Pixel") && !html.includes("Kelly"));
panel._find.query = "zoe";
assert(panel._findDevicesHtml().includes("Zoë"));
panel._find.query = "stale";
html = panel._findDevicesHtml();
assert(html.includes("Kelly") && !html.includes("Peter"));
panel._find.query = "unknown not heard";
assert(panel._findDevicesHtml().includes("Zoë"));
panel._find.query = "no-such-device";
html = panel._findDevicesHtml();
assert(html.includes("No devices match"));
assert(html.includes("data-find-clear"));

// Empty / error / loading states stay honest.
panel._find.query = "";
panel._find.devices = [];
assert(panel._findDevicesHtml().includes("No devices reported."));
panel._find.error = "boom";
assert(panel._findDevicesHtml().includes("unavailable"));
panel._find.loaded = false;
assert(panel._findDevicesHtml().includes("Loading devices."));

console.log("find devices panel harness ok");
