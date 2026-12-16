"use strict";
// Behavioral harness for the Setup Wizard (HA-native step strip,
// proxy profiles/locations preserved). Minimal DOM stubs; no
// server and no browser. Run: node tests/setup_panel_harness.js
// WRITE_PREVIEW=1 also writes evidence/setup-preview.html beside
// the repo copy for visual inspection.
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
const source = fs.readFileSync(panelPath, "utf8");
eval(source);
assert(PanelClass, "panel class registered");

const panel = new PanelClass();
panel._update = () => {};

// Backend-shaped locating payload: one live placed proxy with an
// ATOM profile, one live unplaced proxy with an override, one
// saved-but-undiscovered placement, one adjustment-only saved
// proxy, and one proxy pointing at a deleted profile.
const payload = {
  config: {
    version: 3,
    selected_area_ids: ["kitchen", "living_room"],
    adjacency: [
      { a: "kitchen", b: "living_room", type: "door", confirmed: true },
    ],
    proxy_locations: [
      { proxy_id: "ref-kitchen", mode: "room", room_ids: ["kitchen"],
        x: 1.5, y: 2, z: null },
      { proxy_id: "ref-saved", mode: "intersection",
        room_ids: ["kitchen", "living_room"], x: null, y: null, z: null },
    ],
    proxy_adjustment_profiles: [
      { id: "atom", name: "ATOM proxy", rssi_offset_db: 34,
        vertical_attenuation_db: 6 },
    ],
    proxy_adjustments: [
      { proxy_id: "ref-kitchen", profile_id: "atom",
        rssi_offset_override_db: null },
      { proxy_id: "ref-tablet", profile_id: null,
        rssi_offset_override_db: 5,
        vertical_attenuation_override_db: 11 },
      { proxy_id: "ref-adjust-only", profile_id: "atom",
        rssi_offset_override_db: null },
      { proxy_id: "ref-stale", profile_id: "deleted-profile",
        rssi_offset_override_db: null },
    ],
    geometry_priors: null,
    updated_at: "2026-12-16T12:00:00+00:00",
  },
  effective_selected_area_ids: ["kitchen", "living_room"],
  selection_source: "wizard",
  areas: [
    { area_id: "kitchen", name: "Kitchen", floor_name: "First Floor",
      selected: true, calibration_windows: 12 },
    { area_id: "living_room", name: "Living Room",
      floor_name: "First Floor", selected: true,
      calibration_windows: 8 },
    { area_id: "basement", name: "Basement", floor_name: "Basement",
      selected: false, calibration_windows: 0 },
  ],
  proxies: [
    { proxy_id: "ref-kitchen", proxy: "Kitchen S10", online: true,
      heartbeat_age_s: 4, location: null, bermuda_offset_db: 34 },
    { proxy_id: "ref-tablet", proxy: "Tablet", online: false,
      heartbeat_age_s: 900, location: null, bermuda_offset_db: 5 },
    { proxy_id: "ref-stale", proxy: "Stale Proxy", online: null,
      heartbeat_age_s: null, location: null, bermuda_offset_db: null },
  ],
  unknown_pairs: [],
  adjacency_placeholder: false,
  has_house_map: false,
  geometry_priors: null,
  shadow: true,
};

Object.assign(panel._setup, panel._normalizeConfig(payload));
panel._setup.loaded = true;
panel._setup.dirty = false;
const s = panel._setup;

// Preservation: saved-only and adjustment-only proxies survive
// normalization and the save payload round-trip.
assert.strictEqual(s.proxies.length, 5, "all five proxies kept");
const byId = Object.fromEntries(s.proxies.map((p) => [p.proxy_id, p]));
assert.strictEqual(byId["ref-saved"].discovered, false);
assert.deepStrictEqual(byId["ref-saved"].room_ids,
  ["kitchen", "living_room"]);
assert.strictEqual(byId["ref-adjust-only"].discovered, false);
assert.strictEqual(byId["ref-adjust-only"].profile_id, "atom");
assert.strictEqual(byId["ref-kitchen"].discovered, true);
const out = panel._setupConfigPayload();
assert.deepStrictEqual(
  out.proxy_locations.map((p) => p.proxy_id).sort(),
  ["ref-kitchen", "ref-saved"], "placed locations round-trip");
assert.deepStrictEqual(
  out.proxy_adjustments.map((p) => p.proxy_id).sort(),
  ["ref-adjust-only", "ref-kitchen", "ref-stale", "ref-tablet"],
  "adjustments round-trip, including adjustment-only proxy");
assert.deepStrictEqual(out.proxy_adjustment_profiles,
  [{ id: "atom", name: "ATOM proxy", rssi_offset_db: 34,
     vertical_attenuation_db: 6 }]);
assert.strictEqual(
  out.proxy_adjustments.find((p) => p.proxy_id === "ref-tablet")
    .vertical_attenuation_override_db,
  11,
  "vertical override round-trips");

// Unknown profile is visible and blocks validation with a named
// error instead of failing the whole backend save.
const errors = panel._setupValidate(4);
assert(errors.some((e) => e.includes("deleted-profile")),
  `unknown profile error named: ${errors}`);
s.step = 3;
let html = panel._setupHtml();
assert(html.includes('Unknown profile "deleted-profile"'),
  "unknown profile option rendered selected");
assert(html.includes("Saved, not discovered"), "saved-only badge");
assert(html.includes("Status unknown"), "honest unknown status");
assert(html.includes("Offline"), "offline status text");
assert(html.includes("Heartbeat unknown"), "honest heartbeat");
assert(html.includes("Last heartbeat 4s ago"), "heartbeat age labeled");
assert(html.includes("34 dB horizontal (ATOM proxy)"),
  "profile horizontal effective offset");
assert(html.includes("6 dB vertical (ATOM proxy)"),
  "profile vertical effective offset");
assert(html.includes("5 dB horizontal (override)"), "override wins");
assert(html.includes("11 dB vertical (override)"),
  "vertical override wins");
assert(html.includes("Horizontal dB"), "horizontal profile column");
assert(html.includes("Vertical dB"), "vertical profile column");
assert(html.includes("Vertical attenuation override dB"),
  "vertical per-proxy field");
assert(html.includes("2 / 5 placed"), "placed count from draft");
assert(html.includes("1 online · 1 offline · 3 status unknown"),
  "status counts from draft");
assert(html.includes('for="setup-proxy-0-mode"'), "label associated");
assert(html.includes('id="setup-proxy-0-mode"'), "control id present");
assert(html.includes('aria-label="Kitchen S10"'), "proxy section label");
assert(html.includes("Step 3 of 4"), "step count in nav");

// Step states carry real counts; completion is honest.
const states = panel._setupStepStates();
assert.deepStrictEqual(states.map((x) => x.detail), [
  "2 / 3 selected",
  "1 / 1 pairs confirmed",
  "2 / 5 placed",
  "No map imported",
]);
assert.deepStrictEqual(states.map((x) => x.complete),
  [true, true, false, true]);
s.dirty = true;
assert.strictEqual(panel._setupStepStates()[3].detail, "Unsaved changes");
assert.strictEqual(panel._setupStepStates()[3].complete, false);
s.dirty = false;

// Progress bar widths are exactly step/4 (numeric chart check).
assert.deepStrictEqual([1, 2, 3, 4].map((n) => panel._setupProgressPct(n)),
  [25, 50, 75, 100]);

// Step 1: selected rows marked, search no-match row present.
s.step = 1;
s.search = "zzz";
html = panel._setupHtml();
assert(html.includes('id="setup-no-match">'), "no-match shown on miss");
assert(html.includes('class="selected"'), "selected row marked");
s.search = "";
html = panel._setupHtml();
assert(html.includes('id="setup-no-match" hidden'), "no-match hidden");

// Step 2: confirmed/unconfirmed/unknown counts, labeled controls.
s.step = 2;
html = panel._setupHtml();
assert(html.includes("1 confirmed · 0 unconfirmed · 0 unknown pair(s)"));
assert(html.includes('aria-label="Connection 1 room A"'));
assert(html.includes('aria-label="Remove connection 1"'));

// Step 4 review: unplaced/unmeasured named, profile column present.
s.step = 4;
html = panel._setupHtml();
assert(html.includes("<th>Effective offset</th>"), "offset column");
assert(html.includes("Unplaced"), "unplaced named in review");
assert(html.includes("Unmeasured"), "unmeasured coords named");
assert(html.includes("2/5"), "placed tile");
assert(html.includes('data-action="setup-discard"') === false,
  "discard hidden when clean");
s.dirty = true;
assert(panel._setupHtml().includes('data-action="setup-discard"'),
  "discard shown when dirty");
s.dirty = false;

// Step-strip navigation: forward validates, back is free.
s.step = 1;
s.errors = [];
panel._setupGoto(3);
assert.strictEqual(s.step, 3, "valid forward jump lands");
// Break step 3 (unknown profile) then try to jump past it.
panel._setupGoto(4);
assert.strictEqual(s.step, 3, "invalid step blocks forward jump");
assert(s.errors.some((e) => e.includes("deleted-profile")));
panel._setupGoto(1);
assert.strictEqual(s.step, 1, "back jump always allowed");
assert.deepStrictEqual(s.errors, []);

// Focus lands where named after a re-render (never dropped).
let focused = null;
const fakeBody = {
  innerHTML: "",
  querySelector: (sel) => ({ focus: () => { focused = sel; } }),
};
panel.shadowRoot.getElementById = (id) =>
  id === "setup-body" ? fakeBody : null;
panel._renderSetup("title");
assert.strictEqual(focused, "[data-setup-title]");
panel._renderSetup("errors");
assert.strictEqual(focused, "[data-setup-errors]");
panel._renderSetup();
assert.strictEqual(focused, "[data-setup-errors]",
  "poll render does not steal focus");

if (process.env.WRITE_PREVIEW) {
  const style = source.match(/<style>([\s\S]*?)<\/style>/)[1];
  const strip = (current) => {
    const names = ["Locating areas", "Room connections",
      "Proxy locations", "Review and save"];
    const buttons = names.map((name, i) => {
      const state = panel._setupStepStates()[i];
      const cls = i + 1 === current ? "current" : state.complete ? "done" : "";
      return `<button type="button" class="${cls}" data-setup-step="${i + 1}">` +
        `<span class="setup-step-num">${i + 1}</span>` +
        `<span class="setup-step-label">${name}</span>` +
        `<span class="setup-step-detail">${state.detail}</span></button>`;
    }).join("");
    return `<div class="setup-steps">${buttons}</div>` +
      `<div class="setup-progress"><div style="width:${panel._setupProgressPct(current)}%"></div></div>`;
  };
  const cards = [1, 2, 3, 4].map((step) => {
    s.step = step;
    s.errors = [];
    return `<div class="card" id="tab-setup"><h2>Setup Wizard ` +
      `<span class="badge">${panel._setupStepStates().filter((x) => x.complete).length} of 4 done</span></h2>` +
      strip(step) + panel._setupHtml() + "</div>";
  }).join("\n");
  const page = "<!DOCTYPE html><html><head><meta charset=utf-8>" +
    "<meta name=viewport content='width=device-width,initial-scale=1'>" +
    "<title>Setup Wizard preview</title><style>" +
    ":root{--primary-color:#03a9f4;--card-background-color:#fff;" +
    "--secondary-background-color:#f5f5f5;--divider-color:#e0e0e0;" +
    "--primary-text-color:#212121;--secondary-text-color:#727272;" +
    "--text-primary-color:#fff;--error-color:#db4437;" +
    "--success-color:#43a047;--warning-color:#f59e0b}" +
    "body{font-family:Roboto,system-ui,sans-serif;margin:16px}" +
    style + "</style></head><body>" + cards + "</body></html>";
  const outDir = path.join(__dirname, "..", "evidence");
  fs.mkdirSync(outDir, { recursive: true });
  fs.writeFileSync(path.join(outDir, "setup-preview.html"), page);
  console.log("preview written");
}

console.log("setup_panel_harness: all assertions passed");
