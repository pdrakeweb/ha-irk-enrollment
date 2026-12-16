// IRK Enrollment admin panel. Single self-contained web component, no
// build step, no external requests. Talks to the integration over the
// admin-only websocket commands irk_enrollment/*. The panel never
// receives or displays an IRK, a device address, or any key material.
//
// Ceremony wizard: 1 Select, 2 Confirm authorization, 3 Start/wait,
// 4 Verify connection. Pages auto-advance on status changes. The shell
// is rendered exactly once; polls update only status/locations/
// enrollment nodes by id and toggle page visibility, never replacing
// form inputs: replacing the focused input drops keyboard focus to the
// HA frontend, whose global key handler then opens quick search.
class IrkEnrollmentPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._status = null;
    this._enrollments = [];
    this._locations = [];
    this._calibration = null;
    this._calibrationSignature = "";
    this._error = null;
    this._pollTimer = null;
    this._busy = false;
    this._shellRendered = false;
    this._pickerSignature = "";
    this._deviceLabels = [];
    this._step = 1;
    this._tab = "locations";
    this._section = "devices";
    this._sectionTab = {
      devices: "locations", enrollment: "wizard",
      calibration: "guided", setup: "setup",
      notifications: "notifications",
    };
    this._seenOutcomeKey = null;
    this._profileTouched = false;
    this._kindTouched = false;
    this._setupChecked = {};
    // Setup Wizard draft. Polls never touch this: unsaved edits must
    // survive the 3 s refresh, and re-rendering would drop focus.
    this._setup = {
      loaded: false, loading: false, error: null, source: null,
      step: 1, areas: [], selected: [], adjacency: [], proxies: [],
      version: null, updatedAt: null, dirty: false, message: null,
      selectionSource: null, effectiveSelected: [], unknownPairs: [],
      adjacencyPlaceholder: false, hasHouseMap: false, shadow: true,
      geometryPriors: null, geometrySettings: null,
      importMapJson: null, importResult: null,
      geometryPriors: null, geometrySettings: null,
    };
    this._setupRenderedStep = 0;
    // Map view (section of Device Locations). The house-map document
    // is fetched lazily on first open and cached; polls only redraw
    // device dots from the locations payload already loaded.
    this._locView = "list";
    this._locExpanded = {};
    this._deviceDetailTabs = {};
    this._map = {
      loaded: false, loading: false, error: null,
      doc: null, source: null, floorId: null,
    };
    // Find Devices / Notifications load only while their tab is
    // active. Their forms live in the one-time shell; polls update
    // only the results / rule-list containers, never the inputs,
    // so search and form focus survive the 3 s refresh.
    this._proxyHealth = {
      payload: null, loaded: false, loading: false, error: null,
      signature: "",
    };
    this._find = {
      devices: [], shadow: true, loaded: false, loading: false,
      error: null, query: "", signature: "", pendingRender: false,
      message: null, expanded: {},
    };
    this._notifications = {
      rules: [], notifyServices: [], defaultOff: true,
      loaded: false, everLoaded: false, loading: false,
      saving: false, saveQueued: false, dirty: false,
      error: null, message: null, signature: "",
      optionsSignature: "", pendingRender: false,
    };
    this._ruleCounter = 0;
    this._guided = {
      payload: null, loaded: false, loading: false, error: null,
      message: null, view: "calibration", signature: "",
      pendingRender: false,
      form: {
        deviceIndex: 0, rooms: null,
        spots: ["center", "far corner", "occupied"], customSpot: "",
        duration: 60, settle: 10, carry: "pocket", door: "as_found",
        passLabel: "Pass A", startArea: "", dwell: 30,
        repeatReverse: false, readinessDevice: 0,
      },
    };
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) {
      this._renderShell();
      this._updatePickers(true);
      this._loadDeviceLabels();
      this._refresh();
    }
  }

  _personLabels() {
    if (!this._hass || !this._hass.states) return [];
    return Object.values(this._hass.states)
      .filter((e) => e.entity_id && e.entity_id.startsWith("person."))
      .map((e) => (e.attributes && e.attributes.friendly_name) || e.entity_id.slice(7))
      .filter(Boolean)
      .sort();
  }

  async _loadDeviceLabels() {
    try {
      const devices = await this._hass.callWS({
        type: "config/device_registry/list",
      });
      const labels = new Set();
      for (const d of devices || []) {
        const ids = (d.identifiers || []).map((i) => String(i[0] || ""));
        if (!ids.includes("mobile_app") && !ids.includes("bluetooth")) continue;
        const name = d.name_by_user || d.name;
        if (!name) continue;
        const detail = [d.manufacturer, d.model].filter(Boolean).join(" ");
        labels.add(detail && !name.includes(detail) ? `${name} (${detail})` : name);
      }
      this._deviceLabels = [...labels].sort();
    } catch (err) {
      this._deviceLabels = [];
    }
    this._updatePickers(true);
  }

  _updatePickers(force) {
    if (!this._shellRendered) return;
    const root = this.shadowRoot;
    const focused = root.activeElement;
    if (!force && focused && (focused.id === "person" || focused.id === "device")) return;
    const people = this._personLabels();
    const signature = people.join("|") + "||" + this._deviceLabels.join("|");
    if (signature === this._pickerSignature) return;
    this._pickerSignature = signature;
    const fill = (id, labels) => {
      const list = root.getElementById(id);
      if (!list) return;
      list.innerHTML = labels
        .map((label) => `<option value="${this._esc(label)}"></option>`)
        .join("");
    };
    fill("person-options", people);
    fill("device-options", this._deviceLabels);
  }

  connectedCallback() {
    this._pollTimer = setInterval(() => this._refresh(), 3000);
  }

  disconnectedCallback() {
    if (this._pollTimer) clearInterval(this._pollTimer);
    this._pollTimer = null;
  }

  async _refresh() {
    if (!this._hass) return;
    try {
      const [status, enrollments, locations, calibration] =
        await Promise.all([
          this._hass.callWS({ type: "irk_enrollment/status" }),
          this._hass.callWS({ type: "irk_enrollment/enrollments" }),
          this._hass.callWS({ type: "irk_enrollment/locations" }),
          this._hass
            .callWS({ type: "irk_enrollment/calibration" })
            .catch(() => null),
        ]);
      this._status = status;
      this._enrollments = enrollments.enrollments || [];
      this._locations = locations.locations || [];
      if (calibration) this._calibration = calibration;
      this._error = null;
      if (!this._setup.loaded && !this._setup.loading) {
        this._loadLocatingConfig();
      }
    } catch (err) {
      this._error = (err && err.message) || "Could not load status";
    }
    this._autoAdvance();
    this._update();
    this._updatePickers(false);
    // Find Devices / Notifications poll only while their tab is
    // active; each load isolates its own websocket errors.
    if (this._tab === "find-devices") this._loadFindDevices();
    if (this._tab === "proxy-health") this._loadProxyHealth();
    if (this._tab === "notifications") this._loadNotifications();
    if (this._tab === "guided") this._loadGuided();
  }

  // Mirror of core.wizard_stage: auto-advance only on transitions.
  _autoAdvance() {
    const s = this._status || {};
    const active = s.ceremony_state && s.ceremony_state !== "idle";
    if (active) {
      if (this._step < 3) {
        this._step = 3;
        this._tab = "wizard";
      }
      return;
    }
    const key = s.last_outcome
      ? `${s.last_finished_at || ""}|${s.last_outcome}`
      : null;
    if (key && key !== this._seenOutcomeKey) {
      const firstLoad = this._seenOutcomeKey === null && this._step === 1;
      this._seenOutcomeKey = key;
      if (!firstLoad && this._step === 3) this._step = 4;
    }
  }

  _suggestProfile(device) {
    const text = (device || "").toLowerCase();
    return ["iphone", "ipad", "apple", "watch", "airpods"].some((w) =>
      text.includes(w)
    )
      ? "Heart Sensor"
      : "Keyboard";
  }

  // Top-level sections group the views so one dashboard does not
  // carry every control at once. Each section remembers its last
  // subview. One sidebar entry; sections are tabs inside it.
  _sections() {
    return [
      { id: "devices", label: "Devices",
        tabs: ["locations", "find-devices", "proxy-health"] },
      { id: "enrollment", label: "Enrollment",
        tabs: ["wizard", "enrollments"] },
      { id: "calibration", label: "Calibration",
        tabs: ["guided", "calibration"] },
      { id: "setup", label: "Setup", tabs: ["setup"] },
      { id: "notifications", label: "Notifications",
        tabs: ["notifications"] },
    ];
  }

  _sectionForTab(tab) {
    const found = this._sections().find((s) => s.tabs.includes(tab));
    return found ? found.id : "devices";
  }

  _deviceKind(device) {
    const text = (device || "").toLowerCase();
    if (text.includes("apple watch")) return "apple-watch";
    if (["galaxy watch", "pixel watch", "wear os", "android watch",
         "watch ultra", "watch"].some((w) => text.includes(w)))
      return "android-watch";
    if (["iphone", "ipad", "apple"].some((w) => text.includes(w)))
      return "apple";
    return "android-phone";
  }

  _deviceKinds() {
    return [
      ["android-phone", "Android phone"],
      ["iphone", "iPhone / iPad"],
      ["wearos-watch", "Galaxy / Wear OS watch"],
      ["apple-watch", "Apple Watch"],
      ["other", "Other BLE device"],
    ];
  }

  _kindLabel(kind) {
    const found = this._deviceKinds().find(([id]) => id === kind);
    return found ? found[1] : kind || "-";
  }

  _profileForKind(kind) {
    return kind === "android-phone" ? "Keyboard" : "Heart Sensor";
  }

  // Setup checklist per kind. Native attempt first where evidence
  // supports it; installs are fallback, never the first step.
  _setupChecklist(kind) {
    const nearProxy = "After pairing, wake the device and keep it near " +
      "a Bluetooth proxy (the capture station is not a proxy) until " +
      "validation finishes.";
    if (kind === "wearos-watch") return [
      "Native attempt first: on the watch, open Settings, Bluetooth, " +
        "and look for IRK Capture after Start. Some watches show it; " +
        "Galaxy Watch usually filters BLE sensors out of that list.",
      "If it does not appear, install Gear Tracker II by LimeGreenV: " +
        "Play Store on the watch (Wi-Fi or LTE), or Play Store on the " +
        "phone and choose the watch as the install device.",
      "Open Gear Tracker II on the watch and allow Bluetooth / nearby " +
        "devices permission if asked. Do not use Samsung Health " +
        "Accessories on the phone: that bonds the phone, not the watch.",
      "In Gear Tracker II go to Devices, let it scan, and pair with " +
        "IRK Capture after Start. Confirm pairing if asked.",
      "After capture, remove the IRK Capture sensor in Gear Tracker II " +
        "so the watch advertises freely again.",
      "If Gear Tracker II shows a memorized IRK Capture that errors " +
        "on tap and no capture lands, the bond is stale: remove the " +
        "device in Gear Tracker II, forget IRK Capture in watch " +
        "Bluetooth settings if listed, toggle Bluetooth, restart " +
        "Gear Tracker II, and scan fresh. Renaming the station does " +
        "not clear a stale bond.",
      nearProxy,
    ];
    if (kind === "apple-watch") return [
      "No install needed. On Apple Watch open Settings, Bluetooth.",
      "After Start, tap IRK Capture under Health Devices and confirm pairing.",
      "After capture, forget the pairing on the watch.",
      nearProxy,
    ];
    if (kind === "iphone") return [
      "No install needed. Open Bluetooth settings on the device.",
      "After Start, pair with IRK Capture and confirm pairing.",
      "After capture, forget the pairing on the device.",
      nearProxy,
    ];
    if (kind === "android-phone") return [
      "No install needed. Open Bluetooth settings, Pair new device.",
      "After Start, tap Logitech K380 and confirm pairing. Showing " +
        "not connected afterward is normal.",
      "After capture, forget the pairing on the phone.",
      nearProxy,
    ];
    return [
      "Check the device manual for how it pairs with a BLE heart-rate " +
        "sensor or keyboard, and pick that profile below.",
      "After Start, pair with the advertised name and confirm pairing.",
      "After capture, forget the pairing on the device.",
      nearProxy,
    ];
  }

  // Pairing steps per device kind. Watches filter Bluetooth
  // settings by device type: HID keyboards never appear on either
  // watch OS, and Galaxy Watch also hides BLE sensors there, so
  // Android watches pair through the Gear Tracker II app instead.
  _pairingInstructions(device, profile, kindOverride) {
    const kind = kindOverride || this._deviceKind(device);
    if (profile === "Keyboard" && kind.endsWith("watch")) {
      return "Warning: watches do not show HID keyboards in " +
        "Bluetooth settings. Switch the profile to Heart Sensor " +
        "for a watch.";
    }
    if (kind === "android-watch" || kind === "wearos-watch") {
      return "Native attempt first: watch Settings, Bluetooth, look " +
        "for IRK Capture. Galaxy Watch usually filters BLE sensors " +
        "out of that list; if absent, open Gear Tracker II on the " +
        "watch, go to Devices, scan, and pair with IRK Capture. " +
        "Confirm pairing if asked, then remove the sensor in Gear " +
        "Tracker II after capture and keep the watch awake near a " +
        "Bluetooth proxy until validation finishes.";
    }
    if (kind === "apple-watch") {
      return "On Apple Watch, open Settings, Bluetooth, and under " +
        "Health Devices tap IRK Capture. Confirm pairing, then " +
        "forget the pairing after capture.";
    }
    if (profile === "Heart Sensor") {
      return "On the device, open Bluetooth settings and pair with " +
        "IRK Capture. Confirm pairing, then forget the pairing " +
        "after capture.";
    }
    return "On the phone, open Bluetooth settings, Pair new device, " +
      "and tap Logitech K380. Confirm pairing; showing not " +
      "connected afterward is normal. Forget the pairing after " +
      "capture.";
  }

  async _start() {
    const root = this.shadowRoot;
    this._busy = true;
    this._error = null;
    this._update();
    try {
      this._status = await this._hass.callWS({
        type: "irk_enrollment/start_ceremony",
        person_label: root.getElementById("person").value.trim(),
        device_label: root.getElementById("device").value.trim(),
        profile: root.getElementById("profile").value,
        consent_confirmed: root.getElementById("consent").checked,
      });
      this._step = 3;
    } catch (err) {
      this._error = (err && err.message) || "Start failed";
    }
    this._busy = false;
    this._update();
    this._refresh();
  }

  async _stop() {
    this._busy = true;
    this._update();
    try {
      this._status = await this._hass.callWS({
        type: "irk_enrollment/stop_ceremony",
      });
    } catch (err) {
      this._error = (err && err.message) || "Stop failed";
    }
    this._busy = false;
    this._update();
    this._refresh();
  }

  async _retryValidation() {
    this._busy = true;
    this._error = null;
    this._update();
    try {
      this._status = await this._hass.callWS({
        type: "irk_enrollment/retry_validation",
      });
    } catch (err) {
      this._error = (err && err.message) || "Validation retry failed";
    }
    this._busy = false;
    this._update();
    this._refresh();
  }

  async _calibrationCall(payload) {
    this._busy = true;
    this._error = null;
    this._update();
    try {
      this._calibration = await this._hass.callWS(payload);
    } catch (err) {
      this._error = (err && err.message) || "Calibration request failed";
    }
    this._busy = false;
    this._update();
    this._refresh();
  }

  async _calibrationStart() {
    const root = this.shadowRoot;
    await this._calibrationCall({
      type: "irk_enrollment/calibration_start",
      device_index: Number(root.getElementById("cal-device").value || 0),
      room: root.getElementById("cal-room").value.trim(),
      spot: root.getElementById("cal-spot").value.trim(),
      duration_seconds: Number(
        root.getElementById("cal-duration").value || 60
      ),
    });
  }

  async _calibrationExport() {
    try {
      const result = await this._hass.callWS({
        type: "irk_enrollment/calibration_export",
      });
      const blob = new Blob([result.calibration_json], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "irk-room-calibration.json";
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      this._error = (err && err.message) || "Export failed";
      this._update();
    }
  }

  async _calibrationImport(file) {
    if (!file) return;
    const text = await file.text();
    await this._calibrationCall({
      type: "irk_enrollment/calibration_import",
      calibration_json: text,
    });
  }

  _esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  _verificationLabel(verification, evidence) {
    return {
      verified: "Verified",
      verified_by_tracking:
        "Verified by tracking" +
        (evidence === "bermuda"
          ? " (Bermuda)"
          : evidence === "tracker_home"
            ? " (tracker home)"
            : ""),
      unverified: "Paired, unverified",
      mismatch: "Mismatch",
    }[verification] || "-";
  }

  _stateLabel(state) {
    return {
      idle: "Idle",
      waiting_for_station: "Waiting for station (profile-change reboot)",
      advertising: "Advertising - pair the device now",
    }[state] || state || "Unknown";
  }


  _setDeviceDetailTab(value, container, rerender) {
    const [key, tab] = String(value || "").split("|");
    if (!key || !["signal", "diagram", "details"].includes(tab)) return false;
    this._deviceDetailTabs[key] = tab;
    rerender();
    const again = container.querySelector(
      `[data-device-detail-tab="${CSS.escape(value)}"]`);
    if (again) again.focus();
    return true;
  }

  _deviceDetailTabKeydown(event, container, rerender) {
    const current = event.target.closest
      ? event.target.closest("[data-device-detail-tab]") : null;
    if (!current) return;
    const tabs = [...container.querySelectorAll(
      "[data-device-detail-tab]")].filter((el) =>
      el.dataset.deviceDetailTab.split("|")[0] ===
        current.dataset.deviceDetailTab.split("|")[0]);
    const index = tabs.indexOf(current);
    let next = null;
    if (event.key === "ArrowRight") next = tabs[(index + 1) % tabs.length];
    else if (event.key === "ArrowLeft") {
      next = tabs[(index - 1 + tabs.length) % tabs.length];
    } else if (event.key === "Home") next = tabs[0];
    else if (event.key === "End") next = tabs[tabs.length - 1];
    if (!next) return;
    event.preventDefault();
    this._setDeviceDetailTab(next.dataset.deviceDetailTab, container, rerender);
  }

  _renderShell() {
    if (this._shellRendered) return;
    this._shellRendered = true;
    const root = this.shadowRoot;
    root.innerHTML = `
      <style>
        :host { display: block; padding: 0; color: var(--primary-text-color);
          background: var(--primary-background-color);
          font-family: var(--paper-font-body1_-_font-family, sans-serif); }
        .topbar { position: sticky; top: 0; z-index: 10; width: 100%;
          box-sizing: border-box;
          background: var(--app-header-background-color, var(--primary-color));
          color: var(--app-header-text-color, var(--text-primary-color, #fff));
          box-shadow: 0 2px 4px rgba(0, 0, 0, 0.18); }
        .content { padding: 16px; box-sizing: border-box; }
        .card { background: var(--card-background-color);
          border: 1px solid var(--divider-color); border-radius: 12px;
          padding: 16px; margin-bottom: 16px; max-width: 760px; }
        h1 { font-size: 20px; margin: 0 0 12px; }
        h2 { font-size: 16px; margin: 0 0 8px; }
        label { display: block; font-size: 13px;
          color: var(--secondary-text-color); margin: 10px 0 4px; }
        input[type="text"], select { width: 100%; box-sizing: border-box;
          padding: 8px; border: 1px solid var(--divider-color);
          border-radius: 8px; background: var(--card-background-color);
          color: var(--primary-text-color); }
        .consent { display: flex; gap: 8px; align-items: flex-start;
          margin-top: 12px; font-size: 13px; }
        .consent input { margin-top: 2px; }
        button { padding: 8px 16px; border: 0; border-radius: 8px;
          cursor: pointer; margin: 14px 8px 0 0; font-size: 14px; }
        button.primary { background: var(--primary-color);
          color: var(--text-primary-color, #fff); }
        button.secondary { background: var(--secondary-background-color);
          color: var(--primary-text-color);
          border: 1px solid var(--divider-color); }
        button:disabled { opacity: 0.5; cursor: default; }
        table { width: 100%; border-collapse: collapse; font-size: 13px; }
        th, td { text-align: left; padding: 6px 8px;
          border-bottom: 1px solid var(--divider-color); }
        th { color: var(--secondary-text-color); font-weight: 500; }
        .error { color: var(--error-color, #db4437); margin-top: 10px;
          font-size: 13px; }
        .hint { color: var(--secondary-text-color); font-size: 13px; }
        .steps { display: flex; gap: 6px; flex-wrap: wrap; margin: 0 0 12px;
          font-size: 12px; }
        .steps span { padding: 4px 10px; border-radius: 999px;
          border: 1px solid var(--divider-color);
          color: var(--secondary-text-color); }
        .steps span.current { background: var(--primary-color);
          color: var(--text-primary-color, #fff); border-color: transparent; }
        .big { font-size: 18px; font-weight: 600; }
        .tabs { display: flex; flex-wrap: nowrap; overflow-x: auto;
          scrollbar-width: none; width: 100%; box-sizing: border-box;
          background: var(--card-background-color);
          border-bottom: 1px solid var(--divider-color); margin: 0;
          padding: 0 8px; }
        .tabs::-webkit-scrollbar { display: none; }
        .tabs button { margin: 0; padding: 11px 18px; border-radius: 0;
          background: transparent; color: var(--secondary-text-color);
          border: 0; border-bottom: 3px solid transparent;
          flex: 0 0 auto; white-space: nowrap; }
        .tabs button[aria-selected="true"] {
          color: var(--primary-color); font-weight: 600;
          border-bottom-color: var(--primary-color); }
        .tabs button:focus-visible { outline: 2px solid var(--primary-color);
          outline-offset: -2px; }
        .sections { display: flex; flex-wrap: nowrap; overflow-x: auto;
          scrollbar-width: none; width: 100%; box-sizing: border-box;
          margin: 0; padding: 0 8px; }
        .sections::-webkit-scrollbar { display: none; }
        .sections button { margin: 0; padding: 14px 18px 11px;
          border-radius: 0; background: transparent; color: inherit;
          border: 0; border-bottom: 3px solid transparent;
          font-weight: 500; flex: 1 1 0; min-width: 118px;
          white-space: nowrap; opacity: 0.78; }
        .sections button[aria-selected="true"] {
          border-bottom-color: currentColor; opacity: 1; }
        .sections button:focus-visible {
          outline: 2px solid currentColor; outline-offset: -2px; }
        h3 { font-size: 14px; margin: 14px 0 6px; }
        .badge { display: inline-block; padding: 1px 8px; border-radius: 999px;
          border: 1px solid var(--divider-color); font-size: 11px;
          color: var(--secondary-text-color); vertical-align: middle; }
        .chip { display: inline-block; padding: 1px 8px; margin: 0 4px 4px 0;
          border-radius: 999px; background: var(--secondary-background-color);
          border: 1px solid var(--divider-color); font-size: 12px; }
        .bar { height: 8px; border-radius: 4px; min-width: 90px;
          background: var(--secondary-background-color);
          border: 1px solid var(--divider-color); overflow: hidden; }
        .bar > div { height: 100%; background: var(--primary-color); }
        .dot { display: inline-block; width: 9px; height: 9px;
          border-radius: 50%; margin-right: 5px; vertical-align: middle;
          background: var(--secondary-text-color); }
        .dot.online { background: var(--success-color, #43a047); }
        .dot.offline { background: var(--error-color, #db4437); }
        .grid { display: grid; grid-template-columns: repeat(auto-fit,
          minmax(150px, 1fr)); gap: 8px; margin: 8px 0; }
        .tile { border: 1px solid var(--divider-color); border-radius: 8px;
          padding: 8px; }
        .tile .num { font-size: 20px; font-weight: 600; }
        .tile .lbl { font-size: 12px; color: var(--secondary-text-color); }
        details { font-size: 13px; color: var(--secondary-text-color);
          margin: 6px 0; }
        summary { cursor: pointer; }
        .checklist { list-style: none; padding: 0; margin: 6px 0;
          font-size: 13px; }
        .checklist li { padding: 3px 0; }
        .area-list { max-height: 320px; overflow: auto;
          border: 1px solid var(--divider-color); border-radius: 8px;
          padding: 6px 10px; }
        .area-list label { display: flex; gap: 8px; align-items: center;
          margin: 4px 0; color: var(--primary-text-color); font-size: 13px; }
        .rowflex { display: flex; gap: 8px; flex-wrap: wrap;
          align-items: end; }
        .rowflex > div { flex: 1 1 130px; }
        input[type="number"], input[type="search"],
        input[type="time"] { width: 100%;
          box-sizing: border-box; padding: 8px;
          border: 1px solid var(--divider-color); border-radius: 8px;
          background: var(--card-background-color);
          color: var(--primary-text-color); }
        .warn { color: var(--error-color, #db4437); }
        .viewtoggle { display: flex; gap: 4px; margin: 8px 0; }
        .viewtoggle button { margin: 0; padding: 5px 14px;
          background: transparent; color: var(--secondary-text-color);
          border: 1px solid var(--divider-color); }
        .viewtoggle button[aria-pressed="true"] {
          color: var(--primary-text-color);
          background: var(--secondary-background-color); }
        .map-svg { width: 100%; height: auto; display: block;
          border: 1px solid var(--divider-color); border-radius: 8px;
          background: var(--card-background-color); }
        .map-room { fill: var(--secondary-background-color);
          stroke: var(--divider-color); stroke-width: 0.03; }
        .map-room-label { fill: var(--primary-text-color);
          text-anchor: middle; dominant-baseline: middle; }
        .map-proxy { fill: var(--secondary-text-color); }
        .map-proxy-label { fill: var(--secondary-text-color);
          text-anchor: middle; }
        .map-device { fill: var(--primary-color); }
        .map-device-label { fill: var(--primary-text-color);
          text-anchor: middle; }
        .map-uncertainty { fill: var(--primary-color); fill-opacity: 0.12;
          stroke: var(--primary-color); stroke-opacity: 0.55;
          stroke-width: 0.02; }
        .card.wide { max-width: 1100px; }
        .table-wrap { overflow-x: auto; }
        .table-wrap table { min-width: 900px; }
        .table-wrap table.find-table { min-width: 0; width: 100%; }
        .find-detail td { background: var(--secondary-background-color); }
        .device-detail { padding: 4px 2px 8px; }
        .device-detail-title { font-size: clamp(26px, 5vw, 42px);
          line-height: 1.08; font-weight: 750; margin: 4px 0 2px;
          letter-spacing: -0.02em; }
        .device-detail-title .room { color: var(--primary-color); }
        .device-detail-sub { color: var(--secondary-text-color);
          font-size: 14px; margin: 0 0 12px; }
        .device-detail-tabs { display: flex; gap: 4px; overflow-x: auto;
          border-bottom: 1px solid var(--divider-color); margin: 8px 0 12px; }
        .device-detail-tabs button { margin: 0; padding: 9px 16px;
          border-radius: 8px 8px 0 0; background: transparent;
          color: var(--secondary-text-color);
          border-bottom: 3px solid transparent; white-space: nowrap; }
        .device-detail-tabs button[aria-selected="true"] {
          color: var(--primary-color); font-weight: 650;
          border-bottom-color: var(--primary-color);
          background: var(--card-background-color); }
        .signal-kpis, .instrument-readouts { display: grid;
          grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
          gap: 8px; margin: 8px 0 14px; }
        .signal-kpi, .instrument-readout { border: 1px solid var(--divider-color);
          border-radius: 10px; padding: 10px; background: var(--card-background-color); }
        .signal-kpi .v, .instrument-readout .v { font-size: 22px;
          font-weight: 700; font-variant-numeric: tabular-nums; }
        .signal-kpi .l, .instrument-readout .l { font-size: 12px;
          color: var(--secondary-text-color); }
        .signal-chart { display: grid; gap: 9px; margin: 10px 0 4px; }
        .signal-row { display: grid; grid-template-columns: minmax(110px, 1fr) 2fr minmax(92px, auto);
          gap: 10px; align-items: center; }
        .signal-who { font-weight: 600; overflow-wrap: anywhere; }
        .signal-track { position: relative; height: 16px; border-radius: 5px;
          background: var(--secondary-background-color);
          border: 1px solid var(--divider-color); overflow: hidden; }
        .signal-fill { height: 100%; background: var(--primary-color); }
        .signal-fill.weak { background: var(--warning-color, #f59e0b); }
        .signal-threshold { position: absolute; top: 0; bottom: 0; width: 2px;
          background: var(--error-color, #db4437); }
        .signal-val { text-align: right; font-variant-numeric: tabular-nums; }
        .signal-axis { display: grid; grid-template-columns: minmax(110px, 1fr) 2fr minmax(92px, auto);
          gap: 10px; color: var(--secondary-text-color); font-size: 11px; }
        .signal-scale { position: relative; height: 18px; }
        .signal-scale span { position: absolute; transform: translateX(-50%); }
        .signal-scale span:first-child { transform: none; }
        .signal-scale span:last-child { transform: translateX(-100%); }
        .room-diagram { display: grid;
          grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
          gap: 10px; margin: 10px 0; }
        .room-box { border: 1px solid var(--divider-color); border-radius: 12px;
          padding: 12px; background: var(--card-background-color); min-height: 104px; }
        .room-box.current { border: 2px solid var(--primary-color);
          background: var(--secondary-background-color); }
        .room-box h4 { margin: 0 0 8px; font-size: 16px; }
        .room-device { display: inline-block; padding: 5px 10px;
          border-radius: 999px; background: var(--primary-color);
          color: var(--text-primary-color, #fff); font-weight: 650; margin-bottom: 8px; }
        .room-proxy { display: block; padding: 5px 0;
          border-top: 1px dashed var(--divider-color); font-size: 13px; }
        .instrument-grid { display: grid;
          grid-template-columns: minmax(150px, 210px) 1fr; gap: 12px;
          align-items: start; }
        .instrument-gauge { border: 1px solid var(--divider-color);
          border-radius: 10px; padding: 10px; text-align: center;
          background: var(--card-background-color); }
        .instrument-gauge .gv { font-size: 30px; font-weight: 750;
          font-variant-numeric: tabular-nums; }
        @media (max-width: 620px) {
          .signal-row, .signal-axis { grid-template-columns: minmax(82px, 1fr) 1.5fr minmax(76px, auto); gap: 6px; }
          .instrument-grid { grid-template-columns: 1fr; }
          .device-detail-tabs button { padding: 9px 12px; }
        }
        .table-wrap button { margin: 0; padding: 5px 10px; }
        .geometry-heat td { min-width: 118px; vertical-align: top; }
        .geometry-heat .expected { font-weight: 650; font-size: 15px; }
        button:focus-visible, input:focus-visible,
        select:focus-visible { outline: 2px solid var(--primary-color);
          outline-offset: 1px; }
        .sub { display: block; color: var(--secondary-text-color);
          font-size: 12px; }
        .search-row { max-width: 480px; }
        .toggle-cell { white-space: nowrap; }
        .toggle-cell input { width: 18px; height: 18px;
          vertical-align: middle; }
        .example-rule { border: 1px dashed var(--divider-color);
          border-radius: 8px; padding: 8px; margin-top: 8px;
          color: var(--secondary-text-color); font-size: 13px; }
        .status-line { font-size: 13px; margin: 6px 0;
          color: var(--secondary-text-color); }
        .status-line.is-error { color: var(--error-color, #db4437); }
        [hidden] { display: none !important; }
        .guided-instruction { font-size: 22px; font-weight: 650;
          line-height: 1.3; margin: 12px 0; }
        .guided-countdown { font-size: 34px; font-weight: 700;
          font-variant-numeric: tabular-nums; margin: 8px 0; }
        .guided-actions { display: flex; gap: 10px; flex-wrap: wrap;
          margin: 14px 0; }
        .guided-actions button { min-height: 56px; min-width: 150px;
          font-size: 16px; margin: 0; }
        .guided-checks { display: flex; gap: 8px; flex-wrap: wrap;
          margin: 6px 0; }
        .guided-checks label { display: flex; gap: 7px; align-items: center;
          border: 1px solid var(--divider-color); border-radius: 8px;
          padding: 10px 12px; margin: 0; color: var(--primary-text-color);
          font-size: 14px; }
        .guided-checks input { width: 20px; height: 20px; }
        .status-done { color: var(--success-color, #43a047); }
        .status-current { font-weight: 700; }
        .status-skipped, .status-error { color: var(--error-color, #db4437); }
      </style>
      <header class="topbar">
        <div class="sections" role="tablist" aria-label="IRK Enrollment sections">
          <button role="tab" id="section-btn-devices" data-section="devices"
            aria-selected="true">Devices</button>
          <button role="tab" id="section-btn-enrollment" data-section="enrollment"
            aria-selected="false" tabindex="-1">Enrollment</button>
          <button role="tab" id="section-btn-calibration" data-section="calibration"
            aria-selected="false" tabindex="-1">Calibration</button>
          <button role="tab" id="section-btn-setup" data-section="setup"
            aria-selected="false" tabindex="-1">Setup</button>
          <button role="tab" id="section-btn-notifications" data-section="notifications"
            aria-selected="false" tabindex="-1">Notifications</button>
        </div>
        <div class="tabs" id="subtabs" role="tablist" aria-label="Section views">
          <button role="tab" id="tab-btn-locations" data-tab="locations" data-section="devices"
            aria-controls="tab-locations" aria-selected="true">Locations</button>
          <button role="tab" id="tab-btn-find-devices" data-tab="find-devices" data-section="devices"
            aria-controls="tab-find-devices" aria-selected="false" tabindex="-1">Find Devices</button>
          <button role="tab" id="tab-btn-proxy-health" data-tab="proxy-health" data-section="devices"
            aria-controls="tab-proxy-health" aria-selected="false" tabindex="-1" hidden>Proxy Health</button>
          <button role="tab" id="tab-btn-wizard" data-tab="wizard" data-section="enrollment"
            aria-controls="tab-wizard" aria-selected="false" tabindex="-1" hidden>New Enrollment</button>
          <button role="tab" id="tab-btn-enrollments" data-tab="enrollments" data-section="enrollment"
            aria-controls="tab-enrollments" aria-selected="false" tabindex="-1" hidden>History</button>
          <button role="tab" id="tab-btn-guided" data-tab="guided" data-section="calibration"
            aria-controls="tab-guided" aria-selected="false" tabindex="-1" hidden>Guided</button>
          <button role="tab" id="tab-btn-calibration" data-tab="calibration" data-section="calibration"
            aria-controls="tab-calibration" aria-selected="false" tabindex="-1" hidden>Manual</button>
          <button role="tab" id="tab-btn-setup" data-tab="setup" data-section="setup"
            aria-controls="tab-setup" aria-selected="false" tabindex="-1" hidden>Locating Setup</button>
          <button role="tab" id="tab-btn-notifications" data-tab="notifications" data-section="notifications"
            aria-controls="tab-notifications" aria-selected="false" tabindex="-1" hidden>Room Notifications</button>
        </div>
      </header>
      <main class="content">
      <div class="card">
        <h2>Status</h2>
        <table>
          <tr><th>Status</th><td id="st-state">-</td>
              <th>Station</th><td id="st-station">-</td></tr>
          <tr><th>Advertising</th><td id="st-advertising">-</td>
              <th>Profile</th><td id="st-profile">-</td></tr>
          <tr><th>Pending</th><td id="st-pending">-</td>
              <th>Last outcome</th><td id="st-outcome">-</td></tr>
        </table>
        <div class="error" id="error" hidden></div>
      </div>
      <div class="card" role="tabpanel" id="tab-locations"
        aria-labelledby="tab-btn-locations">
        <h2>Device Locations <span class="badge" id="shadow-badge">Shadow mode</span></h2>
        <div id="first-run"></div>
        <details><summary>Classifier vs Bermuda</summary>
          <p>Classifier room is shown beside Bermuda area for comparison
          only. Bermuda stays authoritative; no automations use the
          classifier.</p>
          <p id="verification-help-locations"></p>
        </details>
        <div class="viewtoggle" role="group" aria-label="Locations view">
          <button id="loc-view-list" data-loc-view="list"
            aria-pressed="true">List</button>
          <button id="loc-view-map" data-loc-view="map"
            aria-pressed="false">Map</button>
        </div>
        <div id="locations"><p class="hint">Loading locations.</p></div>
        <div id="map-view" hidden></div>
      </div>
      <div class="card wide" role="tabpanel" id="tab-find-devices"
        aria-labelledby="tab-btn-find-devices" hidden>
        <h2>Find Devices <span class="badge" id="find-shadow">Shadow mode</span></h2>
        <div class="search-row">
          <label for="find-search">Search person, device, or room</label>
          <input id="find-search" type="search" autocomplete="off"
            placeholder="Search person, device, or room">
        </div>
        <p class="status-line" id="find-status" role="status"></p>
        <div id="find-results"><p class="hint">Loading devices.</p></div>
        <details><summary>Room labels</summary>
          <p>Room is the last confirmed room. Classifier and Bermuda
          rooms appear only as a labeled fallback when no room is
          confirmed. Stale means the last reading is over 15 minutes
          old.</p>
        </details>
      </div>
      <div class="card wide" role="tabpanel" id="tab-proxy-health"
        aria-labelledby="tab-btn-proxy-health" hidden>
        <h2>Proxy Health</h2>
        <p class="status-line" id="proxy-health-status" role="status"></p>
        <div id="proxy-health-body"><p class="hint">Loading proxy health.</p></div>
        <details><summary>Online basis</summary>
          <p>Online means a tracked-device heartbeat or fresh Bermuda
          distance entity was seen recently. Bermuda active/total is
          the scanner authority. A healthy proxy may not detect a
          given device; per-device detection is on each device.</p>
        </details>
      </div>
      <div class="card" role="tabpanel" id="tab-calibration"
        aria-labelledby="tab-btn-calibration" hidden>
        <h2>Room calibration (shadow mode)</h2>
        <details><summary>Capture protocol</summary>
          <p>Calibrate 3 spots per room, 60 seconds each: room center,
          far corner, and the spot actually occupied (couch arm, desk
          chair, counter). Repeat the couch spot last. Wait 10 seconds
          after arriving before starting. Bermuda stays authoritative.</p>
        </details>
        <div id="cal-summary"></div>
        <label for="cal-device">Device</label>
        <select id="cal-device"></select>
        <label for="cal-room">Room (ground truth)</label>
        <input id="cal-room" type="text" maxlength="80" autocomplete="off"
          list="cal-room-options" placeholder="Pick a Home Assistant area or type">
        <datalist id="cal-room-options"></datalist>
        <label for="cal-spot">Spot</label>
        <input id="cal-spot" type="text" maxlength="80" autocomplete="off"
          placeholder="e.g. couch arm, counter, desk chair">
        <label for="cal-duration">Dwell</label>
        <select id="cal-duration">
          <option value="60" selected>60 seconds</option>
          <option value="30">30 seconds</option>
          <option value="120">120 seconds</option>
        </select>
        <div>
          <button class="primary" id="cal-start">Start capture</button>
          <button class="secondary" id="cal-cancel">Cancel capture</button>
          <button class="secondary" id="cal-export">Export calibration</button>
          <button class="secondary" id="cal-import-btn">Import calibration</button>
          <input id="cal-import" type="file" accept="application/json" hidden>
        </div>
        <p class="hint" id="cal-status">No capture running.</p>
        <h3>Sessions</h3>
        <div id="cal-sessions"></div>
        <h3>Windows per room</h3>
        <div id="cal-counts"></div>
        <h3>Walk-test checklist</h3>
        <div id="walk-checklist"></div>
        <h3>Proxy health</h3>
        <p class="hint">Proxy online, heartbeat, scanner registration,
        and debounce counts are in Devices &gt; Proxy Health.</p>
      </div>
      <div class="card wide" role="tabpanel" id="tab-guided"
        aria-labelledby="tab-btn-guided" hidden>
        <h2>Guided Calibration <span class="badge">Shadow mode</span></h2>
        <div class="viewtoggle" role="group" aria-label="Guided wizard view">
          <button data-guided-view="calibration" aria-pressed="true">Room calibration</button>
          <button data-guided-view="transition" aria-pressed="false">Room transitions</button>
          <button data-guided-view="readiness" aria-pressed="false">Readiness and results</button>
        </div>
        <p class="status-line" id="guided-status" role="status"></p>
        <div id="guided-body"><p class="hint">Loading guided wizard.</p></div>
      </div>
      <div class="card" role="tabpanel" id="tab-setup"
        aria-labelledby="tab-btn-setup" hidden>
        <h2>Setup Wizard <span class="badge" id="setup-dirty" hidden>Unsaved changes</span></h2>
        <div class="steps" id="setup-steps">
          <span data-setup-step="1">1 Locating areas</span>
          <span data-setup-step="2">2 Room connections</span>
          <span data-setup-step="3">3 Proxy locations</span>
          <span data-setup-step="4">4 Review and save</span>
        </div>
        <div id="setup-body"><p class="hint">Loading locating config.</p></div>
      </div>
      <div class="card wide" role="tabpanel" id="tab-notifications"
        aria-labelledby="tab-btn-notifications" hidden>
        <h2>Notifications <span class="badge" id="notif-default">Default off</span></h2>
        <p class="status-line" id="notif-banner">Notifications are off until a rule is enabled.</p>
        <p class="status-line" id="notif-status" role="status"></p>
        <h3>Rules</h3>
        <div id="notif-rules"><p class="hint">Loading rules.</p></div>
        <h3>Add rule</h3>
        <div class="rowflex">
          <div><label for="notif-name">Name</label>
            <input id="notif-name" type="text" maxlength="120"
              autocomplete="off" placeholder="e.g. Kitchen arrival"></div>
          <div><label for="notif-person">Person</label>
            <input id="notif-person" type="text" maxlength="120"
              autocomplete="off" list="notif-person-options"
              placeholder="Any person">
            <datalist id="notif-person-options"></datalist></div>
          <div><label for="notif-device">Device</label>
            <input id="notif-device" type="text" maxlength="120"
              autocomplete="off" list="notif-device-options"
              placeholder="Any device">
            <datalist id="notif-device-options"></datalist></div>
          <div><label for="notif-room">Room</label>
            <input id="notif-room" type="text" maxlength="120"
              autocomplete="off" list="notif-room-options"
              placeholder="e.g. Kitchen">
            <datalist id="notif-room-options"></datalist></div>
        </div>
        <div class="rowflex">
          <div><label for="notif-trigger">Trigger</label>
            <select id="notif-trigger">
              <option value="enter" selected>Enter room</option>
              <option value="exit">Exit room</option>
              <option value="dwell">Dwell in room</option>
            </select></div>
          <div><label for="notif-dwell">Dwell minutes</label>
            <input id="notif-dwell" type="number" min="1" max="1440"
              step="1" value="30"></div>
          <div><label for="notif-quiet-start">Quiet start</label>
            <input id="notif-quiet-start" type="time"></div>
          <div><label for="notif-quiet-end">Quiet end</label>
            <input id="notif-quiet-end" type="time"></div>
          <div><label for="notif-target">Notify target</label>
            <select id="notif-target">
              <option value="" selected>No target (rule stays unarmed)</option>
            </select></div>
          <div><label for="notif-cooldown">Cooldown minutes</label>
            <input id="notif-cooldown" type="number" min="0" max="1440"
              step="1" value="60"></div>
        </div>
        <p class="hint">Person and device may be left blank to match
          any. Dwell minutes apply to the dwell trigger. Quiet hours
          need both a start and an end. New rules are created off;
          enable a rule in the list to arm it. A rule with no notify
          target never sends.</p>
        <div class="error" id="notif-form-error" hidden></div>
        <div>
          <button class="primary" id="notif-add">Add rule</button>
          <button class="secondary" id="notif-save">Save rules</button>
        </div>
      </div>
      <div class="card" role="tabpanel" id="tab-wizard"
        aria-labelledby="tab-btn-wizard" hidden>
        <h2>New Enrollment</h2>
        <div class="steps" id="steps">
          <span data-step="1">1 Select</span>
          <span data-step="2">2 Confirm authorization</span>
          <span data-step="3">3 Start and pair</span>
          <span data-step="4">4 Verify connection</span>
        </div>
        <div id="page-1">
          <label for="person">Person</label>
          <input id="person" type="text" maxlength="80" autocomplete="off"
            list="person-options" placeholder="Search people or type a name">
          <datalist id="person-options"></datalist>
          <label for="device-kind">Device kind</label>
          <select id="device-kind">
            <option value="">Choose device kind</option>
            <option value="android-phone">Android phone</option>
            <option value="iphone">iPhone / iPad</option>
            <option value="wearos-watch">Galaxy / Wear OS watch</option>
            <option value="apple-watch">Apple Watch</option>
            <option value="other">Other BLE device</option>
          </select>
          <div id="setup-checklist"></div>
          <label for="device">Device</label>
          <input id="device" type="text" maxlength="80" autocomplete="off"
            list="device-options" placeholder="Search phones/watches or type a label">
          <datalist id="device-options"></datalist>
          <p class="hint">Pick from the search list or type manually (Other).
            Labels are consent-record text only; a device that does not exist
            in Home Assistant yet can still be enrolled.</p>
          <label for="profile">Profile</label>
          <select id="profile">
            <option value="Keyboard">Keyboard - Android phones</option>
            <option value="Heart Sensor">Heart Sensor - Apple devices, Apple Watch, Android watches</option>
          </select>
          <p class="hint" id="profile-hint"></p>
          <button class="primary" id="next-1">Next</button>
        </div>
        <div id="page-2" hidden>
          <table>
            <tr><th>Person</th><td id="sum-person">-</td></tr>
            <tr><th>Device kind</th><td id="sum-kind">-</td></tr>
            <tr><th>Device</th><td id="sum-device">-</td></tr>
            <tr><th>Profile</th><td id="sum-profile">-</td></tr>
            <tr><th>Pairs as</th><td id="sum-advertised">-</td></tr>
          </table>
          <label>Owner consent (required)</label>
          <div class="consent">
            <input id="consent" type="checkbox">
            <label for="consent" id="consent-label" style="margin:0">The device owner agreed to this enrollment.</label>
          </div>
          <p class="hint" id="consent-scope"></p>
          <div class="consent">
            <input id="setup-skip" type="checkbox">
            <label for="setup-skip" style="margin:0">Skip setup checklist (pairing may fail if the device is not ready)</label>
          </div>
          <p class="hint">Start stays disabled until consent is checked. It also needs the setup checklist done or explicitly skipped.</p>
          <button class="secondary" id="back-2">Back</button>
          <button class="primary" id="start">Start ceremony</button>
        </div>
        <div id="page-3" hidden>
          <p class="big" id="wait-title">Preparing station</p>
          <p id="wait-detail" class="hint"></p>
          <table>
            <tr><th>Pair with</th><td id="wait-advertised">-</td></tr>
            <tr><th>For</th><td id="wait-pending">-</td></tr>
            <tr><th>Advertising timeout</th><td id="st-timeout">-</td></tr>
          </table>
          <p class="hint" id="wait-instructions"></p>
          <button class="secondary" id="stop">Stop ceremony</button>
        </div>
        <div id="page-4" hidden>
          <p class="big" id="verify-title">Result</p>
          <p id="verify-detail" class="hint"></p>
          <table>
            <tr><th>Outcome</th><td id="verify-outcome">-</td></tr>
            <tr><th>Verification</th><td id="verify-verification">-</td></tr>
            <tr><th>Private BLE entry</th><td id="verify-private">-</td></tr>
            <tr><th>Tracker</th><td id="verify-tracker">-</td></tr>
            <tr><th>Bermuda sensors</th><td id="verify-bermuda">-</td></tr>
          </table>
          <p class="hint" id="verify-guidance"></p>
          <p class="hint" id="verification-help"></p>
          <button class="secondary" id="retry-validation" hidden>Retry validation (no recapture)</button>
          <button class="secondary" id="retry">Capture again</button>
          <button class="primary" id="done">Done</button>
        </div>
      </div>
      <div class="card" role="tabpanel" id="tab-enrollments"
        aria-labelledby="tab-btn-enrollments" hidden>
        <h2>Enrollments / History</h2>
        <div id="enrollments"><p class="hint">No enrollments recorded yet.</p></div>
      </div>
      </main>`;
    const tabButtons = [...root.querySelectorAll(".tabs button")];
    const sectionButtons = [...root.querySelectorAll(".sections button")];
    const selectTab = (tab, focus) => {
      if (
        this._tab === "setup" && tab !== "setup" && this._setup.dirty &&
        !window.confirm("Unsaved setup changes. Leave Setup Wizard?")
      ) {
        return;
      }
      this._tab = tab;
      this._section = this._sectionForTab(tab);
      this._sectionTab[this._section] = tab;
      try {
        history.replaceState(null, "",
          `#${this._section}/${tab}`);
      } catch (err) { /* hash is a convenience only */ }
      if (tab === "setup" && !this._setup.loaded && !this._setup.loading) {
        this._loadLocatingConfig();
      }
      if (tab === "find-devices") this._loadFindDevices();
      if (tab === "proxy-health") this._loadProxyHealth();
      if (tab === "notifications") this._loadNotifications();
      if (tab === "guided") this._loadGuided();
      this._update();
      if (focus) {
        const btn = root.getElementById(`tab-btn-${tab}`);
        if (btn) btn.focus();
      }
    };
    const arrowNav = (buttons, index, event, pick) => {
      const visible = buttons.filter((b) => !b.hidden);
      const at = visible.indexOf(buttons[index]);
      let next = null;
      if (event.key === "ArrowRight")
        next = visible[(at + 1) % visible.length];
      else if (event.key === "ArrowLeft")
        next = visible[(at - 1 + visible.length) % visible.length];
      else if (event.key === "Home") next = visible[0];
      else if (event.key === "End") next = visible[visible.length - 1];
      if (next) {
        event.preventDefault();
        pick(next);
      }
    };
    sectionButtons.forEach((btn, index) => {
      const pick = (b) =>
        selectTab(this._sectionTab[b.dataset.section], true);
      btn.addEventListener("click", () =>
        selectTab(this._sectionTab[btn.dataset.section], false));
      btn.addEventListener("keydown", (event) =>
        arrowNav(sectionButtons, index, event, (b) => {
          selectTab(this._sectionTab[b.dataset.section], false);
          b.focus();
        }));
    });
    tabButtons.forEach((btn, index) => {
      btn.addEventListener("click", () => selectTab(btn.dataset.tab, false));
      btn.addEventListener("keydown", (event) =>
        arrowNav(tabButtons, index, event,
          (b) => selectTab(b.dataset.tab, true)));
    });
    // Deep link: #section/view or legacy #view.
    try {
      const parts = (window.location.hash || "").replace(/^#/, "")
        .split("/").filter(Boolean);
      const known = this._sections().flatMap((s) => s.tabs);
      const target = parts.find((part) => known.includes(part));
      if (target && target !== this._tab) selectTab(target, false);
    } catch (err) { /* landing view stands */ }
    const onFormInput = () => {
      const device = root.getElementById("device").value;
      if (!this._kindTouched && device) {
        const inferred = this._deviceKind(device);
        root.getElementById("device-kind").value =
          inferred === "android-watch" ? "wearos-watch"
          : inferred === "apple" ? "iphone" : inferred;
      }
      if (!this._profileTouched) {
        const kind = root.getElementById("device-kind").value;
        root.getElementById("profile").value = kind
          ? this._profileForKind(kind) : this._suggestProfile(device);
      }
      this._update();
    };
    root.getElementById("person").addEventListener("input", onFormInput);
    root.getElementById("device").addEventListener("input", onFormInput);
    root.getElementById("profile").addEventListener("change", () => {
      this._profileTouched = true;
      this._update();
    });
    root.getElementById("consent").addEventListener("change", () => this._update());
    root.getElementById("setup-skip").addEventListener("change", () => this._update());
    root.getElementById("device-kind").addEventListener("change", () => {
      this._kindTouched = true;
      const kind = root.getElementById("device-kind").value;
      if (kind && !this._profileTouched) {
        root.getElementById("profile").value = this._profileForKind(kind);
      }
      this._update();
    });
    root.getElementById("next-1").addEventListener("click", () => {
      this._step = 2;
      this._update();
    });
    root.getElementById("back-2").addEventListener("click", () => {
      this._step = 1;
      this._update();
    });
    root.getElementById("start").addEventListener("click", () => this._start());
    root.getElementById("stop").addEventListener("click", () => this._stop());
    root.getElementById("retry-validation").addEventListener("click", () =>
      this._retryValidation());
    root.getElementById("retry").addEventListener("click", () => {
      this._step = 1;
      root.getElementById("consent").checked = false;
      this._update();
    });
    root.getElementById("cal-start").addEventListener("click", () =>
      this._calibrationStart()
    );
    root.getElementById("cal-cancel").addEventListener("click", () =>
      this._calibrationCall({ type: "irk_enrollment/calibration_cancel" })
    );
    root.getElementById("cal-export").addEventListener("click", () =>
      this._calibrationExport()
    );
    root.getElementById("cal-import-btn").addEventListener("click", () =>
      root.getElementById("cal-import").click()
    );
    root.getElementById("cal-import").addEventListener("change", (event) =>
      this._calibrationImport(event.target.files[0])
    );
    root.getElementById("cal-sessions").addEventListener("click", (event) => {
      const id = event.target.dataset && event.target.dataset.deleteSession;
      if (id) {
        this._calibrationCall({
          type: "irk_enrollment/calibration_delete",
          session_id: id,
        });
      }
    });
    root.getElementById("setup-body").addEventListener("click", (event) =>
      this._setupClick(event)
    );
    root.getElementById("setup-body").addEventListener("change", (event) =>
      this._setupChange(event)
    );
    root.getElementById("setup-body").addEventListener("input", (event) =>
      this._setupInput(event)
    );
    root.getElementById("first-run").addEventListener("click", (event) => {
      const tab = event.target.dataset && event.target.dataset.gotoTab;
      if (tab) selectTab(tab, false);
    });
    root.getElementById("tab-guided").addEventListener("click", (event) => {
      const viewBtn = event.target.closest
        ? event.target.closest("[data-guided-view]") : null;
      if (viewBtn) {
        this._guided.view = viewBtn.dataset.guidedView;
        this._updateGuided(true);
        return;
      }
      const goto = event.target.closest
        ? event.target.closest("[data-guided-goto-setup]") : null;
      if (goto) { selectTab("setup", false); return; }
      const actionBtn = event.target.closest
        ? event.target.closest("[data-guided-action]") : null;
      if (actionBtn) this._guidedAction(actionBtn.dataset.guidedAction);
      const startBtn = event.target.closest
        ? event.target.closest("[data-guided-start]") : null;
      if (startBtn) this._guidedStart(startBtn.dataset.guidedStart);
      const exportBtn = event.target.closest
        ? event.target.closest("[data-guided-export]") : null;
      if (exportBtn) this._guidedExport(exportBtn.dataset.guidedExport);
      if (event.target.id === "guided-threshold-save") {
        this._guidedSaveThresholds();
      }
    });
    root.getElementById("tab-guided").addEventListener("change", (event) => {
      this._guidedFormChange(event);
    });
    root.getElementById("tab-guided").addEventListener("input", (event) => {
      this._guidedFormChange(event);
    });
    root.getElementById("tab-guided").addEventListener("focusout", (event) => {
      if (this._guided.pendingRender &&
          !event.currentTarget.contains(event.relatedTarget)) {
        this._updateGuided(true);
      }
    });
    root.querySelectorAll("[data-loc-view]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._locView = btn.dataset.locView;
        if (this._locView === "map") this._loadMap(false);
        this._update();
      });
    });
    root.getElementById("map-view").addEventListener("click", (event) => {
      const action = event.target.dataset && event.target.dataset.mapAction;
      if (action === "refresh") this._loadMap(true);
    });
    root.getElementById("map-view").addEventListener("change", (event) => {
      if (event.target.id === "map-floor") {
        this._map.floorId = event.target.value;
        // Blur so the redraw is not skipped as "selector in use";
        // _update restores focus to the new selector afterwards.
        event.target.blur();
        this._update();
      }
    });
    // Find Devices: search input lives in the shell and is never
    // replaced; typing re-renders only the results container.
    root.getElementById("find-search").addEventListener("input", (event) => {
      this._find.query = event.target.value;
      this._find.message = null;
      this._updateFindDevices(true);
    });
    root.getElementById("locations").addEventListener("click", (event) => {
      const detailTab = event.target.closest
        ? event.target.closest("[data-device-detail-tab]") : null;
      if (detailTab) {
        this._setDeviceDetailTab(detailTab.dataset.deviceDetailTab,
          root.getElementById("locations"), () => this._update());
        return;
      }
      const toggle = event.target.closest
        ? event.target.closest("[data-loc-toggle]") : null;
      if (!toggle) return;
      const key = toggle.dataset.locToggle;
      this._locExpanded[key] = !this._locExpanded[key];
      this._update();
      const again = root.querySelector(
        `[data-loc-toggle="${CSS.escape(key)}"]`);
      if (again) again.focus();
    });
    root.getElementById("locations").addEventListener("keydown", (event) => {
      this._deviceDetailTabKeydown(event,
        root.getElementById("locations"), () => this._update());
    });
    root.getElementById("find-results").addEventListener("click", (event) => {
      const detailTab = event.target.closest
        ? event.target.closest("[data-device-detail-tab]") : null;
      if (detailTab) {
        this._find.signature = "";
        this._setDeviceDetailTab(detailTab.dataset.deviceDetailTab,
          root.getElementById("find-results"),
          () => this._updateFindDevices(true));
        return;
      }
      const toggle = event.target.closest
        ? event.target.closest("[data-find-toggle]") : null;
      if (toggle) {
        const key = toggle.dataset.findToggle;
        this._find.expanded[key] = !this._find.expanded[key];
        this._find.signature = "";
        this._updateFindDevices(true);
        const again = root.querySelector(
          `[data-find-toggle="${CSS.escape(key)}"]`);
        if (again) again.focus();
        return;
      }
      const btn = event.target.closest
        ? event.target.closest("[data-find-ring]") : null;
      if (!btn) return;
      const device = this._find.devices[Number(btn.dataset.findRing)];
      const who = device
        ? [device.person_label, device.device_label]
            .filter(Boolean).join(" / ") || "This device"
        : "This device";
      this._find.message =
        `${who} is marked ring-supported, but no ring command is ` +
        "available in this panel yet.";
      this._updateFindDevices(false);
    });
    root.getElementById("find-results").addEventListener("keydown", (event) => {
      this._find.signature = "";
      this._deviceDetailTabKeydown(event,
        root.getElementById("find-results"),
        () => this._updateFindDevices(true));
    });
    root.getElementById("find-results").addEventListener("focusout", (event) => {
      if (this._find.pendingRender &&
          !event.currentTarget.contains(event.relatedTarget)) {
        this._updateFindDevices(true);
      }
    });
    // Notifications: rule list events are delegated; the add-rule
    // form inputs are shell nodes and are never re-rendered.
    root.getElementById("notif-rules").addEventListener("change", (event) => {
      if (event.target.dataset &&
          event.target.dataset.ruleToggle != null) {
        this._toggleRule(event.target);
      }
    });
    root.getElementById("notif-rules").addEventListener("click", (event) => {
      const btn = event.target.closest
        ? event.target.closest("[data-rule-delete]") : null;
      if (btn) this._deleteRule(btn);
    });
    root.getElementById("tab-notifications")
      .addEventListener("focusout", (event) => {
        if (this._notifications.pendingRender &&
            !event.currentTarget.contains(event.relatedTarget)) {
          this._updateNotifications(true);
        }
      });
    root.getElementById("notif-add").addEventListener("click", () =>
      this._addRule()
    );
    root.getElementById("notif-save").addEventListener("click", () =>
      this._saveNotifications("Notification rules saved.")
    );
    root.getElementById("notif-trigger").addEventListener("change", () =>
      this._updateNotifications(false)
    );
    for (const id of ["notif-name", "notif-person", "notif-device",
                      "notif-room", "notif-trigger", "notif-dwell",
                      "notif-quiet-start", "notif-quiet-end",
                      "notif-target", "notif-cooldown"]) {
      root.getElementById(id).addEventListener("input", (event) =>
        this._clearRuleFormError(event)
      );
      root.getElementById(id).addEventListener("change", (event) =>
        this._clearRuleFormError(event)
      );
    }
    root.getElementById("done").addEventListener("click", () => {
      this._step = 1;
      this._tab = "locations";
      root.getElementById("consent").checked = false;
      this._update();
    });
    this._update();
  }

  // ---- shared display helpers -------------------------------------
  _pct(value) {
    const n = Number(value);
    if (!Number.isFinite(n)) return null;
    const frac = n > 1 ? n / 100 : n;
    return Math.round(Math.min(1, Math.max(0, frac)) * 1000) / 10;
  }

  _bar(pct, label) {
    if (pct == null) return "-";
    return `<div class="bar" role="img" aria-label="${this._esc(label)} ${pct}%">` +
      `<div data-confidence-pct="${pct}" style="width:${pct}%"></div></div>`;
  }

  _shadowOf(loc) {
    const shadow = (loc && loc.shadow) || {};
    return { ...loc, ...shadow };
  }

  _detectionRows(source) {
    if (!Array.isArray(source)) return [];
    const mapped = source.map((r) => ({
      name: r.proxy || r.proxy_name || r.name || "Proxy",
      detection: r.detection || r.visibility ||
        (r.debounced_ft != null ? "heard" : "no_recent_sighting"),
      distance: r.debounced_ft != null ? r.debounced_ft : r.distance_ft,
      raw: r.raw_ft,
      rssi: r.rssi != null ? r.rssi : r.rssi_dbm,
      age: r.last_detected_age_s,
    }));
    const rank = (r) => r.detection === "heard" ? 3
      : r.detection === "not_heard" ? 2 : 1;
    const byName = new Map();
    for (const r of mapped) {
      const cur = byName.get(r.name);
      if (!cur || rank(r) > rank(cur)) byName.set(r.name, r);
    }
    return [...byName.values()].sort((a, b) => a.name.localeCompare(b.name));
  }

  _detectionTable(source) {
    // Useful rows only: proxies that heard this device, nearest
    // first, with distance and last-detected age. Proxies with no
    // sighting collapse into one quiet line instead of a table of
    // empty rows. Proxy connection/health lives in Proxy Health.
    const rows = this._detectionRows(source);
    if (!rows.length) return '<p class="hint">No proxy detection data.</p>';
    const age = (v) => v == null ? "-"
      : v < 60 ? `${Math.round(v)}s ago`
      : v < 3600 ? `${Math.floor(v / 60)}m ago`
      : `${Math.floor(v / 3600)}h ago`;
    const heard = rows.filter((r) => r.detection === "heard")
      .sort((a, b) => (a.distance == null ? Infinity : a.distance) -
        (b.distance == null ? Infinity : b.distance));
    const quiet = rows.filter((r) => r.detection !== "heard");
    const quietHtml = quiet.length
      ? `<details><summary class="hint">Not heard by ${quiet.length} ` +
        `prox${quiet.length === 1 ? "y" : "ies"}</summary>` +
        `<p class="hint">${quiet.map((r) =>
          `${this._esc(r.name)} (${r.detection === "not_heard"
            ? "not heard" : "no recent sighting"}` +
          `${r.age == null ? "" : `, last ${age(r.age)}`})`
        ).join(", ")}</p></details>`
      : "";
    if (!heard.length) {
      return '<p class="hint">Not heard by any proxy recently.</p>' +
        quietHtml;
    }
    const hasRssi = heard.some((r) => r.rssi != null);
    return `<div class="table-wrap"><table aria-label="Device detection by proxy">` +
      `<thead><tr><th scope="col">Proxy</th>` +
      `<th scope="col">Distance</th>` +
      (hasRssi ? `<th scope="col">RSSI</th>` : "") +
      `<th scope="col">Raw</th><th scope="col">Last detected</th></tr></thead><tbody>` +
      heard.map((r) => `<tr><td><span class="dot online"></span>` +
        `${this._esc(r.name)}</td>` +
        `<td>${r.distance == null ? "-" : `${Number(r.distance).toFixed(1)} ft`}</td>` +
        (hasRssi
          ? `<td>${r.rssi == null ? "-" : `${Math.round(r.rssi)} dBm`}</td>`
          : "") +
        `<td>${r.raw == null ? "-" : `${Number(r.raw).toFixed(1)} ft`}</td>` +
        `<td>${age(r.age)}</td></tr>`).join("") +
      `</tbody></table></div>` + quietHtml;
  }

  async _loadProxyHealth() {
    const ph = this._proxyHealth;
    if (!this._hass || ph.loading) return;
    ph.loading = true;
    try {
      ph.payload = await this._hass.callWS({
        type: "irk_enrollment/proxy_health",
      });
      ph.error = null;
    } catch (err) {
      ph.error = (err && err.message) || "Proxy health unavailable";
    }
    ph.loaded = true;
    ph.loading = false;
    this._updateProxyHealth();
  }

  _proxyHealthHtml() {
    const ph = this._proxyHealth;
    if (!ph.loaded) return '<p class="hint">Loading proxy health.</p>';
    if (ph.error && !ph.payload) {
      return `<p class="hint">Proxy health unavailable: ${this._esc(ph.error)}</p>`;
    }
    const payload = ph.payload || {};
    const proxies = Array.isArray(payload.proxies) ? payload.proxies : [];
    const bermuda = payload.bermuda || {};
    const onlineCount = proxies.filter((r) => r.connected || r.online).length;
    const tile = (num, lbl) =>
      `<div class="tile"><div class="num">${num == null ? "-" : num}</div>` +
      `<div class="lbl">${lbl}</div></div>`;
    const tiles = `<div class="grid">` +
      tile(bermuda.active_proxies, "Bermuda active proxies") +
      tile(bermuda.total_proxies, "Bermuda total proxies") +
      tile(bermuda.visible_devices, "Bermuda visible devices") +
      tile(bermuda.total_devices, "Bermuda total devices") +
      tile(`${onlineCount}/${proxies.length}`, "Connected proxies") +
      `</div>`;
    if (!proxies.length) return tiles + '<p class="hint">No proxies registered.</p>';
    const location = (loc) => {
      if (!loc || typeof loc !== "object") return "-";
      const rooms = loc.room_ids || loc.rooms || [];
      return rooms.length ? rooms.join(", ") : loc.mode || "-";
    };
    const age = (v) => v == null ? "-"
      : v < 60 ? `${Math.round(v)}s ago`
      : v < 3600 ? `${Math.floor(v / 60)}m ago`
      : `${Math.floor(v / 3600)}h ago`;
    const rows = proxies.map((r) => {
      const connected = r.connected === true ? "Connected"
        : r.connected === false ? "Not connected" : "Unknown";
      const cls = r.connected ? "online" : r.connected === false ? "offline" : "";
      return `<tr><td><span class="dot ${cls}"></span>${this._esc(r.proxy || "-")}</td>` +
        `<td>${connected}</td>` +
        `<td>${age(r.last_ble_advertisement_age_s)}</td>` +
        `<td>${age(r.last_tracked_device_age_s)}</td>` +
        `<td>${r.ble_devices_heard != null ? r.ble_devices_heard : r.devices_heard != null ? r.devices_heard : "-"}</td>` +
        `<td>${r.tracked_devices_heard != null ? r.tracked_devices_heard : "-"}</td>` +
        `<td>${r.accepted == null ? "-" : r.accepted} / ${r.rejected == null ? "-" : r.rejected} / ${r.censored_far == null ? "-" : r.censored_far}</td>` +
        `<td>${this._esc(location(r.location))}</td></tr>`;
    }).join("");
    return tiles +
      `<div class="table-wrap"><table aria-label="Proxy health">` +
      `<thead><tr><th scope="col">Proxy</th><th scope="col">Connected</th>` +
      `<th scope="col">Last BLE advertisement</th>` +
      `<th scope="col">Last tracked device</th>` +
      `<th scope="col">Devices heard (5m)</th>` +
      `<th scope="col">Tracked devices</th>` +
      `<th scope="col">Accepted / rejected / censored</th>` +
      `<th scope="col">Location</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  _updateProxyHealth() {
    if (!this._shellRendered) return;
    const root = this.shadowRoot;
    const ph = this._proxyHealth;
    const statusEl = root.getElementById("proxy-health-status");
    if (statusEl) {
      const text = !ph.loaded ? "Loading proxy health."
        : ph.error ? `Update failed: ${ph.error}. Showing last loaded data.`
        : `${((ph.payload || {}).proxies || []).length} proxy record(s).`;
      if (statusEl.textContent !== text) statusEl.textContent = text;
      statusEl.classList.toggle("is-error", Boolean(ph.error));
    }
    const body = root.getElementById("proxy-health-body");
    if (!body) return;
    const signature = JSON.stringify([ph.payload, ph.error, ph.loaded]);
    if (signature === ph.signature) return;
    ph.signature = signature;
    body.innerHTML = this._proxyHealthHtml();
  }

  _areaName(areaId) {
    const area = this._setup.areas.find((a) => a.area_id === areaId);
    return area ? area.name : areaId;
  }

  _firstRunHtml() {
    const cal = this._calibration || {};
    const windows = (cal.devices || []).reduce(
      (sum, d) => sum + Object.values(d.calibration_counts || {})
        .reduce((a, b) => a + (Number(b) || 0), 0), 0);
    const hasConfig = this._setup.selected.length > 0;
    const hasCalibration = (cal.sessions || []).length > 0 || windows > 0;
    if (!this._setup.loaded || hasConfig || hasCalibration) return "";
    const item = (done, label, tab, button) =>
      `<li>${done ? "[x]" : "[ ]"} ${this._esc(label)} ` +
      (tab ? `<button class="secondary" data-goto-tab="${tab}">${button}</button>` : "") +
      `</li>`;
    return `<h3>First-run checklist</h3><ul class="checklist">` +
      item(this._locations.length > 0, "Enroll a device", "wizard", "New Enrollment") +
      item(false, "Select locating areas", "setup", "Setup Wizard") +
      item(false, "Confirm room connections", "setup", "Setup Wizard") +
      item(false, "Set proxy locations", "setup", "Setup Wizard") +
      item(false, "Calibrate 3 spots per room", "calibration", "Calibration") +
      `</ul>`;
  }

  // ---- shared device row + detail ---------------------------------
  // Locations and Find Devices render the identical collapsed row
  // (name / signal / location) and the identical expanded detail
  // card from the same fields; only grouping/search differ.
  _deviceKey(device, index) {
    return `${device.person_label || ""}|${device.device_label || index}`;
  }

  _deviceRoom(device) {
    if (device.confirmed_room) {
      return { room: device.confirmed_room, source: "confirmed" };
    }
    if (device.classifier_room) {
      return { room: device.classifier_room, source: "classifier, unconfirmed" };
    }
    const bermuda = device.bermuda_area || device.area;
    if (bermuda) return { room: bermuda, source: "Bermuda" };
    return { room: "Unknown", source: "no room reported" };
  }

  _deviceAgeText(value) {
    if (value == null || value === "") return "-";
    const v = Number(value);
    if (!Number.isFinite(v)) return "-";
    return v < 60 ? `${Math.round(v)}s ago`
      : v < 3600 ? `${Math.floor(v / 60)}m ago`
      : `${Math.floor(v / 3600)}h ago`;
  }

  _signalRows(loc) {
    const rows = this._detectionRows(loc.device_detection);
    const heard = rows.filter((r) => r.detection === "heard");
    const hasRssi = heard.some((r) => r.rssi != null &&
      Number.isFinite(Number(r.rssi)));
    heard.sort((a, b) => hasRssi
      ? (Number(b.rssi) || -999) - (Number(a.rssi) || -999)
      : (a.distance == null ? Infinity : a.distance) -
        (b.distance == null ? Infinity : b.distance));
    return { rows, heard, quiet: rows.filter((r) => r.detection !== "heard"),
      hasRssi };
  }

  _signalChartHtml(loc, signal) {
    const { heard, quiet, hasRssi } = signal;
    if (!heard.length) {
      return '<p class="hint">Not heard by any proxy recently.</p>' +
        (quiet.length ? `<p class="hint">Not heard by ${quiet.length} ` +
          `prox${quiet.length === 1 ? "y" : "ies"}: ` +
          `${quiet.map((r) => this._esc(r.name)).join(", ")}</p>` : "");
    }
    // RSSI scale is fixed -100..-50 dBm; -80 weak threshold at 40%.
    // Without per-proxy RSSI, chart estimated distance on a fixed
    // 1..100 ft log scale. Never derive/fabricate RSSI.
    const width = (r) => {
      if (hasRssi) {
        const rssi = Number(r.rssi);
        return Number.isFinite(rssi)
          ? Math.min(100, Math.max(0, (rssi + 100) / 50 * 100)) : 0;
      }
      const d = Number(r.distance);
      return Number.isFinite(d) && d > 0
        ? Math.min(100, Math.max(0,
            (1 - Math.log10(Math.min(100, Math.max(1, d))) / 2) * 100))
        : 0;
    };
    const rows = heard.map((r) => {
      const pct = Math.round(width(r) * 10) / 10;
      const weak = hasRssi ? Number(r.rssi) < -80 : Number(r.distance) > 30;
      const value = hasRssi
        ? `${r.rssi == null ? "-" : `${Math.round(r.rssi)} dBm`}` +
          `<span class="sub">${r.distance == null ? "distance unknown" : `${Number(r.distance).toFixed(1)} ft`} · ${this._deviceAgeText(r.age)}</span>`
        : `${r.distance == null ? "-" : `${Number(r.distance).toFixed(1)} ft`}` +
          `<span class="sub">raw ${r.raw == null ? "-" : `${Number(r.raw).toFixed(1)} ft`} · ${this._deviceAgeText(r.age)}</span>`;
      return `<div class="signal-row"><div class="signal-who">${this._esc(r.name)}` +
        `${r.name === (loc.nearest_proxy || loc.nearest_scanner) ? '<span class="sub">nearest</span>' : ""}</div>` +
        `<div class="signal-track" role="img" aria-label="${this._esc(r.name)} ${hasRssi ? `${Math.round(r.rssi)} dBm` : `${Number(r.distance).toFixed(1)} feet`}">` +
        `<div class="signal-fill${weak ? " weak" : ""}" data-signal-pct="${pct}" style="width:${pct}%"></div>` +
        `${hasRssi ? '<div class="signal-threshold" data-threshold-pct="40" style="left:40%"></div>' : ""}</div>` +
        `<div class="signal-val">${value}</div></div>`;
    }).join("");
    const axis = hasRssi
      ? [["0", "-100"], ["20", "-90"], ["40", "-80 weak"],
         ["60", "-70"], ["80", "-60"], ["100", "-50"]]
      : [["100", "1 ft"], ["76.1", "3 ft"], ["50", "10 ft"],
         ["26.1", "30 ft"], ["0", "100 ft"]];
    return `<h4>${hasRssi ? "Signal by proxy — dBm" : "Distance by proxy — estimated ft, log scale"}</h4>` +
      `<div class="signal-chart">${rows}` +
      `<div class="signal-axis" aria-hidden="true"><div></div><div class="signal-scale">` +
      axis.map(([left, label]) =>
        `<span style="left:${left}%">${label}</span>`).join("") +
      `</div><div></div></div></div>` +
      (quiet.length ? `<details><summary class="hint">Not heard by ${quiet.length} ` +
        `prox${quiet.length === 1 ? "y" : "ies"}</summary><p class="hint">` +
        `${quiet.map((r) => `${this._esc(r.name)} (${r.detection === "not_heard" ? "not heard" : "no recent sighting"}${r.age == null ? "" : `, last ${this._deviceAgeText(r.age)}`})`).join(", ")}</p></details>` : "");
  }

  _roomDiagramHtml(loc, signal, room) {
    const heardByName = new Map(signal.heard.map((r) => [r.name, r]));
    const proxyRooms = new Map();
    for (const proxy of this._setup.proxies || []) {
      const rooms = (proxy.room_ids || []).map((id) => this._areaName(id));
      if (rooms.length) proxyRooms.set(proxy.proxy_name, rooms);
    }
    const rooms = new Map();
    const ensure = (name) => {
      if (!rooms.has(name)) rooms.set(name, []);
      return rooms.get(name);
    };
    if (room !== "Unknown") ensure(room);
    for (const row of signal.rows) {
      const assigned = proxyRooms.get(row.name);
      if (assigned && assigned.length) {
        for (const name of assigned) ensure(name).push(row);
      }
    }
    for (const name of loc.credible_rooms || []) ensure(name);
    const unassigned = signal.rows.filter((r) => !proxyRooms.has(r.name));
    const proxyLine = (r) => `<span class="room-proxy"><span class="dot ${r.detection === "heard" ? "online" : ""}"></span>` +
      `${this._esc(r.name)}<span class="sub">${r.detection === "heard" ? `${r.rssi == null ? "" : `${Math.round(r.rssi)} dBm · `}${r.distance == null ? "distance unknown" : `${Number(r.distance).toFixed(1)} ft`} · ${this._deviceAgeText(r.age)}` : "not heard recently"}</span></span>`;
    const boxes = [...rooms.entries()].map(([name, proxies]) =>
      `<div class="room-box${name === room ? " current" : ""}"><h4>${this._esc(name)}</h4>` +
      `${name === room ? `<span class="room-device">${this._esc(loc.device_label || "Device")}</span>` : ""}` +
      `${proxies.length ? proxies.map(proxyLine).join("") : '<span class="hint">No assigned proxy reported</span>'}</div>`
    ).join("");
    return `<p class="hint">Schematic room grouping — not a floor plan; proxy positions are not to scale.</p>` +
      (boxes ? `<div class="room-diagram">${boxes}</div>`
        : '<p class="hint">Room unknown. No room diagram can be drawn from current data.</p>') +
      (unassigned.length ? `<div class="room-box"><h4>Proxy room unknown</h4>` +
        `${unassigned.map(proxyLine).join("")}</div>` : "");
  }

  _instrumentHtml(loc, signal, detail) {
    const { heard, hasRssi } = signal;
    const strongest = heard[0];
    const gaugePct = strongest
      ? hasRssi
        ? Math.min(100, Math.max(0, (Number(strongest.rssi) + 100) / 50 * 100))
        : Math.min(100, Math.max(0, (1 - Math.log10(Math.min(100,
            Math.max(1, Number(strongest.distance) || 100))) / 2) * 100))
      : 0;
    const arc = 169.6;
    const dash = Math.round(arc * gaugePct / 100 * 10) / 10;
    const gaugeValue = strongest
      ? hasRssi ? `${Math.round(strongest.rssi)}` : `${Number(strongest.distance).toFixed(1)}`
      : "-";
    const gaugeLabel = hasRssi ? "dBm · strongest" : "ft · nearest";
    const second = heard[1];
    const margin = hasRssi && strongest && second
      ? `${Number(strongest.rssi) - Number(second.rssi) >= 0 ? "+" : ""}${Math.round(Number(strongest.rssi) - Number(second.rssi))} dB`
      : "-";
    const ratio = strongest && second && Number(strongest.distance) > 0
      ? `${(Number(second.distance) / Number(strongest.distance)).toFixed(1)}x`
      : "-";
    const readout = (value, label) =>
      `<div class="instrument-readout"><div class="v">${value}</div><div class="l">${label}</div></div>`;
    const ordered = [...signal.heard, ...signal.quiet];
    const rows = ordered.map((r, i) => {
      const rank = r.detection === "heard" ? heard.indexOf(r) + 1 : "-";
      const delta = hasRssi && r.rssi != null && strongest
        ? `${Math.round(Number(r.rssi) - Number(strongest.rssi))}` : "-";
      return `<tr><td>${rank}</td><td>${this._esc(r.name)}</td>` +
        `<td>${r.rssi == null ? "-" : Math.round(r.rssi)}</td><td>${delta}</td>` +
        `<td>${r.distance == null ? "-" : Number(r.distance).toFixed(1)}</td>` +
        `<td>${r.raw == null ? "-" : Number(r.raw).toFixed(1)}</td>` +
        `<td>${this._deviceAgeText(r.age)}</td>` +
        `<td>${r.detection === "heard" ? "heard" : r.detection === "not_heard" ? "not heard" : "no recent sighting"}</td></tr>`;
    }).join("");
    return `<div class="instrument-grid"><div class="instrument-gauge">` +
      `<svg viewBox="0 0 140 82" width="150" role="img" aria-label="${this._esc(gaugeLabel)} ${this._esc(gaugeValue)}">` +
      `<path d="M16 74 A54 54 0 0 1 124 74" fill="none" stroke="var(--secondary-background-color)" stroke-width="11" stroke-linecap="round"/>` +
      `<path d="M16 74 A54 54 0 0 1 124 74" fill="none" stroke="var(--primary-color)" stroke-width="11" stroke-linecap="round" data-gauge-pct="${Math.round(gaugePct * 10) / 10}" stroke-dasharray="${dash} ${arc}"/>` +
      `<text x="8" y="82" font-size="8.5" fill="var(--secondary-text-color)">${hasRssi ? "-100" : "100 ft"}</text>` +
      `<text x="108" y="82" font-size="8.5" fill="var(--secondary-text-color)">${hasRssi ? "-50" : "1 ft"}</text></svg>` +
      `<div class="gv">${gaugeValue}</div><div class="l">${gaugeLabel}</div></div>` +
      `<div class="instrument-readouts">` +
      readout(this._esc(detail.room), "Location") +
      readout(detail.distanceText, "Est. distance") +
      readout(this._esc(detail.seen.text), "Last seen") +
      readout(`${heard.length}/${signal.rows.length}`, "Proxies hearing") +
      readout(detail.pct == null ? "-" : `${detail.pct}%`, "Classifier confidence") +
      readout(margin, "Margin over #2") +
      readout(ratio, "#2 distance / nearest") +
      readout(`${loc.calibration_windows || 0}`, "Calibration windows") +
      `</div></div>` +
      `<div class="table-wrap"><table class="find-table" aria-label="Instrument proxy detail"><thead><tr>` +
      `<th>#</th><th>Proxy</th><th>RSSI</th><th>Delta dB</th><th>Est ft</th><th>Raw ft</th><th>Last detected</th><th>Detection</th>` +
      `</tr></thead><tbody>${rows}</tbody></table></div>` +
      detail.extraHtml;
  }

  _deviceDetailHtml(raw, index = 0) {
    const loc = this._shadowOf(raw);
    const key = this._deviceKey(loc, index);
    const activeTab = ["signal", "diagram", "details"]
      .includes(this._deviceDetailTabs[key])
      ? this._deviceDetailTabs[key] : "signal";
    // missing data must read Unknown, never 0%: guard before _pct.
    const pct = loc.classifier_confidence == null ||
        loc.classifier_confidence === ""
      ? null : this._pct(loc.classifier_confidence);
    const status = loc.status || loc.classifier_status ||
      (loc.classifier_room ? (pct != null && pct >= 50 ? "known" : "between")
        : "unknown");
    const bermuda = loc.bermuda_area || loc.area || "Awaiting Bermuda";
    const { room, source } = this._deviceRoom(loc);
    const agrees = loc.classifier_agrees;
    const credibleNames = (loc.credible_rooms && loc.credible_rooms.length)
      ? loc.credible_rooms
      : (loc.credible_set || []).map((entry) =>
          typeof entry === "string" ? this._areaName(entry)
            : entry.room || entry.area);
    const credible = credibleNames.map((name) => {
      const prob = this._pct((loc.belief_by_room || {})[name] != null
        ? loc.belief_by_room[name]
        : (loc.credible_set_probs || {})[name]);
      return `<span class="chip">${this._esc(name)}${prob == null ? "" : ` ${prob}%`}</span>`;
    }).join("");
    const beliefSource = loc.belief_by_room &&
        Object.keys(loc.belief_by_room).length
      ? loc.belief_by_room : loc.belief;
    const belief = beliefSource && typeof beliefSource === "object"
      ? Object.entries(beliefSource)
          .map(([name, p]) => [name, this._pct(p)])
          .filter(([, p]) => p != null)
          .sort((a, b) => b[1] - a[1]).slice(0, 5)
      : [];
    const seen = this._relativeAge(loc);
    const distance = loc.nearest_proxy_distance_ft == null ||
        loc.nearest_proxy_distance_ft === ""
      ? NaN : Number(loc.nearest_proxy_distance_ft);
    const distanceText = Number.isFinite(distance)
      ? `${distance.toFixed(1)} ft` : "-";
    const nearest = loc.nearest_proxy || loc.nearest_scanner || "None heard";
    const heardCount = Array.isArray(loc.proxies_heard)
      ? loc.proxies_heard.length
      : loc.proxies_heard == null ? null : Number(loc.proxies_heard);
    const updated = loc.last_updated
      ? new Date(loc.last_updated).toLocaleTimeString() : "-";
    const signal = this._signalRows(loc);
    const strongest = signal.heard[0];
    const extraHtml =
      `${credible ? `<div><span class="hint">Credible set</span> ${credible}</div>` : ""}` +
      `${belief.length ? `<table><tr><th>Belief</th><th></th><th>%</th></tr>${belief.map(([name, p]) => `<tr><td>${this._esc(name)}</td><td>${this._bar(p, name)}</td><td>${p}%</td></tr>`).join("")}</table>` : ""}` +
      `<table aria-label="Device detail"><tbody>` +
      `<tr><th scope="row">Status</th><td>${this._esc(status)}${seen.stale ? ' <span class="badge">stale</span>' : ""}</td></tr>` +
      `<tr><th scope="row">Classifier</th><td>${this._esc(loc.classifier_room || "unknown")} · Confidence ${pct == null ? "-" : pct + "%"} ${this._bar(pct, "Confidence")}${loc.classifier_runner_up ? `, next ${this._esc(loc.classifier_runner_up)}` : ""}${loc.classifier_model ? `, ${this._esc(loc.classifier_model)}` : ""}</td></tr>` +
      `<tr><th scope="row">Bermuda area</th><td>${this._esc(bermuda)} · ${agrees === true ? "agrees" : agrees === false ? "differs" : "no comparison"}${loc.floor ? `, ${this._esc(loc.floor)}` : ""}</td></tr>` +
      `<tr><th scope="row">Confirmed room</th><td>${this._esc(loc.confirmed_room || "-")} · tracker ${this._esc(loc.tracker_state || "-")}, updated ${this._esc(updated)}</td></tr>` +
      `<tr><th scope="row">Verification</th><td>${this._esc(this._verificationLabel(loc.verification, loc.verification_evidence))}</td></tr>` +
      `${loc.guidance ? `<tr><th scope="row">Guidance</th><td>${this._esc(loc.guidance)}</td></tr>` : ""}` +
      `</tbody></table>`;
    const detail = { room, pct, seen, distanceText, extraHtml };
    const signalHtml =
      `<div class="signal-kpis">` +
      `<div class="signal-kpi"><div class="v">${this._esc(room)}</div><div class="l">Location · ${this._esc(source)}</div></div>` +
      `<div class="signal-kpi"><div class="v">${distanceText}</div><div class="l">Est. distance</div></div>` +
      `<div class="signal-kpi"><div class="v">${strongest && signal.hasRssi ? `${Math.round(strongest.rssi)} dBm` : this._esc(nearest)}</div><div class="l">${signal.hasRssi ? "Strongest" : "Nearest proxy"}</div></div>` +
      `<div class="signal-kpi"><div class="v">${this._esc(seen.text)}</div><div class="l">Last seen · ${heardCount == null || !Number.isFinite(heardCount) ? signal.heard.length : heardCount} Proxies heard</div></div>` +
      `</div>${this._signalChartHtml(loc, signal)}`;
    const panels = {
      signal: signalHtml,
      diagram: this._roomDiagramHtml(loc, signal, room),
      details: this._instrumentHtml(loc, signal, detail),
    };
    const name = [loc.person_label, loc.device_label]
      .filter(Boolean).join(" / ") || "Device";
    const title = room === "Unknown"
      ? `${this._esc(name)} · <span class="room">Location unknown</span>`
      : `${this._esc(name)} · In the <span class="room">${this._esc(room)}</span>`;
    const tabs = [["signal", "Signal"], ["diagram", "Diagram"],
      ["details", "Details"]].map(([id, label]) =>
      `<button role="tab" data-device-detail-tab="${this._esc(key)}|${id}" ` +
      `aria-selected="${activeTab === id}" tabindex="${activeTab === id ? "0" : "-1"}">${label}</button>`
    ).join("");
    return `<div class="device-detail">
      <div class="device-detail-title">${title}</div>
      <p class="device-detail-sub">${distanceText} from ${this._esc(nearest)} · seen ${this._esc(seen.text)} · Bermuda area ${this._esc(bermuda)}</p>
      <div class="device-detail-tabs" role="tablist" aria-label="${this._esc(name)} detail views">${tabs}</div>
      <div role="tabpanel">${panels[activeTab]}</div>
    </div>`;
  }

  _deviceRowHtml(device, index, expanded, toggleAttr) {
    const { room, source } = this._deviceRoom(device);
    const key = this._deviceKey(device, index);
    const name = [device.person_label, device.device_label]
      .filter(Boolean).join(" / ") || "-";
    const distance = device.nearest_proxy_distance_ft == null ||
        device.nearest_proxy_distance_ft === ""
      ? NaN : Number(device.nearest_proxy_distance_ft);
    const nearest = device.nearest_proxy || device.nearest_scanner;
    const signal = nearest
      ? `${Number.isFinite(distance) ? `${distance.toFixed(1)} ft` : "heard"}` +
        `<span class="sub">${this._esc(nearest)}</span>`
      : "Not heard";
    const summary = `<tr>` +
      `<td><button class="secondary" ${toggleAttr}="${this._esc(key)}" ` +
      `aria-expanded="${expanded}" ` +
      `aria-label="${expanded ? "Collapse" : "Expand"} ${this._esc(name)}">` +
      `${expanded ? "▾" : "▸"}</button> ${this._esc(name)}</td>` +
      `<td>${signal}</td>` +
      `<td>${this._esc(room)}<span class="sub">${this._esc(source)}</span></td></tr>`;
    if (!expanded) return summary;
    return summary +
      `<tr class="find-detail"><td colspan="3">` +
      `${this._deviceDetailHtml(device, index)}</td></tr>`;
  }

  _deviceTableHtml(rowsHtml, label) {
    return `<div class="table-wrap"><table class="find-table" aria-label="${label}">` +
      `<thead><tr><th scope="col">Device</th>` +
      `<th scope="col">Signal</th><th scope="col">Location</th>` +
      `</tr></thead><tbody>${rowsHtml}</tbody></table></div>`;
  }

  _locationsHtml() {
    if (!this._locations.length) {
      return '<p class="hint">No IRK devices yet. Enroll a device in ' +
        "the New Enrollment tab and its room location will appear here.</p>";
    }
    // Locations = rooms that have devices, devices grouped under
    // each room with a count; Unknown last.
    const groups = new Map();
    this._locations.forEach((raw, index) => {
      const device = this._shadowOf(raw);
      const { room } = this._deviceRoom(device);
      if (!groups.has(room)) groups.set(room, []);
      groups.get(room).push({ device, index });
    });
    const rooms = [...groups.keys()].sort((a, b) =>
      a === "Unknown" ? 1 : b === "Unknown" ? -1 : a.localeCompare(b));
    return rooms.map((room) => {
      const items = groups.get(room);
      const rows = items.map(({ device, index }) =>
        this._deviceRowHtml(device, index,
          Boolean(this._locExpanded[this._deviceKey(device, index)]),
          "data-loc-toggle")).join("");
      return `<h3>${this._esc(room)} ` +
        `<span class="badge">${items.length} device${items.length === 1 ? "" : "s"}</span></h3>` +
        this._deviceTableHtml(rows, `Devices in ${room}`);
    }).join("");
  }

  // ---- map view -----------------------------------------------------
  // Geometry comes only from the map_export document. Rooms/proxies
  // flagged placeholder carry invented rectangles/positions (wizard
  // export), so they are never drawn as a floor plan: with no real
  // geometry the view shows room tiles with confidence bars instead.
  async _loadMap(force) {
    const map = this._map;
    if (map.loading || (map.loaded && !force)) return;
    map.loading = true;
    this._update();
    try {
      const result = await this._hass.callWS({
        type: "irk_enrollment/map_export",
      });
      map.doc = (result && result.map) ||
        (result && result.map_json ? JSON.parse(result.map_json) : null);
      map.source = (result && result.source) || null;
      map.error = null;
      const { floors, drawnRooms } = this._mapGeometry(map.doc);
      if (!floors.some((f) => f.id === map.floorId)) {
        const withGeometry = floors.find((f) =>
          drawnRooms.some((r) => r.floor_id === f.id));
        map.floorId = (withGeometry || floors[0] || {}).id || null;
      }
    } catch (err) {
      map.error = (err && err.message) || "Map export failed";
    }
    map.loaded = true;
    map.loading = false;
    this._update();
  }

  _mapGeometry(doc) {
    const rooms = ((doc && doc.rooms) || []).map((room) => {
      const exterior = (room.polygon && room.polygon.exterior) || [];
      const points = exterior
        .filter((p) => Array.isArray(p) &&
          Number.isFinite(Number(p[0])) && Number.isFinite(Number(p[1])))
        .map((p) => [Number(p[0]), Number(p[1])]);
      const distinct = new Set(points.map((p) => p.join(",")));
      return {
        ...room, points,
        drawn: room.placeholder !== true && distinct.size >= 3,
      };
    });
    return {
      rooms,
      floors: (doc && doc.floors) || [],
      drawnRooms: rooms.filter((r) => r.drawn),
    };
  }

  _mapDeviceRows() {
    return this._locations.map((raw) => {
      const loc = this._shadowOf(raw);
      const rawConf = Number(loc.classifier_confidence);
      const confidence = Number.isFinite(rawConf)
        ? Math.min(1, Math.max(0, rawConf > 1 ? rawConf / 100 : rawConf))
        : null;
      return {
        who: [loc.person_label, loc.device_label].filter(Boolean).join(" / "),
        short: loc.device_label || loc.person_label || "Device",
        roomName: loc.confirmed_room || loc.classifier_room || null,
        areaId: loc.confirmed_area_id || loc.best_area_id || null,
        bermuda: loc.area || loc.bermuda_area || null,
        confidence,
        pct: this._pct(loc.classifier_confidence),
        status: loc.status || null,
      };
    });
  }

  _deviceMatchesRoom(device, room) {
    if (device.areaId && room.ha_area_id) {
      return device.areaId === room.ha_area_id;
    }
    return Boolean(device.roomName) &&
      (device.roomName === room.name ||
        device.roomName === room.ha_area_name_hint);
  }

  _centroid(points) {
    let twiceArea = 0, cx = 0, cy = 0;
    for (let i = 0; i < points.length; i++) {
      const [x1, y1] = points[i];
      const [x2, y2] = points[(i + 1) % points.length];
      const cross = x1 * y2 - x2 * y1;
      twiceArea += cross;
      cx += (x1 + x2) * cross;
      cy += (y1 + y2) * cross;
    }
    if (!twiceArea) {
      const n = points.length || 1;
      return [
        points.reduce((sum, p) => sum + p[0], 0) / n,
        points.reduce((sum, p) => sum + p[1], 0) / n,
      ];
    }
    return [cx / (3 * twiceArea), cy / (3 * twiceArea)];
  }

  _mapTilesHtml(rooms) {
    const devices = this._mapDeviceRows();
    const groups = [];
    const used = new Set();
    for (const room of rooms || []) {
      const members = devices.filter((d, i) =>
        !used.has(i) && this._deviceMatchesRoom(d, room));
      members.forEach((d) => used.add(devices.indexOf(d)));
      groups.push({ name: room.name || room.id, members });
    }
    const rest = devices.filter((d, i) => !used.has(i));
    const restByRoom = new Map();
    for (const d of rest) {
      const name = d.roomName || d.bermuda || "Unknown room";
      if (!restByRoom.has(name)) restByRoom.set(name, []);
      restByRoom.get(name).push(d);
    }
    for (const name of [...restByRoom.keys()].sort()) {
      groups.push({ name, members: restByRoom.get(name) });
    }
    if (!groups.length) {
      return '<p class="hint">No rooms or devices yet.</p>';
    }
    return `<div class="grid" data-map-tiles="rooms">${groups.map((g) =>
      `<div class="tile"><div class="lbl">${this._esc(g.name)}</div>` +
      `<div class="num">${g.members.length}</div>` +
      g.members.map((d) =>
        `<div class="lbl">${this._esc(d.who)}` +
        `${d.pct == null ? "" : ` ${d.pct}%`}</div>${this._bar(d.pct, "Confidence")}`
      ).join("") + `</div>`).join("")}</div>`;
  }

  _mapHtml() {
    const map = this._map;
    const refresh =
      `<button class="secondary" data-map-action="refresh">Refresh map</button>`;
    if (map.loading && !map.loaded) {
      return '<p class="hint">Loading map.</p>';
    }
    if (map.error && !map.doc) {
      return `<p class="error">Map unavailable: ${this._esc(map.error)}</p>` +
        refresh + this._mapTilesHtml([]);
    }
    const { rooms, floors, drawnRooms } = this._mapGeometry(map.doc);
    const floorId = floors.some((f) => f.id === map.floorId)
      ? map.floorId
      : ((floors.find((f) => drawnRooms.some((r) => r.floor_id === f.id)) ||
          floors[0] || {}).id || null);
    const selector = floors.length > 1
      ? `<div class="rowflex"><div><label for="map-floor">Floor</label>` +
        `<select id="map-floor">${floors.map((f) => {
          const hasGeometry = drawnRooms.some((r) => r.floor_id === f.id);
          return `<option value="${this._esc(f.id)}"` +
            `${f.id === floorId ? " selected" : ""}>${this._esc(f.name || f.id)}` +
            `${hasGeometry ? "" : " (no geometry)"}</option>`;
        }).join("")}</select></div><div>${refresh}</div></div>`
      : `<div>${refresh}</div>`;
    const onFloor = drawnRooms.filter((r) =>
      !floors.length || r.floor_id === floorId);
    if (!onFloor.length) {
      return selector +
        `<p class="hint" data-map-empty="no-geometry">No floor-plan ` +
        `geometry${map.source ? ` (map source: ${this._esc(map.source)})` : ""}. ` +
        `Room tiles show classifier confidence.</p>` +
        `<details><summary>About map geometry</summary><p>Placeholder ` +
        `rectangles from the Setup Wizard are not a floor plan and are ` +
        `not drawn. Import a measured house map in Setup Wizard step 4 ` +
        `to see rooms, proxies, and devices plotted.</p></details>` +
        this._mapTilesHtml(rooms);
    }
    // Proxies plot only at a measured (non-placeholder) position.
    const roomById = new Map(rooms.map((r) => [r.id, r]));
    const geometryFloors = new Set(drawnRooms.map((r) => r.floor_id));
    const allProxies = (map.doc.proxies || []).filter((p) =>
      p.placeholder !== true && Array.isArray(p.position) &&
      Number.isFinite(Number(p.position[0])) &&
      Number.isFinite(Number(p.position[1])));
    const proxies = allProxies.filter((p) => {
      const anchor = roomById.get(p.room_id) ||
        roomById.get((p.boundary_room_ids || [])[0]);
      const proxyFloor = p.floor_id || (anchor && anchor.floor_id) || null;
      return proxyFloor ? proxyFloor === floorId
        : geometryFloors.size === 1;
    });
    const devices = this._mapDeviceRows();
    const placed = [];
    const unplaced = [];
    const perRoomCount = new Map();
    for (const device of devices) {
      const room = onFloor.find((r) => this._deviceMatchesRoom(device, r));
      if (!room) { unplaced.push(device); continue; }
      const index = perRoomCount.get(room.id) || 0;
      perRoomCount.set(room.id, index + 1);
      placed.push({ device, room, index });
    }
    const xs = [], ys = [];
    for (const room of onFloor) {
      for (const [x, y] of room.points) { xs.push(x); ys.push(y); }
    }
    for (const p of proxies) {
      xs.push(Number(p.position[0])); ys.push(Number(p.position[1]));
    }
    const minX = Math.min(...xs), maxX = Math.max(...xs);
    const minY = Math.min(...ys), maxY = Math.max(...ys);
    const span = Math.max(maxX - minX, maxY - minY) || 1;
    const pad = span * 0.05;
    const flipY = (y) => minY + maxY - y;
    const font = span / 34, smallFont = span / 44;
    const strokeWidth = span / 500, dotR = span / 90, proxyR = span / 70;
    const num = (v) => Math.round(v * 1000) / 1000;
    const roomSvg = onFloor.map((room) => {
      const label = Array.isArray(room.label_position) &&
        Number.isFinite(Number(room.label_position[0])) &&
        Number.isFinite(Number(room.label_position[1]))
        ? [Number(room.label_position[0]), Number(room.label_position[1])]
        : this._centroid(room.points);
      const points = room.points
        .map(([x, y]) => `${num(x)},${num(flipY(y))}`).join(" ");
      return `<polygon class="map-room" data-map-room="${this._esc(room.id)}" ` +
        `points="${points}" style="stroke-width:${num(strokeWidth)}">` +
        `<title>${this._esc(room.name || room.id)}</title></polygon>` +
        `<text class="map-room-label" x="${num(label[0])}" ` +
        `y="${num(flipY(label[1]))}" font-size="${num(font)}">` +
        `${this._esc(room.name || room.id)}</text>`;
    }).join("");
    const proxySvg = proxies.map((p) => {
      const x = Number(p.position[0]), y = flipY(Number(p.position[1]));
      const diamond = [[x, y - proxyR], [x + proxyR, y], [x, y + proxyR],
        [x - proxyR, y]].map(([a, b]) => `${num(a)},${num(b)}`).join(" ");
      return `<polygon class="map-proxy" data-map-proxy="${this._esc(p.name || p.id)}" ` +
        `points="${diamond}"><title>${this._esc(p.name || p.id)}</title></polygon>` +
        `<text class="map-proxy-label" x="${num(x)}" y="${num(y - proxyR * 1.6)}" ` +
        `font-size="${num(smallFont)}">${this._esc(p.name || p.id)}</text>`;
    }).join("");
    const deviceSvg = placed.map(({ device, room, index }) => {
      const [cx, cy] = this._centroid(room.points);
      const roomXs = room.points.map((p) => p[0]);
      const roomYs = room.points.map((p) => p[1]);
      const roomSpan = Math.min(
        Math.max(...roomXs) - Math.min(...roomXs),
        Math.max(...roomYs) - Math.min(...roomYs)) || span;
      const angle = index * 2.39996;
      const offset = index === 0 ? 0 : dotR * 3.4 * Math.sqrt(index);
      const x = cx + Math.cos(angle) * offset;
      const y = flipY(cy + Math.sin(angle) * offset);
      const conf = device.confidence;
      // Uncertainty radius: (1 - confidence) x half the room's
      // smaller span; unknown confidence draws the full dashed ring.
      const uncertaintyR = conf == null
        ? roomSpan / 2
        : (1 - conf) * roomSpan / 2;
      const label = `${device.who}, ${room.name || room.id}, ` +
        (device.pct == null ? "confidence unknown" : `${device.pct}%`);
      return `<circle class="map-uncertainty" cx="${num(x)}" cy="${num(y)}" ` +
        `r="${num(uncertaintyR)}" data-uncertainty-r="${num(uncertaintyR)}" ` +
        `data-confidence-pct="${device.pct == null ? "" : device.pct}" ` +
        `style="stroke-width:${num(strokeWidth)}` +
        `${conf == null ? `;stroke-dasharray:${num(span / 60)}` : ""}">` +
        `<title>${this._esc(label)}</title></circle>` +
        `<circle class="map-device" data-map-device="${this._esc(device.who)}" ` +
        `cx="${num(x)}" cy="${num(y)}" r="${num(dotR)}">` +
        `<title>${this._esc(label)}</title></circle>` +
        `<text class="map-device-label" x="${num(x)}" ` +
        `y="${num(y + dotR * 2.6)}" font-size="${num(smallFont)}">` +
        `${this._esc(device.short)}</text>`;
    }).join("");
    const floorName = (floors.find((f) => f.id === floorId) || {}).name;
    const chips =
      `<span class="chip">${this._esc(floorName || "Floor")}</span>` +
      `<span class="chip">Rooms ${onFloor.length}</span>` +
      `<span class="chip">Proxies ${proxies.length}/${allProxies.length}</span>` +
      `<span class="chip">Devices ${placed.length}/${devices.length}</span>` +
      (map.source ? `<span class="chip">Source ${this._esc(map.source)}</span>` : "");
    const deviceTable = devices.length
      ? `<table><tr><th>Device</th><th>Room</th><th>Confidence</th><th>%</th>` +
        `<th>On map</th></tr>${devices.map((d) => {
          const isPlaced = placed.some((p) => p.device === d);
          return `<tr><td>${this._esc(d.who)}</td>` +
            `<td>${this._esc(d.roomName || d.bermuda || "unknown")}</td>` +
            `<td>${this._bar(d.pct, "Confidence")}</td>` +
            `<td>${d.pct == null ? "-" : d.pct + "%"}</td>` +
            `<td>${isPlaced ? "yes" : "no"}</td></tr>`;
        }).join("")}</table>`
      : '<p class="hint">No devices yet.</p>';
    return selector + `<div>${chips}</div>` +
      (map.error ? `<p class="error">Refresh failed: ${this._esc(map.error)}</p>` : "") +
      `<svg class="map-svg" data-map-svg="floor-plan" role="img" ` +
      `aria-label="Floor plan, ${this._esc(floorName || "floor")}" ` +
      `viewBox="${num(minX - pad)} ${num(minY - pad)} ` +
      `${num(maxX - minX + 2 * pad)} ${num(maxY - minY + 2 * pad)}">` +
      roomSvg + proxySvg + deviceSvg + `</svg>` +
      `<details><summary>About this map</summary><p>Device dots sit at ` +
      `the room centroid; the ring radius is (1 - confidence) times ` +
      `half the room's smaller span. Diamonds are proxies at measured ` +
      `positions. Classifier (shadow); Bermuda stays authoritative.</p></details>` +
      deviceTable;
  }

  // ---- Find Devices -------------------------------------------------
  // Contract: irk_enrollment/find_devices -> {devices: [{person_label,
  // device_label, confirmed_room, classifier_room, bermuda_area, floor,
  // classifier_confidence, status, nearest_proxy,
  // nearest_proxy_distance_ft, last_seen, data_age_seconds,
  // proxies_heard, tracker_state, verification, guidance,
  // ring_supported}], shadow: true}. Loaded on tab select and polled
  // only while the tab is active.
  async _loadFindDevices() {
    const find = this._find;
    if (!this._hass || find.loading) return;
    find.loading = true;
    try {
      const result = await this._hass.callWS({
        type: "irk_enrollment/find_devices",
      });
      find.devices = Array.isArray(result && result.devices)
        ? result.devices : [];
      find.shadow = !result || result.shadow !== false;
      find.error = null;
    } catch (err) {
      // Backend may lag the panel: keep the last data and show the
      // error in this tab only; never fail the whole refresh.
      find.error = (err && err.message) || "Find Devices unavailable";
    }
    find.loaded = true;
    find.loading = false;
    this._updateFindDevices(false);
  }

  _relativeAge(device) {
    // Number(null) is 0: missing age must stay unknown, not
    // "just now".
    let age = !device || device.data_age_seconds == null ||
        device.data_age_seconds === ""
      ? NaN : Number(device.data_age_seconds);
    const seen = device && device.last_seen;
    const seenMs = typeof seen === "number"
      ? (seen > 1e12 ? seen : seen * 1000)
      : Date.parse(seen || "");
    if (!Number.isFinite(age)) {
      age = Number.isFinite(seenMs) ? (Date.now() - seenMs) / 1000 : NaN;
    }
    if (age < 0 && age > -120) age = 0;
    if (!Number.isFinite(age) || age < 0) {
      return { text: "Unknown", age: null, stale: false, seenMs: null };
    }
    const seconds = Math.floor(age);
    let text;
    if (seconds < 5) text = "just now";
    else if (seconds < 60) text = `${seconds}s ago`;
    else if (seconds < 3600) text = `${Math.floor(seconds / 60)}m ago`;
    else if (seconds < 86400) {
      const hours = Math.floor(seconds / 3600);
      const minutes = Math.floor((seconds % 3600) / 60);
      text = minutes ? `${hours}h ${minutes}m ago` : `${hours}h ago`;
    } else text = `${Math.floor(seconds / 86400)}d ago`;
    return {
      text, age: seconds, stale: seconds > 900,
      seenMs: Number.isFinite(seenMs) ? seenMs : null,
    };
  }

  _findMatches(device, query) {
    const terms = String(query || "").trim().toLowerCase()
      .split(/\s+/).filter(Boolean);
    if (!terms.length) return true;
    const haystack = [
      device.person_label, device.device_label, device.confirmed_room,
      device.classifier_room, device.bermuda_area, device.floor,
      device.status, device.nearest_proxy,
    ].filter(Boolean).join(" ").toLowerCase();
    return terms.every((term) => haystack.includes(term));
  }

  _findDevicesHtml() {
    const find = this._find;
    if (!find.loaded) return '<p class="hint">Loading devices.</p>';
    if (!find.devices.length) {
      return find.error
        ? '<p class="hint">Find Devices unavailable. The backend ' +
          "command may not be ready yet.</p>"
        : '<p class="hint">No devices reported.</p>';
    }
    const shown = find.devices
      .map((device, index) => ({ device, index }))
      .filter(({ device }) => this._findMatches(device, find.query));
    if (!shown.length) {
      return `<p class="hint">No devices match ` +
        `"${this._esc(find.query.trim())}".</p>`;
    }
    const rows = shown.map(({ device, index }) => {
      const key = this._deviceKey(device, index);
      const expanded = Boolean(find.expanded[key]);
      let html = this._deviceRowHtml(device, index, expanded,
        "data-find-toggle");
      if (expanded && device.ring_supported === true) {
        html = html.replace("</div></td></tr>",
          `<div><button class="secondary" data-find-ring="${index}">` +
          "Ring</button></div></div></td></tr>");
      }
      return html;
    }).join("");
    return this._deviceTableHtml(rows, "Find devices");
  }

  // Targeted update: status text plus the results container only.
  // The search input is a shell node and is never touched, so it
  // cannot lose focus on a poll. A focused control inside the
  // results (Ring) defers the redraw until focus leaves.
  _updateFindDevices(force) {
    if (!this._shellRendered) return;
    const root = this.shadowRoot;
    const find = this._find;
    const badge = root.getElementById("find-shadow");
    if (badge) {
      const text = find.shadow ? "Shadow mode" : "Live";
      if (badge.textContent !== text) badge.textContent = text;
    }
    const shownCount = find.devices
      .filter((device) => this._findMatches(device, find.query)).length;
    let status;
    if (!find.loaded) status = "Loading devices.";
    else if (find.error && find.devices.length) {
      status = `Update failed: ${find.error}. ` +
        "Showing last loaded data.";
    } else if (find.error) {
      status = `Find Devices unavailable: ${find.error}`;
    } else {
      status = `${shownCount} of ${find.devices.length} device(s) shown.`;
    }
    if (find.message) status += ` ${find.message}`;
    const statusEl = root.getElementById("find-status");
    if (statusEl) {
      if (statusEl.textContent !== status) statusEl.textContent = status;
      statusEl.classList.toggle("is-error", Boolean(find.error));
    }
    const results = root.getElementById("find-results");
    if (!results) return;
    const signature = JSON.stringify([
      find.devices, find.query, find.error, find.loaded, find.expanded,
      this._deviceDetailTabs,
      Math.floor(Date.now() / 30000),
    ]);
    if (signature === find.signature) return;
    const focused = root.activeElement;
    if (!force && focused && results.contains(focused)) {
      find.pendingRender = true;
      return;
    }
    find.signature = signature;
    find.pendingRender = false;
    results.innerHTML = this._findDevicesHtml();
  }

  // ---- Notifications ------------------------------------------------
  // Contract: irk_enrollment/notifications -> {rules: [{id, name,
  // enabled, person_label, device_label, room, trigger,
  // dwell_minutes, quiet_start, quiet_end, notify_targets,
  // cooldown_minutes}], notify_services: [names], default_off: true};
  // irk_enrollment/notifications_save {rules} -> same payload.
  // Rules default off; toggle / add / delete save immediately and
  // Save rules re-saves the current list (retry after a failure).
  _normalizeRule(rule) {
    const r = rule || {};
    const targets = Array.isArray(r.notify_targets)
      ? r.notify_targets
          .filter((t) => typeof t === "string" && t.trim())
          .map((t) => t.trim())
      : typeof r.notify_targets === "string" && r.notify_targets.trim()
        ? [r.notify_targets.trim()] : [];
    const minutes = (value, fallback) => {
      if (value == null || value === "") return fallback;
      const n = Number(value);
      return Number.isFinite(n) ? Math.round(n) : fallback;
    };
    return {
      id: typeof r.id === "string" ? r.id.trim() : "",
      name: String(r.name || "").trim(),
      enabled: r.enabled === true || r.enabled === 1,
      person_label: String(r.person_label || "").trim(),
      device_label: String(r.device_label || "").trim(),
      room: String(r.room || "").trim(),
      trigger: ["enter", "exit", "dwell"].includes(r.trigger)
        ? r.trigger : "enter",
      dwell_minutes: minutes(r.dwell_minutes, 30),
      quiet_start: String(r.quiet_start || "").trim(),
      quiet_end: String(r.quiet_end || "").trim(),
      notify_targets: targets,
      cooldown_minutes: minutes(r.cooldown_minutes, 60),
    };
  }

  _applyNotificationsPayload(result, keepRules) {
    const n = this._notifications;
    if (!keepRules) {
      n.rules = (Array.isArray(result && result.rules)
        ? result.rules : []).map((rule) => this._normalizeRule(rule));
    }
    const services = Array.isArray(result && result.notify_services)
      ? result.notify_services : [];
    n.notifyServices = [...new Set(services
      .map((s) => typeof s === "string" ? s : (s && (s.name || s.service)) || "")
      .filter(Boolean))].sort();
    n.defaultOff = !result || result.default_off !== false;
    n.loaded = true;
    n.everLoaded = true;
  }

  async _loadNotifications() {
    const n = this._notifications;
    if (!this._hass || n.loading || n.saving) return;
    n.loading = true;
    try {
      const result = await this._hass.callWS({
        type: "irk_enrollment/notifications",
      });
      // Unsaved local edits (a failed save) are never overwritten
      // by a poll; only services/default refresh around them.
      this._applyNotificationsPayload(result, n.dirty);
      if (!n.dirty) n.error = null;
    } catch (err) {
      if (!n.dirty) {
        n.error = (err && err.message) || "Notifications unavailable";
      }
      n.loaded = true;
    }
    n.loading = false;
    this._updateNotifications(false);
  }

  async _saveNotifications(successMessage) {
    const n = this._notifications;
    if (!this._hass) return;
    if (n.saving) {
      n.saveQueued = true;
      return;
    }
    const snapshot = n.rules.map((rule) => this._normalizeRule(rule));
    const snapshotSignature = JSON.stringify(snapshot);
    n.saving = true;
    n.error = null;
    this._updateNotifications(false);
    try {
      const result = await this._hass.callWS({
        type: "irk_enrollment/notifications_save",
        rules: snapshot,
      });
      // Edits made while saving stay local and queue another save;
      // the returned payload must not overwrite them.
      const keepRules = JSON.stringify(
        n.rules.map((rule) => this._normalizeRule(rule))
      ) !== snapshotSignature;
      this._applyNotificationsPayload(result, keepRules);
      n.dirty = keepRules;
      n.error = null;
      if (!keepRules) {
        n.message = successMessage || "Notification rules saved.";
      }
    } catch (err) {
      n.dirty = true;
      n.message = null;
      n.error = "Save failed: " +
        ((err && err.message) || "unknown error") +
        ". Changes are kept in this panel; use Save rules to retry.";
    }
    n.saving = false;
    this._updateNotifications(false);
    if (n.saveQueued) {
      n.saveQueued = false;
      this._saveNotifications(successMessage);
    }
  }

  _triggerLabel(trigger) {
    return {
      enter: "Enter room", exit: "Exit room", dwell: "Dwell in room",
    }[trigger] || trigger;
  }

  _ruleDisplayName(rule) {
    return rule.name || `${rule.room} ${rule.trigger}`.trim() || "Rule";
  }

  _rulesHtml() {
    const n = this._notifications;
    if (!n.everLoaded) {
      return n.error
        ? '<p class="hint">Notifications unavailable. The backend ' +
          "command may not be ready yet.</p>"
        : '<p class="hint">Loading rules.</p>';
    }
    if (!n.rules.length) {
      return '<p class="hint">No notification rules saved.</p>' +
        '<div class="example-rule">' +
        '<label class="toggle-cell"><input type="checkbox" disabled ' +
        'aria-label="Example rule (unarmed)"> Off</label> ' +
        "<strong>Example: entered Kitchen</strong> " +
        '<span class="badge">Example - unarmed</span> ' +
        "<span>Any person / any device, Kitchen, Enter room, " +
        "quiet 22:00-07:00, no notify target. Example only; " +
        "not saved.</span></div>";
    }
    const rows = n.rules.map((rule, index) => {
      const name = this._ruleDisplayName(rule);
      const example = rule.id === "example_kitchen_enter" ||
        /^example\b/i.test(rule.name);
      const unarmed = !rule.notify_targets.length;
      return `<tr>` +
        `<td><label class="toggle-cell">` +
        `<input type="checkbox" data-rule-toggle="${index}" ` +
        `data-rule-id="${this._esc(rule.id)}"` +
        `${rule.enabled ? " checked" : ""} ` +
        `aria-label="Enable rule ${this._esc(name)}"> ` +
        `<span data-rule-state="${index}">` +
        `${rule.enabled ? "On" : "Off"}</span></label></td>` +
        `<td>${this._esc(name)}` +
        `${example ? ' <span class="badge">Example</span>' : ""}` +
        `${unarmed ? ' <span class="badge">Unarmed</span>' : ""}</td>` +
        `<td>${this._esc(rule.person_label || "Any person")}` +
        `<span class="sub">${this._esc(rule.device_label || "Any device")}</span></td>` +
        `<td>${this._esc(rule.room || "-")}</td>` +
        `<td>${this._esc(this._triggerLabel(rule.trigger))}</td>` +
        `<td>${rule.trigger === "dwell"
          ? `${rule.dwell_minutes} min` : "-"}</td>` +
        `<td>${rule.quiet_start && rule.quiet_end
          ? `${this._esc(rule.quiet_start)}-${this._esc(rule.quiet_end)}`
          : "-"}</td>` +
        `<td>${unarmed ? "None (unarmed)"
          : this._esc(rule.notify_targets.join(", "))}</td>` +
        `<td>${rule.cooldown_minutes} min</td>` +
        `<td><button class="secondary" data-rule-delete="${index}" ` +
        `data-rule-id="${this._esc(rule.id)}" ` +
        `aria-label="Delete rule ${this._esc(name)}">Delete</button></td>` +
        `</tr>`;
    }).join("");
    return `<div class="table-wrap"><table aria-label="Notification rules">` +
      `<thead><tr><th scope="col">Enabled</th><th scope="col">Name</th>` +
      `<th scope="col">Person / device</th><th scope="col">Room</th>` +
      `<th scope="col">Trigger</th><th scope="col">Dwell</th>` +
      `<th scope="col">Quiet hours</th><th scope="col">Notify target</th>` +
      `<th scope="col">Cooldown</th><th scope="col"></th></tr></thead>` +
      `<tbody>${rows}</tbody></table></div>`;
  }

  // Datalist / notify-target options refresh only on change and
  // never while one of those form controls is focused, so typing
  // in the add-rule form is never disturbed by a poll.
  _updateRuleFormOptions(root) {
    const n = this._notifications;
    const people = [...new Set([
      ...this._personLabels(),
      ...this._find.devices.map((d) => d.person_label),
      ...n.rules.map((r) => r.person_label),
    ].filter(Boolean))].sort();
    const devices = [...new Set([
      ...this._deviceLabels,
      ...this._find.devices.map((d) => d.device_label),
      ...n.rules.map((r) => r.device_label),
    ].filter(Boolean))].sort();
    const rooms = [...new Set([
      ...this._setup.areas.map((a) => a.name),
      ...this._find.devices.flatMap((d) => [
        d.confirmed_room, d.classifier_room, d.bermuda_area]),
      ...n.rules.map((r) => r.room),
    ].filter(Boolean))].sort();
    const signature = JSON.stringify([
      people, devices, rooms, n.notifyServices,
    ]);
    if (signature === n.optionsSignature) return;
    const focused = root.activeElement;
    if (focused && ["notif-person", "notif-device", "notif-room",
                    "notif-target"].includes(focused.id)) {
      return;
    }
    n.optionsSignature = signature;
    const fill = (id, labels) => {
      const list = root.getElementById(id);
      if (list) {
        list.innerHTML = labels
          .map((label) => `<option value="${this._esc(label)}"></option>`)
          .join("");
      }
    };
    fill("notif-person-options", people);
    fill("notif-device-options", devices);
    fill("notif-room-options", rooms);
    const target = root.getElementById("notif-target");
    if (target) {
      const current = target.value;
      target.innerHTML =
        '<option value="">No target (rule stays unarmed)</option>' +
        n.notifyServices.map((name) =>
          `<option value="${this._esc(name)}">${this._esc(name)}</option>`
        ).join("");
      target.value = n.notifyServices.includes(current) ? current : "";
    }
  }

  // Targeted update: banner/status text, form option lists (guarded
  // above), and the rule-list container only. Add-rule inputs are
  // shell nodes and are never replaced or rewritten here; a focused
  // toggle/delete inside the list defers the redraw until blur.
  _updateNotifications(force) {
    if (!this._shellRendered) return;
    const root = this.shadowRoot;
    const n = this._notifications;
    const enabled = n.rules.filter((r) => r.enabled).length;
    const armed = n.rules
      .filter((r) => r.enabled && r.notify_targets.length).length;
    let banner;
    if (!n.everLoaded || (!enabled && !armed)) {
      banner = "Notifications are off until a rule is enabled.";
    } else if (armed) {
      banner = `Notifications on for ${armed} enabled rule(s).` +
        (enabled > armed
          ? ` ${enabled - armed} enabled rule(s) have no notify ` +
            "target and never send."
          : "");
    } else {
      banner = "Notifications are off until a rule is enabled " +
        "with a notify target. Enabled rule(s) without a target " +
        "never send.";
    }
    if (n.dirty && !n.saving) {
      banner += " Unsaved changes in this panel.";
    }
    const bannerEl = root.getElementById("notif-banner");
    if (bannerEl && bannerEl.textContent !== banner) {
      bannerEl.textContent = banner;
    }
    const badge = root.getElementById("notif-default");
    if (badge) {
      const text = n.defaultOff ? "Default off" : "Default on";
      if (badge.textContent !== text) badge.textContent = text;
    }
    const status = n.error ? n.error
      : n.message ? n.message
      : !n.everLoaded ? "Loading rules."
      : `${n.rules.length} rule(s), ${enabled} enabled, ` +
        `${n.notifyServices.length} notify service(s).`;
    const statusEl = root.getElementById("notif-status");
    if (statusEl) {
      if (statusEl.textContent !== status) statusEl.textContent = status;
      statusEl.classList.toggle("is-error", Boolean(n.error));
    }
    const trigger = root.getElementById("notif-trigger");
    const dwell = root.getElementById("notif-dwell");
    if (trigger && dwell) {
      const disabled = trigger.value !== "dwell";
      if (dwell.disabled !== disabled) dwell.disabled = disabled;
    }
    const saveBtn = root.getElementById("notif-save");
    if (saveBtn) {
      const text = n.saving ? "Saving rules" : "Save rules";
      if (saveBtn.textContent !== text) saveBtn.textContent = text;
    }
    this._updateRuleFormOptions(root);
    const rulesEl = root.getElementById("notif-rules");
    if (!rulesEl) return;
    const signature = JSON.stringify([n.rules, n.everLoaded]);
    if (signature === n.signature) return;
    const focused = root.activeElement;
    if (!force && focused && rulesEl.contains(focused)) {
      n.pendingRender = true;
      return;
    }
    n.signature = signature;
    n.pendingRender = false;
    rulesEl.innerHTML = this._rulesHtml();
  }

  _toggleRule(input) {
    const n = this._notifications;
    const index = Number(input.dataset.ruleToggle);
    const rule = n.rules[index];
    if (!rule) return;
    rule.enabled = input.checked;
    n.dirty = true;
    n.message = null;
    // Targeted state label; mark the rendered signature current so
    // the save/poll return does not replace the focused toggle.
    const stateEl = this.shadowRoot
      .querySelector(`[data-rule-state="${index}"]`);
    if (stateEl) stateEl.textContent = rule.enabled ? "On" : "Off";
    n.signature = JSON.stringify([n.rules, n.everLoaded]);
    this._updateNotifications(false);
    const name = this._ruleDisplayName(rule);
    this._saveNotifications(rule.enabled
      ? rule.notify_targets.length
        ? `Rule enabled and saved: ${name}.`
        : `Rule enabled and saved but unarmed (no notify target): ${name}.`
      : `Rule disabled and saved: ${name}.`);
  }

  _deleteRule(btn) {
    const n = this._notifications;
    const index = Number(btn.dataset.ruleDelete);
    const removed = n.rules[index];
    if (!removed) return;
    n.rules.splice(index, 1);
    n.dirty = true;
    n.message = null;
    // Row indexes shift after a delete, so the list re-renders;
    // focus moves to the next delete button (or Add rule) instead
    // of being dropped to the HA frontend.
    n.signature = "";
    this._updateNotifications(true);
    const nextIndex = Math.min(index, n.rules.length - 1);
    const next = nextIndex >= 0
      ? this.shadowRoot
          .querySelector(`[data-rule-delete="${nextIndex}"]`)
      : this.shadowRoot.getElementById("notif-add");
    if (next) next.focus();
    this._saveNotifications(
      `Rule deleted and saved: ${this._ruleDisplayName(removed)}.`);
  }

  _clearRuleFormError(event) {
    const el = event && event.currentTarget;
    if (el) el.removeAttribute("aria-invalid");
    const errorEl = this.shadowRoot.getElementById("notif-form-error");
    if (errorEl) {
      errorEl.hidden = true;
      errorEl.textContent = "";
    }
  }

  _addRule() {
    const root = this.shadowRoot;
    const n = this._notifications;
    const value = (id) => root.getElementById(id).value.trim();
    const room = value("notif-room");
    const trigger = root.getElementById("notif-trigger").value;
    const dwellRaw = value("notif-dwell");
    const cooldownRaw = value("notif-cooldown");
    const quietStart = value("notif-quiet-start");
    const quietEnd = value("notif-quiet-end");
    const errors = [];
    let firstInvalid = null;
    const check = (ok, id, message) => {
      root.getElementById(id).setAttribute("aria-invalid", String(!ok));
      if (!ok) {
        errors.push(message);
        if (!firstInvalid) firstInvalid = id;
      }
    };
    check(Boolean(room), "notif-room", "Room is required.");
    check(["enter", "exit", "dwell"].includes(trigger),
      "notif-trigger", "Trigger must be enter, exit, or dwell.");
    const dwell = dwellRaw === "" ? 30 : Number(dwellRaw);
    check(Number.isInteger(dwell) && dwell >= 1 && dwell <= 1440,
      "notif-dwell", "Dwell minutes must be 1-1440.");
    const cooldown = cooldownRaw === "" ? 60 : Number(cooldownRaw);
    check(Number.isInteger(cooldown) && cooldown >= 0 && cooldown <= 1440,
      "notif-cooldown", "Cooldown minutes must be 0-1440.");
    check(Boolean(quietStart) === Boolean(quietEnd),
      "notif-quiet-start", "Quiet start and end must be set together.");
    if (quietStart && quietEnd) {
      check(quietStart !== quietEnd, "notif-quiet-end",
        "Quiet start and end must differ.");
    }
    if (errors.length) {
      const errorEl = root.getElementById("notif-form-error");
      errorEl.hidden = false;
      errorEl.textContent = errors.join(" ");
      if (firstInvalid) root.getElementById(firstInvalid).focus();
      return;
    }
    this._clearRuleFormError(null);
    const target = value("notif-target");
    const rule = this._normalizeRule({
      id: `rule_${Date.now().toString(36)}_${++this._ruleCounter}`,
      name: value("notif-name") || `${room} ${trigger}`,
      enabled: false,
      person_label: value("notif-person"),
      device_label: value("notif-device"),
      room,
      trigger,
      dwell_minutes: dwell,
      quiet_start: quietStart,
      quiet_end: quietEnd,
      notify_targets: target ? [target] : [],
      cooldown_minutes: cooldown,
    });
    n.rules = [...n.rules, rule];
    n.dirty = true;
    n.message = null;
    n.signature = "";
    this._updateNotifications(true);
    // Clear the form for the next rule; focus stays on Add rule.
    for (const id of ["notif-name", "notif-person", "notif-device",
                      "notif-room", "notif-quiet-start",
                      "notif-quiet-end"]) {
      root.getElementById(id).value = "";
    }
    root.getElementById("notif-trigger").value = "enter";
    root.getElementById("notif-dwell").value = "30";
    root.getElementById("notif-cooldown").value = "60";
    root.getElementById("notif-target").value = "";
    this._updateNotifications(false);
    this._saveNotifications(
      `Rule added off and saved: ${rule.name}. ` +
      "Enable it in the list to arm it.");
  }

  // ---- guided calibration / transition wizard ----------------------
  async _loadGuided() {
    if (!this._hass || this._guided.loading) return;
    this._guided.loading = true;
    try {
      this._guided.payload = await this._hass.callWS({
        type: "irk_enrollment/guided",
      });
      this._guided.loaded = true;
      this._guided.error = null;
    } catch (err) {
      this._guided.error =
        (err && err.message) || "Guided wizard unavailable";
    }
    this._guided.loading = false;
    this._updateGuided(false);
  }

  async _guidedCall(payload, message) {
    this._busy = true;
    this._guided.error = null;
    this._updateGuided(true);
    try {
      this._guided.payload = await this._hass.callWS(payload);
      this._guided.loaded = true;
      this._guided.message = message || null;
    } catch (err) {
      this._guided.error =
        (err && err.message) || "Guided wizard request failed";
    }
    this._busy = false;
    this._guided.signature = "";
    this._updateGuided(true);
    this._refresh();
  }

  _guidedFormChange(event) {
    const form = this._guided.form;
    const el = event.target;
    if (!el || !el.id) {
      if (el && el.dataset && el.dataset.guidedRoom) {
        const rooms = new Set(
          form.rooms || (this._guided.payload || {}).selected_area_ids || []
        );
        if (el.checked) rooms.add(el.dataset.guidedRoom);
        else rooms.delete(el.dataset.guidedRoom);
        form.rooms = [...rooms];
      }
      if (el && el.dataset && el.dataset.guidedSpot) {
        const spots = new Set(form.spots);
        if (el.checked) spots.add(el.dataset.guidedSpot);
        else spots.delete(el.dataset.guidedSpot);
        form.spots = [...spots];
      }
      return;
    }
    const map = {
      "guided-device": ["deviceIndex", Number],
      "guided-custom-spot": ["customSpot", String],
      "guided-duration": ["duration", Number],
      "guided-settle": ["settle", Number],
      "guided-carry": ["carry", String],
      "guided-door": ["door", String],
      "guided-pass": ["passLabel", String],
      "guided-start-area": ["startArea", String],
      "guided-dwell": ["dwell", Number],
      "guided-readiness-device": ["readinessDevice", Number],
    };
    if (el.id === "guided-reverse") form.repeatReverse = el.checked;
    else if (map[el.id]) form[map[el.id][0]] = map[el.id][1](el.value);
    if (el.id === "guided-readiness-device") this._updateGuided(true);
  }

  async _guidedStart(runType) {
    const form = this._guided.form;
    const payload = this._guided.payload || {};
    const common = {
      type: "irk_enrollment/guided_start",
      run_type: runType,
      device_index: Number(form.deviceIndex) || 0,
      carry: form.carry,
      door: form.door,
      pass_label: form.passLabel || "Pass A",
    };
    if (runType === "calibration") {
      const spots = [...form.spots];
      if (form.customSpot.trim()) spots.push(form.customSpot.trim());
      Object.assign(common, {
        area_ids: form.rooms || payload.selected_area_ids || [],
        spots,
        duration_seconds: Number(form.duration) || 60,
        settle_seconds: Number(form.settle) || 0,
      });
    } else {
      Object.assign(common, {
        start_area_id:
          form.startArea || (payload.selected_area_ids || [])[0] || "",
        dwell_seconds: Number(form.dwell) || 30,
        repeat_reverse: Boolean(form.repeatReverse),
      });
    }
    await this._guidedCall(common, "Guided run started.");
  }

  async _guidedAction(action) {
    const run = (this._guided.payload || {}).active_run;
    await this._guidedCall(
      {
        type: "irk_enrollment/guided_action",
        action,
        run_id: run ? run.id : undefined,
      },
      null
    );
  }

  async _guidedExport(runId) {
    try {
      const result = await this._hass.callWS({
        type: "irk_enrollment/guided_export",
        run_id: runId || undefined,
      });
      const blob = new Blob([result.guided_json], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "irk-guided-wizard.json";
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      this._guided.error = (err && err.message) || "Export failed";
      this._updateGuided(true);
    }
  }

  async _guidedSaveThresholds() {
    const root = this.shadowRoot;
    const thresholds = {};
    root.querySelectorAll("[data-guided-threshold]").forEach((input) => {
      thresholds[input.dataset.guidedThreshold] = Number(input.value);
    });
    await this._guidedCall(
      {
        type: "irk_enrollment/guided_thresholds",
        thresholds,
      },
      "Readiness thresholds saved. Promotion remains a manual decision."
    );
  }

  _guidedDeviceOptions(selected) {
    const devices = (this._guided.payload || {}).devices || [];
    return devices.map((device) =>
      `<option value="${device.index}"${Number(selected) === device.index ? " selected" : ""}>` +
      `${this._esc([device.person_label, device.device_label].filter(Boolean).join(" / "))}</option>`
    ).join("");
  }

  _guidedPrechecksHtml() {
    const payload = this._guided.payload || {};
    const checks = payload.prechecks || {};
    const device = (payload.devices || [])[Number(this._guided.form.deviceIndex) || 0];
    const heard = device && device.proxies_heard > 0;
    return `<div class="grid">` +
      `<div class="tile"><div class="num">${checks.selected_areas || 0}</div><div class="lbl">Selected rooms</div></div>` +
      `<div class="tile"><div class="num">${checks.confirmed_edges || 0}</div><div class="lbl">Confirmed connections</div></div>` +
      `<div class="tile"><div class="num">${checks.unknown_pairs || 0}</div><div class="lbl">Unknown room pairs</div></div>` +
      `<div class="tile"><div class="num">${checks.proxies_online || 0}/${checks.proxies_total || 0}</div><div class="lbl">Proxy records online</div></div>` +
      `<div class="tile"><div class="num">${heard ? device.proxies_heard : 0}</div><div class="lbl">Proxies hearing device</div></div>` +
      `</div>` +
      (heard ? "" : `<p class="warn">Device is not currently heard. Check phone Bluetooth and proxy health before starting.</p>`) +
      (checks.manual_capture_running
        ? `<p class="warn">A manual calibration capture is running. Guided start is blocked until it finishes.</p>` : "");
  }

  _guidedSetupHtml() {
    const payload = this._guided.payload || {};
    const form = this._guided.form;
    const view = this._guided.view;
    if (view === "readiness") return this._guidedReadinessHtml();
    const common =
      `<label for="guided-device">Person / device</label>` +
      `<select id="guided-device">${this._guidedDeviceOptions(form.deviceIndex)}</select>` +
      `<div class="rowflex">` +
      `<div><label for="guided-carry">Carry position</label><select id="guided-carry">` +
      ["pocket", "hand", "desk", "charger", "other"].map((value) =>
        `<option value="${value}"${form.carry === value ? " selected" : ""}>${value}</option>`).join("") +
      `</select></div>` +
      `<div><label for="guided-door">Door state</label><select id="guided-door">` +
      [["as_found", "As found"], ["open", "Open"], ["closed", "Closed"],
       ["not_applicable", "Not applicable"]].map(([value, label]) =>
        `<option value="${value}"${form.door === value ? " selected" : ""}>${label}</option>`).join("") +
      `</select></div>` +
      `<div><label for="guided-pass">Pass / day label</label>` +
      `<input id="guided-pass" type="text" maxlength="80" value="${this._esc(form.passLabel)}"></div>` +
      `</div>`;
    if (view === "calibration") {
      const selectedRooms = new Set(form.rooms || payload.selected_area_ids || []);
      const rooms = (payload.areas || []).map((area) =>
        `<label><input type="checkbox" data-guided-room="${this._esc(area.area_id)}"` +
        `${selectedRooms.has(area.area_id) ? " checked" : ""}> ${this._esc(area.name)}` +
        `${area.floor_name ? ` <span class="sub">${this._esc(area.floor_name)}</span>` : ""}</label>`
      ).join("");
      const spots = ["center", "far corner", "occupied", "boundary"].map((spot) =>
        `<label><input type="checkbox" data-guided-spot="${spot}"` +
        `${form.spots.includes(spot) ? " checked" : ""}> ${spot}</label>`
      ).join("");
      return this._guidedPrechecksHtml() + common +
        `<h3>Rooms</h3><div class="guided-checks">${rooms || '<span class="hint">No selected rooms. Use Setup Wizard first.</span>'}</div>` +
        `<h3>Spots per room</h3><div class="guided-checks">${spots}</div>` +
        `<div class="rowflex">` +
        `<div><label for="guided-custom-spot">Custom spot</label>` +
        `<input id="guided-custom-spot" type="text" maxlength="80" value="${this._esc(form.customSpot)}" placeholder="e.g. couch arm"></div>` +
        `<div><label for="guided-duration">Capture seconds</label>` +
        `<input id="guided-duration" type="number" min="15" max="300" value="${form.duration}"></div>` +
        `<div><label for="guided-settle">Settle seconds</label>` +
        `<input id="guided-settle" type="number" min="0" max="60" value="${form.settle}"></div>` +
        `</div>` +
        `<div class="guided-actions"><button class="primary" data-guided-start="calibration"` +
        `${this._busy || !(payload.selected_area_ids || []).length ? " disabled" : ""}>Start guided calibration</button></div>` +
        `<p class="hint">Sequence is room by room, spot by spot. Transit records nothing. Existing manual sessions remain unchanged.</p>`;
    }
    const edges = payload.confirmed_edges || [];
    const unknown = payload.unknown_pairs || [];
    const startArea = form.startArea || (payload.selected_area_ids || [])[0] || "";
    return this._guidedPrechecksHtml() + common +
      `<div class="rowflex">` +
      `<div><label for="guided-start-area">Start room</label><select id="guided-start-area">` +
      (payload.areas || []).map((area) =>
        `<option value="${this._esc(area.area_id)}"${startArea === area.area_id ? " selected" : ""}>${this._esc(area.name)}</option>`).join("") +
      `</select></div>` +
      `<div><label for="guided-dwell">Dwell seconds at each end</label>` +
      `<input id="guided-dwell" type="number" min="10" max="180" value="${form.dwell}"></div>` +
      `<div><label class="consent"><input id="guided-reverse" type="checkbox"${form.repeatReverse ? " checked" : ""}> Repeat every connection in reverse</label></div>` +
      `</div>` +
      `<h3>Confirmed connections (${edges.length})</h3>` +
      (edges.length
        ? `<table><tr><th>Room A</th><th>Room B</th></tr>${edges.map((edge) =>
            `<tr><td>${this._esc(edge.a_room)}</td><td>${this._esc(edge.b_room)}</td></tr>`).join("")}</table>`
        : `<p class="warn">No confirmed room connections. Transition route is blocked; no connections will be invented.</p>`) +
      `<h3>Unknown pairs blocked from route (${unknown.length})</h3>` +
      (unknown.length
        ? `<table><tr><th>Room A</th><th>Room B</th><th>Status</th></tr>${unknown.map((edge) =>
            `<tr><td>${this._esc(edge.a_room)}</td><td>${this._esc(edge.b_room)}</td><td>Unknown</td></tr>`).join("")}</table>`
        : `<p class="hint">No unknown selected-room pairs.</p>`) +
      `<div class="guided-actions">` +
      `<button class="primary" data-guided-start="transition"${this._busy || !edges.length ? " disabled" : ""}>Start guided transitions</button>` +
      `<button class="secondary" data-guided-goto-setup="1">Open room connections</button></div>` +
      `<p class="hint">Route covers each confirmed connection at least once where the graph allows. Tap threshold crossing and arrival on each leg.</p>`;
  }

  _guidedInstruction(run) {
    const item = run.current_item || {};
    const config = run.config || {};
    if (run.status === "paused") return "Paused. Resume when ready.";
    if (run.type === "calibration") {
      if (run.phase === "move")
        return `Go to ${item.room}, ${item.spot}. Carry: ${config.carry}. Door: ${config.door}.`;
      if (run.phase === "settle") return `Stay at ${item.room}, ${item.spot}. Settling.`;
      if (run.phase === "capture") return `Stay at ${item.room}, ${item.spot}. Capturing.`;
      if (run.phase === "result") return "Spot result recorded.";
    } else {
      if (run.phase === "start_dwell")
        return `Stay in ${item.from_room}. Next: ${item.to_room}.`;
      if (run.phase === "walk")
        return item.threshold_at
          ? `Walk to ${item.to_room}. Tap Arrived at the destination.`
          : `Walk from ${item.from_room} to ${item.to_room}. Tap Threshold crossed at the doorway or boundary.`;
      if (run.phase === "target_dwell") return `Stay in ${item.to_room}.`;
      if (run.phase === "relocate")
        return `Move to ${item.to_room}. This relocation is not scored.`;
      if (run.phase === "result") return "Transition leg recorded.";
    }
    return run.phase || "Guided run";
  }

  _guidedActiveHtml(run) {
    const progress = run.progress || {};
    const pct = progress.total
      ? Math.round((progress.done / progress.total) * 1000) / 10 : 0;
    const item = run.current_item || {};
    const warnings = (run.config && run.config.warnings) || [];
    const result = run.last_result;
    let resultHtml = "";
    if (run.phase === "result" && result) {
      resultHtml = result.ok
        ? `<div class="grid">` +
          (result.windows != null
            ? `<div class="tile"><div class="num">${result.windows}</div><div class="lbl">Windows</div></div>` +
              `<div class="tile"><div class="num">${result.heard_windows}</div><div class="lbl">Heard windows</div></div>` +
              `<div class="tile"><div class="num">${result.all_absent_windows}</div><div class="lbl">All-absent windows</div></div>` +
              `<div class="tile"><div class="num">${result.proxies_heard}</div><div class="lbl">Proxies heard</div></div>`
            : `<div class="tile"><div class="num">${result.latency_seconds == null ? "-" : result.latency_seconds + "s"}</div><div class="lbl">Threshold latency</div></div>` +
              `<div class="tile"><div class="num">${result.arrival_latency_seconds == null ? "-" : result.arrival_latency_seconds + "s"}</div><div class="lbl">Arrival latency</div></div>`) +
          `</div>`
        : `<p class="warn">${this._esc(result.error || run.error || "Item incomplete")}</p>`;
    }
    const actions = [];
    if (run.status === "paused") {
      actions.push(["resume", "Resume", "primary"]);
    } else if (run.phase === "move") {
      actions.push(["arrived", "I am at the spot", "primary"]);
    } else if (run.phase === "walk" && !item.threshold_at) {
      actions.push(["threshold", "Threshold crossed", "primary"]);
    } else if (run.phase === "walk" || run.phase === "relocate") {
      actions.push(["arrived", "Arrived", "primary"]);
    } else if (run.phase === "result") {
      actions.push(["continue", "Continue", "primary"]);
    }
    if (run.status === "active") actions.push(["pause", "Pause", "secondary"]);
    actions.push(["redo", "Redo item", "secondary"]);
    actions.push(["skip", "Skip item", "secondary"]);
    actions.push(["abandon", "Abandon run", "secondary"]);
    const rows = (run.items || []).map((row, index) => {
      const label = row.kind === "spot"
        ? `${row.room} / ${row.spot}`
        : `${row.from_room} to ${row.to_room}${row.kind === "relocate" ? " (relocate)" : ""}`;
      const detail = row.kind === "spot"
        ? `${row.windows || 0} windows, ${row.proxies_heard || 0} proxies`
        : row.latency_seconds == null ? "-" : `${row.latency_seconds}s latency`;
      return `<tr><td>${index + 1}</td><td>${this._esc(label)}</td>` +
        `<td class="status-${this._esc(row.status)}">${this._esc(row.status)}</td>` +
        `<td>${this._esc(detail)}</td></tr>`;
    }).join("");
    return `<div class="grid">` +
      `<div class="tile"><div class="num">${progress.current || 0}/${progress.total || 0}</div><div class="lbl">Current item</div></div>` +
      `<div class="tile"><div class="num">${progress.done || 0}</div><div class="lbl">Done</div></div>` +
      `<div class="tile"><div class="num">${progress.skipped || 0}</div><div class="lbl">Skipped</div></div>` +
      `<div class="tile"><div class="num">${this._esc(run.phase)}</div><div class="lbl">Phase</div></div></div>` +
      `<div class="bar" role="img" aria-label="Guided progress ${pct}%">` +
      `<div data-guided-progress-pct="${pct}" style="width:${pct}%"></div></div>` +
      warnings.map((warning) => `<p class="warn">${this._esc(warning)}</p>`).join("") +
      (run.error && run.phase !== "result" ? `<p class="warn">${this._esc(run.error)}</p>` : "") +
      `<p class="guided-instruction">${this._esc(this._guidedInstruction(run))}</p>` +
      `<p class="guided-countdown" id="guided-countdown">${run.seconds_remaining == null ? "" : run.seconds_remaining + "s"}</p>` +
      resultHtml +
      `<div class="guided-actions">${actions.map(([action, label, cls]) =>
        `<button class="${cls}" data-guided-action="${action}"${this._busy ? " disabled" : ""}>${label}</button>`).join("")}</div>` +
      `<h3>Plan</h3><div class="table-wrap"><table><tr><th>#</th><th>Item</th><th>Status</th><th>Result</th></tr>${rows}</table></div>`;
  }

  _guidedScoreHtml(run) {
    if (!run || run.type !== "transition" || !run.score) return "";
    const score = run.score;
    const metrics = score.metrics || {};
    const metricRows = [
      ["Confirmed accuracy", metrics.confirmed_accuracy_pct],
      ["Belief accuracy", metrics.belief_accuracy_pct],
      ["Credible coverage", metrics.credible_coverage_pct],
      ["Confident wrong", metrics.confident_wrong_pct],
    ].map(([label, value]) =>
      `<tr><td>${label}</td><td>${value == null ? "-" : value + "%"}</td><td>${this._bar(value, label)}</td></tr>`
    ).join("");
    const gates = (score.gates || []).map((gate) =>
      `<tr><td>${this._esc(gate.label)}</td><td>${gate.value == null ? "-" : gate.value + gate.unit}</td>` +
      `<td>${this._esc(gate.operator)} ${gate.threshold}${this._esc(gate.unit)}</td>` +
      `<td>${gate.pass == null ? "No data" : gate.pass ? "Pass" : "Fail"}</td></tr>`
    ).join("");
    const rooms = (score.per_room || []).map((row) =>
      `<tr><td>${this._esc(row.area_id)}</td><td>${row.samples}</td>` +
      `<td>${row.confirmed_accuracy_pct == null ? "-" : row.confirmed_accuracy_pct + "%"}</td>` +
      `<td>${this._bar(row.confirmed_accuracy_pct, row.area_id + " accuracy")}</td>` +
      `<td>${row.credible_coverage_pct == null ? "-" : row.credible_coverage_pct + "%"}</td></tr>`
    ).join("");
    const edges = (score.per_edge || []).map((row) =>
      `<tr><td>${this._esc(row.edge.join(" to "))}</td><td>${row.completed}/${row.legs}</td>` +
      `<td>${row.median_latency_seconds == null ? "-" : row.median_latency_seconds + "s"}</td>` +
      `<td>${row.latency_samples}</td></tr>`
    ).join("");
    const confusion = (score.confusion || []).map((row) =>
      `<tr><td>${this._esc(row.truth_area_id)}</td><td>${this._esc(row.confirmed_area_id)}</td><td>${row.samples}</td></tr>`
    ).join("");
    return `<h3>Latest transition score</h3>` +
      `<div class="grid">` +
      `<div class="tile"><div class="num">${metrics.dwell_samples || 0}</div><div class="lbl">Dwell samples</div></div>` +
      `<div class="tile"><div class="num">${metrics.transition_latency_median_seconds == null ? "-" : metrics.transition_latency_median_seconds + "s"}</div><div class="lbl">Median latency</div></div>` +
      `<div class="tile"><div class="num">${metrics.transition_latency_p90_seconds == null ? "-" : metrics.transition_latency_p90_seconds + "s"}</div><div class="lbl">p90 latency</div></div>` +
      `<div class="tile"><div class="num">${metrics.flap_per_hour == null ? "-" : metrics.flap_per_hour}</div><div class="lbl">Flaps / hour</div></div>` +
      `<div class="tile"><div class="num">${metrics.impossible_transitions || 0}</div><div class="lbl">Impossible transitions</div></div></div>` +
      `<table><tr><th>Metric</th><th>Value</th><th></th></tr>${metricRows}</table>` +
      `<h3>Gates</h3><table><tr><th>Gate</th><th>Value</th><th>Threshold</th><th>Result</th></tr>${gates}</table>` +
      (rooms ? `<h3>Per room</h3><table><tr><th>Room</th><th>Samples</th><th>Confirmed</th><th></th><th>Credible</th></tr>${rooms}</table>` : "") +
      (edges ? `<h3>Per connection</h3><table><tr><th>Connection</th><th>Legs</th><th>Median latency</th><th>Samples</th></tr>${edges}</table>` : "") +
      (confusion ? `<h3>Confusion</h3><table><tr><th>True room</th><th>Confirmed room</th><th>Samples</th></tr>${confusion}</table>` : "");
  }

  _guidedReadinessHtml() {
    const payload = this._guided.payload || {};
    const form = this._guided.form;
    const readiness = (payload.readiness_by_device || [])
      .find((row) => row.device_index === Number(form.readinessDevice)) ||
      (payload.readiness_by_device || [])[0] || {};
    const rooms = (readiness.rooms || []).map((room) => {
      const pct = room.windows_pct_of_target;
      const spots = (room.spots || []).map((spot) =>
        `${spot.spot}: ${spot.windows}w/${spot.sessions}s`).join("; ") || "-";
      const passes = (room.passes || []).map((pass) =>
        `${pass.pass}: ${pass.windows}w/${pass.sessions}s`).join("; ") || "-";
      return `<tr><td>${this._esc(room.room)}</td><td>${room.windows}/${room.windows_target}</td>` +
        `<td>${this._bar(pct, room.room + " windows")}</td><td>${room.sessions}</td>` +
        `<td>${this._esc((room.missing_spots || []).join(", ") || "None")}</td>` +
        `<td>${this._esc(spots)}</td><td>${this._esc(passes)}</td></tr>`;
    }).join("");
    const edges = (readiness.edges || []).map((edge) =>
      `<tr><td>${this._esc(edge.from_room)}</td><td>${this._esc(edge.to_room)}</td>` +
      `<td>${edge.covered ? "Covered" : "Missing"}</td><td>${edge.directions_covered}/2</td></tr>`
    ).join("");
    const thresholds = payload.thresholds || {};
    const thresholdLabels = {
      windows_per_room_min: "Windows per room minimum",
      confirmed_accuracy_min_pct: "Confirmed accuracy minimum %",
      credible_coverage_min_pct: "Credible coverage minimum %",
      credible_coverage_max_pct: "Credible coverage maximum %",
      confident_wrong_max_pct: "Confident wrong maximum %",
      flap_per_hour_max: "Flap per hour maximum",
      transition_latency_median_max_seconds: "Latency median maximum s",
      transition_latency_p90_max_seconds: "Latency p90 maximum s",
      impossible_transitions_max: "Impossible transitions maximum",
      edge_coverage_min_pct: "Edge coverage minimum %",
    };
    const thresholdInputs = Object.entries(thresholdLabels).map(([key, label]) =>
      `<div><label for="threshold-${key}">${label}</label>` +
      `<input id="threshold-${key}" data-guided-threshold="${key}" type="number" step="any" value="${thresholds[key] == null ? "" : thresholds[key]}"></div>`
    ).join("");
    const recent = (payload.recent_runs || []).map((run) =>
      `<tr><td>${this._esc(run.type)}</td><td>${this._esc(run.status)}</td>` +
      `<td>${run.progress ? run.progress.done + "/" + run.progress.total : "-"}</td>` +
      `<td>${this._esc((run.created_at || "").slice(0, 16).replace("T", " "))}</td>` +
      `<td><button class="secondary" data-guided-export="${this._esc(run.id)}">Export JSON</button></td></tr>`
    ).join("");
    const latestTransition = (payload.recent_runs || [])
      .find((run) => run.type === "transition");
    return `<label for="guided-readiness-device">Person / device</label>` +
      `<select id="guided-readiness-device">${this._guidedDeviceOptions(form.readinessDevice)}</select>` +
      `<h3>Calibration coverage</h3>` +
      (rooms
        ? `<div class="table-wrap"><table><tr><th>Room</th><th>Windows</th><th></th><th>Sessions</th><th>Missing spots</th><th>Spots</th><th>Passes</th></tr>${rooms}</table></div>`
        : `<p class="hint">No selected rooms.</p>`) +
      `<h3>Transition edge coverage ${readiness.edge_coverage_pct == null ? "" : readiness.edge_coverage_pct + "%"}</h3>` +
      this._bar(readiness.edge_coverage_pct, "Transition edge coverage") +
      (edges
        ? `<table><tr><th>Room A</th><th>Room B</th><th>Status</th><th>Directions</th></tr>${edges}</table>`
        : `<p class="warn">No confirmed connections.</p>`) +
      this._guidedScoreHtml(latestTransition) +
      `<h3>Thresholds</h3><div class="rowflex">${thresholdInputs}</div>` +
      `<div class="guided-actions"><button class="primary" id="guided-threshold-save">Save thresholds</button></div>` +
      `<p class="hint">Thresholds are explicit. Promotion is a manual decision; no automatic promotion.</p>` +
      `<h3>Recent guided runs</h3>` +
      (recent
        ? `<table><tr><th>Type</th><th>Status</th><th>Done</th><th>Started</th><th></th></tr>${recent}</table>`
        : `<p class="hint">No guided runs yet.</p>`);
  }

  _updateGuided(force) {
    if (!this._shellRendered) return;
    const root = this.shadowRoot;
    const body = root.getElementById("guided-body");
    if (!body) return;
    root.querySelectorAll("[data-guided-view]").forEach((btn) => {
      btn.setAttribute(
        "aria-pressed", String(btn.dataset.guidedView === this._guided.view)
      );
    });
    const status = root.getElementById("guided-status");
    const statusText = this._guided.error || this._guided.message || "";
    if (status && status.textContent !== statusText) {
      status.textContent = statusText;
      status.classList.toggle("is-error", Boolean(this._guided.error));
    }
    const payload = this._guided.payload;
    if (!payload) return;
    const countdown = root.getElementById("guided-countdown");
    if (countdown && payload.active_run) {
      const text = payload.active_run.seconds_remaining == null
        ? "" : `${payload.active_run.seconds_remaining}s`;
      if (countdown.textContent !== text) countdown.textContent = text;
    }
    const signature = JSON.stringify(
      { payload, view: this._guided.view, busy: this._busy },
      (key, value) => key === "seconds_remaining" ? undefined : value
    );
    if (!force && signature === this._guided.signature) return;
    const focused = root.activeElement;
    if (
      !force && focused && body.contains(focused) &&
      ["INPUT", "SELECT", "TEXTAREA"].includes(focused.tagName)
    ) {
      this._guided.pendingRender = true;
      return;
    }
    this._guided.pendingRender = false;
    this._guided.signature = signature;
    const restoreAction = focused && body.contains(focused)
      ? focused.dataset && focused.dataset.guidedAction : null;
    body.innerHTML = payload.active_run
      ? this._guidedActiveHtml(payload.active_run)
      : this._guidedSetupHtml();
    if (restoreAction) {
      const el = body.querySelector(
        `[data-guided-action="${restoreAction}"]`
      );
      if (el) el.focus();
    }
  }

  // ---- calibration tab extras --------------------------------------
  _calCountsHtml() {
    const cal = this._calibration || {};
    const totals = {};
    for (const d of cal.devices || []) {
      for (const [room, n] of Object.entries(d.calibration_counts || {})) {
        totals[room] = (totals[room] || 0) + (Number(n) || 0);
      }
    }
    const sessionCounts = {};
    for (const s of cal.sessions || []) {
      sessionCounts[s.room] = (sessionCounts[s.room] || 0) + 1;
    }
    const rooms = [...new Set([...Object.keys(totals), ...Object.keys(sessionCounts),
      ...this._setup.selected.map((id) => this._areaName(id))])].sort();
    if (!rooms.length) return '<p class="hint">No calibration counts yet.</p>';
    return `<table><tr><th>Room</th><th>Windows</th><th>vs 8</th><th>Sessions</th></tr>${
      rooms.map((room) => {
        const n = totals[room] || 0;
        const width = Math.min(100, Math.round((n / 8) * 1000) / 10);
        return `<tr><td>${this._esc(room)}</td><td>${n}</td>` +
          `<td><div class="bar"><div data-windows-pct="${width}" style="width:${width}%"></div></div></td>` +
          `<td>${sessionCounts[room] || 0}</td></tr>`;
      }).join("")}</table>`;
  }

  _walkChecklistHtml() {
    const cal = this._calibration || {};
    const confirmed = this._setup.adjacency.filter((e) => e.confirmed).length;
    const assigned = this._setup.proxies.filter((p) => p.room_ids.length).length;
    const item = (done, label) => `<li>${done ? "[x]" : "[ ]"} ${this._esc(label)}</li>`;
    return `<ul class="checklist">` +
      item(this._setup.selected.length > 0,
        `Locating areas selected (${this._setup.selected.length})`) +
      item(confirmed > 0, `Room connections confirmed (${confirmed})`) +
      item(this._setup.proxies.length > 0 && assigned === this._setup.proxies.length,
        `Proxy locations set (${assigned}/${this._setup.proxies.length})`) +
      item((cal.sessions || []).length > 0,
        `Calibration sessions (${(cal.sessions || []).length})`) +
      item(false, "Walk test: labeled route, 60-90s dwell per room") +
      item(false, "Outside dwell at each entry door (120s)") +
      item(false, "Stationary flap test (60 min, occupied spot)") +
      `</ul><details><summary>Walk-test protocol</summary>` +
      `<p>Ground truth is the operator room log, never the classifier ` +
      `or Bermuda. Pass 1 phone in pocket, doors as-found; pass 2 on a ` +
      `different day, phone in hand, doored rooms in the opposite door ` +
      `state, route reversed.</p></details>`;
  }

  // ---- Setup Wizard -------------------------------------------------
  // Backend contract (irk_enrollment/locating and locating_save):
  // {config: {version, selected_area_ids, adjacency: [{a,b,type,
  // confirmed}], proxy_locations: [{proxy_id, mode: room|intersection,
  // room_ids, x, y, z}], updated_at}, effective_selected_area_ids,
  // selection_source, areas: [{area_id, name, floor_id, floor_name,
  // floor_level, selected, calibration_windows}], proxies:
  // [{proxy_id, proxy, online, heartbeat_age_s, location|null}],
  // unknown_pairs, adjacency_placeholder, has_house_map, shadow}.
  // Areas/proxies are siblings of config, not inside it. Defensive
  // fallbacks keep older/flatter shapes readable.
  _normalizeConfig(result) {
    const root = result || {};
    const cfg = root.config || root;
    const areas = (root.areas || cfg.areas || []).map((a) => ({
      area_id: a.area_id || a.id,
      name: a.name || a.area_id || a.id,
      floor_id: a.floor_id || a.floor || null,
      floor_name: a.floor_name || null,
      floor_level: a.floor_level == null ? null : a.floor_level,
      selected: Boolean(a.selected),
      calibration_windows: Number(a.calibration_windows) || 0,
    })).filter((a) => a.area_id);
    const adjacency = (cfg.adjacency || []).map((e) => ({
      a: e.a || e.area_a || e.from || (e.rooms || [])[0] || "",
      b: e.b || e.area_b || e.to || (e.rooms || [])[1] || "",
      type: e.type === "stairs" ? "stair" : e.type || "door",
      confirmed: Boolean(e.confirmed),
    }));
    // Live proxies (name/online/heartbeat) joined with the saved
    // placement (config.proxy_locations, mirrored as proxies[].location).
    const savedById = new Map(
      (cfg.proxy_locations || []).map((loc) => [loc.proxy_id, loc]));
    const adjustmentById = new Map(
      (cfg.proxy_adjustments || []).map((adj) => [adj.proxy_id, adj]));
    const profiles = (cfg.proxy_adjustment_profiles || []).map((p) => ({
      id: p.id, name: p.name || p.id,
      rssi_offset_db: p.rssi_offset_db == null ? "" : p.rssi_offset_db,
    })).filter((p) => p.id);
    const liveRows = root.proxies || cfg.proxies || [];
    const seenProxyIds = new Set();
    const toProxy = (row, saved) => {
      const loc = saved || row.location || row;
      return {
        proxy_id: row.proxy_id || row.id || loc.proxy_id,
        proxy_name: row.proxy || row.proxy_name || row.name ||
          row.proxy_id || row.id || "Proxy",
        mode: ["intersection", "between", "boundary", "two"].includes(loc.mode)
          ? "intersection" : "room",
        room_ids: [...(loc.room_ids || loc.rooms || [])],
        x: loc.x == null ? "" : loc.x, y: loc.y == null ? "" : loc.y,
        z: loc.z == null ? "" : loc.z,
        online: row.online == null ? null : Boolean(row.online),
        heartbeat_age_s: row.heartbeat_age_s == null
          ? null : row.heartbeat_age_s,
        profile_id: (adjustmentById.get(row.proxy_id || row.id) || {})
          .profile_id || "",
        rssi_offset_override_db: (() => {
          const adj = adjustmentById.get(row.proxy_id || row.id) || {};
          return adj.rssi_offset_override_db == null
            ? "" : adj.rssi_offset_override_db;
        })(),
        bermuda_offset_db: row.bermuda_offset_db == null
          ? null : row.bermuda_offset_db,
      };
    };
    const proxies = [];
    const seenProxyNames = new Set();
    for (const row of liveRows) {
      const id = row.proxy_id || row.id;
      const nameKey = String(row.proxy || row.proxy_name || row.name || "")
        .trim().replace(/\s+/g, " ").toLowerCase();
      if (!id || seenProxyIds.has(id) ||
          (nameKey && seenProxyNames.has(nameKey))) continue;
      seenProxyIds.add(id);
      if (nameKey) seenProxyNames.add(nameKey);
      proxies.push(toProxy(row, savedById.get(id)));
    }
    // Saved placements for proxies not currently discovered stay
    // editable instead of being silently dropped on the next save.
    for (const loc of cfg.proxy_locations || []) {
      if (loc.proxy_id && !seenProxyIds.has(loc.proxy_id)) {
        seenProxyIds.add(loc.proxy_id);
        proxies.push(toProxy({ proxy_id: loc.proxy_id }, loc));
      }
    }
    // Draft selection starts from what is in effect: with no wizard
    // save yet, config.selected_area_ids is empty and the backend
    // reports defaults via effective_selected_area_ids / areas[].selected.
    const effective = Array.isArray(root.effective_selected_area_ids)
      ? [...root.effective_selected_area_ids]
      : areas.some((a) => a.selected)
        ? areas.filter((a) => a.selected).map((a) => a.area_id)
        : [...(cfg.selected_area_ids || cfg.selected || [])];
    return {
      areas, adjacency, proxies, profiles,
      selected: [...effective],
      effectiveSelected: effective,
      selectionSource: root.selection_source || null,
      unknownPairs: root.unknown_pairs || [],
      adjacencyPlaceholder: Boolean(root.adjacency_placeholder),
      hasHouseMap: Boolean(root.has_house_map),
      geometryPriors: root.geometry_priors || null,
      geometrySettings: cfg.geometry_priors ||
        (root.geometry_priors && root.geometry_priors.settings) || null,
      shadow: root.shadow !== false,
      version: cfg.version == null ? null : cfg.version,
      updatedAt: cfg.updated_at || null,
    };
  }

  _fallbackConfig() {
    let areas = [];
    const hassAreas = (this._hass && this._hass.areas) || null;
    if (hassAreas && typeof hassAreas === "object") {
      areas = Object.entries(hassAreas).map(([id, a]) => ({
        area_id: (a && a.area_id) || id,
        name: (a && a.name) || id,
        floor_id: (a && a.floor_id) || null,
      }));
    }
    if (!areas.length) {
      areas = ((this._calibration || {}).rooms || []).map((name) => ({
        area_id: name, name, floor_id: null }));
    }
    const proxyNames = new Set();
    for (const raw of this._locations) {
      for (const d of this._shadowOf(raw).debounced_distances || []) {
        if (d.proxy || d.proxy_name) proxyNames.add(d.proxy || d.proxy_name);
      }
    }
    return {
      areas, selected: [], adjacency: [], version: null, updatedAt: null,
      effectiveSelected: [], selectionSource: null, unknownPairs: [],
      adjacencyPlaceholder: false, hasHouseMap: false, shadow: true,
      geometryPriors: null, geometrySettings: null,
      profiles: [],
      proxies: [...proxyNames].sort().map((name) => ({
        proxy_id: name, proxy_name: name, mode: "room", room_ids: [],
        x: "", y: "", z: "", online: null, heartbeat_age_s: null,
        profile_id: "", rssi_offset_override_db: "",
        bermuda_offset_db: null })),
    };
  }

  async _loadLocatingConfig() {
    const setup = this._setup;
    setup.loading = true;
    try {
      const result = await this._hass.callWS({
        type: "irk_enrollment/locating",
      });
      Object.assign(setup, this._normalizeConfig(result));
      setup.source = "backend";
      setup.error = null;
    } catch (err) {
      Object.assign(setup, this._fallbackConfig());
      setup.source = "fallback";
      setup.error = "Locating config unavailable from backend: " +
        ((err && err.message) || "unknown error") +
        ". Areas/proxies below are read-only discoveries; saving needs the backend command.";
    }
    setup.loaded = true;
    setup.loading = false;
    setup.dirty = false;
    this._setupRenderedStep = 0;
    this._update();
  }

  _setupValidate(step) {
    const s = this._setup;
    const errors = [];
    // Empty selection is allowed: saving it turns the room HMM off.
    // _saveSetup warns and asks for confirmation; it is not an error.
    if (step >= 2) {
      const seen = new Set();
      for (const e of s.adjacency) {
        if (!e.a || !e.b) errors.push("Every connection needs two rooms.");
        else if (e.a === e.b) errors.push(`Connection ${this._areaName(e.a)} to itself is not valid.`);
        else if (s.selected.length &&
          (!s.selected.includes(e.a) || !s.selected.includes(e.b))) {
          errors.push(`Connection ${this._areaName(e.a)} - ${this._areaName(e.b)} uses an unselected area.`);
        }
        const key = [e.a, e.b].sort().join("|");
        if (seen.has(key)) errors.push(`Duplicate connection ${this._areaName(e.a)} - ${this._areaName(e.b)}.`);
        seen.add(key);
        if (!["door", "open", "stair", "hatch", "elevator", "exterior",
              "virtual", "unknown"].includes(e.type)) {
          errors.push(`Connection type "${e.type}" is not a known type.`);
        }
      }
    }
    if (step >= 3) {
      for (const p of s.proxies) {
        const need = p.mode === "intersection" ? 2 : 1;
        const rooms = p.room_ids.filter(Boolean);
        // A proxy with no rooms is simply unplaced: it is omitted
        // from proxy_locations on save and does not block saving.
        // A partial intersection (one of two rooms) is an error.
        if (rooms.length && rooms.length !== need) {
          errors.push(`${p.proxy_name}: pick ${need === 2 ? "two rooms (intersection)" : "one room"}, or leave both empty to leave it unplaced.`);
        }
        if (new Set(rooms).size !== rooms.length) {
          errors.push(`${p.proxy_name}: intersection rooms must differ.`);
        }
        for (const room of rooms) {
          if (s.selected.length && !s.selected.includes(room)) {
            errors.push(`${p.proxy_name}: ${this._areaName(room)} is not a selected area.`);
          }
        }
        for (const axis of ["x", "y", "z"]) {
          if (p[axis] !== "" && p[axis] != null && !Number.isFinite(Number(p[axis]))) {
            errors.push(`${p.proxy_name}: ${axis} must be a number or empty.`);
          }
        }
        const override = p.rssi_offset_override_db;
        if (override !== "" && override != null &&
            (!Number.isFinite(Number(override)) ||
             Number(override) < -60 || Number(override) > 60)) {
          errors.push(`${p.proxy_name}: offset override must be -60 to 60 dB or empty.`);
        }
      }
      for (const profile of s.profiles || []) {
        const value = Number(profile.rssi_offset_db);
        if (!Number.isFinite(value) || value < -60 || value > 60) {
          errors.push(`Profile ${profile.name}: offset must be -60 to 60 dB.`);
        }
      }
    }
    if (step >= 4 && s.geometrySettings) {
      const ranges = {
        strength_windows: [0.5, 12], distance_scale: [0.5, 5],
        path_loss_exponent: [1.5, 5], sigma_log10: [0.2, 0.7],
      };
      for (const [field, [low, high]] of Object.entries(ranges)) {
        const value = Number(s.geometrySettings[field]);
        if (!Number.isFinite(value) || value < low || value > high) {
          errors.push(`Geometry prior ${field} must be ${low} to ${high}.`);
        }
      }
      for (const [name, raw] of Object.entries(
        s.geometrySettings.attenuation_db || {})) {
        const value = Number(raw);
        if (!Number.isFinite(value) || value < 0 || value > 40) {
          errors.push(`Attenuation ${name} must be 0 to 40 dB.`);
        }
      }
    }
    return [...new Set(errors)];
  }

  _roomOptions(selectedId, includeBlank) {
    const blank = includeBlank
      ? `<option value=""${selectedId ? "" : " selected"}>Select room</option>` : "";
    return blank + this._setup.selected.map((id) =>
      `<option value="${this._esc(id)}"${id === selectedId ? " selected" : ""}>${this._esc(this._areaName(id))}</option>`
    ).join("");
  }


  _geometryPriorHtml(data, title) {
    if (!data) return "";
    const rows = data.rows || [];
    const rooms = data.rooms || [];
    const status = String(data.status || "unknown").replaceAll("_", " ");
    const tiles = `<div class="grid">` +
      `<div class="tile"><div class="num">${this._esc(status)}</div><div class="lbl">Floorplan prior status</div></div>` +
      `<div class="tile"><div class="num">${data.eligible_rooms || 0}</div><div class="lbl">Eligible rooms</div></div>` +
      `<div class="tile"><div class="num">${data.matched_proxies || 0}/${data.eligible_proxies || 0}</div><div class="lbl">Matched / eligible proxies</div></div>` +
      `<div class="tile"><div class="num">${data.blocked_rows || 0}</div><div class="lbl">Blocked rows</div></div></div>`;
    const warnings = (data.warnings || []).map((w) =>
      `<p class="${String(data.status).includes("placeholder") ? "warn" : "hint"}">${this._esc(w)}</p>`).join("");
    const roomRows = rooms.map((room) => {
      const pct = Math.round(Number(room.prior_weight || 0) * 1000) / 10;
      return `<tr><td>${this._esc(room.room)}${room.geometry_only ? ' <span class="badge">geometry only</span>' : ""}</td>` +
        `<td>${room.measured_windows || 0}</td><td>${room.prior_strength_windows || 0}</td>` +
        `<td>${pct}%</td><td>${this._bar(pct, `${room.room} prior weight`)}</td>` +
        `<td>${room.eligible ? `${room.spots || 0} spots / ${room.proxies || 0} proxies` : this._esc((room.blocked_reasons || []).join(", ") || "blocked")}</td></tr>`;
    }).join("");
    const proxies = [];
    const proxySeen = new Set();
    for (const row of rows) {
      const key = row.map_proxy_id || row.proxy;
      if (!proxySeen.has(key)) {
        proxySeen.add(key);
        proxies.push({ key, name: row.proxy });
      }
    }
    const groups = new Map();
    for (const row of rows) {
      const key = `${row.room}\u0000${row.spot}`;
      if (!groups.has(key)) groups.set(key, { room: row.room, spot: row.spot, cells: new Map() });
      groups.get(key).cells.set(row.map_proxy_id || row.proxy, row);
    }
    const heatRows = [...groups.values()].map((group) =>
      `<tr><td>${this._esc(group.room)}<span class="sub">${this._esc(group.spot)}</span></td>` +
      proxies.map((proxy) => {
        const row = group.cells.get(proxy.key);
        if (!row) return "<td>-</td>";
        if (!row.eligible) {
          return `<td data-geometry-blocked="1"><span class="warn">Blocked</span>` +
            `<span class="sub">${this._esc((row.blocked_reasons || []).join(", "))}</span></td>`;
        }
        const detectionPct = Math.round(Number(row.detection_probability || 0) * 1000) / 10;
        const intensity = Math.round(detectionPct * 0.45);
        return `<td data-expected-ft="${row.expected_distance_ft}" data-detection-pct="${detectionPct}" ` +
          `style="background:color-mix(in srgb, var(--primary-color) ${intensity}%, transparent)">` +
          `<span class="expected">${row.expected_distance_ft} ft</span>` +
          `<span class="sub">physical ${row.physical_distance_ft} ft</span>` +
          `<span class="sub">detect ${detectionPct}%</span>` +
          `<span class="sub">attenuation ${row.attenuation_db} dB</span></td>`;
      }).join("") + "</tr>").join("");
    return `<h3>${this._esc(title)}</h3>` + tiles + warnings +
      (roomRows
        ? `<div class="table-wrap"><table aria-label="Geometry prior strength"><tr><th>Room</th><th>Measured windows</th><th>Prior strength</th><th>Prior weight</th><th></th><th>Coverage</th></tr>${roomRows}</table></div>`
        : "") +
      (heatRows
        ? `<div class="table-wrap"><table class="geometry-heat" aria-label="Proxy room expected distances"><tr><th>Room / spot</th>${proxies.map((p) => `<th>${this._esc(p.name)}</th>`).join("")}</tr>${heatRows}</table></div>`
        : '<p class="hint">No proxy-room prior rows. Import a measured irk-house-map to compute them.</p>');
  }

  _geometrySettingsHtml() {
    const settings = this._setup.geometrySettings;
    if (!settings) return "";
    const field = (name, label, step) =>
      `<div><label>${label}</label><input type="number" step="${step}" ` +
      `data-geometry="${name}" value="${this._esc(settings[name])}"></div>`;
    const attenuation = Object.entries(settings.attenuation_db || {})
      .map(([name, value]) =>
        `<tr><td>${this._esc(name.replaceAll("_", " "))}</td>` +
        `<td><input type="number" step="0.5" min="0" max="40" ` +
        `data-attenuation="${this._esc(name)}" value="${this._esc(value)}"></td></tr>`)
      .join("");
    return `<h3>Floorplan prior settings</h3>` +
      `<label class="consent"><input type="checkbox" data-geometry-enabled="1"` +
      `${settings.enabled ? " checked" : ""}> Enable geometry priors</label>` +
      `<p class="hint">Defaults are estimates. Measured calibration progressively replaces prior weight; geometry alone cannot confirm a room.</p>` +
      `<div class="rowflex">` +
      field("strength_windows", "Prior strength (windows)", "0.5") +
      field("distance_scale", "Bermuda / physical distance scale", "0.1") +
      field("path_loss_exponent", "Path-loss exponent", "0.1") +
      field("sigma_log10", "Sigma (log10 ft)", "0.01") +
      `</div><details><summary>Attenuation estimates (dB)</summary>` +
      `<table><tr><th>Class</th><th>dB estimate</th></tr>${attenuation}</table></details>`;
  }

  _setupHtml() {
    const s = this._setup;
    if (!s.loaded) return '<p class="hint">Loading locating config.</p>';
    const errors = s.errors && s.errors.length
      ? `<div class="error">${s.errors.map((e) => this._esc(e)).join("<br>")}</div>` : "";
    const banner =
      (s.error ? `<p class="hint">${this._esc(s.error)}</p>` : "") +
      (s.message ? `<p class="hint">${this._esc(s.message)}</p>` : "") + errors;
    const nav = (back, nextLabel) =>
      `<div>${back ? '<button class="secondary" data-action="setup-back">Back</button>' : ""}` +
      (nextLabel ? `<button class="primary" data-action="setup-next">${nextLabel}</button>` : "") +
      `<button class="secondary" data-action="setup-discard">Discard changes</button></div>`;
    if (s.step === 1) {
      const rows = s.areas.map((a) =>
        `<label data-search="${this._esc(a.name.toLowerCase())}">` +
        `<input type="checkbox" data-area="${this._esc(a.area_id)}"` +
        `${s.selected.includes(a.area_id) ? " checked" : ""}> ` +
        `${this._esc(a.name)}${a.floor_name || a.floor_id ? ` <span class="hint">${this._esc(a.floor_name || a.floor_id)}</span>` : ""}` +
        `${a.calibration_windows ? ` <span class="badge">${a.calibration_windows} cal windows</span>` : ""}</label>`
      ).join("");
      return banner +
        `<h3>Step 1: Locating areas</h3>` +
        `<details><summary>About this step</summary><p>All Home Assistant ` +
        `areas are listed. Select the subset used for room locating; ` +
        `unselected areas are never classified into.</p></details>` +
        `<label for="setup-search">Search areas</label>` +
        `<input id="setup-search" type="search" autocomplete="off" ` +
        `value="${this._esc(s.search || "")}" placeholder="Search areas">` +
        `<p class="hint"><span id="setup-selected-count">${s.selected.length}</span> of ${s.areas.length} selected` +
        `${s.selectionSource === "default" ? " (backend defaults until first save)" : ""}</p>` +
        (s.selected.length ? "" :
          `<p class="warn">No locating areas selected. Saving this ` +
          `turns the room HMM off; no room classification runs.</p>`) +
        `<div class="area-list">${rows || '<p class="hint">No Home Assistant areas found.</p>'}</div>` +
        nav(false, "Next: Room connections");
    }
    if (s.step === 2) {
      const typeOptions = (current) =>
        ["door", "open", "stair", ...( ["door", "open", "stair"].includes(current) ? [] : [current])]
          .map((t) => `<option value="${this._esc(t)}"${t === current ? " selected" : ""}>${this._esc(t)}</option>`).join("");
      // Unknown pairs counted from the draft being edited, matching
      // the backend rule: selected pairs with no confirmed edge.
      const confirmedPairs = new Set(s.adjacency
        .filter((e) => e.confirmed && e.a && e.b)
        .map((e) => [e.a, e.b].sort().join("|")));
      let unknownPairCount = 0;
      for (let i = 0; i < s.selected.length; i++) {
        for (let j = i + 1; j < s.selected.length; j++) {
          if (!confirmedPairs.has(
            [s.selected[i], s.selected[j]].sort().join("|"))) {
            unknownPairCount += 1;
          }
        }
      }
      const rows = s.adjacency.map((e, i) =>
        `<tr><td><select data-edge="${i}" data-field="a">${this._roomOptions(e.a, true)}</select></td>` +
        `<td><select data-edge="${i}" data-field="b">${this._roomOptions(e.b, true)}</select></td>` +
        `<td><select data-edge="${i}" data-field="type">${typeOptions(e.type)}</select></td>` +
        `<td><input type="checkbox" data-edge="${i}" data-field="confirmed"${e.confirmed ? " checked" : ""} aria-label="Confirmed"></td>` +
        `<td><button class="secondary" data-action="edge-remove" data-index="${i}">Remove</button></td></tr>`
      ).join("");
      return banner +
        `<h3>Step 2: Room connections</h3>` +
        `<details><summary>About this step</summary><p>Add each walkable ` +
        `connection once. A pair with no row stays unknown; unknown is ` +
        `never treated as connected or as a wall. Only confirmed rows ` +
        `are stored as fact.</p></details>` +
        (unknownPairCount
          ? `<p class="hint">${unknownPairCount} selected pair(s) ` +
            `still unknown (no confirmed connection).</p>` : "") +
        `<table><tr><th>Room A</th><th>Room B</th><th>Type</th><th>Confirmed</th><th></th></tr>${
          rows || '<tr><td colspan="5">No connections yet. All pairs unknown.</td></tr>'
        }</table>` +
        `<div><button class="secondary" data-action="edge-add">Add connection</button></div>` +
        nav(true, "Next: Proxy locations");
    }
    if (s.step === 3) {
      const profileRows = (s.profiles || []).map((profile, i) =>
        `<tr><td>${this._esc(profile.name)}</td>` +
        `<td><input type="number" step="0.5" min="-60" max="60" ` +
        `data-profile="${i}" data-field="rssi_offset_db" ` +
        `value="${this._esc(profile.rssi_offset_db)}" ` +
        `aria-label="${this._esc(profile.name)} RSSI offset dB"></td>` +
        `<td><button class="secondary" data-action="profile-remove" ` +
        `data-index="${i}">Remove</button></td></tr>`).join("");
      const profilesHtml =
        `<h3>Device-type RSSI adjustment profiles</h3>` +
        `<p class="hint">Offset added to a proxy's RSSI in Bermuda. ` +
        `Positive for insensitive antennas (ATOM ceramic); per-proxy ` +
        `override wins over the profile. Saving writes effective ` +
        `offsets to Bermuda; other scanners are untouched.</p>` +
        `<table><tr><th>Profile</th><th>Offset dB</th><th></th></tr>${
          profileRows ||
          '<tr><td colspan="3">No profiles yet.</td></tr>'}</table>` +
        `<div><button class="secondary" data-action="profile-add-atom">` +
        `Add ATOM profile</button></div>`;
      const rows = s.proxies.map((p, i) => {
        const cls = p.online === true ? "online" : p.online === false ? "offline" : "";
        return `<h3><span class="dot ${cls}"></span>${this._esc(p.proxy_name)}` +
          `${p.heartbeat_age_s == null ? "" : ` <span class="hint">${Math.round(p.heartbeat_age_s)}s</span>`}</h3>` +
          `<div class="rowflex">` +
          `<div><label>Placement</label><select data-proxy="${i}" data-field="mode">` +
          `<option value="room"${p.mode === "room" ? " selected" : ""}>In one room</option>` +
          `<option value="intersection"${p.mode === "intersection" ? " selected" : ""}>Intersection of two rooms</option>` +
          `</select></div>` +
          `<div><label>${p.mode === "intersection" ? "Room 1" : "Room"}</label>` +
          `<select data-proxy="${i}" data-field="room0">${this._roomOptions(p.room_ids[0] || "", true)}</select></div>` +
          (p.mode === "intersection"
            ? `<div><label>Room 2</label><select data-proxy="${i}" data-field="room1">${this._roomOptions(p.room_ids[1] || "", true)}</select></div>`
            : "") +
          ["x", "y", "z"].map((axis) =>
            `<div><label>${axis} (optional)</label>` +
            `<input type="number" step="any" data-proxy="${i}" data-field="${axis}" value="${this._esc(p[axis])}"></div>`
          ).join("") +
          `<div><label>Adjustment profile</label>` +
          `<select data-proxy="${i}" data-field="profile_id">` +
          `<option value=""${p.profile_id ? "" : " selected"}>None</option>` +
          (s.profiles || []).map((profile) =>
            `<option value="${this._esc(profile.id)}"${
              p.profile_id === profile.id ? " selected" : ""}>${
              this._esc(profile.name)} (${this._esc(profile.rssi_offset_db)} dB)</option>`
          ).join("") + `</select></div>` +
          `<div><label>Offset override dB</label>` +
          `<input type="number" step="0.5" min="-60" max="60" ` +
          `data-proxy="${i}" data-field="rssi_offset_override_db" ` +
          `value="${this._esc(p.rssi_offset_override_db)}" ` +
          `placeholder="${p.bermuda_offset_db == null ? "" :
            `Bermuda ${p.bermuda_offset_db}`}"></div>` +
          `</div>`;
      }).join("");
      return banner +
        `<h3>Step 3: Proxy locations</h3>` +
        `<details><summary>About this step</summary><p>Each proxy sits in ` +
        `one room or at the intersection of two rooms; leave the room ` +
        `empty to leave a proxy unplaced. Coordinates are ` +
        `optional and only for a measured position; leave empty when ` +
        `unmeasured.</p></details>` +
        profilesHtml +
        (rows || '<p class="hint">No proxies discovered yet.</p>') +
        nav(true, "Next: Review and save");
    }
    const confirmed = s.adjacency.filter((e) => e.confirmed).length;
    const importResult = s.importResult;
    const report = (importResult && importResult.report) || null;
    const reportRows = report
      ? Object.entries(report)
          .filter(([, v]) => v == null || typeof v !== "object" ||
            (Array.isArray(v) && v.length))
          .map(([k, v]) => [k, Array.isArray(v) ? v.join(", ") : String(v)])
      : [];
    const diffRows = importResult && importResult.diff
      ? (Array.isArray(importResult.diff)
          ? importResult.diff.map((d) => [typeof d === "string" ? d : JSON.stringify(d), ""])
          : Object.entries(importResult.diff).map(([k, v]) =>
              [k, Array.isArray(v) ? `${v.length}` : String(v)]))
      : [];
    return banner +
      `<h3>Step 4: Review and save</h3>` +
      `<div class="grid">` +
      `<div class="tile"><div class="num">${s.selected.length}</div><div class="lbl">Locating areas</div></div>` +
      `<div class="tile"><div class="num">${confirmed}/${s.adjacency.length}</div><div class="lbl">Connections confirmed</div></div>` +
      `<div class="tile"><div class="num">${s.proxies.length}</div><div class="lbl">Proxies</div></div>` +
      `<div class="tile"><div class="num">${s.version == null ? "-" : this._esc(s.version)}</div><div class="lbl">Config version</div></div>` +
      `</div>` +
      (s.selected.length ? "" :
        `<p class="warn">No locating areas selected: saving turns ` +
        `the room HMM off.</p>`) +
      (s.hasHouseMap
        ? `<p class="hint">A stored house map exists; saving merges ` +
          `these edits into it.</p>` : "") +
      `<table><tr><th>Proxy</th><th>Placement</th><th>Rooms</th><th>x / y / z</th></tr>${
        s.proxies.map((p) => `<tr><td>${this._esc(p.proxy_name)}</td>` +
          `<td>${p.mode === "intersection" ? "Intersection of two rooms" : "In one room"}</td>` +
          `<td>${p.room_ids.filter(Boolean).map((id) => this._esc(this._areaName(id))).join(", ") || "-"}</td>` +
          `<td>${[p.x, p.y, p.z].map((v) => v === "" || v == null ? "-" : this._esc(v)).join(" / ")}</td></tr>`).join("")
      }</table>` +
      this._geometrySettingsHtml() +
      this._geometryPriorHtml(s.geometryPriors, "Floorplan calibration priors") +
      `<div><button class="secondary" data-action="setup-back">Back</button>` +
      `<button class="primary" data-action="setup-save">Save locating config</button>` +
      `<button class="secondary" data-action="map-export">Export map</button>` +
      `<button class="secondary" data-action="map-import-btn">Import map (dry run)</button>` +
      `<input id="setup-import-file" type="file" accept="application/json" hidden></div>` +
      (importResult
        ? `<h3>${importResult.applied ? "Import applied" : "Import dry run"}</h3>` +
          (diffRows.length
            ? `<table><tr><th>Diff</th><th>Count / value</th></tr>${diffRows.map(([k, v]) =>
                `<tr><td>${this._esc(k)}</td><td>${this._esc(v)}</td></tr>`).join("")}</table>`
            : '<p class="hint">No differences reported.</p>') +
          (reportRows.length
            ? `<table><tr><th>Report</th><th></th></tr>${reportRows.map(([k, v]) =>
                `<tr><td>${this._esc(k)}</td><td>${this._esc(v)}</td></tr>`).join("")}</table>` : "") +
          ((importResult.warnings || []).length
            ? `<p class="hint">Warnings: ${importResult.warnings.map((w) => this._esc(w)).join("; ")}</p>` : "") +
          this._geometryPriorHtml(importResult.geometry_priors,
            importResult.applied ? "Applied floorplan priors" : "Dry-run floorplan priors") +
          (importResult.config &&
            !(importResult.config.selected_area_ids || []).length
            ? `<p class="warn">Imported map matches no locating areas; ` +
              `applying it would leave the room HMM off.</p>` : "") +
          ((importResult.errors || []).length
            ? `<p class="error">Errors: ${importResult.errors.map((w) => this._esc(w)).join("; ")}</p>`
            : importResult.applied ? ""
            : `<div><button class="primary" data-action="map-import-apply">Apply import</button></div>`)
        : "");
  }

  _renderSetup() {
    const body = this.shadowRoot.getElementById("setup-body");
    if (!body) return;
    body.innerHTML = this._setupHtml();
    this._setupRenderedStep = this._setup.step;
  }

  _setupDirty() {
    this._setup.dirty = true;
    this._setup.message = null;
    const badge = this.shadowRoot.getElementById("setup-dirty");
    if (badge) badge.hidden = false;
  }

  _setupClick(event) {
    const btn = event.target.closest ? event.target.closest("[data-action]") : null;
    if (!btn) return;
    const s = this._setup;
    const action = btn.dataset.action;
    if (action === "setup-next") {
      s.errors = this._setupValidate(s.step);
      if (!s.errors.length && s.step < 4) s.step += 1;
      this._renderSetup();
      this._update();
    } else if (action === "setup-back") {
      s.errors = [];
      if (s.step > 1) s.step -= 1;
      this._renderSetup();
      this._update();
    } else if (action === "edge-add") {
      s.adjacency.push({ a: "", b: "", type: "door", confirmed: false });
      this._setupDirty();
      this._renderSetup();
    } else if (action === "edge-remove") {
      s.adjacency.splice(Number(btn.dataset.index), 1);
      this._setupDirty();
      this._renderSetup();
    } else if (action === "profile-add-atom") {
      s.profiles = s.profiles || [];
      if (!s.profiles.some((p) => p.id === "atom")) {
        s.profiles.push({ id: "atom", name: "ATOM proxy",
          rssi_offset_db: 34 });
      }
      this._setupDirty();
      this._renderSetup();
    } else if (action === "profile-remove") {
      const removed = (s.profiles || [])[Number(btn.dataset.index)];
      s.profiles.splice(Number(btn.dataset.index), 1);
      if (removed) {
        for (const p of s.proxies) {
          if (p.profile_id === removed.id) p.profile_id = "";
        }
      }
      this._setupDirty();
      this._renderSetup();
    } else if (action === "setup-discard") {
      if (!s.dirty || window.confirm("Discard unsaved setup changes?")) {
        s.loaded = false;
        this._loadLocatingConfig();
      }
    } else if (action === "setup-save") {
      this._saveSetup();
    } else if (action === "map-export") {
      this._exportMap();
    } else if (action === "map-import-btn") {
      this.shadowRoot.getElementById("setup-import-file").click();
    } else if (action === "map-import-apply") {
      this._importMap(false);
    }
  }

  _setupChange(event) {
    const el = event.target;
    const s = this._setup;
    if (el.id === "setup-import-file") {
      this._readImportFile(el.files && el.files[0]);
      return;
    }
    if (el.dataset.geometryEnabled) {
      if (s.geometrySettings) s.geometrySettings.enabled = el.checked;
      this._setupDirty();
      return;
    }
    if (el.dataset.area) {
      const id = el.dataset.area;
      s.selected = el.checked
        ? [...new Set([...s.selected, id])]
        : s.selected.filter((x) => x !== id);
      this._setupDirty();
      const count = this.shadowRoot.getElementById("setup-selected-count");
      if (count) count.textContent = String(s.selected.length);
      return;
    }
    if (el.dataset.edge != null) {
      const edge = s.adjacency[Number(el.dataset.edge)];
      if (!edge) return;
      edge[el.dataset.field] = el.dataset.field === "confirmed"
        ? el.checked : el.value;
      this._setupDirty();
      return;
    }
    if (el.dataset.proxy != null) {
      const proxy = s.proxies[Number(el.dataset.proxy)];
      if (!proxy) return;
      const field = el.dataset.field;
      if (field === "mode") {
        proxy.mode = el.value;
        proxy.room_ids = proxy.room_ids.slice(0, el.value === "intersection" ? 2 : 1);
        this._setupDirty();
        this._renderSetup();
      } else if (field === "room0" || field === "room1") {
        proxy.room_ids[field === "room0" ? 0 : 1] = el.value;
        this._setupDirty();
      } else if (field === "profile_id") {
        proxy.profile_id = el.value;
        this._setupDirty();
      }
    }
  }

  _setupInput(event) {
    const el = event.target;
    const s = this._setup;
    if (el.id === "setup-search") {
      s.search = el.value;
      const query = el.value.trim().toLowerCase();
      this.shadowRoot.querySelectorAll("[data-search]").forEach((row) => {
        row.style.display = !query || row.dataset.search.includes(query) ? "" : "none";
      });
      return;
    }
    if (el.dataset.geometry && s.geometrySettings) {
      s.geometrySettings[el.dataset.geometry] = el.value;
      this._setupDirty();
      return;
    }
    if (el.dataset.attenuation && s.geometrySettings) {
      s.geometrySettings.attenuation_db[el.dataset.attenuation] = el.value;
      this._setupDirty();
      return;
    }
    if (el.dataset.profile != null) {
      const profile = (s.profiles || [])[Number(el.dataset.profile)];
      if (profile) {
        profile[el.dataset.field] = el.value;
        this._setupDirty();
      }
      return;
    }
    if (el.dataset.proxy != null &&
        ["x", "y", "z", "rssi_offset_override_db"].includes(el.dataset.field)) {
      const proxy = s.proxies[Number(el.dataset.proxy)];
      if (proxy) {
        proxy[el.dataset.field] = el.value;
        this._setupDirty();
      }
    }
  }

  _setupConfigPayload() {
    const s = this._setup;
    const num = (v) => (v === "" || v == null ? null : Number(v));
    return {
      selected_area_ids: [...s.selected],
      adjacency: s.adjacency.map((e) => ({
        a: e.a, b: e.b, type: e.type, confirmed: Boolean(e.confirmed) })),
      // Backend mode is room|intersection; unknown fields are dropped
      // server-side, so send exactly the stored shape. Unplaced
      // proxies (empty selection / HMM off) are omitted, not sent
      // with an invalid room count.
      proxy_locations: s.proxies
        .filter((p) => p.room_ids.filter(Boolean).length ===
          (p.mode === "intersection" ? 2 : 1))
        .map((p) => ({
          proxy_id: p.proxy_id, mode: p.mode,
          room_ids: p.room_ids.filter(Boolean),
          x: num(p.x), y: num(p.y), z: num(p.z) })),
      proxy_adjustment_profiles: (s.profiles || []).map((profile) => ({
        id: profile.id, name: profile.name,
        rssi_offset_db: Number(profile.rssi_offset_db) })),
      proxy_adjustments: s.proxies
        .filter((p) => p.profile_id ||
          (p.rssi_offset_override_db !== "" &&
           p.rssi_offset_override_db != null))
        .map((p) => ({
          proxy_id: p.proxy_id,
          profile_id: p.profile_id || null,
          rssi_offset_override_db: num(p.rssi_offset_override_db) })),
      geometry_priors: s.geometrySettings ? {
        enabled: Boolean(s.geometrySettings.enabled),
        strength_windows: Number(s.geometrySettings.strength_windows),
        distance_scale: Number(s.geometrySettings.distance_scale),
        path_loss_exponent: Number(s.geometrySettings.path_loss_exponent),
        sigma_log10: Number(s.geometrySettings.sigma_log10),
        attenuation_db: Object.fromEntries(Object.entries(
          s.geometrySettings.attenuation_db || {}).map(([k, v]) => [k, Number(v)])),
      } : null,
      version: s.version == null ? 1 : s.version,
      updated_at: s.updatedAt || null,
    };
  }

  async _saveSetup() {
    const s = this._setup;
    s.errors = this._setupValidate(3);
    if (s.errors.length) {
      this._renderSetup();
      return;
    }
    if (!s.selected.length && !window.confirm(
      "No locating areas selected. Saving turns the room HMM off " +
      "and no room classification will run. Save anyway?")) {
      return;
    }
    this._busy = true;
    try {
      const result = await this._hass.callWS({
        type: "irk_enrollment/locating_save",
        config: this._setupConfigPayload(),
      });
      if (result && (result.config || result.selected_area_ids || result.areas)) {
        Object.assign(s, this._normalizeConfig(result));
      } else if (result && result.version != null) {
        s.version = result.version;
      }
      s.dirty = false;
      s.error = null;
      s.source = "backend";
      this._map.loaded = false;
      s.message = s.selected.length
        ? "Locating config saved."
        : "Locating config saved. Room HMM is off (no areas selected).";
    } catch (err) {
      s.errors = ["Save failed: " + ((err && err.message) || "unknown error")];
    }
    this._busy = false;
    this._renderSetup();
    this._update();
  }

  _downloadJson(filename, value) {
    const blob = new Blob(
      [typeof value === "string" ? value : JSON.stringify(value, null, 2)],
      { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.click();
    URL.revokeObjectURL(url);
  }

  async _exportMap() {
    const s = this._setup;
    try {
      const result = await this._hass.callWS({
        type: "irk_enrollment/map_export",
      });
      this._downloadJson("irk-house-map.json",
        (result && result.map_json) || (result && result.map) || result);
      s.message = "Map exported" +
        (result && result.source ? ` (source: ${result.source}).` : ".");
      s.errors = [];
    } catch (err) {
      s.errors = ["Export failed: " + ((err && err.message) || "unknown error")];
    }
    this._renderSetup();
  }

  async _readImportFile(file) {
    if (!file) return;
    const s = this._setup;
    try {
      s.importMapJson = await file.text();
      JSON.parse(s.importMapJson);
    } catch (err) {
      s.importMapJson = null;
      s.errors = ["Import file is not valid JSON."];
      s.importResult = null;
      this._renderSetup();
      return;
    }
    await this._importMap(true);
  }

  async _importMap(dryRun) {
    const s = this._setup;
    if (!s.importMapJson) return;
    try {
      const result = await this._hass.callWS({
        type: "irk_enrollment/map_import",
        map_json: s.importMapJson,
        dry_run: dryRun,
      });
      s.importResult = {
        dry_run: result ? result.dry_run : dryRun,
        applied: Boolean(result && result.applied),
        diff: (result && result.diff) || null,
        report: (result && result.report) || null,
        config: (result && result.config) || null,
        warnings: (result && result.warnings) || [],
        geometry_priors: (result && result.geometry_priors) || null,
        errors: (result && result.errors) || [],
      };
      s.errors = [];
      if (!dryRun && s.importResult.applied) {
        this._map.loaded = false;
        s.message = "Map imported.";
        s.dirty = false;
        s.loaded = false;
        await this._loadLocatingConfig();
        s.message = "Map imported.";
        s.step = 4;
      }
    } catch (err) {
      s.importResult = {
        diff: null, warnings: [],
        errors: [(err && err.message) || "Import failed"],
      };
    }
    this._renderSetup();
    this._update();
  }

  _updateCalibration(root) {
    const cal = this._calibration || {};
    const statusEl = root.getElementById("cal-status");
    if (!statusEl) return;
    if (!this._calibration) {
      statusEl.textContent = "Calibration unavailable.";
    }
    // Device/room options: refresh only on change and never while the
    // operator is interacting with those controls (focus rule).
    const focused = root.activeElement;
    const signature =
      (cal.devices || []).map((d) => d.device_label).join("|") +
      "||" +
      (cal.rooms || []).join("|");
    if (
      signature !== this._calibrationSignature &&
      !(focused && ["cal-device", "cal-room", "cal-spot"].includes(focused.id))
    ) {
      this._calibrationSignature = signature;
      const deviceSelect = root.getElementById("cal-device");
      const current = deviceSelect.value;
      deviceSelect.innerHTML = (cal.devices || [])
        .map(
          (d) =>
            `<option value="${d.index}">${this._esc(
              [d.person_label, d.device_label].filter(Boolean).join(" / ")
            )}</option>`
        )
        .join("");
      if (current) deviceSelect.value = current;
      root.getElementById("cal-room-options").innerHTML = (cal.rooms || [])
        .map((room) => `<option value="${this._esc(room)}"></option>`)
        .join("");
    }
    const active = cal.active_capture;
    statusEl.textContent = active
      ? `Capturing ${active.room} / ${active.spot}: ` +
        `${active.seconds_remaining}s left, ` +
        `${active.windows_collected} windows. Stay at the spot.`
      : cal.last_capture_error ||
        "No capture running. Start a capture at each spot.";
    root.getElementById("cal-start").disabled = Boolean(active) || this._busy;
    root.getElementById("cal-cancel").disabled = !active || this._busy;
    const sessionsEl = root.getElementById("cal-sessions");
    const sessions = cal.sessions || [];
    const html = sessions.length
      ? `<table><tr><th>Room</th><th>Spot</th><th>Windows</th>
           <th>Captured</th><th></th></tr>${sessions
          .map(
            (s) => `<tr><td>${this._esc(s.room)}</td>
              <td>${this._esc(s.spot)}</td><td>${s.windows}</td>
              <td>${this._esc((s.started_at || "").slice(0, 16).replace("T", " "))}</td>
              <td><button class="secondary" data-delete-session="${this._esc(s.id)}">Delete</button></td></tr>`
          )
          .join("")}</table>`
      : '<p class="hint">No calibration sessions yet.</p>';
    if (sessionsEl.innerHTML !== html) sessionsEl.innerHTML = html;
    for (const [id, content] of [
      ["cal-counts", this._calCountsHtml()],
      ["walk-checklist", this._walkChecklistHtml()],
    ]) {
      const el = root.getElementById(id);
      if (el && el.innerHTML !== content) el.innerHTML = content;
    }
    const summaryEl = root.getElementById("cal-summary");
    if (summaryEl) {
      const windows = (cal.devices || []).reduce(
        (sum, d) => sum + Object.values(d.calibration_counts || {})
          .reduce((a, b) => a + (Number(b) || 0), 0), 0);
      const summary = `<div class="grid">` +
        `<div class="tile"><div class="num">${sessions.length}</div><div class="lbl">Sessions</div></div>` +
        `<div class="tile"><div class="num">${windows}</div><div class="lbl">Windows</div></div>` +
        `<div class="tile"><div class="num">${(cal.rooms || []).length}</div><div class="lbl">HA areas</div></div>` +
        `<div class="tile"><div class="num">${cal.shadow_mode ? "Shadow" : "-"}</div><div class="lbl">Mode</div></div></div>`;
      if (summaryEl.innerHTML !== summary) summaryEl.innerHTML = summary;
    }
  }

  // Poll updates touch only status/locations/enrollment/button/page
  // nodes. Form inputs are never replaced, so focus survives polls.
  _update() {
    if (!this._shellRendered) return;
    const root = this.shadowRoot;
    const s = this._status || {};
    const active = Boolean(s.ceremony_state && s.ceremony_state !== "idle");
    const advertising =
      s.advertising === null || s.advertising === undefined
        ? "unknown"
        : s.advertising
          ? "on"
          : "off";
    const timeout =
      s.timeout_seconds_remaining == null
        ? "-"
        : `${Math.floor(s.timeout_seconds_remaining / 60)}:${String(
            s.timeout_seconds_remaining % 60
          ).padStart(2, "0")}`;
    const setText = (id, value) => {
      const el = root.getElementById(id);
      if (el && el.textContent !== value) el.textContent = value;
    };
    setText("st-state", this._stateLabel(s.ceremony_state));
    setText("st-station", s.station_available ? "available" : "unavailable");
    setText("st-advertising", advertising);
    setText("st-profile", s.profile || "-");
    setText(
      "st-pending",
      s.pending_person ? `${s.pending_person} / ${s.pending_device}` : "-"
    );
    setText("st-outcome", s.last_outcome || "-");
    setText("st-timeout", timeout);
    setText(
      "consent-label",
      s.consent_label || "The device owner agreed to this enrollment."
    );
    setText(
      "consent-scope",
      s.consent_scope ||
        "Home Assistant will store the device's IRK (Identity Resolving " +
          "Key) in Private BLE Device so Bermuda can detect which room " +
          "the device is in, in this home only. Home Assistant admins " +
          "and backups can recover the IRK. Deleting the Private BLE " +
          "Device entry stops tracking immediately, but does not rotate " +
          "the device's IRK."
    );
    const errorEl = root.getElementById("error");
    if (errorEl) {
      errorEl.hidden = !this._error;
      if (this._error) errorEl.textContent = this._error;
    }
    // Sections + subviews: toggle visibility only; selection
    // survives polls. Single-view sections hide the subview bar.
    this._section = this._sectionForTab(this._tab);
    for (const section of this._sections()) {
      const sBtn = root.getElementById(`section-btn-${section.id}`);
      if (sBtn) {
        const current = section.id === this._section;
        sBtn.setAttribute("aria-selected", String(current));
        sBtn.tabIndex = current ? 0 : -1;
      }
      for (const tab of section.tabs) {
        const panel = root.getElementById(`tab-${tab}`);
        if (panel) panel.hidden = tab !== this._tab;
        const btn = root.getElementById(`tab-btn-${tab}`);
        if (btn) {
          btn.hidden = section.id !== this._section;
          btn.setAttribute("aria-selected", String(tab === this._tab));
          btn.tabIndex = tab === this._tab ? 0 : -1;
        }
      }
    }
    const subtabs = root.getElementById("subtabs");
    if (subtabs) {
      const current = this._sections()
        .find((s) => s.id === this._section);
      subtabs.hidden = !current || current.tabs.length < 2;
    }
    setText("verification-help", s.verification_help || "");
    setText("verification-help-locations", s.verification_help || "");
    // Wizard pages + step indicator.
    for (let page = 1; page <= 4; page++) {
      const el = root.getElementById(`page-${page}`);
      if (el) el.hidden = page !== this._step;
    }
    root.querySelectorAll("#steps span").forEach((span) => {
      span.classList.toggle(
        "current",
        Number(span.dataset.step) === this._step
      );
    });
    const person = root.getElementById("person").value.trim();
    const device = root.getElementById("device").value.trim();
    const profile = root.getElementById("profile").value;
    const consentEl = root.getElementById("consent");
    const advertised =
      profile === "Heart Sensor" ? "IRK Capture" : "Logitech K380";
    const kind = root.getElementById("device-kind").value;
    const checklistEl = root.getElementById("setup-checklist");
    if (checklistEl) {
      const items = kind ? this._setupChecklist(kind) : [];
      const html = items.length
        ? "<p class=\"hint\">Setup checklist for " +
          this._esc(this._kindLabel(kind)) + ":</p>" +
          items.map((item, index) => {
            const key = kind + ":" + index;
            const checked = this._setupChecked[key] ? " checked" : "";
            return "<div class=\"consent\"><input type=\"checkbox\" " +
              "data-setup-check=\"" + this._esc(key) + "\"" + checked +
              "><label style=\"margin:0\">" + this._esc(item) +
              "</label></div>";
          }).join("")
        : "";
      if (checklistEl.innerHTML !== html) {
        checklistEl.innerHTML = html;
        checklistEl.querySelectorAll("[data-setup-check]").forEach((box) => {
          box.addEventListener("change", () => {
            this._setupChecked[box.dataset.setupCheck] = box.checked;
            this._update();
          });
        });
      }
    }
    const setupItems = kind ? this._setupChecklist(kind) : [];
    const setupDone = kind && setupItems.every(
      (_, index) => this._setupChecked[kind + ":" + index]);
    const setupSkip = root.getElementById("setup-skip");
    setText(
      "profile-hint",
      device
        ? `Suggested for this device: ${this._suggestProfile(device)}. ` +
            `Station will advertise as ${advertised}. ` +
            this._pairingInstructions(device, profile, kind || undefined)
        : ""
    );
    root.getElementById("next-1").disabled =
      !(person && device && profile && kind) || active || this._busy;
    setText("sum-person", person || "-");
    setText("sum-kind", this._kindLabel(kind));
    setText("sum-device", device || "-");
    setText("sum-profile", profile);
    setText("sum-advertised", advertised);
    root.getElementById("start").disabled =
      active || this._busy || !(consentEl && consentEl.checked) ||
      !(setupDone || (setupSkip && setupSkip.checked));
    root.getElementById("stop").disabled = !active || this._busy;
    // Wait page.
    const waiting = s.ceremony_state === "waiting_for_station";
    setText(
      "wait-title",
      waiting ? "Waiting for station" : "Pair the device now"
    );
    setText(
      "wait-detail",
      waiting
        ? "Profile change reboots the capture station. Advertising " +
            "turns on automatically when it comes back."
        : "Station is advertising. This page advances automatically " +
            "when the capture lands."
    );
    setText("wait-advertised", s.advertised_name || advertised);
    setText(
      "wait-pending",
      s.pending_person ? `${s.pending_person} / ${s.pending_device}` : "-"
    );
    setText(
      "wait-instructions",
      this._pairingInstructions(
        s.pending_device || device, s.pending_profile || profile)
    );
    // Verify page.
    const outcome = s.last_outcome || "";
    const retryOutcomes = [
      "advertising_timeout",
      "station_unavailable",
      "stopped",
      "mismatch_recapture",
      "private_ble_validation_failed",
    ];
    const failed =
      retryOutcomes.includes(outcome) ||
      outcome.startsWith("private_ble_validation_failed") ||
      (outcome.startsWith("private_ble_abort_") &&
        outcome !== "private_ble_abort_already_configured");
    setText(
      "verify-title",
      failed ? "Capture did not complete" : "Device enrolled"
    );
    setText(
      "verify-detail",
      s.last_person
        ? `${s.last_person} / ${s.last_device || ""}`
        : "No ceremony result yet."
    );
    setText("verify-outcome", outcome || "-");
    const retryValidationBtn = root.getElementById("retry-validation");
    if (retryValidationBtn) {
      retryValidationBtn.hidden = !s.validation_retry_available;
    }
    setText(
      "verify-verification",
      {
        verified:
          "Verified: the station confirmed the key resolves the " +
          "connecting address.",
        verified_by_tracking:
          "Verified by tracking: live tracking proves the IRK " +
          "resolves this device's rotating advertisements. Stronger " +
          "evidence than the station check during pairing.",
        unverified:
          "Paired, unverified: the station could not confirm during " +
          "pairing. Not a failure. This clears automatically once " +
          "the tracker reads home or Bermuda places the device, or " +
          "forget the pairing and run the ceremony again.",
        mismatch:
          "Mismatch: forget the pairing on the device and capture again.",
      }[s.last_verification] || s.last_verification || "-"
    );
    setText(
      "verify-private",
      s.private_ble_loaded ? "created and loaded" : "not loaded"
    );
    setText(
      "verify-tracker",
      s.tracker_home === null || s.tracker_home === undefined
        ? "unknown"
        : s.tracker_home
          ? "home"
          : "not home yet"
    );
    setText(
      "verify-bermuda",
      s.bermuda_sensors_present ? "present" : "not yet"
    );
    setText(
      "verify-guidance",
      outcome.startsWith("private_ble_validation_failed")
        ? "Private BLE could not validate the capture (irk_not_found " +
            "means no proxy saw a resolvable address for this key). " +
            "Wake the device, remove the sensor from Gear Tracker II, " +
            "keep it near a Bluetooth proxy, then Retry validation: " +
            "no recapture needed for 15 minutes. If Gear Tracker II " +
            "shows a memorized IRK Capture that errors on tap, clear " +
            "the stale bond before capturing again."
        : failed
        ? "Check station power and Wi-Fi, forget any partial pairing " +
            "on the device, then capture again."
        : s.bermuda_sensors_present
          ? "Bermuda is tracking this device; see the Device " +
              "Locations tab. Forget the pairing on the device."
          : "Bermuda area/distance sensors may take a few minutes to " +
              "appear. If they do not, select the device in Bermuda " +
              "Configure. Forget the pairing on the device."
    );
    // Locations + enrollments (targeted innerHTML, no form inputs).
    const locationsEl = root.getElementById("locations");
    if (locationsEl) {
      locationsEl.hidden = this._locView !== "list";
      const html = this._locationsHtml();
      if (locationsEl.innerHTML !== html) {
        const focused = root.activeElement;
        const restore = focused && locationsEl.contains(focused) &&
            focused.dataset && focused.dataset.locToggle
          ? `[data-loc-toggle="${CSS.escape(focused.dataset.locToggle)}"]`
          : focused && locationsEl.contains(focused) && focused.dataset &&
              focused.dataset.deviceDetailTab
            ? `[data-device-detail-tab="${CSS.escape(focused.dataset.deviceDetailTab)}"]`
            : null;
        locationsEl.innerHTML = html;
        if (restore) {
          const el = locationsEl.querySelector(restore);
          if (el) el.focus();
        }
      }
    }
    for (const view of ["list", "map"]) {
      const btn = root.getElementById(`loc-view-${view}`);
      if (btn) btn.setAttribute("aria-pressed", String(view === this._locView));
    }
    const mapEl = root.getElementById("map-view");
    if (mapEl) {
      mapEl.hidden = this._locView !== "map";
      // Redraw dots from fresh locations each poll, but never replace
      // the floor selector while it is being used.
      const focused = root.activeElement;
      if (this._locView === "map" &&
          !(focused && focused.id === "map-floor")) {
        const html = this._mapHtml();
        if (mapEl.innerHTML !== html) {
          // Replacing the focused control would drop focus to the
          // HA frontend (quick-search bug); restore it after.
          const restore = focused && mapEl.contains(focused)
            ? focused.id || (focused.dataset && focused.dataset.mapAction)
            : null;
          mapEl.innerHTML = html;
          if (restore) {
            const el = root.getElementById(restore) ||
              mapEl.querySelector(`[data-map-action="${restore}"]`);
            if (el) el.focus();
          }
        }
      }
    }
    const firstRunEl = root.getElementById("first-run");
    if (firstRunEl) {
      const html = this._firstRunHtml();
      if (firstRunEl.innerHTML !== html) firstRunEl.innerHTML = html;
    }
    setText("shadow-badge",
      !this._calibration || this._calibration.shadow_mode !== false
        ? "Shadow mode" : "Published");
    // Setup Wizard: pills + dirty badge only. The step body renders
    // on load/navigation/structural edits, never on a poll, so
    // unsaved edits and input focus survive refresh.
    root.querySelectorAll("#setup-steps span").forEach((span) => {
      span.classList.toggle(
        "current", Number(span.dataset.setupStep) === this._setup.step);
    });
    const dirtyEl = root.getElementById("setup-dirty");
    if (dirtyEl) dirtyEl.hidden = !this._setup.dirty;
    if (this._setup.loaded && this._setupRenderedStep === 0) {
      this._renderSetup();
    }
    this._updateCalibration(root);
    // Find Devices / Notifications: targeted, signature-guarded
    // updates; their shell form inputs are never replaced.
    this._updateFindDevices(false);
    this._updateNotifications(false);
    this._updateGuided(false);
    const rows = this._enrollments
      .map(
        (r) => `<tr>
          <td>${this._esc(r.person_label)}</td>
          <td>${this._esc(r.device_label)}</td>
          <td>${this._esc(r.profile || "-")}</td>
          <td>${this._esc((r.finished_at || r.started_at || "").slice(0, 10))}</td>
          <td>${this._esc(r.outcome)}</td>
          <td>${this._esc(this._verificationLabel(r.verification, r.verification_evidence))}</td>
        </tr>`
      )
      .join("");
    const enrollmentsEl = root.getElementById("enrollments");
    if (enrollmentsEl) {
      const html = rows
        ? `<table><tr><th>Person</th><th>Device</th><th>Profile</th>
             <th>Date</th><th>Outcome</th><th>Verification</th></tr>${rows}</table>`
        : '<p class="hint">No enrollments recorded yet.</p>';
      if (enrollmentsEl.innerHTML !== html) enrollmentsEl.innerHTML = html;
    }
  }
}

customElements.define("irk-enrollment-panel", IrkEnrollmentPanel);
