"use strict";
// Proxy Health: Connected / Last BLE / Last tracked / devices heard
// stay separate; unknown is honest; poll re-render keeps focus.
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
panel._setup.areas = [{ area_id: "kitchen", name: "Kitchen" }];
panel._proxyHealth = {
  loaded: true, loading: false, error: null, signature: "",
  payload: {
    bermuda: { active_proxies: 2, total_proxies: 3,
      visible_devices: null, total_devices: 9 },
    proxies: [
      { proxy: "Barn", connected: true, online: true,
        last_ble_advertisement_age_s: 9,
        last_tracked_device_age_s: null,
        ble_devices_heard: 1, ble_devices_window_s: 300,
        tracked_devices_heard: 0, accepted: null, rejected: null,
        censored_far: null, location: null },
      { proxy: "Kitchen", connected: false, online: false,
        last_ble_advertisement_age_s: 90061,
        last_tracked_device_age_s: 65,
        ble_devices_heard: 0, ble_devices_window_s: 300,
        tracked_devices_heard: 0, accepted: 4, rejected: 1,
        censored_far: 2,
        location: { room_ids: ["kitchen"], mode: "room" } },
      // Legacy online=true from recent BLE must not count as
      // connected, and unknown counts stay unknown.
      { proxy: "Tablet", connected: null, online: true,
        last_ble_advertisement_age_s: 1,
        last_tracked_device_age_s: 30,
        ble_devices_heard: null, ble_devices_window_s: 300,
        tracked_devices_heard: 1, accepted: 3, rejected: 0,
        censored_far: 0, location: null },
    ],
  },
};
const html = panel._proxyHealthHtml();
// Tiles: strict connected count, unknown named, Bermuda null honest.
assert(html.includes(">1/3<"), html);
assert(html.includes("Connected proxies (1 unknown)"), html);
assert(html.includes(">Unknown<"), html);
// Separate columns, window from payload, secondary diagnostics.
for (const label of ["Connected", "Last BLE advertisement",
  "Last tracked device", "Devices heard (5m)", "Tracked heard now",
  "Accepted / rejected / censored", "Location"]) {
  assert(html.includes(label), label);
}
assert(html.includes('class="col-secondary"'), html);
assert(html.includes('tabindex="0" role="region"'), html);
assert(html.includes('aria-label="Proxy health table, scrollable"'), html);
// Row states: connected-but-no-tracked is not a fault label;
// not-connected keeps its own last-BLE age; unknown stays unknown.
assert(html.includes("No record"), html);
assert(html.includes("Not connected"), html);
assert(html.includes("1d ago"), html);
assert(html.includes("1m ago"), html);
assert(html.includes(">now<"), html);
assert(html.includes("Not placed"), html);
assert(html.includes(">Kitchen<"), html); // area name, not room id cell
assert(html.includes("Unknown / Unknown / Unknown"), html);
assert(!html.includes("stale"), html);

// Poll re-render preserves table focus + horizontal scroll.
panel._shellRendered = true;
const oldWrap = { scrollLeft: 42 };
const newWrap = { scrollLeft: 0, focused: false,
  focus() { this.focused = true; } };
const statusEl = { textContent: "",
  classList: { toggle() {} } };
let bodyHtml = "";
const body = {
  querySelector: () => (bodyHtml ? newWrap : oldWrap),
  set innerHTML(v) { bodyHtml = v; },
  get innerHTML() { return bodyHtml; },
};
panel.shadowRoot = {
  activeElement: oldWrap,
  getElementById: (id) =>
    id === "proxy-health-status" ? statusEl : body,
};
panel._updateProxyHealth();
assert.strictEqual(newWrap.scrollLeft, 42);
assert.strictEqual(newWrap.focused, true);
assert.strictEqual(statusEl.textContent,
  "3 proxy record(s): 1 connected, 1 not connected, 1 unknown.");
console.log("proxy health panel harness ok");
