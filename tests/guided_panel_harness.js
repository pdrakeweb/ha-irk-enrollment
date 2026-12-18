"use strict";
// Behavioral harness for guided panel rendering and focus preservation.
// Uses minimal DOM stubs; no server and no browser.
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
global.CSS = { escape: (v) => String(v) };

const panelPath = path.join(
  __dirname, "..", "custom_components", "irk_enrollment", "www",
  "irk-enrollment-panel.js"
);
eval(fs.readFileSync(panelPath, "utf8"));
assert(PanelClass, "panel class registered");

const panel = new PanelClass();
panel._shellRendered = true;
panel._guided.payload = {
  devices: [{
    index: 0, person_label: "Peter", device_label: "Pixel 10 Pro",
    proxies_heard: 3, calibration_counts: { Kitchen: 12 },
  }, {
    index: 1, person_label: "Peter", device_label: "Galaxy Watch Ultra",
    proxies_heard: 0, calibration_counts: { Kitchen: 4 },
  }],
  areas: [
    { area_id: "kitchen", name: "Kitchen", floor_name: "First Floor" },
    { area_id: "living_room", name: "Living Room", floor_name: "First Floor" },
  ],
  selected_area_ids: ["kitchen", "living_room"],
  confirmed_edges: [{
    a: "kitchen", b: "living_room",
    a_room: "Kitchen", b_room: "Living Room",
  }],
  unknown_pairs: [{
    a: "kitchen", b: "living_room",
    a_room: "Kitchen", b_room: "Living Room",
  }],
  prechecks: {
    selected_areas: 2, confirmed_edges: 1, unknown_pairs: 0,
    proxies_online: 3, proxies_total: 4, manual_capture_running: false,
  },
  active_run: null,
  recent_runs: [{
    id: "run1", type: "transition", status: "completed",
    created_at: "2026-12-16T12:00:00+00:00",
    progress: { done: 1, total: 1 },
    score: {
      metrics: {
        dwell_samples: 10, confirmed_accuracy_pct: 80,
        belief_accuracy_pct: 90, credible_coverage_pct: 100,
        confident_wrong_pct: 0, transition_latency_median_seconds: 15,
        transition_latency_p90_seconds: 25, flap_per_hour: 0,
        impossible_transitions: 0,
      },
      gates: [{
        label: "Confirmed accuracy", value: 80, operator: ">=",
        threshold: 90, unit: "%", pass: false,
      }],
      per_room: [{
        area_id: "kitchen", samples: 5,
        confirmed_accuracy_pct: 80, credible_coverage_pct: 100,
      }],
      per_edge: [{
        edge: ["kitchen", "living_room"], legs: 1, completed: 1,
        median_latency_seconds: 15, latency_samples: 1,
      }],
      confusion: [{
        truth_area_id: "kitchen", confirmed_area_id: "living_room",
        samples: 1,
      }],
    },
  }],
  readiness_by_device: [{
    device_index: 0,
    rooms: [{
      area_id: "kitchen", room: "Kitchen", windows: 4,
      windows_target: 8, windows_pct_of_target: 50, sessions: 1,
      missing_spots: ["far corner", "occupied"],
      spots: [{ spot: "center", windows: 4, sessions: 1 }],
      passes: [{ pass: "existing/manual", windows: 4, sessions: 1 }],
      spot_categories: { center: 4, "far corner": 0, occupied: 0 },
      last_calibrated_at: "2026-12-16T19:39:02+00:00",
      quality: { score: 62, grade: "D", proxies_heard: 3,
        hearing_rate_pct: 92,
        components: { samples: 67, spots: 33, proxy_coverage: 71,
          signal_stability: 80, freshness: 100, classifier: null } },
    }],
    edges: [{
      from_room: "Kitchen", to_room: "Living Room",
      covered: true, directions_covered: 1,
    }],
    edge_coverage_pct: 100,
  }],
  thresholds: {
    windows_per_room_min: 8, confirmed_accuracy_min_pct: 90,
    credible_coverage_min_pct: 90, credible_coverage_max_pct: 95,
    confident_wrong_max_pct: 5, flap_per_hour_max: 1,
    transition_latency_median_max_seconds: 45,
    transition_latency_p90_max_seconds: 90,
    impossible_transitions_max: 0, edge_coverage_min_pct: 100,
  },
};

// Calibration setup: rooms/spots/carry/door/pass and exact start action.
let html = panel._guidedSetupHtml();
assert(html.includes("Start guided calibration"));
assert(html.includes('data-guided-room="kitchen"'));
assert(html.includes('data-guided-spot="far corner"'));
assert(html.includes("Carry position"));
assert(html.includes("Door state"));

// Room/connection diagram: real counts, honest unknown, pressed state.
// Kitchen windows = 12 (Pixel) + 0 (watch not selected yet) = 12.
assert(html.includes('data-cal-room="kitchen"'));
assert(html.includes('aria-label="Calibrate Kitchen only"'));
assert(html.includes("12 signal samples (1 selected device)"));
assert(html.includes("1 confirmed · 1 unknown connections"));
assert(html.includes('class="compact-table cal-room-table"'));
assert(!html.includes("cal-edge"), "no connection chips");
assert(!html.includes("cal-room-grid"), "no room card grid");
assert(html.includes("Unknown pairs for selected rooms (1)"));
assert(html.includes("<details"), "connections collapsed");
// Run checkbox lives in the room table, exactly once per room.
assert.strictEqual(html.match(/data-guided-room="kitchen"/g).length, 1);
assert.strictEqual(html.match(/data-guided-room="living_room"/g).length, 1);
assert(html.includes('data-guided-device="0"'));
assert(html.includes('data-guided-device="1"'));
assert(html.includes("not heard now"));
assert(html.includes("Start guided calibration (2 rooms · 1 device)"));
// Progress bar: Kitchen 12/18 samples, 1/3 spots -> 50% Partial.
assert(html.includes("12/18 signal samples · 50% · Partial"));
assert(html.includes("1/3 spots"));
assert(html.includes("2026-12-16"));
assert(html.includes("62/100 · grade C"));
assert(html.includes("Quality = samples 25%"));
assert(html.includes("Classifier confidence not scored"));
assert(html.includes("A signal sample is one 5-second"));
assert(html.includes("Kitchen measurement diagram"));
assert(html.includes("Schematic only, not floor-plan positions"));
assert(html.includes('data-cal-spot="center"'));
assert(html.includes('data-cal-spot="far corner"'));
assert(html.includes('data-cal-spot="occupied"'));
assert(html.includes('data-cal-spot="boundary"'));
assert(html.includes('data-cal-spot="corner"'));
assert(html.includes("measured · 4 samples"));
assert(html.includes("Door / transition"));
assert(html.includes("Living Room · measured"));
panel._calSpotClick("kitchen", "occupied");
assert.deepStrictEqual(panel._guided.form.rooms, ["kitchen"]);
assert.deepStrictEqual(panel._guided.form.spots, ["occupied"]);
panel._guided.form.rooms = null;
panel._guided.form.spots = ["center", "far corner", "occupied"];

// Check the watch too: both devices capture together, counts add up.
panel._shellRendered = false;
panel.shadowRoot = { querySelector: () => null };
panel._guidedFormChange({ target: {
  dataset: { guidedDevice: "1" }, checked: true,
} });
assert.deepStrictEqual(panel._guidedSelectedDeviceIndexes(), [0, 1]);
html = panel._guidedSetupHtml();
assert(html.includes("16 signal samples (2 selected devices)"));
assert(html.includes("Start guided calibration (2 rooms · 2 devices)"));
assert(html.includes("Galaxy Watch Ultra is not currently heard"));

// Click Kitchen: calibration targets that room only, wizard preserved.
panel._calRoomClick("kitchen");
assert.deepStrictEqual(panel._guided.form.rooms, ["kitchen"]);
html = panel._guidedSetupHtml();
assert(html.includes('data-cal-room="kitchen" aria-pressed="true"'));
assert(html.includes('data-cal-room="living_room" aria-pressed="false"'));
assert(html.includes("Start guided calibration (Kitchen · 2 devices)"));
assert(html.includes('data-guided-room="living_room"'));

// Start payload carries both device indexes and the clicked room.
let startPayload = null;
panel._guidedCall = async (payload) => { startPayload = payload; };
panel._guidedStart("calibration");
assert.deepStrictEqual(startPayload.device_indexes, [0, 1]);
assert.strictEqual(startPayload.device_index, 0);
assert.deepStrictEqual(startPayload.area_ids, ["kitchen"]);
panel._guided.form.rooms = null;
panel._guided.form.deviceIndexes = null;
panel._shellRendered = true;

// Transition setup: confirmed edge only, unknown blocked, reverse option.
panel._guided.view = "transition";
html = panel._guidedSetupHtml();
assert(html.includes("Start guided transitions"));
assert(html.includes("Repeat every connection in reverse"));
assert(html.includes("Kitchen"));
assert(html.includes("Living Room"));

// Active calibration: instruction, large actions, exact progress bar.
// 1 done of 4 = 25.0% exactly.
panel._guided.payload.active_run = {
  id: "run2", type: "calibration", status: "active", phase: "move",
  seconds_remaining: null,
  config: { carry: "pocket", door: "closed", warnings: [] },
  progress: { current: 2, total: 4, done: 1, skipped: 0 },
  current_item: {
    id: "i2", kind: "spot", room: "Kitchen", spot: "far corner",
    status: "current", windows: 0, proxies_heard: 0,
  },
  items: [
    { id: "i1", kind: "spot", room: "Kitchen", spot: "center", status: "done", windows: 12, proxies_heard: 3 },
    { id: "i2", kind: "spot", room: "Kitchen", spot: "far corner", status: "current", windows: 0, proxies_heard: 0 },
    { id: "i3", kind: "spot", room: "Kitchen", spot: "occupied", status: "pending", windows: 0, proxies_heard: 0 },
    { id: "i4", kind: "spot", room: "Living Room", spot: "center", status: "pending", windows: 0, proxies_heard: 0 },
  ],
};
html = panel._guidedActiveHtml(panel._guided.payload.active_run);
assert(html.includes("Go to Kitchen, far corner"));
assert(html.includes('data-guided-progress-pct="25"'));
assert(html.includes('style="width:25%"'));
assert(html.includes('data-guided-action="arrived"'));
assert(html.includes('data-guided-action="pause"'));
assert(html.includes('data-guided-action="redo"'));
assert(html.includes('data-guided-action="skip"'));

// Multi-device active/result: together line, per-device heard table,
// no ambiguous primary-device heard tile.
panel._guided.payload.active_run.devices = [
  { index: 0, person_label: "Peter", device_label: "Pixel 10 Pro" },
  { index: 1, person_label: "Peter", device_label: "Galaxy Watch Ultra" },
];
panel._guided.payload.active_run.phase = "result";
panel._guided.payload.active_run.last_result = {
  ok: true, windows: 12, heard_windows: 11, all_absent_windows: 1,
  proxies_heard: 3,
  devices_result: [
    { index: 0, person_label: "Peter", device_label: "Pixel 10 Pro",
      heard_windows: 11, windows: 12 },
    { index: 1, person_label: "Peter", device_label: "Galaxy Watch Ultra",
      heard_windows: 5, windows: 12 },
  ],
};
html = panel._guidedActiveHtml(panel._guided.payload.active_run);
assert(html.includes("Capturing together: Peter / Pixel 10 Pro, " +
  "Peter / Galaxy Watch Ultra"));
assert(html.includes("Signal samples (each device)"));
assert(html.includes("<td>11</td>"));
assert(html.includes("<td>5</td>"));
assert(!html.includes("All-absent windows"));

// Transition walk: threshold action first, then arrival action.
panel._guided.payload.active_run = {
  id: "run3", type: "transition", status: "active", phase: "walk",
  seconds_remaining: null, config: { warnings: [] },
  progress: { current: 1, total: 1, done: 0, skipped: 0 },
  current_item: {
    id: "l1", kind: "leg", from_room: "Kitchen", to_room: "Living Room",
    status: "current", threshold_at: null, latency_seconds: null,
  },
  items: [{
    id: "l1", kind: "leg", from_room: "Kitchen", to_room: "Living Room",
    status: "current", threshold_at: null, latency_seconds: null,
  }],
};
html = panel._guidedActiveHtml(panel._guided.payload.active_run);
assert(html.includes("Threshold crossed"));
panel._guided.payload.active_run.current_item.threshold_at = 123;
html = panel._guidedActiveHtml(panel._guided.payload.active_run);
assert(html.includes('data-guided-action="arrived"'));

// Readiness: windows bar 4/8 = 50% exactly, missing spots, score bars.
panel._guided.payload.active_run = null;
panel._guided.view = "readiness";
html = panel._guidedSetupHtml();
assert(html.includes("4/8"));
assert(html.includes('data-confidence-pct="50"'));
assert(html.includes('style="width:50%"'));
assert(html.includes("far corner, occupied"));
assert(html.includes("Latest transition score"));
assert(html.includes('data-confidence-pct="80"'));
assert(html.includes("Export JSON"));



// Calibration UX: occupied explained, 30s default with options,
// completion banner with windows saved per room/spot.
panel._guided.view = "calibration";
panel._guided.form.rooms = null;
html = panel._guidedSetupHtml();
assert(html.includes("where you normally sit or stand"));
assert(html.includes('value="30" selected'));
assert(html.includes("30 seconds (about 6 signal samples)"));
assert(html.includes("15 seconds (about 3 signal samples)"));
panel._guided.payload.recent_runs.unshift({
  id: "office-run", type: "calibration", status: "completed",
  created_at: "2026-12-16T19:39:02+00:00",
  progress: {done: 2, skipped: 1, total: 3},
  devices: [{person_label: "Peter", device_label: "Pixel 10 Pro"}],
  items: [
    {room: "Office", spot: "center", status: "done", windows: 12},
    {room: "Office", spot: "far corner", status: "done", windows: 12},
    {room: "Office", spot: "occupied", status: "skipped", windows: 0},
  ],
});
html = panel._guidedSetupHtml();
assert(html.includes("Calibration saved — Office"));
assert(html.includes("<b>24 signal samples saved</b>"));
assert(html.includes("center: 12 signal samples saved"));
assert(html.includes("occupied: skipped"));
assert(html.includes("1 skipped (progress kept)"));
assert(html.includes('data-guided-dismiss-result="office-run"'));
panel._guided.dismissedRunId = "office-run";
assert(!panel._guidedSetupHtml().includes("Calibration saved"));
panel._guided.dismissedRunId = null;
panel._guided.payload.recent_runs.shift();

// Compact at Pete scale: 10 rooms, 45 unknown pairs render as one
// table + counts, never 45 chips or 10 cards.
{
  const areas = Array.from({length: 10}, (_, i) => ({
    area_id: `room${i}`, name: `Room ${i}`, floor_name: null,
  }));
  const unknown = [];
  for (let i = 0; i < 10; i++) for (let j = i + 1; j < 10; j++) {
    unknown.push({a: `room${i}`, b: `room${j}`,
      a_room: `Room ${i}`, b_room: `Room ${j}`});
  }
  assert.strictEqual(unknown.length, 45);
  const saved = panel._guided.payload;
  panel._guided.payload = {...saved, areas,
    selected_area_ids: areas.map((a) => a.area_id),
    confirmed_edges: [], unknown_pairs: unknown,
    prechecks: {...saved.prechecks, selected_areas: 10,
      confirmed_edges: 0, unknown_pairs: 45}};
  panel._guided.view = "calibration";
  panel._guided.form.rooms = ["room0"];
  const big = panel._guidedSetupHtml();
  assert.strictEqual(big.match(/data-cal-room=/g).length, 10);
  assert.strictEqual(big.match(/data-guided-room=/g).length, 10);
  assert(!big.includes("cal-edge"));
  assert(big.includes("Unknown pairs for selected rooms (9)"));
  assert(big.includes("Selected: <b>Room 0</b>"));
  panel._guided.payload = saved;
  panel._guided.form.rooms = null;
}

// Scroll preservation: poll re-render restores scrolled ancestors
// and window, focus restore uses preventScroll.
{
  const scroller = {scrollTop: 1234, scrollLeft: 0, isConnected: true};
  panel.parentElement = scroller;
  scroller.parentElement = null;
  global.window.scrollY = 777; global.window.scrollX = 0;
  let scrolledTo = null;
  global.window.scrollTo = (x, y) => { scrolledTo = [x, y];
    global.window.scrollX = x; global.window.scrollY = y; };
  const saved = panel._captureScroll();
  scroller.scrollTop = 0; global.window.scrollY = 0;
  panel._restoreScroll(saved);
  assert.strictEqual(scroller.scrollTop, 1234);
  assert.deepStrictEqual(scrolledTo, [0, 777]);
  panel.parentElement = null;
  const src = fs.readFileSync(panelPath, "utf8");
  assert(src.includes("el.focus({ preventScroll: true })"));
  assert(src.includes("position: sticky; bottom: 0"),
    "sticky guided action footer");
}

// Focus preservation: poll render defers while a guided input is focused.
const body = {
  innerHTML: "before",
  contains: (el) => el && el.insideGuided === true,
  querySelector: () => null,
};
const status = {
  textContent: "",
  classList: { toggle: () => {} },
};
const countdown = { textContent: "" };
panel.shadowRoot = {
  activeElement: { tagName: "INPUT", insideGuided: true },
  getElementById: (id) => {
    if (id === "guided-body") return body;
    if (id === "guided-status") return status;
    if (id === "guided-countdown") return countdown;
    return null;
  },
  querySelectorAll: () => [],
};
panel._guided.signature = "";
panel._guided.pendingRender = false;
panel._updateGuided(false);
assert.strictEqual(body.innerHTML, "before");
assert.strictEqual(panel._guided.pendingRender, true);

// Sections group every view exactly once; landing is Devices.
const sections = panel._sections();
assert.deepStrictEqual(sections.map((s) => s.id),
  ["devices", "enrollment", "calibration", "setup", "notifications"]);
assert.deepStrictEqual(sections.flatMap((s) => s.tabs).sort(),
  ["calibration", "enrollments", "find-devices", "firmware", "guided",
   "locations", "notifications", "proxy-health", "setup", "wizard"]);
assert.strictEqual(panel._sectionForTab("guided"), "calibration");
assert.strictEqual(panel._sectionForTab("wizard"), "enrollment");
assert.strictEqual(panel._sectionForTab("find-devices"), "devices");

// Watch pairing instructions are device-specific.
assert(panel._pairingInstructions("Galaxy Watch Ultra", "Heart Sensor")
  .includes("Gear Tracker II"));
assert(panel._pairingInstructions("Apple Watch", "Heart Sensor")
  .includes("Health Devices"));
assert(panel._pairingInstructions("Galaxy Watch Ultra", "Keyboard")
  .includes("do not show HID keyboards"));
assert(panel._pairingInstructions("Pixel 10 Pro", "Keyboard")
  .includes("Logitech K380"));
assert.strictEqual(panel._suggestProfile("Galaxy Watch Ultra"),
  "Heart Sensor");
assert.strictEqual(panel._suggestProfile("Apple Watch"),
  "Heart Sensor");

// Device-kind setup checklists: native attempt first for Wear OS.
const wear = panel._setupChecklist("wearos-watch").join(" ");
assert(wear.indexOf("Native attempt first") < wear.indexOf("Gear Tracker II"));
assert(wear.includes("LimeGreenV"));
assert(wear.includes("bonds the phone, not the watch"));
assert(panel._setupChecklist("apple-watch").join(" ").includes("No install"));
assert(panel._setupChecklist("android-phone").join(" ").includes("Logitech K380"));
assert.strictEqual(panel._profileForKind("wearos-watch"), "Heart Sensor");
assert.strictEqual(panel._profileForKind("android-phone"), "Keyboard");
assert(panel._pairingInstructions("", "Heart Sensor", "wearos-watch")
  .includes("Native attempt first"));

console.log("guided panel harness ok");
