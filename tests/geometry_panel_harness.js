"use strict";
// Behavioral harness for floorplan prior panel rendering.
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
global.customElements = { define: (_name, cls) => { PanelClass = cls; } };
global.window = { confirm: () => true };

const panelPath = path.join(
  __dirname, "..", "custom_components", "irk_enrollment", "www",
  "irk-enrollment-panel.js"
);
eval(fs.readFileSync(panelPath, "utf8"));
assert(PanelClass, "panel class registered");
const panel = new PanelClass();

const settings = {
  enabled: true, strength_windows: 4, distance_scale: 2,
  path_loss_exponent: 3, sigma_log10: 0.38,
  attenuation_db: { open: 0, drywall: 3, wood_floor: 7, unknown: 4 },
};
const data = {
  status: "ready", eligible_rooms: 3, eligible_proxies: 2,
  matched_proxies: 2, blocked_rows: 1, warnings: ["1 row blocked"],
  settings,
  rooms: [
    { room: "Kitchen", measured_windows: 22, prior_strength_windows: 4,
      prior_weight: 4 / 26, geometry_only: false, eligible: true,
      spots: 1, proxies: 2 },
    { room: "Living Room", measured_windows: 13,
      prior_strength_windows: 4, prior_weight: 4 / 17,
      geometry_only: false, eligible: true, spots: 1, proxies: 2 },
    { room: "Bedroom", measured_windows: 0, prior_strength_windows: 4,
      prior_weight: 1, geometry_only: true, eligible: true,
      spots: 1, proxies: 2 },
  ],
  rows: [
    { room: "Kitchen", spot: "center", proxy: "Kitchen Proxy",
      map_proxy_id: "kp", eligible: true, expected_distance_ft: 9.28,
      physical_distance_ft: 4.64, detection_probability: 0.94,
      attenuation_db: 0 },
    { room: "Kitchen", spot: "center", proxy: "Attic Proxy",
      map_proxy_id: "ap", eligible: true, expected_distance_ft: 62.5,
      physical_distance_ft: 18.2, detection_probability: 0.55,
      attenuation_db: 7 },
    { room: "Bedroom", spot: "center", proxy: "Kitchen Proxy",
      map_proxy_id: "kp", eligible: false,
      blocked_reasons: ["placeholder_room"] },
  ],
};

let html = panel._geometryPriorHtml(data, "Floorplan calibration priors");
// Exact prior-weight bars: 4/26=15.4%, 4/17=23.5%, geometry-only=100%.
assert(html.includes('data-confidence-pct="15.4"'));
assert(html.includes('style="width:15.4%"'));
assert(html.includes('data-confidence-pct="23.5"'));
assert(html.includes('style="width:23.5%"'));
assert(html.includes('data-confidence-pct="100"'));
assert(html.includes('style="width:100%"'));
// Heatmap numeric labels and detection percentages are exact.
assert(html.includes('data-expected-ft="9.28"'));
assert(html.includes('data-detection-pct="94"'));
assert(html.includes("9.28 ft"));
assert(html.includes("detect 94%"));
assert(html.includes('data-expected-ft="62.5"'));
assert(html.includes('data-detection-pct="55"'));
assert(html.includes('data-geometry-blocked="1"'));
assert(html.includes("placeholder_room"));
assert(html.includes("geometry only"));

panel._setup.geometrySettings = JSON.parse(JSON.stringify(settings));
html = panel._geometrySettingsHtml();
assert(html.includes("Enable geometry priors"));
assert(html.includes('data-geometry="strength_windows"'));
assert(html.includes('data-attenuation="drywall"'));
assert(html.includes("Measured calibration progressively replaces"));

// Setup payload carries numeric settings, not input strings.
panel._setup.selected = ["kitchen"];
panel._setup.adjacency = [];
panel._setup.proxies = [];
panel._setup.geometrySettings.strength_windows = "4";
panel._setup.geometrySettings.attenuation_db.drywall = "3";
const payload = panel._setupConfigPayload();
assert.strictEqual(payload.geometry_priors.strength_windows, 4);
assert.strictEqual(payload.geometry_priors.attenuation_db.drywall, 3);
assert.strictEqual(payload.geometry_priors.enabled, true);

// Focus rule: geometry numeric input updates draft without rerender.
panel._setup.dirty = false;
panel.shadowRoot = {
  activeElement: null,
  getElementById: () => ({ hidden: true }),
  querySelectorAll: () => [],
};
panel._setupInput({
  target: { dataset: { geometry: "distance_scale" }, value: "2.5" },
});
assert.strictEqual(panel._setup.geometrySettings.distance_scale, "2.5");
assert.strictEqual(panel._setup.dirty, true);

console.log("geometry panel harness ok");
