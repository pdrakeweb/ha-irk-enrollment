"use strict";
// Locations: room cards first, devices nested inside, empty
// selected rooms at the bottom, shared hybrid detail preserved.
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
panel._setup.loaded = true;
panel._setup.source = "backend";
panel._setup.areas = [
  { area_id: "kitchen", name: "Kitchen" },
  { area_id: "living", name: "Living Room" },
  { area_id: "bedroom", name: "Bedroom" },
  { area_id: "attic", name: "Attic" },
  { area_id: "draft", name: "Draft Room" },
];
// Draft selection differs from the selection in effect: Locations
// must follow effectiveSelected, never unsaved Setup edits.
panel._setup.selected = ["kitchen", "living", "bedroom", "attic", "draft"];
panel._setup.dirty = true;
panel._setup.effectiveSelected = ["kitchen", "living", "bedroom", "attic"];
panel._setup.proxies = [
  { proxy_name: "Kitchen Gateway", room_ids: ["kitchen"] },
];
panel._locations = [
  { person_label: "Zoe", device_label: "Phone",
    confirmed_room: "Living Room", bermuda_area: "Living Room",
    nearest_proxy: "Living Proxy", nearest_proxy_distance_ft: 5.0,
    data_age_seconds: 9 },
  // Case/whitespace variant of the selected Kitchen area: one card.
  { person_label: "Peter", device_label: "Pixel",
    confirmed_room: "  KITCHEN ", bermuda_area: "Kitchen",
    classifier_room: "Kitchen", classifier_confidence: 0.87,
    nearest_proxy: "Kitchen Gateway", nearest_proxy_distance_ft: 2.95,
    proxies_heard: 2, data_age_seconds: 4,
    device_detection: [
      { proxy: "Kitchen Gateway", detection: "heard", debounced_ft: 3.0,
        raw_ft: 2.9, rssi: -71, last_detected_age_s: 4 },
      { proxy: "Attic Gateway", detection: "heard", debounced_ft: 24,
        raw_ft: 25, rssi: -90, last_detected_age_s: 6 },
    ] },
  { person_label: "Amy", device_label: "Watch",
    confirmed_room: "Kitchen", bermuda_area: "Kitchen",
    nearest_proxy: "Kitchen Gateway", nearest_proxy_distance_ft: 4.0,
    data_age_seconds: 7 },
  // No room anywhere: honest Unknown, last occupied card.
  { person_label: "Sam", device_label: "Tag", data_age_seconds: 4000 },
];
panel._locExpanded = { "Peter|Pixel": true };

let html = panel._locationsHtml();
assert(html.includes('data-locations-layout="room-cards"'));
// Order: occupied alphabetical, Unknown, then empty selected A-Z.
const order = [...html.matchAll(/data-room-section="([^"]+)"/g)]
  .map((m) => m[1]);
assert.deepStrictEqual(order,
  ["Kitchen", "Living Room", "Unknown", "Attic", "Bedroom"], order);
// Unsaved draft room never appears; merged Kitchen counted once.
assert(!html.includes("Draft Room"));
assert.strictEqual(html.match(/data-room-section="Kitchen"/g).length, 1);
assert(html.includes('data-room-empty="true"'));
assert(html.includes("2 devices"));
assert(html.includes("1 device"));
assert(html.includes("0 devices"));
assert(html.includes('<details class="room-section empty"'));
assert(html.includes('class="empty-chip"'));
assert(!html.includes("No tracked devices assigned here."));
// Distance bar numeric: log scale 1..100 ft; harness distances
// checked via aria label percent presence.
assert(html.includes("loc-signal-bar"));
assert(!html.includes("No devices in this room."));
// Devices nested and name-sorted inside Kitchen (Amy before Peter).
const kitchen = html.split('data-room-section="Kitchen"')[1]
  .split("</section>")[0];
assert(kitchen.indexOf("Amy / Watch") < kitchen.indexOf("Peter / Pixel"));
assert(kitchen.includes('aria-label="Devices in Kitchen"'));
assert(html.includes('aria-labelledby="room-section-heading-0"'));
assert(html.includes('<h3 id="room-section-heading-0">Kitchen</h3>'));
// Expanded device keeps the shared hybrid detail, keyboard toggle
// wired to its detail row. Signal bars: -71 dBm on -100..-50 is
// 58%, -90 dBm is 20%, weak threshold -80 dBm at 40%.
assert(html.includes('aria-expanded="true"'));
assert(html.includes('aria-controls="loc-device-detail-1"'));
assert(html.includes('<tr class="find-detail" id="loc-device-detail-1">'));
assert(html.includes("device-detail-title"));
assert(html.includes('aria-selected="true" tabindex="0">Signal'));
assert(html.includes('data-signal-pct="58"'));
assert(html.includes('data-signal-pct="20"'));
assert(html.includes('data-threshold-pct="40"'));
// Collapsed toggles carry no dangling aria-controls.
assert.strictEqual(html.match(/aria-controls=/g).length, 1);
assert(html.includes('aria-expanded="false"'));
// Unknown device reads unknown, not a fabricated room/signal.
assert(html.includes("Location unknown") || html.includes("no room reported"));
assert(html.includes("Not heard"));

// Selected room literally named Unknown stays separate from the
// no-room-reported Unknown group, and empty still sorts last.
panel._setup.areas.push({ area_id: "unknown_room", name: "Unknown" });
panel._setup.effectiveSelected.push("unknown_room");
html = panel._locationsHtml();
const kinds = [...html.matchAll(
  /data-room-section="Unknown" data-room-kind="(\w+)" data-room-empty="(\w+)"/g)]
  .map((m) => `${m[1]}:${m[2]}`);
assert.deepStrictEqual(kinds, ["unknown:false", "room:true"], kinds);
panel._setup.effectiveSelected.pop();
panel._setup.areas.pop();

// Escaping: hostile room name cannot break out of attributes/text.
panel._locations = [{ person_label: "Eve", device_label: "Phone",
  confirmed_room: '"><script>x</script>', data_age_seconds: 1 }];
panel._setup.effectiveSelected = [];
html = panel._locationsHtml();
assert(!html.includes("<script>x</script>"));
assert(html.includes("&quot;&gt;&lt;script&gt;"));

// Honest selected-room state: loading and unavailable are not
// "no selected rooms".
panel._locations = [];
panel._setup.loaded = false;
panel._setup.source = null;
html = panel._locationsHtml();
assert(html.includes('data-selected-rooms="loading"'));
assert(!html.includes("No IRK devices or selected rooms yet"));
panel._setup.loaded = true;
panel._setup.source = "fallback";
html = panel._locationsHtml();
assert(html.includes('data-selected-rooms="unavailable"'));
assert(html.includes("showing device rooms only"));
// Loaded backend, nothing anywhere: the real empty state.
panel._setup.source = "backend";
html = panel._locationsHtml();
assert(html.includes("No IRK devices or selected rooms yet"));
console.log("locations panel harness ok");
