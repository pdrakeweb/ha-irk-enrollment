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
    this._checklistKind = null;
    this._ceremonyKind = null;
    this._renderedStep = 1;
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
    this._ota = {
      payload: null, loaded: false, loading: false, error: null,
      busy: false, message: null,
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
    this._confirmation = { settings: null, stats: null, loaded: false,
      error: null, signature: "" };
    this._guided = {
      payload: null, loaded: false, loading: false, error: null,
      message: null, view: "calibration", signature: "",
      dismissedRunId: null,
      pendingRender: false,
      form: {
        deviceIndex: 0, deviceIndexes: null, rooms: null,
        spots: ["center", "far corner", "occupied"], customSpot: "",
        duration: 30, settle: 10, carry: "pocket", door: "as_found",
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
    this._pollTimer = setInterval(() => this._refresh(), 2000);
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
    if (this._tab === "firmware") this._loadOta();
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
      { id: "setup", label: "Setup", tabs: ["setup", "firmware"] },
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

  // Plain-words history outcome. Unknown outcomes keep their raw
  // backend value; a missing outcome is unknown, never a success.
  _outcomeLabel(outcome) {
    const raw = String(outcome || "");
    if (!raw) return "Unknown (not recorded)";
    const known = {
      enrolled: "Enrolled",
      captured: "Captured (Private BLE not created)",
      private_ble_abort_already_configured: "Already enrolled",
      advertising_timeout: "Advertising timeout",
      station_unavailable: "Station unavailable",
      stopped: "Stopped",
      mismatch_recapture: "Mismatch - recapture needed",
    };
    if (known[raw]) return known[raw];
    if (raw.startsWith("private_ble_validation_failed"))
      return "Private BLE validation failed";
    if (raw.startsWith("private_ble_abort_"))
      return "Private BLE setup stopped";
    return raw;
  }

  _historyDate(value) {
    if (!value) return "Unknown";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "Unknown";
    return date.toLocaleString(undefined, {
      year: "numeric", month: "short", day: "numeric",
      hour: "numeric", minute: "2-digit",
    });
  }

  // Counts from the real history rows only. Verified + not verified
  // always equals records; enrolled is a subset of records.
  _enrollmentSummary(rows) {
    const list = Array.isArray(rows) ? rows : [];
    const verified = list.filter((r) =>
      ["verified", "verified_by_tracking"].includes(r.verification)
    ).length;
    return {
      records: list.length,
      enrolled: list.filter((r) =>
        ["enrolled", "private_ble_abort_already_configured"]
          .includes(r.outcome)).length,
      verified,
      notVerified: list.length - verified,
    };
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
      this._ceremonyKind =
        root.getElementById("device-kind").value || null;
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
        root.getElementById("cal-duration").value || 30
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
      waiting_for_station: "Switching station to capture mode",
      advertising: "Advertising - pair the device now",
    }[state] || state || "Unknown";
  }


  _setDeviceDetailTab(value, container, rerender) {
    const raw = String(value || "");
    const cut = raw.lastIndexOf("|");
    const key = cut < 0 ? "" : raw.slice(0, cut);
    const tab = cut < 0 ? "" : raw.slice(cut + 1);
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
      el.dataset.deviceDetailTab.slice(0,
        el.dataset.deviceDetailTab.lastIndexOf("|")) ===
        current.dataset.deviceDetailTab.slice(0,
          current.dataset.deviceDetailTab.lastIndexOf("|")));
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
        /* Compact layout: counts are one stat strip, lists are
           dense rows/tables. No card or chip per item. */
        .stat-strip { display: flex; flex-wrap: wrap; gap: 4px 18px;
          margin: 8px 0; padding: 8px 10px; border: 1px solid
          var(--divider-color); border-radius: 8px;
          background: var(--secondary-background-color);
          font-variant-numeric: tabular-nums; }
        .stat-strip .stat b { font-size: 17px; font-weight: 700; }
        .stat-strip .stat span { color: var(--secondary-text-color);
          font-size: 12px; margin-left: 5px; }
        .compact-table { width: 100%; border-collapse: collapse;
          font-variant-numeric: tabular-nums; }
        .compact-table th, .compact-table td { padding: 6px 8px;
          text-align: left; border-bottom: 1px solid
          var(--divider-color); vertical-align: middle; }
        .compact-table th { font-size: 11px; text-transform: uppercase;
          color: var(--secondary-text-color); }
        .compact-table .num { text-align: right; }
        .compact-table tr.selected td {
          background: var(--secondary-background-color); }
        .compact-scroll { overflow-x: auto; }
        .compact-scroll:focus-visible { outline: 2px solid
          var(--primary-color); outline-offset: 1px; }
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
        .table-wrap:focus-visible { outline: 2px solid var(--primary-color);
          outline-offset: 1px; }
        .table-wrap table { min-width: 900px; }
        .table-wrap table.proxy-table { min-width: 820px;
          font-variant-numeric: tabular-nums; }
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
        .device-detail, .signal-chart, .signal-row, .signal-kpis,
        .room-diagram, .instrument-grid { min-width: 0; max-width: 100%;
          box-sizing: border-box; }
        .device-detail-title, .device-detail-sub, .signal-kpi .v,
        .signal-val { overflow-wrap: anywhere; }
        .find-table { table-layout: fixed; }
        .find-table td, .find-table th { min-width: 0;
          overflow-wrap: anywhere; }
        .setup-section { border: 1px solid var(--divider-color);
          border-radius: 10px; padding: 12px; margin: 12px 0;
          background: var(--secondary-background-color); }
        .setup-section h3 { margin-top: 0; }
        @media (max-width: 620px) {
          .content { padding: 8px; }
          .card { padding: 10px; box-sizing: border-box; }
          .device-detail-title { font-size: 24px; }
          .signal-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
          .signal-kpi { padding: 8px; min-width: 0; }
          .signal-kpi .v { font-size: 18px; }
          .signal-row { grid-template-columns: minmax(0, 1fr) auto;
            grid-template-areas: "who val" "track track"; gap: 4px 8px; }
          .signal-who { grid-area: who; }
          .signal-val { grid-area: val; }
          .signal-track { grid-area: track; width: 100%; }
          .signal-axis { grid-template-columns: 1fr; }
          .signal-axis > div:first-child, .signal-axis > div:last-child {
            display: none; }
          .instrument-table th:nth-child(4),
          .instrument-table td:nth-child(4),
          .instrument-table th:nth-child(6),
          .instrument-table td:nth-child(6),
          .instrument-table th:nth-child(8),
          .instrument-table td:nth-child(8) { display: none; }
          .room-section .find-table > tbody > tr:not(.find-detail)
            > td:first-child { white-space: normal; }
          /* Proxy Health: primary separate signals fit the phone;
             diagnostics columns return on wider screens. */
          .table-wrap table.proxy-table { min-width: 0; font-size: 12px; }
          .proxy-table th, .proxy-table td { padding: 6px 4px; }
          .proxy-table .col-secondary { display: none; }
          .instrument-grid { grid-template-columns: 1fr; }
          .profile-table { font-size: 12px; }
          .profile-table th, .profile-table td { padding: 6px 3px; }
          .profile-table input { width: 52px; min-width: 0; }
          .profile-table button { padding: 5px 6px; }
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
        .search-field { display: flex; gap: 6px; align-items: stretch; }
        .search-field input[type="search"] { flex: 1 1 auto;
          min-width: 0; min-height: 44px; font-size: 16px; }
        .search-clear { margin: 0; flex: 0 0 auto; min-width: 44px;
          min-height: 44px; padding: 0 12px; }
        .find-list { list-style: none; margin: 4px 0 0; padding: 0; }
        .find-item { border-bottom: 1px solid var(--divider-color); }
        .find-item:first-child { border-top: 1px solid var(--divider-color); }
        .find-row { display: grid; width: 100%; box-sizing: border-box;
          grid-template-columns: auto minmax(0, 1fr) auto auto;
          gap: 4px 12px; align-items: center; margin: 0;
          min-height: 56px; padding: 8px 4px; text-align: left;
          background: transparent; color: var(--primary-text-color);
          border-radius: 0; font-size: 14px; }
        .find-row:hover { background: var(--secondary-background-color); }
        .find-row:focus-visible { outline: 2px solid var(--primary-color);
          outline-offset: -2px; }
        .find-primary { font-weight: 600; overflow-wrap: anywhere; }
        .find-secondary { display: block; margin-top: 2px;
          color: var(--secondary-text-color); font-size: 12px;
          overflow-wrap: anywhere; }
        .find-signal { text-align: right; font-variant-numeric: tabular-nums;
          overflow-wrap: anywhere; }
        .find-signal .sub { text-align: right; }
        .find-chevron { color: var(--secondary-text-color); font-size: 16px; }
        .find-row .dot { margin-right: 0; }
        .dot.stale { background: var(--warning-color, #f59e0b); }
        .find-detail { background: var(--secondary-background-color);
          padding: 4px 12px 12px; }
        .find-ring { margin: 8px 0 0; min-height: 44px; }
        @media (max-width: 620px) {
          .search-row { max-width: none; }
          .find-row { padding: 8px 2px; }
          .find-detail { padding: 4px 6px 10px; }
        }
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
        .room-sections { display: grid; gap: 8px; }
        .room-section { border: 1px solid var(--divider-color);
          border-radius: 8px; padding: 8px 12px;
          background: var(--card-background-color); }
        .room-section.empty { opacity: 0.85; border-style: dashed; }
        .room-section-head { display: flex; justify-content: space-between;
          gap: 10px; align-items: baseline; margin-bottom: 4px;
          flex-wrap: wrap; }
        .room-section-head h3 { font-size: 17px; margin: 0;
          min-width: 0; overflow-wrap: anywhere; }
        .room-section-head .badge { flex: none; }
        .room-empty { color: var(--secondary-text-color); margin: 4px 0; }
        .device-name { display:inline-block; max-width:calc(100% - 52px); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; vertical-align:middle; }
        .loc-signal-bar { height:6px; border-radius:3px; background:var(--divider-color); margin:4px 0; overflow:hidden; }
        .loc-signal-bar>div { height:100%; background:var(--primary-color); }
        .empty-chips { display:flex; flex-wrap:wrap; gap:6px; margin:8px 0; }
        .empty-chip { border:1px solid var(--divider-color); border-radius:999px; padding:3px 9px; font-size:12px; color:var(--secondary-text-color); }
        .status-strip { display:flex; flex-wrap:wrap; gap:6px 18px; font-size:13px; }
        .status-strip b { font-variant-numeric:tabular-nums; }

        .room-section button[data-loc-toggle] { min-width: 40px;
          min-height: 40px; }
        @media (max-width: 620px) {
          .room-section { padding: 8px; }
          .room-section-head h3 { font-size: 16px; }
        }
        .rule-flow { display: grid; gap: 12px; }
        .rule-card { border: 1px solid var(--divider-color);
          border-radius: 12px; padding: 12px;
          background: var(--card-background-color); }
        .rule-flow-line { display: flex; align-items: stretch; gap: 8px;
          overflow-x: auto; padding: 4px 0 10px; }
        .rule-node { flex: 1 1 130px; min-width: 118px;
          border: 1px solid var(--divider-color); border-radius: 10px;
          padding: 10px; background: var(--secondary-background-color); }
        .rule-node .k { font-size: 11px; text-transform: uppercase;
          color: var(--secondary-text-color); }
        .rule-node .v { font-size: 16px; font-weight: 650;
          overflow-wrap: anywhere; }
        .rule-arrow { align-self: center; font-size: 22px;
          color: var(--secondary-text-color); }
        .rule-state { font-size: clamp(34px, 7vw, 56px); line-height: 1;
          font-weight: 800; letter-spacing: -0.03em; }
        .rule-state.off { color: var(--secondary-text-color); }
        .rule-state.on { color: var(--success-color, #43a047); }
        .rule-card-head { display: flex; justify-content: space-between;
          gap: 12px; align-items: start; flex-wrap: wrap; }
        /* Grid/flex min-content must not blow the card past a
           phone viewport; the flow line scrolls inside instead. */
        .rule-flow > * { min-width: 0; }
        .rule-state-wrap { margin-left: auto; text-align: right; }
        .cal-diagram { border: 1px solid var(--divider-color);
          border-radius: 8px; padding: 10px 12px; margin: 10px 0;
          background: var(--card-background-color); }
        .cal-room-table { min-width: 560px; }
        .cal-room-table .cal-room { margin: 0; padding: 6px 8px;
          min-height: 40px; background: transparent; border: 0;
          border-radius: 6px; color: var(--primary-text-color);
          font-weight: 650; text-align: left; }
        .cal-room-table .cal-room:hover {
          background: var(--secondary-background-color); }
        .cal-room-table .cal-room[aria-pressed="true"] {
          color: var(--primary-color);
          box-shadow: inset 3px 0 0 var(--primary-color); }
        .cal-room-table .th-short { display: none; }
        @media (max-width: 620px) {
          .cal-room-table .th-short { display: inline; }
        }
        .cal-room-table input[type="checkbox"] { width: 20px;
          height: 20px; vertical-align: middle; }
        .cal-selected-detail { margin-top: 8px; font-size: 13px;
          color: var(--secondary-text-color); }
        .cal-selected-detail b { color: var(--primary-text-color); }
        .cal-progress { min-width: 150px; }
        .cal-progress .bar { min-width: 110px; }
        @media (max-width: 620px) {
          .cal-progress { min-width: 104px; }
          .cal-progress .bar { min-width: 84px; }
        }
        .cal-connections { margin-top: 6px; }
        .cal-connections summary { min-height: 32px; }
        .room-schematic-wrap { margin-top: 10px; }
        .room-schematic { position: relative; max-width: 720px;
          aspect-ratio: 16 / 10; margin: 8px auto; border: 3px solid
          var(--secondary-text-color); border-radius: 6px;
          background: var(--secondary-background-color); }
        .room-schematic .edge-label { position: absolute;
          font-size: 11px; color: var(--secondary-text-color);
          text-transform: uppercase; letter-spacing: .06em; }
        .spot-marker { position: absolute; transform: translate(-50%,-50%);
          min-width: 74px; min-height: 40px; padding: 4px 6px;
          border-radius: 999px; border: 2px solid
          var(--secondary-text-color); background:
          var(--card-background-color); color: var(--primary-text-color);
          font-size: 12px; font-weight: 650; line-height: 1.15; }
        .spot-marker .sub { display: block; font-weight: 500; }
        .spot-marker.measured { border-color: var(--success-color,#43a047);
          box-shadow: inset 0 0 0 2px var(--success-color,#43a047); }
        .spot-marker.skipped { border-color: var(--warning-color,#f59e0b);
          box-shadow: inset 0 0 0 2px var(--warning-color,#f59e0b); }
        .spot-marker.missing { border-style: dashed; }
        .spot-marker.transition { min-width: 64px; border-radius: 6px; }
        .schematic-legend { display: flex; gap: 14px; flex-wrap: wrap;
          justify-content: center; font-size: 12px;
          color: var(--secondary-text-color); }
        @media (max-width: 620px) {
          .spot-marker { min-width: 58px; font-size: 10px; padding: 3px; }
          .room-schematic { aspect-ratio: 4 / 3; }
        }
        .cal-result-banner { border: 1px solid var(--divider-color);
          border-left: 4px solid var(--primary-color); border-radius: 8px;
          padding: 10px 12px; margin: 10px 0;
          background: var(--secondary-background-color); }
        .cal-result-banner.ok { border-left-color:
          var(--success-color, #43a047); }
        .cal-result-banner.warn-banner { border-left-color:
          var(--warning-color, #f59e0b); }
        .cal-result-banner h3 { margin-top: 0; font-size: 17px; }
        @media (max-width: 620px) {
          .cal-room-table { min-width: 0; font-size: 12px; }
          .cal-room-table .col-floor, .cal-room-table .col-last,
          .cal-room-table .col-conn {
            display: none; }
          .cal-room-table th, .cal-room-table td { padding: 5px 4px; }
          .cal-room-table .cal-room { padding: 6px 4px; }
          .cal-room-table .th-full { display: none; }
        }
        .guided-instruction { font-size: 22px; font-weight: 650;
          line-height: 1.3; margin: 12px 0; }
        .guided-countdown { font-size: 34px; font-weight: 700;
          font-variant-numeric: tabular-nums; margin: 8px 0; }
        .guided-actions { display: flex; gap: 10px; flex-wrap: wrap;
          margin: 14px 0; position: sticky; bottom: 0; z-index: 5;
          padding: 10px 0 calc(10px + env(safe-area-inset-bottom, 0px));
          background: var(--card-background-color);
          border-top: 1px solid var(--divider-color); }
        .guided-actions button { min-height: 56px; min-width: 150px;
          flex: 1 1 180px; }
          font-size: 16px; margin: 0; }
        .guided-checks { display: grid; margin: 6px 0;
          border-top: 1px solid var(--divider-color); }
        .guided-checks label { display: flex; gap: 8px; align-items: center;
          border-bottom: 1px solid var(--divider-color);
          padding: 7px 4px; margin: 0; color: var(--primary-text-color);
          font-size: 14px; min-height: 40px; box-sizing: border-box; }
        .guided-checks .sub { display: inline; margin-left: auto;
          text-align: right; }
        .guided-spots { display: flex; flex-wrap: wrap; gap: 0 18px;
          border-top: 0; }
        .guided-spots label { border-bottom: 0; }
        .guided-checks input { width: 20px; height: 20px; }
        /* Setup Wizard (HA-native): step strip with real per-step
           counts, progress bar, list rows, footer nav. */
        .setup-steps { display: grid; grid-template-columns: repeat(4, 1fr);
          gap: 6px; margin: 0 0 8px; }
        .setup-steps button { margin: 0; padding: 10px; min-height: 64px;
          text-align: left; border-radius: 10px;
          background: var(--secondary-background-color);
          color: var(--secondary-text-color);
          border: 1px solid var(--divider-color); }
        .setup-steps button.current { background: var(--card-background-color);
          color: var(--primary-text-color);
          border: 2px solid var(--primary-color); }
        .setup-steps button.done { color: var(--primary-text-color); }
        .setup-step-num { display: inline-flex; align-items: center;
          justify-content: center; width: 22px; height: 22px;
          border-radius: 50%; margin-right: 6px; font-size: 12px;
          font-weight: 700; background: var(--divider-color);
          color: var(--primary-text-color); }
        .setup-steps button.current .setup-step-num {
          background: var(--primary-color);
          color: var(--text-primary-color, #fff); }
        .setup-steps button.done .setup-step-num {
          background: var(--success-color, #43a047);
          color: var(--text-primary-color, #fff); }
        .setup-step-label { font-weight: 650; font-size: 13px; }
        .setup-step-detail { display: block; margin-top: 4px;
          font-size: 12px; color: var(--secondary-text-color); }
        .setup-progress { height: 6px; border-radius: 3px; overflow: hidden;
          background: var(--secondary-background-color);
          border: 1px solid var(--divider-color); margin: 0 0 12px; }
        .setup-progress > div { height: 100%; width: 25%;
          background: var(--primary-color); }
        .setup-nav { display: flex; gap: 8px; flex-wrap: wrap;
          align-items: center; margin-top: 16px;
          padding-top: 12px; border-top: 1px solid var(--divider-color); }
        .setup-nav button { margin: 0; min-height: 44px; }
        .setup-nav .spacer { flex: 1 1 auto; }
        .setup-step-count { font-size: 13px;
          color: var(--secondary-text-color); }
        .setup-table-wrap { overflow-x: auto; }
        .setup-table-wrap table { min-width: 560px; }
        .setup-proxy { border-bottom: 1px solid var(--divider-color);
          padding: 4px 2px; margin: 0;
          background: var(--card-background-color); }
        .setup-proxy > summary { cursor: pointer; min-height: 44px;
          display: flex; gap: 8px; align-items: center; flex-wrap: wrap;
          font-weight: 650; color: var(--primary-text-color); }
        .setup-proxy > summary .hint { font-weight: 400; }
        .setup-proxy-body { padding: 4px 0 10px; }
        #tab-setup input, #tab-setup select { min-height: 40px; }
        #tab-setup .area-list label { min-height: 44px; padding: 2px 6px;
          border-radius: 8px; margin: 0; }
        #tab-setup .area-list label.selected {
          background: var(--secondary-background-color); }
        #tab-setup .area-list input[type="checkbox"] { width: 20px;
          height: 20px; flex: 0 0 auto; }
        #tab-setup td input[type="checkbox"] { width: 20px; height: 20px; }
        #tab-setup [data-setup-title]:focus,
        #tab-setup [data-setup-errors]:focus { outline: 2px solid
          var(--primary-color); outline-offset: 2px; }
        @media (max-width: 620px) {
          .setup-steps { grid-template-columns: repeat(2, 1fr); }
          .setup-nav .primary { flex: 1 1 160px; }
          #tab-setup input, #tab-setup select { font-size: 16px; }
        }
        .status-done { color: var(--success-color, #43a047); }
        .status-current { font-weight: 700; }
        .status-skipped, .status-error { color: var(--error-color, #db4437); }
        /* Enrollment only: 44px touch targets, no iOS input zoom,
           history scrolls inside its card on narrow screens. */
        #tab-wizard button, #tab-enrollments button { min-height: 44px; }
        #tab-wizard input[type="text"], #tab-wizard select {
          min-height: 44px; font-size: 16px; }
        #tab-wizard .consent input { width: 20px; height: 20px;
          flex: 0 0 auto; }
        #tab-wizard .consent label { cursor: pointer; }
        #tab-wizard .steps span[aria-current="step"] {
          background: var(--primary-color);
          color: var(--text-primary-color, #fff);
          border-color: transparent; }
        #tab-wizard h3:focus, #tab-wizard .big:focus {
          outline: 2px solid var(--primary-color); outline-offset: 2px; }
        .history-wrap { overflow-x: auto; }
        .history-wrap table { min-width: 640px; }
        .history-wrap caption { text-align: left; font-size: 12px;
          color: var(--secondary-text-color); padding: 4px 8px; }
        @media (max-width: 620px) {
          #tab-wizard .steps span { flex: 1 1 40%; text-align: center; }
          #tab-wizard table th { width: 38%; }
        }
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
          <button role="tab" id="tab-btn-firmware" data-tab="firmware" data-section="setup"
            aria-controls="tab-firmware" aria-selected="false" tabindex="-1" hidden>Station Firmware</button>
          <button role="tab" id="tab-btn-notifications" data-tab="notifications" data-section="notifications"
            aria-controls="tab-notifications" aria-selected="false" tabindex="-1" hidden>Room Notifications</button>
        </div>
      </header>
      <main class="content">
      <div class="card">
        <div class="status-strip" aria-label="Status">
          <span>Status <b id="st-state">-</b></span>
          <span>Station <b id="st-station">-</b></span>
          <span>Advertising <b id="st-advertising">-</b></span>
          <span>Profile <b id="st-profile">-</b></span>
          <span>Pending <b id="st-pending">-</b></span>
          <span>Last outcome <b id="st-outcome">-</b></span>
        </div>
        <div class="error" id="error" role="alert" hidden></div>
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
          <label for="find-search">Search person, device, room, or proxy</label>
          <div class="search-field">
            <input id="find-search" type="search" autocomplete="off"
              enterkeyhint="search" aria-controls="find-results"
              aria-describedby="find-status"
              placeholder="Search person, device, room, or proxy">
            <button type="button" class="secondary search-clear"
              id="find-clear" aria-label="Clear search" hidden>Clear</button>
          </div>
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
        <details><summary>What each column means</summary>
          <p>Connected: scanner registered with Home Assistant
          Bluetooth. Last BLE advertisement: any Bluetooth device,
          stationary sensors included. Last tracked device: a
          consented person-device only, so no tracked device nearby
          is not a fault. Devices heard counts distinct Bluetooth
          devices in the labeled window. Unknown means that signal
          is unavailable; No record means nothing has been recorded
          since tracking started. Neither means offline.</p>
        </details>
      </div>
      <div class="card" role="tabpanel" id="tab-calibration"
        aria-labelledby="tab-btn-calibration" hidden>
        <h2>Room calibration (shadow mode)</h2>
        <details><summary>Capture protocol</summary>
          <p>Calibrate 3 spots per room, 30 seconds each: room center,
          far corner, and occupied — where you normally sit or stand
          (desk chair, couch, bedside, counter). Wait 10 seconds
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
          <option value="15">15 seconds</option>
          <option value="20">20 seconds</option>
          <option value="30" selected>30 seconds</option>
          <option value="45">45 seconds</option>
          <option value="60">60 seconds</option>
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
        <h2>Setup Wizard <span class="badge" id="setup-done-pill" hidden></span>
          <span class="badge" id="setup-dirty" hidden>Unsaved changes</span></h2>
        <div class="setup-steps" id="setup-steps" role="group"
          aria-label="Setup steps">
          <button type="button" data-setup-step="1">
            <span class="setup-step-num">1</span><span class="setup-step-label">Locating areas</span>
            <span class="setup-step-detail" data-setup-detail="1">Loading</span></button>
          <button type="button" data-setup-step="2">
            <span class="setup-step-num">2</span><span class="setup-step-label">Room connections</span>
            <span class="setup-step-detail" data-setup-detail="2">Loading</span></button>
          <button type="button" data-setup-step="3">
            <span class="setup-step-num">3</span><span class="setup-step-label">Proxy locations</span>
            <span class="setup-step-detail" data-setup-detail="3">Loading</span></button>
          <button type="button" data-setup-step="4">
            <span class="setup-step-num">4</span><span class="setup-step-label">Review and save</span>
            <span class="setup-step-detail" data-setup-detail="4">Loading</span></button>
        </div>
        <div class="setup-progress" role="progressbar" id="setup-progress"
          aria-label="Setup step" aria-valuemin="1" aria-valuemax="4"
          aria-valuenow="1"><div id="setup-progress-fill"></div></div>
        <div id="setup-body"><p class="hint">Loading locating config.</p></div>
      </div>
      <div class="card wide" role="tabpanel" id="tab-firmware"
        aria-labelledby="tab-btn-firmware" hidden>
        <h2>Station Firmware</h2>
        <p class="status-line" id="ota-status" role="status"></p>
        <div id="ota-body"><p class="hint">Loading firmware status.</p></div>
        <details><summary>How pair updates work</summary>
          <p>The station carries a proxy image and a capture image in
          two partitions. An update installs the proxy image first,
          verifies the station returns, then installs the capture
          image and verifies again. Preflight checks run before each
          upload; any failed check stops the update. Stage the pair
          (manifest.json plus both images, optional rollback folder)
          in the pair directory shown above.</p>
        </details>
      </div>
      <div class="card wide" role="tabpanel" id="tab-notifications"
        aria-labelledby="tab-btn-notifications" hidden>
        <h2>Notifications <span class="badge" id="notif-default">Default off</span></h2>
        <p class="status-line" id="notif-banner">Notifications are off until a rule is enabled.</p>
        <p class="status-line" id="notif-status" role="status"></p>
        <h3>Calibration confirmation</h3>
        <div id="confirm-body"><p class="hint">Loading.</p></div>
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
        <div class="steps" id="steps" aria-label="Enrollment progress">
          <span data-step="1">1 Select</span>
          <span data-step="2">2 Confirm authorization</span>
          <span data-step="3">3 Start and pair</span>
          <span data-step="4">4 Verify connection</span>
        </div>
        <p class="status-line" id="wizard-status" role="status"></p>
        <div id="page-1">
          <h3 id="page-1-title" tabindex="-1">Select device</h3>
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
          <p class="hint" id="next-hint"></p>
          <button type="button" class="primary" id="next-1"
            aria-describedby="next-hint profile-hint">Next</button>
        </div>
        <div id="page-2" hidden>
          <h3 id="page-2-title" tabindex="-1">Confirm authorization</h3>
          <table>
            <tr><th>Person</th><td id="sum-person">-</td></tr>
            <tr><th>Device kind</th><td id="sum-kind">-</td></tr>
            <tr><th>Device</th><td id="sum-device">-</td></tr>
            <tr><th>Profile</th><td id="sum-profile">-</td></tr>
            <tr><th>Pairs as</th><td id="sum-advertised">-</td></tr>
          </table>
          <label>Owner consent (required)</label>
          <div class="consent">
            <input id="consent" type="checkbox" aria-describedby="consent-scope">
            <label for="consent" id="consent-label" style="margin:0">The device owner agreed to this enrollment.</label>
          </div>
          <p class="hint" id="consent-scope"></p>
          <div class="consent">
            <input id="setup-skip" type="checkbox" aria-describedby="start-hint">
            <label for="setup-skip" style="margin:0">Skip setup checklist (pairing may fail if the device is not ready)</label>
          </div>
          <p class="hint" id="start-hint">Start stays disabled until consent is checked. It also needs the setup checklist done or explicitly skipped.</p>
          <button type="button" class="secondary" id="back-2">Back</button>
          <button type="button" class="primary" id="start"
            aria-describedby="start-hint">Start ceremony</button>
        </div>
        <div id="page-3" hidden>
          <p class="big" id="wait-title" tabindex="-1">Preparing station</p>
          <p id="wait-detail" class="hint"></p>
          <table>
            <tr><th>Pair with</th><td id="wait-advertised">-</td></tr>
            <tr><th>For</th><td id="wait-pending">-</td></tr>
            <tr><th>Advertising timeout</th><td id="st-timeout">-</td></tr>
          </table>
          <p class="hint" id="wait-instructions"></p>
          <button type="button" class="secondary" id="stop">Stop ceremony</button>
        </div>
        <div id="page-4" hidden>
          <p class="big" id="verify-title" tabindex="-1">Result</p>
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
          <button type="button" class="secondary" id="retry-validation" hidden>Retry validation (no recapture)</button>
          <button type="button" class="secondary" id="retry">Capture again</button>
          <button type="button" class="primary" id="done">Done</button>
        </div>
      </div>
      <div class="card" role="tabpanel" id="tab-enrollments"
        aria-labelledby="tab-btn-enrollments" hidden>
        <h2>Enrollments / History</h2>
        <div id="enrollments-summary"></div>
        <div id="enrollments"><p class="hint">No enrollments recorded yet.</p></div>
        <p class="hint">Newest first. Unknown means not recorded, not
          a success or a failure.</p>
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
      if (tab === "firmware") this._loadOta();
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
      this._ceremonyKind = null;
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
    root.getElementById("setup-steps").addEventListener("click", (event) => {
      const btn = event.target.closest
        ? event.target.closest("[data-setup-step]") : null;
      if (btn) this._setupGoto(Number(btn.dataset.setupStep));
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
      const calSpot = event.target.closest
        ? event.target.closest("[data-cal-spot]") : null;
      if (calSpot) {
        this._calSpotClick(calSpot.dataset.calArea,
          calSpot.dataset.calSpot);
        return;
      }
      const calTransition = event.target.closest
        ? event.target.closest("[data-cal-transition]") : null;
      if (calTransition) {
        this._guided.view = "transition";
        this._guided.form.startArea =
          calTransition.dataset.calTransition;
        this._updateGuided(true);
        return;
      }
      const calRoom = event.target.closest
        ? event.target.closest("[data-cal-room]") : null;
      if (calRoom) {
        this._calRoomClick(calRoom.dataset.calRoom);
        return;
      }
      const selfBtn = event.target.closest
        ? event.target.closest("[data-self-action]") : null;
      if (selfBtn) {
        this._selfAction(selfBtn.dataset.selfAction,
          selfBtn.dataset.selfBatch || null);
        return;
      }
      const dismissBtn = event.target.closest
        ? event.target.closest("[data-guided-dismiss-result]") : null;
      if (dismissBtn) {
        this._guided.dismissedRunId =
          dismissBtn.dataset.guidedDismissResult;
        this._updateGuided(true);
        return;
      }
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
      if (event.target.id === "self-enabled") {
        const settings = {
          ...(((this._guided.payload || {}).self_calibration || {})
            .settings || {}),
          enabled: event.target.checked,
        };
        this._selfCall(
          { type: "irk_enrollment/self_calibration_save", settings },
          event.target.checked
            ? "Self-calibration recording on (shadow)."
            : "Self-calibration recording off.");
        return;
      }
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
    root.getElementById("find-search").addEventListener("keydown", (event) => {
      if (event.key === "Escape" && event.target.value) {
        event.preventDefault();
        this._clearFindSearch();
      } else if (event.key === "ArrowDown") {
        const first = root.querySelector("[data-find-toggle]");
        if (first) { event.preventDefault(); first.focus(); }
      }
    });
    root.getElementById("find-clear").addEventListener("click", () => {
      this._clearFindSearch();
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
      if (event.target.closest &&
          event.target.closest("[data-find-clear]")) {
        this._clearFindSearch();
        return;
      }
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
      // List navigation: Up/Down/Home/End between device rows.
      const row = event.target.closest
        ? event.target.closest("[data-find-toggle]") : null;
      if (!row) return;
      const rows = [...root.querySelectorAll("[data-find-toggle]")];
      const index = rows.indexOf(row);
      let next = null;
      if (event.key === "ArrowDown") next = rows[index + 1];
      else if (event.key === "ArrowUp") {
        next = index > 0 ? rows[index - 1]
          : root.getElementById("find-search");
      } else if (event.key === "Home") next = rows[0];
      else if (event.key === "End") next = rows[rows.length - 1];
      if (next) { event.preventDefault(); next.focus(); }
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
    root.getElementById("confirm-body").addEventListener("change", () =>
      this._saveConfirmation());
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
    root.getElementById("ota-body").addEventListener("click", (event) => {
      const btn = event.target.closest
        ? event.target.closest("[data-ota-action]") : null;
      if (!btn || btn.disabled) return;
      if (btn.dataset.otaAction === "preflight") this._otaPreflight();
      if (btn.dataset.otaAction === "install") this._otaInstall();
      if (btn.dataset.otaAction === "fetch") this._otaFetch();
    });
    root.getElementById("done").addEventListener("click", () => {
      this._step = 1;
      this._ceremonyKind = null;
      this._tab = "locations";
      root.getElementById("consent").checked = false;
      this._update();
      const tabBtn = root.getElementById("tab-btn-locations");
      if (tabBtn) tabBtn.focus();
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

  _statStrip(items) {
    return `<div class="stat-strip">` + items.map(([value, label]) =>
      `<span class="stat"><b>${value}</b><span>${label}</span></span>`
    ).join("") + `</div>`;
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
      distance: r.floor_corrected_ft != null ? r.floor_corrected_ft
        : r.debounced_ft != null ? r.debounced_ft : r.distance_ft,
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


  async _loadOta() {
    const ota = this._ota;
    if (!this._hass || ota.loading) return;
    ota.loading = true;
    try {
      ota.payload = await this._hass.callWS({
        type: "irk_enrollment/ota_status",
      });
      ota.error = null;
    } catch (err) {
      ota.error = (err && err.message) || "Firmware status unavailable";
    }
    ota.loaded = true;
    ota.loading = false;
    this._renderOta();
  }

  _otaWaivers(root) {
    const read = (id) => {
      const el = root.getElementById(id);
      return !!(el && el.checked);
    };
    return {
      allow_degraded_bermuda: read("ota-waive-bermuda"),
      allow_no_rollback: read("ota-waive-rollback"),
    };
  }

  async _otaFetch() {
    const ota = this._ota;
    if (!this._hass || ota.busy) return;
    const root = this.shadowRoot;
    const repoEl = root.getElementById("ota-github-repo");
    const tagEl = root.getElementById("ota-github-tag");
    ota.repo = repoEl ? repoEl.value.trim() : "";
    ota.tag = tagEl ? tagEl.value.trim() : "";
    ota.busy = true;
    ota.message = "Fetching firmware pair from GitHub release.";
    this._renderOta();
    try {
      const result = await this._hass.callWS({
        type: "irk_enrollment/ota_fetch_release",
        ...(ota.repo ? { repo: ota.repo } : {}),
        ...(ota.tag ? { tag: ota.tag } : {}),
      });
      ota.message = `Staged build ${result.build_id} from ` +
        `${result.repo} release ${result.tag}. ` +
        "Run preflight before installing.";
    } catch (err) {
      ota.message = (err && err.message) || "Release fetch failed";
    }
    ota.busy = false;
    this._loadOta();
  }

  async _otaPreflight() {
    const ota = this._ota;
    if (!this._hass || ota.busy) return;
    ota.busy = true;
    ota.message = "Running preflight checks.";
    this._renderOta();
    try {
      const result = await this._hass.callWS({
        type: "irk_enrollment/ota_preflight",
        ...this._otaWaivers(this.shadowRoot),
      });
      if (ota.payload) ota.payload.last_preflight = result;
      ota.message = result.ok
        ? "Preflight passed. The staged pair can be installed."
        : `Preflight failed: ${(result.failed || []).join(", ")}`;
    } catch (err) {
      ota.message = (err && err.message) || "Preflight failed";
    }
    ota.busy = false;
    this._renderOta();
  }

  async _otaInstall() {
    const ota = this._ota;
    if (!this._hass || ota.busy) return;
    const staged = (ota.payload || {}).staged || {};
    if (!window.confirm(
      `Install firmware pair ${staged.build_id || ""} on the capture ` +
      "station? Proxy image first, then capture, with verification " +
      "between. The station reboots twice.")) return;
    ota.busy = true;
    ota.message = "Starting update.";
    this._renderOta();
    try {
      await this._hass.callWS({
        type: "irk_enrollment/ota_start",
        ...this._otaWaivers(this.shadowRoot),
      });
      ota.message = "Update running.";
    } catch (err) {
      ota.message = (err && err.message) || "Update could not start";
    }
    ota.busy = false;
    this._loadOta();
  }

  _renderOta() {
    const root = this.shadowRoot;
    if (!root) return;
    const body = root.getElementById("ota-body");
    const statusEl = root.getElementById("ota-status");
    if (!body) return;
    const ota = this._ota;
    if (!ota.loaded) {
      body.innerHTML = '<p class="hint">Loading firmware status.</p>';
      return;
    }
    if (ota.error && !ota.payload) {
      body.innerHTML =
        `<p class="hint">Firmware status unavailable: ${this._esc(ota.error)}</p>`;
      return;
    }
    const payload = ota.payload || {};
    const station = payload.station || {};
    const staged = payload.staged || {};
    const rollback = payload.rollback || {};
    const esc = (v) => this._esc(v == null ? "-" : String(v));
    const kb = (v) => (v == null ? "-" : `${Math.round(v / 1024)} KB`);
    const rows = [
      ["Running build", station.firmware_build],
      ["Mode / partition",
        `${station.firmware_mode || "-"} / ${station.running_partition || "-"}`],
      ["OTA target role", station.ota_target_role],
      ["Bermuda proxies",
        `${station.bermuda_active ?? "-"}/${station.bermuda_total ?? "-"}`],
      ["Wi-Fi", `${station.wifi_bssid || "-"} ${station.wifi_signal_dbm ?? "-"} dBm`],
      ["Heap free / min / largest",
        `${kb(station.heap_free)} / ${kb(station.heap_min_free)} / ${kb(station.heap_largest_block)}`],
      ["Boot count", station.boot_count],
      ["Staged pair", staged.staged
        ? `${staged.build_id} (proxy ${kb((staged.images || {}).proxy?.size)}, capture ${kb((staged.images || {}).capture?.size)})`
        : `none valid (${(staged.failed || []).join(", ")})`],
      ["Rollback pair", rollback.staged ? rollback.build_id : "none staged"],
      ["Firmware source", payload.last_fetch
        ? `${payload.last_fetch.repo} release ${payload.last_fetch.tag}`
        : "staged manually"],
      ["Pair directory", payload.pair_dir],
    ];
    let html = '<table class="ota-table"><tbody>' + rows.map(
      ([label, value]) =>
        `<tr><th scope="row">${esc(label)}</th><td>${esc(value)}</td></tr>`
    ).join("") + "</tbody></table>";
    if (payload.running) {
      const pct = payload.progress_percent;
      html += `<p class="status-line">Updating: ${esc(payload.phase)}` +
        (pct == null ? "" : ` ${pct}%`) + "</p>" +
        (pct == null ? "" :
          `<div class="bar" role="progressbar" aria-valuenow="${pct}" ` +
          `aria-valuemin="0" aria-valuemax="100"><span style="width:${pct}%"></span></div>`);
    }
    const result = payload.last_result;
    if (result && !payload.running) {
      html += `<p class="status-line">Last update: ` +
        (result.ok ? `build ${esc(result.build_id)} installed and verified.`
          : esc(result.error || "failed")) + "</p>";
    }
    const preflight = payload.last_preflight;
    if (preflight && Array.isArray(preflight.checks)) {
      html += "<h3>Preflight checks</h3>" +
        '<table class="ota-table"><tbody>' +
        preflight.checks.map((c) =>
          `<tr><td>${c.ok ? "Pass" : "Fail"}</td>` +
          `<td>${esc(c.check)}</td><td>${esc(c.detail)}</td></tr>`
        ).join("") + "</tbody></table>";
    }
    const disabled = ota.busy || payload.running ? " disabled" : "";
    html += `<div class="rowflex">
      <label>GitHub repo
        <input type="text" id="ota-github-repo"
          placeholder="owner/repo"
          value="${esc(ota.repo ?? payload.github_repo ?? "")}"></label>
      <label>Release tag
        <input type="text" id="ota-github-tag"
          placeholder="latest"
          value="${esc(ota.tag ?? "")}"></label>
      <button type="button" class="secondary" data-ota-action="fetch"${disabled}>Fetch from GitHub release</button>
    </div>
    <div class="rowflex">
      <label><input type="checkbox" id="ota-waive-bermuda">
        Allow degraded Bermuda</label>
      <label><input type="checkbox" id="ota-waive-rollback">
        Allow no rollback pair</label>
    </div>
    <div class="rowflex">
      <button type="button" class="secondary" data-ota-action="preflight"${disabled}>Run preflight</button>
      <button type="button" class="primary" data-ota-action="install"${disabled}>Install staged pair</button>
    </div>`;
    body.innerHTML = html;
    if (statusEl) statusEl.textContent = ota.message || "";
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
    // Connected counts scanner registration only. The legacy
    // "online" fallback (recent BLE) must not inflate it, and
    // unknown connection is reported, not folded into either side.
    const connectedCount =
      proxies.filter((r) => r.connected === true).length;
    const unknownCount =
      proxies.filter((r) => r.connected !== true && r.connected !== false).length;
    const tile = (num, lbl) => [num == null ? "Unknown" : num, lbl];
    const tiles = this._statStrip([
      tile(bermuda.active_proxies, "Bermuda active proxies"),
      tile(bermuda.total_proxies, "Bermuda total proxies"),
      tile(bermuda.visible_devices, "Bermuda visible devices"),
      tile(bermuda.total_devices, "Bermuda total devices"),
      tile(`${connectedCount}/${proxies.length}`,
        "Connected proxies" +
        (unknownCount ? ` (${unknownCount} unknown)` : "")),
    ]);
    if (!proxies.length) {
      return tiles +
        '<p class="hint">No proxy records. Bermuda counts above ' +
        'are separate and may still report scanners.</p>';
    }
    const location = (loc) => {
      if (!loc || typeof loc !== "object") return "Not placed";
      const rooms = loc.room_ids || loc.rooms || [];
      const names = rooms.map((id) => this._areaName(id));
      if (!names.length) return loc.mode || "Not placed";
      return names.join(", ") +
        (loc.mode === "intersection" ? " (intersection)" : "");
    };
    const age = (v) => {
      if (v == null) return "No record";
      const seconds = Number(v);
      if (!Number.isFinite(seconds) || seconds < 0) return "Unknown";
      if (seconds < 2) return "now";
      if (seconds < 60) return `${Math.round(seconds)}s ago`;
      if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
      if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
      return `${Math.floor(seconds / 86400)}d ago`;
    };
    const count = (v) => {
      if (v == null) return "Unknown";
      const n = Number(v);
      return Number.isFinite(n) && n >= 0 ? String(n) : "Unknown";
    };
    // Window label comes from the payload, never assumed.
    const windows = [...new Set(proxies
      .map((r) => Number(r.ble_devices_window_s))
      .filter((v) => Number.isFinite(v) && v > 0))];
    const windowLabel = windows.length === 1
      ? (windows[0] % 60 === 0
        ? `${windows[0] / 60}m` : `${windows[0]}s`)
      : null;
    const rows = proxies.map((r) => {
      const connected = r.connected === true ? "Connected"
        : r.connected === false ? "Not connected" : "Unknown";
      const cls = r.connected === true ? "online"
        : r.connected === false ? "offline" : "";
      const heard = r.ble_devices_heard != null
        ? r.ble_devices_heard : r.devices_heard;
      return `<tr><th scope="row"><span class="dot ${cls}" aria-hidden="true"></span>` +
        `${this._esc(r.proxy || "Unknown")}</th>` +
        `<td>${connected}</td>` +
        `<td>${age(r.last_ble_advertisement_age_s)}</td>` +
        `<td>${age(r.last_tracked_device_age_s)}</td>` +
        `<td>${count(heard)}</td>` +
        `<td class="col-secondary">${count(r.tracked_devices_heard)}</td>` +
        `<td class="col-secondary">${count(r.accepted)} / ${count(r.rejected)} / ${count(r.censored_far)}</td>` +
        `<td class="col-secondary">${this._esc(location(r.location))}</td></tr>`;
    }).join("");
    return tiles +
      `<div class="table-wrap proxy-table-wrap" tabindex="0" role="region" ` +
      `aria-label="Proxy health table, scrollable">` +
      `<table class="proxy-table" aria-label="Proxy health">` +
      `<thead><tr><th scope="col">Proxy</th><th scope="col">Connected</th>` +
      `<th scope="col">Last BLE advertisement</th>` +
      `<th scope="col">Last tracked device</th>` +
      `<th scope="col">Devices heard${windowLabel ? ` (${windowLabel})` : ""}</th>` +
      `<th scope="col" class="col-secondary">Tracked heard now</th>` +
      `<th scope="col" class="col-secondary">Accepted / rejected / censored</th>` +
      `<th scope="col" class="col-secondary">Location</th></tr></thead>` +
      `<tbody>${rows}</tbody></table></div>`;
  }

  _updateProxyHealth() {
    if (!this._shellRendered) return;
    const root = this.shadowRoot;
    const ph = this._proxyHealth;
    const statusEl = root.getElementById("proxy-health-status");
    if (statusEl) {
      const proxies = ((ph.payload || {}).proxies || []);
      const connected =
        proxies.filter((r) => r.connected === true).length;
      const notConnected =
        proxies.filter((r) => r.connected === false).length;
      const unknown = proxies.length - connected - notConnected;
      const text = !ph.loaded ? "Loading proxy health."
        : ph.error ? `Update failed: ${ph.error}. Showing last loaded data.`
        : `${proxies.length} proxy record(s): ${connected} connected, ` +
          `${notConnected} not connected, ${unknown} unknown.`;
      if (statusEl.textContent !== text) statusEl.textContent = text;
      statusEl.classList.toggle("is-error", Boolean(ph.error));
    }
    const body = root.getElementById("proxy-health-body");
    if (!body) return;
    const signature = JSON.stringify([ph.payload, ph.error, ph.loaded]);
    if (signature === ph.signature) return;
    ph.signature = signature;
    // The 2 s poll re-renders ages; keep keyboard focus and
    // horizontal scroll on the table region across the swap.
    const oldWrap = body.querySelector
      ? body.querySelector(".proxy-table-wrap") : null;
    const hadFocus = Boolean(oldWrap && root.activeElement === oldWrap);
    const scrollLeft = oldWrap ? oldWrap.scrollLeft : 0;
    body.innerHTML = this._proxyHealthHtml();
    const newWrap = body.querySelector
      ? body.querySelector(".proxy-table-wrap") : null;
    if (newWrap && scrollLeft) newWrap.scrollLeft = scrollLeft;
    if (newWrap && hadFocus && newWrap.focus) newWrap.focus();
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

  // Enrollment labels often embed the registry model in trailing
  // parentheses ("Pixel 10 Pro (Google Pixel 10 Pro)"), duplicating
  // the short name. Split that detail out: the card title uses the
  // short name only, and person/device/model are properties.
  _deviceNameParts(device) {
    const person = String((device && device.person_label) || "").trim();
    let label = String((device && device.device_label) || "").trim();
    const details = [];
    let match;
    while ((match = label.match(/^(.*?)\s*\(([^()]*)\)\s*$/)) &&
        match[1].trim()) {
      if (match[2].trim()) details.unshift(match[2].trim());
      label = match[1].trim();
    }
    const explicitModel = [device && device.manufacturer,
      device && device.device_model]
      .map((v) => String(v || "").trim()).filter(Boolean).join(" ");
    let model = explicitModel || details.join(" · ");
    if (model.toLowerCase() === label.toLowerCase()) model = "";
    return { person, short: label || model || "Device", model };
  }

  _deviceRoom(device) {
    const pct = device.classifier_confidence == null ||
        device.classifier_confidence === ""
      ? null : this._pct(device.classifier_confidence);
    const weak = device.status === "unknown" ||
      device.status === "between" ||
      device.classifier_status === "unknown" ||
      device.classifier_status === "between" ||
      (pct != null && pct < 50);
    if (device.confirmed_room && weak) {
      return { room: device.confirmed_room,
        source: "last confirmed, current uncertain" };
    }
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
      `${name === room ? `<span class="room-device">${this._esc(this._deviceNameParts(loc).short)}</span>` : ""}` +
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
      readout(`${loc.calibration_windows || 0}`, "Calibration signal samples") +
      `</div></div>` +
      `<div class="table-wrap"><table class="find-table instrument-table" aria-label="Instrument proxy detail"><thead><tr>` +
      `<th>#</th><th>Proxy</th><th>RSSI</th><th>Delta dB</th><th>Est ft</th><th>Raw ft</th><th>Last detected</th><th>Detection</th>` +
      `</tr></thead><tbody>${rows}</tbody></table></div>` +
      detail.extraHtml;
  }

  _deviceDetailHtml(raw, index = 0) {
    const loc = this._shadowOf(raw);
    const key = this._deviceKey(loc, index);
    const parts = this._deviceNameParts(loc);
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
    const beliefSource = loc.belief_by_room &&
        Object.keys(loc.belief_by_room).length
      ? loc.belief_by_room : loc.belief;
    const beliefAll = beliefSource && typeof beliefSource === "object"
      ? Object.entries(beliefSource)
          .map(([name, p]) => [this._areaName(name), this._pct(p)])
          .filter(([, p]) => p != null)
          .sort((a, b) => b[1] - a[1])
      : [];
    const belief = beliefAll.slice(0, 5);
    const beliefOther = beliefAll.slice(5);
    const beliefOtherPct = Math.round(
      beliefOther.reduce((sum, [, p]) => sum + p, 0) * 10) / 10;
    const beliefUniform = beliefAll.length > 5 &&
      beliefAll[0][1] - beliefAll[beliefAll.length - 1][1] <= 0.5;
    const beliefHtml = belief.length
      ? `<h4>Room belief — top ${belief.length}</h4>` +
        (beliefUniform
          ? `<p class="hint">No evidence — uniform belief across ${beliefAll.length} rooms.</p>`
          : "") +
        `<table aria-label="Room belief top 5"><tbody>` +
        belief.map(([name, p]) =>
          `<tr><td>${this._esc(name)}</td><td>${this._bar(p, name)}</td><td>${p}%</td></tr>`).join("") +
        `</tbody></table>` +
        (beliefOther.length
          ? `<details><summary class="hint">Other ${beliefOther.length} rooms · ${beliefOtherPct}%</summary>` +
            `<table aria-label="Room belief other rooms"><tbody>` +
            beliefOther.map(([name, p]) =>
              `<tr><td>${this._esc(name)}</td><td>${this._bar(p, name)}</td><td>${p}%</td></tr>`).join("") +
            `</tbody></table></details>`
          : "")
      : "";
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
      beliefHtml +
      `<table aria-label="Device detail"><tbody>` +
      (parts.person
        ? `<tr><th scope="row">Person</th><td>${this._esc(parts.person)}</td></tr>` : "") +
      `<tr><th scope="row">Device</th><td>${this._esc(parts.short)}</td></tr>` +
      (parts.model
        ? `<tr><th scope="row">Model</th><td>${this._esc(parts.model)}</td></tr>` : "") +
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
    const name = parts.short;
    const uncertain = source.includes("uncertain");
    const title = room === "Unknown"
      ? `${this._esc(name)} · <span class="room">Location unknown</span>`
      : uncertain
        ? `${this._esc(name)} · <span class="room">Location uncertain</span>`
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
    const parts = this._deviceNameParts(device);
    const name = [parts.person, parts.short]
      .filter(Boolean).join(" / ") || "-";
    const distance = device.nearest_proxy_distance_ft == null ||
        device.nearest_proxy_distance_ft === ""
      ? NaN : Number(device.nearest_proxy_distance_ft);
    const nearest = device.nearest_proxy || device.nearest_scanner;
    const seen = this._relativeAge(device);
    const conf = device.classifier_confidence == null ? null : this._pct(device.classifier_confidence);
    // The percent is the top belief room's probability, which is
    // not necessarily the grouped (last confirmed) room; label it
    // with its room so the grouped room cannot be read as holding
    // that confidence when the belief leader is elsewhere.
    const beliefTop = device.belief_by_room &&
        Object.keys(device.belief_by_room).length
      ? Object.entries(device.belief_by_room)
          .sort((a, b) => b[1] - a[1])[0][0]
      : null;
    const confText = conf == null ? ""
      : ` \u00b7 ${beliefTop ? `${this._esc(beliefTop)} ` : ""}${conf}%`;
    const barPct = Number.isFinite(distance) ? Math.max(2, Math.min(100, Math.round(100 * (Math.log10(100) - Math.log10(Math.max(1, Math.min(100, distance)))) / 2))) : 0;
    const signal = nearest
      ? `${Number.isFinite(distance) ? `${distance.toFixed(1)} ft` : "heard"}` +
        `<div class="loc-signal-bar" role="img" aria-label="Distance ${Number.isFinite(distance) ? distance.toFixed(1) : "?"} ft, bar ${barPct} percent on 1 to 100 ft log scale"><div style="width:${barPct}%"></div></div>` +
        `<span class="sub">${this._esc(nearest)} · ${this._esc(seen.text)}${confText}</span>`
      : `Not heard<span class="sub">${this._esc(seen.text)}</span>`;
    // Detail-row id is unique per container (Locations vs Find
    // Devices both live in the DOM) so aria-controls resolves to
    // the row this toggle actually expands.
    const detailId = `${toggleAttr === "data-find-toggle" ? "find" : "loc"}` +
      `-device-detail-${index}`;
    const summary = `<tr>` +
      `<td><button class="secondary" ${toggleAttr}="${this._esc(key)}" ` +
      `aria-expanded="${expanded}" ` +
      (expanded ? `aria-controls="${detailId}" ` : "") +
      `aria-label="${expanded ? "Collapse" : "Expand"} ${this._esc(name)}">` +
      `${expanded ? "▾" : "▸"}</button> <span class="device-name" title="${this._esc(name)}">${this._esc(name)}</span></td>` +
      `<td>${signal}</td>` +
      `<td>${this._esc(room)}<span class="sub">${this._esc(source)}</span></td></tr>`;
    if (!expanded) return summary;
    return summary +
      `<tr class="find-detail" id="${detailId}"><td colspan="3">` +
      `${this._deviceDetailHtml(device, index)}</td></tr>`;
  }

  _deviceTableHtml(rowsHtml, label) {
    return `<div class="table-wrap"><table class="find-table" aria-label="${this._esc(label)}"><colgroup><col style="width:44%"><col style="width:31%"><col style="width:25%"></colgroup>` +
      `<thead><tr><th scope="col">Device</th>` +
      `<th scope="col">Signal</th><th scope="col">Location</th>` +
      `</tr></thead><tbody>${rowsHtml}</tbody></table></div>`;
  }

  _locationsHtml() {
    // Locations is location-first: room cards/sections, devices
    // nested inside. Selected rooms with no devices stay visible
    // at the bottom; Unknown is last among occupied rooms.
    // Grouping ignores case/extra whitespace so a device room and
    // the selected area of the same name share one card; the
    // selected area's name is the display name when they merge.
    // A device with no room reported is its own Unknown group,
    // never merged into a selected room literally named Unknown.
    const clean = (name) => String(name == null ? "" : name)
      .trim().replace(/\s+/g, " ");
    const groups = new Map();
    const ensure = (key, name, kind) => {
      if (!groups.has(key)) {
        groups.set(key, { name, kind, selectedName: null, items: [] });
      }
      return groups.get(key);
    };
    this._locations.forEach((raw, index) => {
      const device = this._shadowOf(raw);
      const { room, source } = this._deviceRoom(device);
      const unknown = source === "no room reported";
      const name = unknown ? "Unknown" : clean(room) || "Unknown";
      const key = unknown || !clean(room)
        ? "\0unknown" : clean(room).toLowerCase();
      ensure(key, name, key === "\0unknown" ? "unknown" : "room")
        .items.push({ device, index });
    });
    // Empty cards come from the selection in effect, not the
    // Setup draft: unsaved checkbox edits must not move rooms
    // here. Until that config loads (or if it failed to load),
    // say so instead of claiming no rooms are selected.
    const setup = this._setup;
    const selectedKnown = Boolean(setup.loaded) &&
      setup.source !== "fallback";
    if (selectedKnown) {
      for (const id of setup.effectiveSelected || []) {
        const name = clean(this._areaName(id));
        if (!name) continue;
        ensure(name.toLowerCase(), name, "room").selectedName = name;
      }
    }
    const note = !setup.loaded
      ? '<p class="hint" data-selected-rooms="loading">' +
        "Selected rooms loading.</p>"
      : !selectedKnown
        ? '<p class="hint" data-selected-rooms="unavailable">' +
          "Selected rooms unavailable; showing device rooms only.</p>"
        : "";
    if (!groups.size) {
      return note || '<p class="hint">No IRK devices or selected ' +
        "rooms yet. Enroll a device or select locating areas " +
        "in Setup.</p>";
    }
    const rank = (group) => group.items.length
      ? (group.kind === "unknown" ? 1 : 0) : 2;
    const rooms = [...groups.values()].sort((a, b) =>
      rank(a) - rank(b) ||
      (a.selectedName || a.name)
        .localeCompare(b.selectedName || b.name));
    const deviceName = ({ device, index }) =>
      [device.person_label, device.device_label]
        .filter(Boolean).join(" / ") || String(index);
    const occupied = rooms.filter((g) => g.items.length);
    const empty = rooms.filter((g) => !g.items.length);
    const occupiedHtml = occupied.map((group, roomIndex) => {
        const room = group.selectedName || group.name;
        const items = [...group.items].sort((a, b) =>
          deviceName(a).localeCompare(deviceName(b)) ||
          a.index - b.index);
        const rows = items.map(({ device, index }) =>
          this._deviceRowHtml(device, index,
            Boolean(this._locExpanded[this._deviceKey(device, index)]),
            "data-loc-toggle")).join("");
        const headingId = `room-section-heading-${roomIndex}`;
        return `<section class="room-section" ` +
          `data-room-section="${this._esc(room)}" ` +
          `data-room-kind="${group.kind}" ` +
          `data-room-empty="false" ` +
          `aria-labelledby="${headingId}">` +
          `<div class="room-section-head">` +
          `<h3 id="${headingId}">${this._esc(room)}</h3>` +
          `<span class="badge">${items.length} device${items.length === 1 ? "" : "s"}</span></div>` +
          this._deviceTableHtml(rows, `Devices in ${room}`) +
          `</section>`;
      }).join("");
    // Empty selected rooms: one compact section, one row per room,
    // still last. No full card per empty room.
    const emptyHtml = empty.length
      ? `<details class="room-section empty" data-empty-rooms="${empty.length}">` +
        `<summary><b>Empty selected rooms</b> <span class="badge">${empty.length} rooms · 0 devices</span></summary>` +
        `<div class="empty-chips">` + empty.map((group) => {
          const room = group.selectedName || group.name;
          return `<span class="empty-chip" data-room-section="${this._esc(room)}" data-room-kind="${group.kind}" data-room-empty="true">${this._esc(room)}</span>`;
        }).join("") + `</div></details>`
      : "";
    return note +
      `<div class="room-sections" data-locations-layout="room-cards">` +
      occupiedHtml + emptyHtml + `</div>`;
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
        short: this._deviceNameParts(loc).short,
        roomName: loc.confirmed_room || loc.classifier_room || loc.display_room || loc.last_known_room || null,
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
    return `<div class="compact-scroll" tabindex="0" role="region" ` +
      `aria-label="Rooms and devices"><table class="compact-table" ` +
      `data-map-tiles="rooms"><thead><tr><th scope="col">Room</th>` +
      `<th scope="col" class="num">Devices</th><th scope="col">Device</th>` +
      `<th scope="col">Confidence</th><th scope="col" class="num">%</th>` +
      `</tr></thead><tbody>` +
      groups.map((g) => g.members.length
        ? g.members.map((d, i) =>
            `<tr>${i === 0
              ? `<td rowspan="${g.members.length}">${this._esc(g.name)}</td>` +
                `<td class="num" rowspan="${g.members.length}">${g.members.length}</td>`
              : ""}<td>${this._esc(d.who)}</td>` +
            `<td>${this._bar(d.pct, "Confidence")}</td>` +
            `<td class="num">${d.pct == null ? "-" : d.pct + "%"}</td></tr>`
          ).join("")
        : `<tr><td>${this._esc(g.name)}</td><td class="num">0</td>` +
          `<td colspan="3" class="hint">No devices</td></tr>`
      ).join("") + `</tbody></table></div>`;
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
    const chips = this._statStrip([
      [this._esc(floorName || "Floor"), "Floor"],
      [onFloor.length, "Rooms"],
      [`${proxies.length}/${allProxies.length}`, "Proxies"],
      [`${placed.length}/${devices.length}`, "Devices placed"],
      ...(map.source ? [[this._esc(map.source), "Source"]] : []),
    ]);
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
    return selector + chips +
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

  _findNorm(value) {
    return String(value || "").normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "").toLowerCase();
  }

  _findMatches(device, query) {
    const terms = this._findNorm(query).trim()
      .split(/\s+/).filter(Boolean);
    if (!terms.length) return true;
    const { room, source } = this._deviceRoom(device);
    const seen = this._relativeAge(device);
    const haystack = this._findNorm([
      device.person_label, device.device_label, device.confirmed_room,
      device.classifier_room, device.bermuda_area, device.floor,
      device.status, device.nearest_proxy, device.nearest_scanner,
      device.tracker_state, device.verification, room, source,
      seen.stale ? "stale" : "",
      device.nearest_proxy || device.nearest_scanner ? "" : "not heard",
    ].filter(Boolean).join(" "));
    return terms.every((term) => haystack.includes(term));
  }

  _clearFindSearch() {
    this._find.query = "";
    this._find.message = null;
    const input = this.shadowRoot.getElementById("find-search");
    if (input) { input.value = ""; input.focus(); }
    this._updateFindDevices(true);
  }

  _findDeviceItemHtml(device, index, expanded) {
    const { room, source } = this._deviceRoom(device);
    const key = this._deviceKey(device, index);
    const parts = this._deviceNameParts(device);
    const name = [parts.person, parts.short]
      .filter(Boolean).join(" / ") || "-";
    const distance = device.nearest_proxy_distance_ft == null ||
        device.nearest_proxy_distance_ft === ""
      ? NaN : Number(device.nearest_proxy_distance_ft);
    const nearest = device.nearest_proxy || device.nearest_scanner;
    const seen = this._relativeAge(device);
    const heardRow = (device.device_detection || []).find((r) =>
      (r.proxy || r.name) === nearest && r.detection === "heard" &&
      r.rssi != null && Number.isFinite(Number(r.rssi)));
    const rssi = heardRow ? `${Math.round(Number(heardRow.rssi))} dBm` : "";
    const signal = nearest
      ? `${[rssi, Number.isFinite(distance)
          ? `${distance.toFixed(1)} ft` : "heard"].filter(Boolean)
          .join(" · ")}` +
        `<span class="sub">${this._esc(nearest)}</span>`
      : "Not heard";
    const dot = !nearest ? "offline" : seen.stale ? "stale" : "online";
    const secondary = `${room} \u00b7 ${source} \u00b7 seen ${seen.text}` +
      (seen.stale ? " \u00b7 stale" : "");
    let html = `<li class="find-item">` +
      `<button type="button" class="find-row" ` +
      `data-find-toggle="${this._esc(key)}" ` +
      `aria-expanded="${expanded}" aria-controls="find-detail-${index}" ` +
      `aria-label="${expanded ? "Collapse" : "Expand"} ${this._esc(name)}, ` +
      `${this._esc(secondary)}">` +
      `<span class="dot ${dot}" aria-hidden="true"></span>` +
      `<span><span class="find-primary">${this._esc(name)}</span>` +
      `<span class="find-secondary">${this._esc(room)} \u00b7 ` +
      `${this._esc(source)} \u00b7 seen ${this._esc(seen.text)}` +
      `${seen.stale ? ' <span class="badge">stale</span>' : ""}</span></span>` +
      `<span class="find-signal">${signal}</span>` +
      `<span class="find-chevron" aria-hidden="true">` +
      `${expanded ? "\u25be" : "\u25b8"}</span></button>`;
    if (expanded) {
      html += `<div class="find-detail" id="find-detail-${index}">` +
        `${this._deviceDetailHtml(device, index)}` +
        (device.ring_supported === true
          ? `<button type="button" class="secondary find-ring" ` +
            `data-find-ring="${index}">Ring</button>`
          : "") +
        `</div>`;
    }
    return html + `</li>`;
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
      .filter(({ device }) => this._findMatches(device, find.query))
      .sort((a, b) => {
        const name = (d) => [d.person_label, d.device_label]
          .filter(Boolean).join(" / ");
        return name(a.device).localeCompare(name(b.device)) ||
          a.index - b.index;
      });
    if (!shown.length) {
      return `<p class="hint">No devices match ` +
        `"${this._esc(find.query.trim())}".</p>` +
        `<button type="button" class="secondary" data-find-clear>` +
        `Clear search</button>`;
    }
    const items = shown.map(({ device, index }) =>
      this._findDeviceItemHtml(device, index,
        Boolean(find.expanded[this._deviceKey(device, index)]))
    ).join("");
    return `<ul class="find-list" aria-label="Find devices">${items}</ul>`;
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
      status = `${shownCount} of ${find.devices.length} ` +
        `device${find.devices.length === 1 ? "" : "s"} shown.`;
    }
    if (find.message) status += ` ${find.message}`;
    const statusEl = root.getElementById("find-status");
    if (statusEl) {
      if (statusEl.textContent !== status) statusEl.textContent = status;
      statusEl.classList.toggle("is-error", Boolean(find.error));
    }
    const clear = root.getElementById("find-clear");
    if (clear) clear.hidden = !find.query;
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
    try {
      const c = await this._hass.callWS({
        type: "irk_enrollment/calibration_confirmation" });
      this._confirmation.settings = c.settings;
      this._confirmation.stats = c.stats;
      this._confirmation.loaded = true;
      this._confirmation.error = null;
    } catch (err) {
      this._confirmation.error =
        (err && err.message) || "Confirmation unavailable";
      this._confirmation.loaded = true;
    }
    this._updateNotifications(false);
  }

  async _saveConfirmation() {
    const root = this.shadowRoot;
    const cur = this._confirmation.settings || {};
    const targets = [...root.querySelectorAll("[data-confirm-target]:checked")]
      .map((el) => el.dataset.confirmTarget);
    const settings = { ...cur,
      enabled: root.getElementById("confirm-enabled").checked,
      notify_targets: targets };
    try {
      const c = await this._hass.callWS({
        type: "irk_enrollment/calibration_confirmation_save", settings });
      this._confirmation.settings = c.settings;
      this._confirmation.stats = c.stats;
      this._confirmation.error = null;
    } catch (err) {
      this._confirmation.error =
        (err && err.message) || "Confirmation save failed";
    }
    this._confirmation.signature = "";
    this._updateNotifications(true);
  }

  _confirmationHtml() {
    const c = this._confirmation;
    if (!c.loaded) return '<p class="hint">Loading.</p>';
    if (c.error && !c.settings)
      return `<p class="hint">${this._esc(c.error)}</p>`;
    const s = c.settings || {};
    const services = this._notifications.notifyServices || [];
    const boxes = services.map((name) =>
      `<label class="toggle-cell"><input type="checkbox" ` +
      `data-confirm-target="${this._esc(name)}"` +
      `${(s.notify_targets || []).includes(name) ? " checked" : ""}> ` +
      `${this._esc(name)}</label>`).join(" ");
    const st = c.stats || {};
    return `<div class="rule-flow"><article class="rule-card">` +
      `<div class="rule-card-head"><div><strong>Are you in room X?</strong> ` +
      `<span class="sub">Center / Corner / Edge / NA / No. ` +
      `Same room at most once per ${s.room_cooldown_minutes || 60}m, ` +
      `max ${s.max_per_day ?? 6}/day, quiet ` +
      `${this._esc(s.quiet_start || "")}-${this._esc(s.quiet_end || "")}.` +
      `</span></div>` +
      `<div class="rule-state-wrap"><div class="rule-state ` +
      `${s.enabled && (s.notify_targets || []).length ? "on" : "off"}">` +
      `${s.enabled ? ((s.notify_targets || []).length ? "On" : "On \u00b7 unarmed") : "Off"}</div>` +
      `<label class="toggle-cell"><input type="checkbox" ` +
      `id="confirm-enabled"${s.enabled ? " checked" : ""}> Enabled</label>` +
      `</div></div>` +
      `<div class="rowflex">${boxes || '<span class="sub">No notify services.</span>'}</div>` +
      `<p class="sub">Sent ${st.sent || 0} \u00b7 confirmed ` +
      `${st.confirmed || 0} \u00b7 no ${st.negative || 0} \u00b7 ` +
      `discarded ${st.discarded || 0}</p>` +
      (c.error ? `<p class="hint">${this._esc(c.error)}</p>` : "") +
      `</article></div>`;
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

  // Effective state, honestly: enabled with no notify target is
  // unarmed and never sends, so it never gets the green "on".
  _ruleState(rule) {
    if (!rule.enabled) {
      return { label: "Off", cls: "off", note: "Off - never sends" };
    }
    if (!rule.notify_targets.length) {
      return { label: "On \u00b7 unarmed", cls: "off",
        note: "No notify target - never sends" };
    }
    return { label: "On", cls: "on", note: "Armed" };
  }

  _ruleNode(kind, value, sub) {
    return `<div class="rule-node" role="listitem">` +
      `<div class="k">${this._esc(kind)}</div>` +
      `<div class="v">${this._esc(value)}</div>` +
      (sub ? `<span class="sub">${this._esc(sub)}</span>` : "") +
      `</div>`;
  }

  _ruleFlowHtml(who, whoSub, trigger, triggerSub, guard, guardSub,
                notify, name) {
    const arrow = '<div class="rule-arrow" aria-hidden="true">\u2192</div>';
    return `<div class="rule-flow-line" role="list" tabindex="0" ` +
      `aria-label="Rule flow for ${this._esc(name)}">` +
      this._ruleNode("Who", who, whoSub) + arrow +
      this._ruleNode("Trigger", trigger, triggerSub) + arrow +
      this._ruleNode("Guard", guard, guardSub) + arrow +
      this._ruleNode("Notify", notify, "") +
      `</div>`;
  }

  _rulesHtml() {
    const n = this._notifications;
    if (!n.everLoaded) {
      return n.error
        ? '<p class="hint">Notifications unavailable. The backend ' +
          "command may not be ready yet. Rule state unknown.</p>"
        : '<p class="hint">Loading rules.</p>';
    }
    if (!n.rules.length) {
      // Example only: disabled toggle, large Off, unarmed - it
      // cannot arm and is not saved.
      return '<p class="hint">No notification rules saved.</p>' +
        '<div class="rule-flow"><article class="rule-card example-rule" ' +
        'aria-label="Example rule">' +
        '<div class="rule-card-head"><div>' +
        "<strong>Example: entered Kitchen</strong> " +
        '<span class="badge">Example - unarmed</span>' +
        '<span class="sub">Example only; not saved.</span></div>' +
        '<div class="rule-state-wrap"><div class="rule-state off">Off</div>' +
        '<label class="toggle-cell"><input type="checkbox" disabled ' +
        'aria-label="Example rule (unarmed)"> Enabled</label></div></div>' +
        this._ruleFlowHtml(
          "Any person", "Any device",
          "Enter room", "Kitchen",
          "22:00-07:00", "quiet hours",
          "None (unarmed)", "Example: entered Kitchen") +
        "</article></div>";
    }
    const on = n.rules.filter((r) => r.enabled &&
      r.notify_targets.length).length;
    const unarmedOn = n.rules.filter((r) => r.enabled &&
      !r.notify_targets.length).length;
    const off = n.rules.length - on - unarmedOn;
    const cards = n.rules.map((rule, index) => {
      const name = this._ruleDisplayName(rule);
      const example = rule.id === "example_kitchen_enter" ||
        /^example\b/i.test(rule.name);
      const unarmed = !rule.notify_targets.length;
      const state = this._ruleState(rule);
      const triggerSub = rule.trigger === "dwell"
        ? `${rule.dwell_minutes} min in ${rule.room || "-"}`
        : (rule.room || "-");
      const guard = rule.quiet_start && rule.quiet_end
        ? `${rule.quiet_start}-${rule.quiet_end}` : "No quiet hours";
      return `<article class="rule-card" ` +
        `aria-label="Rule ${this._esc(name)}">` +
        `<div class="rule-card-head"><div>` +
        `<strong>${this._esc(name)}</strong>` +
        `${example ? ' <span class="badge">Example</span>' : ""}` +
        `${unarmed ? ' <span class="badge">Unarmed</span>' : ""}` +
        `<span class="sub">${this._esc(state.note)}</span></div>` +
        `<div class="rule-state-wrap"><div class="rule-state ${state.cls}" ` +
        `data-rule-state="${index}">${this._esc(state.label)}</div>` +
        `<label class="toggle-cell">` +
        `<input type="checkbox" data-rule-toggle="${index}" ` +
        `data-rule-id="${this._esc(rule.id)}"` +
        `${rule.enabled ? " checked" : ""} ` +
        `aria-label="Enable rule ${this._esc(name)}"> Enabled</label>` +
        `</div></div>` +
        this._ruleFlowHtml(
          rule.person_label || "Any person",
          rule.device_label || "Any device",
          this._triggerLabel(rule.trigger), triggerSub,
          guard, `cooldown ${rule.cooldown_minutes} min`,
          unarmed ? "None (unarmed)" : rule.notify_targets.join(", "),
          name) +
        `<button class="secondary" data-rule-delete="${index}" ` +
        `data-rule-id="${this._esc(rule.id)}" ` +
        `aria-label="Delete rule ${this._esc(name)}">Delete</button>` +
        `</article>`;
    }).join("");
    return `<p class="status-line">${n.rules.length} rule(s) \u00b7 ` +
      `${on} on \u00b7 ${unarmedOn} on unarmed \u00b7 ${off} off</p>` +
      `<div class="rule-flow">${cards}</div>`;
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
    const confirmEl = root.getElementById("confirm-body");
    if (confirmEl) {
      const sig = JSON.stringify([this._confirmation.settings,
        this._confirmation.stats, n.notifyServices,
        this._confirmation.error]);
      const focusedC = root.activeElement;
      if (sig !== this._confirmation.signature &&
          !(focusedC && confirmEl.contains(focusedC))) {
        this._confirmation.signature = sig;
        confirmEl.innerHTML = this._confirmationHtml();
      }
    }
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
    if (stateEl) {
      const state = this._ruleState(rule);
      stateEl.textContent = state.label;
      stateEl.className = `rule-state ${state.cls}`;
    }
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

  _calRoomClick(areaId) {
    // Clicking a room targets calibration at that room only; the
    // wizard below still allows adding rooms back via checkboxes.
    this._guided.form.rooms = [areaId];
    this._updateGuided(true);
    const again = this.shadowRoot.querySelector(
      `[data-cal-room="${CSS.escape(areaId)}"]`);
    if (again) again.focus();
  }

  _calSpotClick(areaId, spot) {
    this._guided.form.rooms = [areaId];
    this._guided.form.spots = [spot];
    this._guided.form.customSpot = "";
    this._updateGuided(true);
    const start = this.shadowRoot.querySelector
      ? this.shadowRoot.querySelector(
          '[data-guided-start="calibration"]') : null;
    if (start) start.focus({ preventScroll: false });
  }

  _guidedSelectedDeviceIndexes() {
    const devices = (this._guided.payload || {}).devices || [];
    const known = devices.map((d) => d.index);
    const form = this._guided.form;
    if (Array.isArray(form.deviceIndexes)) {
      return form.deviceIndexes.filter((i) => known.includes(i));
    }
    if (known.includes(Number(form.deviceIndex))) {
      return [Number(form.deviceIndex)];
    }
    return known.length ? [known[0]] : [];
  }

  _guidedFormChange(event) {
    const form = this._guided.form;
    const el = event.target;
    if (!el || !el.id) {
      if (el && el.dataset && el.dataset.guidedDevice != null) {
        const picked = new Set(this._guidedSelectedDeviceIndexes());
        const index = Number(el.dataset.guidedDevice);
        if (el.checked) picked.add(index);
        else picked.delete(index);
        form.deviceIndexes = [...picked].sort((a, b) => a - b);
        if (form.deviceIndexes.length) {
          form.deviceIndex = form.deviceIndexes[0];
        }
        this._updateGuided(true);
        const again = this.shadowRoot.querySelector(
          `[data-guided-device="${index}"]`);
        if (again) again.focus();
        return;
      }
      if (el && el.dataset && el.dataset.guidedRoom) {
        const rooms = new Set(
          form.rooms || (this._guided.payload || {}).selected_area_ids || []
        );
        if (el.checked) rooms.add(el.dataset.guidedRoom);
        else rooms.delete(el.dataset.guidedRoom);
        form.rooms = [...rooms];
        this._updateGuided(true);
        const again = this.shadowRoot.querySelector(
          `[data-guided-room="${CSS.escape(el.dataset.guidedRoom)}"]`);
        if (again) again.focus();
      }
      if (el && el.dataset && el.dataset.guidedSpot) {
        const spots = new Set(form.spots);
        if (el.checked) spots.add(el.dataset.guidedSpot);
        else spots.delete(el.dataset.guidedSpot);
        form.spots = [...spots];
        this._updateGuided(true);
        const again = this.shadowRoot.querySelector(
          `[data-guided-spot="${CSS.escape(el.dataset.guidedSpot)}"]`);
        if (again) again.focus();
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
    if (el.id === "guided-custom-spot") {
      const start = this.shadowRoot.querySelector(
        '[data-guided-start="calibration"]');
      if (start) start.disabled = !this._guidedCanStartCalibration();
    }
  }

  async _guidedStart(runType) {
    const form = this._guided.form;
    const payload = this._guided.payload || {};
    const deviceIndexes = runType === "calibration"
      ? this._guidedSelectedDeviceIndexes()
      : [Number(form.deviceIndex) || 0];
    const common = {
      type: "irk_enrollment/guided_start",
      run_type: runType,
      device_index: deviceIndexes.length ? deviceIndexes[0] : 0,
      device_indexes: deviceIndexes,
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
        duration_seconds: Number(form.duration) || 30,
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
    const multi = this._guided.view === "calibration";
    const picked = multi
      ? this._guidedSelectedDeviceIndexes()
      : [Number(this._guided.form.deviceIndex) || 0];
    const selected = (payload.devices || [])
      .filter((d) => picked.includes(d.index));
    const notHeard = selected.filter((d) => !(d.proxies_heard > 0));
    const heardCount = selected.length - notHeard.length;
    const label = (d) =>
      [d.person_label, d.device_label].filter(Boolean).join(" / ") ||
      `Device ${d.index}`;
    return this._statStrip([
      [checks.selected_areas || 0, "Selected rooms"],
      [checks.confirmed_edges || 0, "Confirmed connections"],
      [checks.unknown_pairs || 0, "Unknown room pairs"],
      [`${checks.proxies_online || 0}/${checks.proxies_total || 0}`,
        "Proxy records online"],
      [`${heardCount}/${selected.length}`,
        multi ? "Selected devices heard" : "Device heard"],
    ]) +
      (!selected.length
        ? `<p class="warn">No device selected. Check at least one device.</p>`
        : notHeard.map((d) =>
            `<p class="warn">${this._esc(label(d))} is not currently heard. ` +
            `Check Bluetooth and proxy health before starting; its signal samples ` +
            `will record as all-absent until a proxy hears it.</p>`
          ).join("")) +
      (checks.manual_capture_running
        ? `<p class="warn">A manual calibration capture is running. Guided start is blocked until it finishes.</p>` : "");
  }

  _guidedCanStartCalibration() {
    const form = this._guided.form;
    const payload = this._guided.payload || {};
    const rooms = form.rooms || payload.selected_area_ids || [];
    return !this._busy && rooms.length > 0 &&
      this._guidedSelectedDeviceIndexes().length > 0 &&
      (form.spots.length > 0 || form.customSpot.trim().length > 0);
  }

  _calDiagramHtml(selectedRooms) {
    const payload = this._guided.payload || {};
    const areas = payload.areas || [];
    if (!areas.length) {
      return `<div class="cal-diagram"><h3>Rooms and connections</h3>` +
        `<p class="hint">No selected rooms. Use Setup Wizard first; ` +
        `no rooms or connections are invented here.</p></div>`;
    }
    const picked = this._guidedSelectedDeviceIndexes();
    const devices = (payload.devices || [])
      .filter((d) => picked.includes(d.index));
    const edges = payload.confirmed_edges || [];
    const unknown = payload.unknown_pairs || [];
    const touches = (rows, id) =>
      rows.filter((e) => e.a === id || e.b === id);
    const windowsFor = (area) => devices.reduce(
      (sum, d) => sum +
        (Number((d.calibration_counts || {})[area.name]) || 0), 0);
    // Per-room progress: windows vs 18 per selected device
    // (3 spots x 30 s at 5 s ticks) plus spot coverage.
    // Bar = half windows progress + half spots progress.
    const readiness = (payload.readiness_by_device || [])
      .filter((row) => picked.includes(row.device_index));
    const skippedSpots = {};
    for (const run of payload.recent_runs || []) {
      if (run.type !== "calibration") continue;
      for (const item of run.items || []) {
        if (item.status === "skipped" && item.room && item.spot &&
            !(item.room in skippedSpots)) {
          skippedSpots[item.room] = item.spot;
        }
      }
    }
    const progressFor = (area) => {
      const windows = windowsFor(area);
      const target = 18 * Math.max(1, devices.length);
      const categories = ["center", "far corner", "occupied"];
      const spotsDone = categories.filter((cat) =>
        readiness.length && readiness.every((row) => {
          const room = (row.rooms || [])
            .find((r) => r.area_id === area.area_id);
          return room && (room.spot_categories || {})[cat] > 0;
        })).length;
      const pct = Math.round(100 * (
        0.5 * Math.min(1, windows / target) + 0.5 * (spotsDone / 3)));
      const status = windows === 0 && spotsDone === 0
        ? "Not started"
        : windows >= target && spotsDone === 3
          ? "Calibrated" : "Partial";
      const last = readiness.map((row) => {
        const room = (row.rooms || [])
          .find((r) => r.area_id === area.area_id);
        return room && room.last_calibrated_at;
      }).filter(Boolean).sort().pop() || null;
      const qualities = readiness.map((row) => {
        const room = (row.rooms || [])
          .find((r) => r.area_id === area.area_id);
        return room && room.quality;
      }).filter((q) => q && q.score != null);
      const avg = (fn) => qualities.length
        ? Math.round(qualities.reduce((sum, q) => sum + fn(q), 0)
            / qualities.length) : null;
      const quality = qualities.length ? {
        score: avg((q) => q.score),
        components: Object.fromEntries(
          ["samples", "spots", "proxy_coverage",
           "signal_stability", "freshness"].map((key) => {
            const vals = qualities
              .map((q) => q.components[key])
              .filter((v) => v != null);
            return [key, vals.length ? Math.round(
              vals.reduce((a, b) => a + b, 0) / vals.length) : null];
          })),
        proxiesHeard: Math.max(
          ...qualities.map((q) => q.proxies_heard || 0)),
        hearingRate: avg((q) => q.hearing_rate_pct || 0),
      } : null;
      if (quality) {
        quality.grade = quality.score >= 85 ? "A"
          : quality.score >= 70 ? "B" : quality.score >= 55 ? "C"
          : quality.score >= 40 ? "D" : "F";
      }
      return { windows, target, spotsDone, pct, status, last,
        quality, skipped: skippedSpots[area.name] || null };
    };
    // One dense table replaces the room-card grid and the separate
    // "Rooms in this run" checkbox list: checkbox = in this run,
    // room name button = calibrate only that room.
    const rows = areas.map((area) => {
      const pressed = selectedRooms.has(area.area_id);
      const prog = progressFor(area);
      return `<tr${pressed ? ' class="selected"' : ""}>` +
        `<td><input type="checkbox" data-guided-room="${this._esc(area.area_id)}"` +
        `${pressed ? " checked" : ""} ` +
        `aria-label="Include ${this._esc(area.name)} in this run"></td>` +
        `<td><button type="button" class="cal-room" ` +
        `data-cal-room="${this._esc(area.area_id)}" ` +
        `aria-pressed="${pressed}" ` +
        `aria-label="Calibrate ${this._esc(area.name)} only">` +
        `${this._esc(area.name)}</button></td>` +
        `<td class="col-floor">${this._esc(area.floor_name || "Floor unknown")}</td>` +
        `<td class="cal-progress">${this._bar(prog.pct,
            `${area.name} calibration`)}` +
        `<span class="sub">${prog.windows}/${prog.target} signal samples · ` +
        `${prog.pct}% · ${prog.status}</span></td>` +
        `<td class="cal-progress" title="${prog.quality
          ? `Quality = samples 25% + spots 25% + proxy coverage 20% ` +
            `+ signal stability 15% + freshness 15%. ` +
            `Samples ${prog.quality.components.samples}, ` +
            `spots ${prog.quality.components.spots}, ` +
            `proxy coverage ${prog.quality.components.proxy_coverage} ` +
            `(${prog.quality.proxiesHeard} proxies, ` +
            `${prog.quality.hearingRate}% samples heard), ` +
            `stability ${prog.quality.components.signal_stability ?? "n/a"}, ` +
            `freshness ${prog.quality.components.freshness ?? "n/a"}. ` +
            `Classifier confidence not scored per room until a walk test.`
          : "No signal samples yet — quality not scored."}">` +
        (prog.quality
          ? `${this._bar(prog.quality.score,
              `${area.name} calibration quality`)}` +
            `<span class="sub">${prog.quality.score}/100 · ` +
            `grade ${prog.quality.grade}</span>`
          : `<span class="sub">Not scored</span>`) + `</td>` +
        `<td>${prog.spotsDone}/3 spots` +
        `${prog.skipped ? `<span class="sub">${this._esc(prog.skipped)} skipped</span>` : ""}</td>` +
        `<td class="col-last">${prog.last
          ? this._esc(String(prog.last).slice(0, 10)) : "Never"}</td>` +
        `<td class="num col-conn">${touches(edges, area.area_id).length} conf · ` +
        `${touches(unknown, area.area_id).length} unk</td></tr>`;
    }).join("");
    const selectedAreas = areas.filter((a) => selectedRooms.has(a.area_id));
    const selectedIds = new Set(selectedAreas.map((a) => a.area_id));
    const selectedEdges = edges.filter(
      (e) => selectedIds.has(e.a) || selectedIds.has(e.b));
    const selectedUnknown = unknown.filter(
      (e) => selectedIds.has(e.a) || selectedIds.has(e.b));
    const pairList = (rowsToList) =>
      `<div class="compact-scroll" tabindex="0" role="region" ` +
      `aria-label="Room connections"><table class="compact-table">` +
      `<tr><th>Room A</th><th>Room B</th></tr>` +
      rowsToList.map((e) =>
        `<tr><td>${this._esc(e.a_room)}</td>` +
        `<td>${this._esc(e.b_room)}</td></tr>`).join("") +
      `</table></div>`;
    // Selected-room detail only; every other pair is a count.
    // Confirmed and unknown lists stay collapsed until opened.
    const detail = selectedAreas.length
      ? `<p class="cal-selected-detail">Selected: <b>` +
        `${selectedAreas.map((a) => this._esc(a.name)).join(", ")}</b> · ` +
        `${selectedAreas.reduce((sum, a) => sum + windowsFor(a), 0)} signal samples ` +
        `(${devices.length} selected device${devices.length === 1 ? "" : "s"}) · ` +
        `${selectedEdges.length} confirmed · ` +
        `${selectedUnknown.length} unknown connections</p>`
      : `<p class="cal-selected-detail">No room selected for this run.</p>`;
    const connections =
      (selectedEdges.length
        ? `<details class="cal-connections"><summary>Confirmed ` +
          `connections for selected rooms (${selectedEdges.length})</summary>` +
          pairList(selectedEdges) + `</details>` : "") +
      (selectedUnknown.length
        ? `<details class="cal-connections"><summary>Unknown pairs ` +
          `for selected rooms (${selectedUnknown.length})</summary>` +
          pairList(selectedUnknown) + `</details>` : "");
    const focus = selectedAreas[0] || areas[0];
    const spotSamples = (spot) => readiness.reduce((sum, row) => {
      const room = (row.rooms || [])
        .find((r) => r.area_id === focus.area_id);
      if (!room) return sum;
      const exact = (room.spots || [])
        .filter((s) => String(s.spot).toLowerCase() ===
          spot.toLowerCase())
        .reduce((n, s) => n + (Number(s.windows) || 0), 0);
      return sum + (exact ||
        Number((room.spot_categories || {})[spot]) || 0);
    }, 0);
    const skipped = new Set();
    for (const run of payload.recent_runs || []) {
      if (run.type !== "calibration") continue;
      for (const item of run.items || []) {
        if (item.room === focus.name && item.status === "skipped") {
          skipped.add(String(item.spot).toLowerCase());
        }
      }
    }
    const marker = (spot, label, x, y) => {
      const samples = spotSamples(spot);
      const status = samples > 0 ? "measured"
        : skipped.has(spot.toLowerCase()) ? "skipped" : "missing";
      return `<button type="button" class="spot-marker ${status}" ` +
        `style="left:${x}%;top:${y}%" data-cal-area="${this._esc(focus.area_id)}" ` +
        `data-cal-spot="${this._esc(spot)}" aria-label="Calibrate ` +
        `${this._esc(focus.name)} ${this._esc(label)}, ${status}, ` +
        `${samples} signal samples">${this._esc(label)}` +
        `<span class="sub">${status} · ${samples} samples</span></button>`;
    };
    const transitionRows = [
      ...touches(edges, focus.area_id).map((e) => ({...e, kind: "confirmed"})),
      ...touches(unknown, focus.area_id).map((e) => ({...e, kind: "unknown"})),
    ].slice(0, 6);
    const transitionMarkers = transitionRows.map((e, i) => {
      const other = e.a === focus.area_id ? e.b_room : e.a_room;
      const covered = readiness.some((row) => (row.edges || []).some(
        (edge) => edge.covered &&
          ((edge.from_room === focus.name && edge.to_room === other) ||
           (edge.to_room === focus.name && edge.from_room === other))));
      const status = covered ? "measured"
        : e.kind === "confirmed" ? "missing" : "skipped";
      const x = transitionRows.length === 1 ? 50
        : 12 + (76 * i / (transitionRows.length - 1));
      return `<button type="button" class="spot-marker transition ${status}" ` +
        `style="left:${x}%;top:96%" data-cal-transition="${this._esc(focus.area_id)}" ` +
        `aria-label="Transition ${this._esc(focus.name)} to ${this._esc(other)}, ` +
        `${e.kind}, ${covered ? "measured" : "needs measurement"}">` +
        `Door / transition<span class="sub">${this._esc(other)} · ` +
        `${covered ? "measured" : e.kind}</span></button>`;
    }).join("");
    const schematic = `<div class="room-schematic-wrap">` +
      `<h3>${this._esc(focus.name)} measurement diagram</h3>` +
      `<p class="hint">Schematic only, not floor-plan positions. ` +
      `Tap a spot to calibrate only that spot. Tap a transition ` +
      `to open transition calibration.</p>` +
      `<div class="room-schematic" role="group" aria-label="` +
      `${this._esc(focus.name)} schematic measurement diagram">` +
      `<span class="edge-label" style="left:46%;top:2%">Edge</span>` +
      `<span class="edge-label" style="left:46%;bottom:8%">Edge</span>` +
      marker("corner", "Corner", 8, 10) +
      marker("far corner", "Far corner", 92, 10) +
      marker("boundary", "Edge / boundary", 50, 10) +
      marker("boundary", "Edge / boundary", 8, 50) +
      marker("center", "Center", 50, 46) +
      marker("occupied", "Occupied", 72, 68) +
      marker("corner", "Corner", 8, 86) +
      marker("corner", "Corner", 92, 86) +
      transitionMarkers + `</div>` +
      `<div class="schematic-legend"><span>Green: measured</span>` +
      `<span>Amber: skipped / unknown</span>` +
      `<span>Dashed: missing</span></div></div>`;
    return `<div class="cal-diagram"><h3>Rooms and connections</h3>` +
      `<p class="hint">Check rooms for this run, or tap a room name ` +
      `to calibrate only that room. Checked devices capture at the ` +
      `same time; carry them together.</p>` +
      `<div class="compact-scroll" tabindex="0" role="region" ` +
      `aria-label="Calibration rooms"><table class="compact-table ` +
      `cal-room-table"><thead><tr><th scope="col">Run</th>` +
      `<th scope="col">Room</th><th scope="col" class="col-floor">Floor</th>` +
      `<th scope="col" title="A signal sample is one 5-second Bluetooth snapshot: which proxies heard the device and at what estimated distance.">Calibration progress</th>` +
      `<th scope="col">Quality</th>` +
      `<th scope="col">Spots</th>` +
      `<th scope="col" class="col-last">Last calibrated</th>` +
      `<th scope="col" class="num col-conn">Connections</th></tr></thead>` +
      `<tbody>${rows}</tbody></table></div>` +
      detail + schematic + connections + this._selfCalibrationHtml() + `</div>`;
  }


  async _selfCall(payload, message) {
    this._busy = true;
    this._guided.error = null;
    try {
      await this._hass.callWS(payload);
      this._guided.message = message || null;
    } catch (err) {
      this._guided.error =
        (err && err.message) || "Self-calibration request failed";
    }
    this._busy = false;
    this._guided.signature = "";
    await this._loadGuided();
  }

  _selfAction(action, batchId) {
    if (action === "batch") {
      this._selfCall(
        { type: "irk_enrollment/self_calibration_batch" },
        "Batch analysis complete. Review the proposal below.");
    } else if (action === "promote" && batchId) {
      this._selfCall(
        { type: "irk_enrollment/self_calibration_promote",
          batch_id: batchId },
        "Promoted. Pseudo samples now join the classifier at capped, " +
        "decaying weight; manual calibration stays ground truth.");
    } else if (action === "clear") {
      this._selfCall(
        { type: "irk_enrollment/self_calibration_clear" },
        "Pseudo samples and batches cleared.");
    }
  }

  _selfCalibrationHtml() {
    const self = (this._guided.payload || {}).self_calibration;
    if (!self) return "";
    const settings = self.settings || {};
    const pct = (v) => v == null ? "n/a" : `${Math.round(v * 100)}%`;
    const roomRows = (self.devices || []).flatMap((device) =>
      (device.rooms || []).map((room) => {
        const total = room.manual_samples + room.pseudo_samples;
        const pseudoPct = total
          ? Math.round(100 * room.pseudo_samples / total) : 0;
        const label = [device.person_label, device.device_label]
          .filter(Boolean).join(" / ");
        return `<tr><td>${this._esc(label)}</td>` +
          `<td>${this._esc(room.room)}</td>` +
          `<td class="num">${room.manual_samples}</td>` +
          `<td class="num">${room.pseudo_samples}</td>` +
          `<td>${this._bar(pseudoPct,
            `${room.room} pseudo share`)}` +
          `<span class="sub">${pseudoPct}% pseudo</span></td>` +
          `<td class="num">${room.effective_weight}</td></tr>`;
      })).join("");
    const batch = (self.batches || [])[0] || null;
    const batchHtml = batch
      ? `<div class="compact-scroll" tabindex="0" role="region" ` +
        `aria-label="Latest self-calibration batch">` +
        `<table class="compact-table"><thead><tr>` +
        `<th scope="col">Batch</th><th scope="col" class="num">Holdout</th>` +
        `<th scope="col" class="num">Accuracy manual</th>` +
        `<th scope="col" class="num">Accuracy +pseudo</th>` +
        `<th scope="col" class="num">Log-loss manual</th>` +
        `<th scope="col" class="num">Log-loss +pseudo</th>` +
        `<th scope="col" class="num">Outliers</th>` +
        `<th scope="col">Verdict</th></tr></thead><tbody><tr>` +
        `<td>${this._esc(String(batch.created_at || "").slice(0, 16)
          .replace("T", " "))} UTC</td>` +
        `<td class="num">${(batch.baseline || {}).n ?? 0}</td>` +
        `<td class="num">${pct((batch.baseline || {}).accuracy)}</td>` +
        `<td class="num">${pct((batch.candidate || {}).accuracy)}</td>` +
        `<td class="num">${(batch.baseline || {}).log_loss ?? "n/a"}</td>` +
        `<td class="num">${(batch.candidate || {}).log_loss ?? "n/a"}</td>` +
        `<td class="num">${(batch.drift || {}).outlier_pct ?? 0}%</td>` +
        `<td>${batch.status === "promoted" ? "Promoted"
          : batch.recommend_promotion ? "Recommend promotion"
          : `Blocked: ${this._esc(
              (batch.blocked_reasons || []).join(", "))}`}</td>` +
        `</tr></tbody></table></div>` +
        (batch.recommend_promotion && batch.status !== "promoted" &&
            self.promoted_batch_id !== batch.id
          ? `<div class="guided-actions"><button class="primary" ` +
            `data-self-action="promote" data-self-batch="${this._esc(batch.id)}">` +
            `Promote pseudo samples (capped weight)</button></div>` : "")
      : `<p class="hint">No batch yet. Batches run automatically every ` +
        `${settings.batch_interval_hours || 24}h once ` +
        `${settings.batch_min_new_samples || 20} new pseudo samples exist, ` +
        `or run one now.</p>`;
    return `<div class="self-calibration"><h3>Self-calibration (shadow)</h3>` +
      `<p class="hint">Records a pseudo-labeled signal sample only when ` +
      `classifier, Bermuda, nearest-proxy room and a ` +
      `${settings.min_dwell_seconds || 120}s stable dwell all agree at ` +
      `&ge;${Math.round((settings.min_confidence || 0.9) * 100)}% ` +
      `confidence. Pseudo samples stay separate from manual calibration, ` +
      `decay (half-life ${settings.half_life_days || 30} days), and join ` +
      `the classifier only after a holdout-validated batch you promote. ` +
      `Effective weight is capped at ` +
      `${Math.round((settings.max_weight_fraction_of_manual || 0.5) * 100)}% ` +
      `of manual samples per room.</p>` +
      `<label class="consent"><input id="self-enabled" type="checkbox"` +
      `${settings.enabled ? " checked" : ""}> Record high-confidence ` +
      `pseudo samples</label>` +
      (self.promoted_at
        ? `<p class="hint">Promoted ${this._esc(
            String(self.promoted_at).slice(0, 16).replace("T", " "))} UTC.</p>`
        : "") +
      (roomRows
        ? `<div class="compact-scroll" tabindex="0" role="region" ` +
          `aria-label="Manual versus pseudo samples by room">` +
          `<table class="compact-table"><thead><tr>` +
          `<th scope="col">Device</th><th scope="col">Room</th>` +
          `<th scope="col" class="num">Manual</th>` +
          `<th scope="col" class="num">Pseudo</th>` +
          `<th scope="col">Pseudo share</th>` +
          `<th scope="col" class="num">Effective weight</th>` +
          `</tr></thead><tbody>${roomRows}</tbody></table></div>`
        : `<p class="hint">No pseudo samples yet.</p>`) +
      batchHtml +
      `<div class="guided-actions">` +
      `<button class="secondary" data-self-action="batch">Run batch now</button>` +
      `<button class="secondary" data-self-action="clear">Clear pseudo samples</button>` +
      `</div></div>`;
  }

  _guidedDeviceChecksHtml() {
    const payload = this._guided.payload || {};
    const picked = new Set(this._guidedSelectedDeviceIndexes());
    const boxes = (payload.devices || []).map((device) => {
      const label = [device.person_label, device.device_label]
        .filter(Boolean).join(" / ") || `Device ${device.index}`;
      const heard = device.proxies_heard > 0
        ? `heard by ${device.proxies_heard} prox${device.proxies_heard === 1 ? "y" : "ies"}`
        : "not heard now";
      return `<label><input type="checkbox" ` +
        `data-guided-device="${device.index}"` +
        `${picked.has(device.index) ? " checked" : ""}> ` +
        `${this._esc(label)} <span class="sub">${heard}</span></label>`;
    }).join("");
    return `<h3>Devices (capture together)</h3>` +
      `<div class="guided-checks">${boxes ||
        '<span class="hint">No enrolled devices.</span>'}</div>`;
  }

  _guidedLastRunBannerHtml() {
    const payload = this._guided.payload || {};
    const run = (payload.recent_runs || [])
      .find((r) => r.type === "calibration" &&
        ["completed", "abandoned"].includes(r.status));
    if (!run || run.id === this._guided.dismissedRunId) return "";
    const items = run.items || [];
    const done = items.filter((i) => i.status === "done");
    const skipped = items.filter((i) => i.status === "skipped");
    const failed = items.filter((i) => i.status === "error");
    const windows = done.reduce((sum, i) => sum + (i.windows || 0), 0);
    const rooms = [...new Set(items.map((i) => i.room).filter(Boolean))];
    const devices = (run.devices || []).map((d) =>
      [d.person_label, d.device_label].filter(Boolean).join(" / "))
      .filter(Boolean);
    const perRoom = rooms.map((room) => {
      const roomDone = done.filter((i) => i.room === room);
      const roomWindows = roomDone.reduce(
        (sum, i) => sum + (i.windows || 0), 0);
      const spots = items.filter((i) => i.room === room).map((i) =>
        `${i.spot}: ${i.status === "done"
          ? `${i.windows || 0} signal samples saved` : i.status}`).join(" · ");
      return `<tr><td>${this._esc(room)}</td>` +
        `<td class="num">${roomWindows}</td><td>${this._esc(spots)}</td></tr>`;
    }).join("");
    const ok = run.status === "completed" && done.length > 0;
    return `<div class="cal-result-banner${ok ? " ok" : " warn-banner"}" ` +
      `role="status" data-guided-last-result="${this._esc(run.id)}">` +
      `<h3>${ok ? "Calibration saved" : "Calibration ended"}` +
      `${rooms.length ? ` — ${rooms.map((r) => this._esc(r)).join(", ")}` : ""}</h3>` +
      `<p>${done.length} spot${done.length === 1 ? "" : "s"} recorded, ` +
      `<b>${windows} signal samples saved</b>` +
      `${devices.length ? ` for ${devices.map((d) => this._esc(d)).join(", ")}` : ""}` +
      `${skipped.length ? ` · ${skipped.length} skipped (progress kept)` : ""}` +
      `${failed.length ? ` · ${failed.length} failed` : ""}` +
      `${run.status === "abandoned" ? " · run abandoned, recorded spots above are kept" : ""}.</p>` +
      (perRoom
        ? `<div class="compact-scroll" tabindex="0" role="region" ` +
          `aria-label="Calibration result by room">` +
          `<table class="compact-table"><thead><tr><th scope="col">Room</th>` +
          `<th scope="col" class="num">Signal samples saved</th>` +
          `<th scope="col">Spots</th></tr></thead><tbody>${perRoom}` +
          `</tbody></table></div>` : "") +
      `<div class="guided-actions"><button class="secondary" ` +
      `data-guided-dismiss-result="${this._esc(run.id)}">Dismiss</button></div>` +
      `</div>`;
  }

  _guidedSetupHtml() {
    const payload = this._guided.payload || {};
    const form = this._guided.form;
    const view = this._guided.view;
    if (view === "readiness") return this._guidedReadinessHtml();
    const deviceControl = view === "calibration"
      ? this._guidedDeviceChecksHtml()
      : `<label for="guided-device">Person / device (one)</label>` +
        `<select id="guided-device">${this._guidedDeviceOptions(form.deviceIndex)}</select>`;
    const common = deviceControl +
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
      const spotHelp = {
        "center": ["Center", "middle of the room"],
        "far corner": ["Far corner", "corner farthest from the door"],
        "occupied": ["Occupied",
          "where you normally sit or stand — desk chair, couch, bedside"],
        "boundary": ["Boundary", "just inside the doorway"],
      };
      const spots = ["center", "far corner", "occupied", "boundary"]
        .map((spot) => {
          const [label, help] = spotHelp[spot];
          return `<label title="${this._esc(help)}">` +
            `<input type="checkbox" data-guided-spot="${spot}"` +
            `${form.spots.includes(spot) ? " checked" : ""}> ` +
            `${label} <span class="sub">${this._esc(help)}</span></label>`;
        }).join("");
      const deviceCount = this._guidedSelectedDeviceIndexes().length;
      const roomNames = (payload.areas || [])
        .filter((a) => selectedRooms.has(a.area_id)).map((a) => a.name);
      const roomPart = roomNames.length === 1 ? roomNames[0]
        : `${roomNames.length} rooms`;
      const startLabel = `Start guided calibration (${roomPart} · ` +
        `${deviceCount} device${deviceCount === 1 ? "" : "s"})`;
      const canStart = this._guidedCanStartCalibration();
      return this._guidedLastRunBannerHtml() +
        this._guidedPrechecksHtml() +
        this._calDiagramHtml(selectedRooms) + common +
        `<h3>Spots per room</h3><div class="guided-checks guided-spots">${spots}</div>` +
        `<div class="rowflex">` +
        `<div><label for="guided-custom-spot">Custom spot</label>` +
        `<input id="guided-custom-spot" type="text" maxlength="80" value="${this._esc(form.customSpot)}" placeholder="e.g. couch arm"></div>` +
        `<div><label for="guided-duration">Record per spot</label>` +
        `<select id="guided-duration">` +
        [15, 20, 30, 45, 60].map((sec) =>
          `<option value="${sec}"${Number(form.duration) === sec ? " selected" : ""}>` +
          `${sec} seconds (about ${Math.round(sec / 5)} signal samples)</option>`
        ).join("") + `</select></div>` +
        `<div><label for="guided-settle">Settle seconds</label>` +
        `<input id="guided-settle" type="number" min="0" max="60" value="${form.settle}"></div>` +
        `</div>` +
        `<div class="guided-actions"><button class="primary" data-guided-start="calibration"` +
        `${canStart ? "" : " disabled"}>${this._esc(startLabel)}</button></div>` +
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
      (unknown.length
        ? `<details class="cal-connections"><summary>Unknown pairs ` +
          `blocked from route (${unknown.length})</summary>` +
          `<div class="compact-scroll" tabindex="0" role="region" ` +
          `aria-label="Unknown room pairs"><table class="compact-table">` +
          `<tr><th>Room A</th><th>Room B</th><th>Status</th></tr>` +
          unknown.map((edge) =>
            `<tr><td>${this._esc(edge.a_room)}</td>` +
            `<td>${this._esc(edge.b_room)}</td><td>Unknown</td></tr>`
          ).join("") + `</table></div></details>`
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
      const n = (run.devices || []).length;
      const together = n > 1 ? ` Carry all ${n} devices together.` : "";
      if (run.phase === "move")
        return `Go to ${item.room}, ${item.spot}. Carry: ${config.carry}. Door: ${config.door}.${together}`;
      if (run.phase === "settle") return `Stay at ${item.room}, ${item.spot}. Settling.${together}`;
      if (run.phase === "capture") return `Stay at ${item.room}, ${item.spot}. Capturing.${together}`;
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
    const runDevices = (run.devices || []).map((d) =>
      [d.person_label, d.device_label].filter(Boolean).join(" / ") ||
      "Device").join(", ");
    const devicesHtml = runDevices
      ? `<p class="hint">${run.type === "calibration" &&
          (run.devices || []).length > 1
          ? "Capturing together" : "Device"}: ${this._esc(runDevices)}</p>`
      : "";
    let resultHtml = "";
    if (run.phase === "result" && result) {
      const perDevice = result.devices_result || [];
      const perDeviceHtml = perDevice.length > 1
        ? `<div class="table-wrap"><table><tr><th>Device</th>` +
          `<th>Heard signal samples</th><th>Signal samples</th></tr>` +
          perDevice.map((d) => `<tr><td>${this._esc(
            [d.person_label, d.device_label].filter(Boolean).join(" / ") ||
            "Device")}</td><td>${d.heard_windows}</td>` +
            `<td>${d.windows}</td></tr>`).join("") +
          `</table></div>`
        : "";
      resultHtml = result.ok
        ? this._statStrip(result.windows != null
            ? [[result.windows,
                `Signal samples${perDevice.length > 1 ? " (each device)" : ""}`],
               ...(perDevice.length > 1 ? []
                 : [[result.heard_windows, "Heard signal samples"],
                    [result.all_absent_windows, "All-absent signal samples"]]),
               [result.proxies_heard, "Proxies heard"]]
            : [[result.latency_seconds == null ? "-"
                  : result.latency_seconds + "s", "Threshold latency"],
               [result.arrival_latency_seconds == null ? "-"
                  : result.arrival_latency_seconds + "s",
                "Arrival latency"]]) + perDeviceHtml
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
        ? `${row.windows || 0} signal samples, ${row.proxies_heard || 0} proxies`
        : row.latency_seconds == null ? "-" : `${row.latency_seconds}s latency`;
      return `<tr><td>${index + 1}</td><td>${this._esc(label)}</td>` +
        `<td class="status-${this._esc(row.status)}">${this._esc(row.status)}</td>` +
        `<td>${this._esc(detail)}</td></tr>`;
    }).join("");
    return this._statStrip([
      [`${progress.current || 0}/${progress.total || 0}`, "Current item"],
      [progress.done || 0, "Done"],
      [progress.skipped || 0, "Skipped"],
      [this._esc(run.phase), "Phase"],
    ]) +
      `<div class="bar" role="img" aria-label="Guided progress ${pct}%">` +
      `<div data-guided-progress-pct="${pct}" style="width:${pct}%"></div></div>` +
      (result && result.skipped
        ? `<p class="cal-result-banner" role="status">Skipped ` +
          `${this._esc(result.room || "")} / ${this._esc(result.spot || "")}. ` +
          `Progress kept: ${progress.done || 0} done, ` +
          `${progress.skipped || 0} skipped.</p>` : "") +
      warnings.map((warning) => `<p class="warn">${this._esc(warning)}</p>`).join("") +
      (run.error && run.phase !== "result" ? `<p class="warn">${this._esc(run.error)}</p>` : "") +
      devicesHtml +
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
      this._statStrip([
        [metrics.dwell_samples || 0, "Dwell samples"],
        [metrics.transition_latency_median_seconds == null ? "-"
          : metrics.transition_latency_median_seconds + "s", "Median latency"],
        [metrics.transition_latency_p90_seconds == null ? "-"
          : metrics.transition_latency_p90_seconds + "s", "p90 latency"],
        [metrics.flap_per_hour == null ? "-" : metrics.flap_per_hour,
          "Flaps / hour"],
        [metrics.impossible_transitions || 0, "Impossible transitions"],
      ]) +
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
        `<td>${this._bar(pct, room.room + " signal samples")}</td><td>${room.sessions}</td>` +
        `<td>${this._esc((room.missing_spots || []).join(", ") || "None")}</td>` +
        `<td>${this._esc(spots)}</td><td>${this._esc(passes)}</td></tr>`;
    }).join("");
    const edges = (readiness.edges || []).map((edge) =>
      `<tr><td>${this._esc(edge.from_room)}</td><td>${this._esc(edge.to_room)}</td>` +
      `<td>${edge.covered ? "Covered" : "Missing"}</td><td>${edge.directions_covered}/2</td></tr>`
    ).join("");
    const thresholds = payload.thresholds || {};
    const thresholdLabels = {
      windows_per_room_min: "Signal samples per room minimum",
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
        ? `<div class="table-wrap"><table><tr><th>Room</th><th>Signal samples</th><th></th><th>Sessions</th><th>Missing spots</th><th>Spots</th><th>Passes</th></tr>${rooms}</table></div>`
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

  // Poll re-renders replace guided body HTML. Without this the
  // momentary height collapse clamps the HA scroll container to
  // the top every poll, making the bottom unreachable. Capture
  // every scrolled ancestor (window, HA panel scroller, shadow
  // scroll regions) and restore after the replacement.
  _captureScroll() {
    const saved = [];
    const seen = new Set();
    const save = (el) => {
      if (!el || seen.has(el)) return;
      seen.add(el);
      if (el.scrollTop || el.scrollLeft) {
        saved.push([el, el.scrollTop, el.scrollLeft]);
      }
    };
    if (typeof window !== "undefined") {
      saved.push([window, window.scrollY || 0, window.scrollX || 0]);
    }
    if (typeof document !== "undefined") save(document.scrollingElement);
    let node = this;
    while (node) {
      save(node);
      node = node.parentElement ||
        (node.getRootNode && node.getRootNode().host) || null;
      if (node === this) break;
    }
    if (this.shadowRoot && this.shadowRoot.querySelectorAll) {
      this.shadowRoot.querySelectorAll("*").forEach(save);
    }
    return saved;
  }

  _restoreScroll(saved) {
    const apply = () => {
      for (const [el, top, left] of saved || []) {
        if (el === (typeof window !== "undefined" ? window : null)) {
          if (window.scrollY !== top || window.scrollX !== left) {
            window.scrollTo(left, top);
          }
        } else if (el && el.isConnected !== false) {
          if (el.scrollTop !== top) el.scrollTop = top;
          if (el.scrollLeft !== left) el.scrollLeft = left;
        }
      }
    };
    apply();
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(apply);
    }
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
    const restore = focused && body.contains(focused) && focused.dataset
      ? [["guidedAction", "data-guided-action"],
         ["calRoom", "data-cal-room"],
         ["guidedDevice", "data-guided-device"],
         ["guidedRoom", "data-guided-room"],
         ["guidedSpot", "data-guided-spot"]]
          .find(([key]) => focused.dataset[key] != null)
      : null;
    const restoreValue = restore ? focused.dataset[restore[0]] : null;
    const scroll = this._captureScroll();
    body.innerHTML = payload.active_run
      ? this._guidedActiveHtml(payload.active_run)
      : this._guidedSetupHtml();
    if (restore) {
      const el = body.querySelector(
        `[${restore[1]}="${CSS.escape(restoreValue)}"]`
      );
      // preventScroll: restoring focus must not yank the page.
      if (el) el.focus({ preventScroll: true });
    }
    this._restoreScroll(scroll);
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
    return `<table><tr><th>Room</th><th>Signal samples</th><th>vs 8</th><th>Sessions</th></tr>${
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
      vertical_attenuation_db:
        p.vertical_attenuation_db == null ? 0 : p.vertical_attenuation_db,
    })).filter((p) => p.id);
    const clientProfiles = (cfg.client_adjustment_profiles || []).map((p) => ({
      id: p.id, name: p.name || p.id, kind: p.kind || "",
      model: p.model || "",
      tx_offset_db: p.tx_offset_db == null ? "" : p.tx_offset_db,
      formula: p.formula || "constant_db",
      scale: p.scale == null ? 1 : p.scale,
      exponent: p.exponent == null ? 1 : p.exponent,
    })).filter((p) => p.id);
    const liveRows = root.proxies || cfg.proxies || [];
    const seenProxyIds = new Set();
    const toProxy = (row, saved, discovered) => {
      const loc = saved || row.location || row;
      const adjustment = adjustmentById.get(row.proxy_id || row.id) ||
        row.adjustment || {};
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
        profile_id: adjustment.profile_id || "",
        rssi_offset_override_db:
          adjustment.rssi_offset_override_db == null
            ? "" : adjustment.rssi_offset_override_db,
        vertical_attenuation_override_db:
          adjustment.vertical_attenuation_override_db == null
            ? "" : adjustment.vertical_attenuation_override_db,
        floor_id: row.floor_id || null,
        bermuda_offset_db: row.bermuda_offset_db == null
          ? null : row.bermuda_offset_db,
        discovered,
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
      proxies.push(toProxy(row, savedById.get(id), true));
    }
    // Saved placements for proxies not currently discovered stay
    // editable instead of being silently dropped on the next save.
    for (const loc of cfg.proxy_locations || []) {
      if (loc.proxy_id && !seenProxyIds.has(loc.proxy_id)) {
        seenProxyIds.add(loc.proxy_id);
        proxies.push(toProxy({ proxy_id: loc.proxy_id }, loc, false));
      }
    }
    // Same for saved profile/override adjustments with no saved
    // placement and no live discovery: keep the row so the next
    // save preserves the adjustment instead of dropping it.
    for (const adj of cfg.proxy_adjustments || []) {
      if (adj.proxy_id && !seenProxyIds.has(adj.proxy_id)) {
        seenProxyIds.add(adj.proxy_id);
        proxies.push(toProxy({ proxy_id: adj.proxy_id }, null, false));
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
      areas, adjacency, proxies, profiles, clientProfiles,
      clientAdjustments: cfg.client_adjustments || [],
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
        vertical_attenuation_override_db: "", floor_id: null,
        bermuda_offset_db: null, discovered: null })),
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
          errors.push(`${p.proxy_name}: horizontal offset override must be -60 to 60 dB or empty.`);
        }
        const vertical = p.vertical_attenuation_override_db;
        if (vertical !== "" && vertical != null &&
            (!Number.isFinite(Number(vertical)) ||
             Number(vertical) < -60 || Number(vertical) > 60)) {
          errors.push(`${p.proxy_name}: vertical attenuation override must be -60 to 60 dB or empty.`);
        }
      }
      for (const p of s.proxies) {
        if (p.profile_id &&
            !(s.profiles || []).some((profile) => profile.id === p.profile_id)) {
          errors.push(`${p.proxy_name}: adjustment profile ` +
            `"${p.profile_id}" no longer exists. Pick a profile or None.`);
        }
      }
      for (const profile of s.profiles || []) {
        const value = Number(profile.rssi_offset_db);
        if (!Number.isFinite(value) || value < -60 || value > 60) {
          errors.push(`Profile ${profile.name}: horizontal offset must be -60 to 60 dB.`);
        }
        const vertical = Number(profile.vertical_attenuation_db || 0);
        if (!Number.isFinite(vertical) || vertical < -60 || vertical > 60) {
          errors.push(`Profile ${profile.name}: vertical attenuation must be -60 to 60 dB.`);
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
    const tiles = this._statStrip([
      [this._esc(status), "Floorplan prior status"],
      [data.eligible_rooms || 0, "Eligible rooms"],
      [`${data.matched_proxies || 0}/${data.eligible_proxies || 0}`,
        "Matched / eligible proxies"],
      [data.blocked_rows || 0, "Blocked rows"],
    ]);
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
        ? `<div class="table-wrap"><table aria-label="Geometry prior strength"><tr><th>Room</th><th>Measured signal samples</th><th>Prior strength</th><th>Prior weight</th><th></th><th>Coverage</th></tr>${roomRows}</table></div>`
        : "") +
      (heatRows
        ? `<div class="table-wrap"><table class="geometry-heat" aria-label="Proxy room expected distances"><tr><th>Room / spot</th>${proxies.map((p) => `<th>${this._esc(p.name)}</th>`).join("")}</tr>${heatRows}</table></div>`
        : '<p class="hint">No proxy-room prior rows. Import a measured irk-house-map to compute them.</p>');
  }

  _geometrySettingsHtml() {
    const settings = this._setup.geometrySettings;
    if (!settings) return "";
    const field = (name, label, step) =>
      `<div><label for="setup-geometry-${name}">${label}</label>` +
      `<input id="setup-geometry-${name}" type="number" step="${step}" ` +
      `data-geometry="${name}" value="${this._esc(settings[name])}"></div>`;
    const attenuation = Object.entries(settings.attenuation_db || {})
      .map(([name, value]) =>
        `<tr><td>${this._esc(name.replaceAll("_", " "))}</td>` +
        `<td><input type="number" step="0.5" min="0" max="40" ` +
        `aria-label="${this._esc(name.replaceAll("_", " "))} attenuation dB" ` +
        `data-attenuation="${this._esc(name)}" value="${this._esc(value)}"></td></tr>`)
      .join("");
    return `<h3>Floorplan prior settings</h3>` +
      `<label class="consent"><input type="checkbox" data-geometry-enabled="1"` +
      `${settings.enabled ? " checked" : ""}> Enable geometry priors</label>` +
      `<p class="hint">Defaults are estimates. Measured calibration progressively replaces prior weight; geometry alone cannot confirm a room.</p>` +
      `<div class="rowflex">` +
      field("strength_windows", "Prior strength (signal samples)", "0.5") +
      field("distance_scale", "Bermuda / physical distance scale", "0.1") +
      field("path_loss_exponent", "Path-loss exponent", "0.1") +
      field("sigma_log10", "Sigma (log10 ft)", "0.01") +
      `</div><details><summary>Attenuation estimates (dB)</summary>` +
      `<div class="setup-table-wrap"><table><tr><th>Class</th><th>dB estimate</th></tr>${attenuation}</table></div></details>`;
  }

  // Per-step completion from the draft being edited, with the real
  // counts shown in the step strip. Unknown stays unknown: no
  // confirmed connection is not "done", an unplaced proxy is not
  // placed, and an unsaved draft is not saved.
  _setupStepStates() {
    const s = this._setup;
    const pairs = s.selected.length < 2
      ? 0 : (s.selected.length * (s.selected.length - 1)) / 2;
    const confirmedPairs = new Set(s.adjacency
      .filter((e) => e.confirmed && e.a && e.b)
      .map((e) => [e.a, e.b].sort().join("|")));
    const placed = s.proxies.filter((p) =>
      p.room_ids.filter(Boolean).length ===
        (p.mode === "intersection" ? 2 : 1)).length;
    return [
      { complete: s.selected.length > 0,
        detail: `${s.selected.length} / ${s.areas.length} selected` },
      { complete: pairs > 0 && confirmedPairs.size >= pairs,
        detail: pairs
          ? `${confirmedPairs.size} / ${pairs} pairs confirmed`
          : "Needs 2+ areas" },
      { complete: s.proxies.length > 0 && placed === s.proxies.length,
        detail: `${placed} / ${s.proxies.length} placed` },
      { complete: Boolean(s.updatedAt) && !s.dirty,
        detail: s.dirty ? "Unsaved changes"
          : s.hasHouseMap ? "Map stored" : "No map imported" },
    ];
  }

  _setupProgressPct(step) {
    return Math.max(1, Math.min(4, step)) * 25;
  }

  // Step-strip navigation: back is always allowed; forward
  // validates each step passed, stopping on the first failure.
  _setupGoto(step) {
    const s = this._setup;
    if (!s.loaded || step === s.step || step < 1 || step > 4) return;
    if (step > s.step) {
      for (let at = s.step; at < step; at += 1) {
        s.errors = this._setupValidate(at);
        if (s.errors.length) {
          s.step = at;
          this._renderSetup("errors");
          this._update();
          return;
        }
      }
    }
    s.errors = [];
    s.step = step;
    this._renderSetup("title");
    this._update();
  }

  _proxyPlacementState(p) {
    const rooms = p.room_ids.filter(Boolean).length;
    const need = p.mode === "intersection" ? 2 : 1;
    if (rooms === need) return "Placed";
    return rooms ? "Partially placed" : "Unplaced";
  }

  _proxyStatusText(p) {
    if (p.discovered === false) return "Saved, not discovered";
    if (p.online === true) return "Online";
    if (p.online === false) return "Offline";
    return "Status unknown";
  }

  // Effective RSSI offset exactly as the backend computes it:
  // per-proxy override wins, then the adjustment profile, else
  // no managed offset. An unknown profile is named, not hidden.
  _effectiveOffsetText(p) {
    const profile = p.profile_id
      ? (this._setup.profiles || []).find((row) => row.id === p.profile_id)
      : null;
    const horizontal = p.rssi_offset_override_db !== "" &&
        p.rssi_offset_override_db != null
      ? `${p.rssi_offset_override_db} dB horizontal (override)`
      : profile
        ? `${profile.rssi_offset_db} dB horizontal (${profile.name})`
        : p.profile_id
          ? `Unknown profile "${p.profile_id}"`
          : "No horizontal offset managed";
    const vertical = p.vertical_attenuation_override_db !== "" &&
        p.vertical_attenuation_override_db != null
      ? `${p.vertical_attenuation_override_db} dB vertical (override)`
      : profile
        ? `${profile.vertical_attenuation_db || 0} dB vertical (${profile.name})`
        : "0 dB vertical";
    return `${horizontal} · ${vertical}`;
  }

  _setupHtml() {
    const s = this._setup;
    if (!s.loaded) return '<p class="hint">Loading locating config.</p>';
    const errors = s.errors && s.errors.length
      ? `<div class="error" role="alert" tabindex="-1" data-setup-errors>` +
        `${s.errors.map((e) => this._esc(e)).join("<br>")}</div>` : "";
    const banner =
      (s.error ? `<p class="hint">${this._esc(s.error)}</p>` : "") +
      (s.message ? `<p class="hint" role="status">${this._esc(s.message)}</p>` : "") + errors;
    const title = (text) =>
      `<h3 tabindex="-1" data-setup-title>${text}</h3>`;
    const nav = (back, nextLabel) =>
      `<div class="setup-nav">` +
      (back ? '<button class="secondary" data-action="setup-back">Back</button>' : "") +
      `<span class="spacer"></span>` +
      `<span class="setup-step-count">Step ${s.step} of 4</span>` +
      (s.dirty
        ? '<button class="secondary" data-action="setup-discard">Discard changes</button>'
        : "") +
      (nextLabel ? `<button class="primary" data-action="setup-next">${nextLabel}</button>` : "") +
      `</div>`;
    if (s.step === 1) {
      const query = (s.search || "").trim().toLowerCase();
      const rows = s.areas.map((a) =>
        `<label class="${s.selected.includes(a.area_id) ? "selected" : ""}" ` +
        `data-search="${this._esc(a.name.toLowerCase())}"` +
        `${query && !a.name.toLowerCase().includes(query) ? ' style="display:none"' : ""}>` +
        `<input type="checkbox" data-area="${this._esc(a.area_id)}"` +
        `${s.selected.includes(a.area_id) ? " checked" : ""}> ` +
        `${this._esc(a.name)}${a.floor_name || a.floor_id ? ` <span class="hint">${this._esc(a.floor_name || a.floor_id)}</span>` : ""}` +
        `${a.calibration_windows ? ` <span class="badge">${a.calibration_windows} signal samples</span>` : ""}</label>`
      ).join("");
      const anyVisible = s.areas.some(
        (a) => !query || a.name.toLowerCase().includes(query));
      return banner +
        title("Step 1: Locating areas") +
        `<details><summary>About this step</summary><p>All Home Assistant ` +
        `areas are listed. Select the subset used for room locating; ` +
        `unselected areas are never classified into.</p></details>` +
        `<label for="setup-search">Search areas</label>` +
        `<input id="setup-search" type="search" autocomplete="off" ` +
        `value="${this._esc(s.search || "")}" placeholder="Search areas">` +
        `<p class="hint" role="status"><span id="setup-selected-count">${s.selected.length}</span> of ${s.areas.length} selected` +
        `${s.selectionSource === "default" ? " (backend defaults until first save)" : ""}</p>` +
        (s.selected.length ? "" :
          `<p class="warn">No locating areas selected. Saving this ` +
          `turns the room HMM off; no room classification runs.</p>`) +
        `<div class="area-list">${rows || '<p class="hint">No Home Assistant areas found.</p>'}` +
        `<p class="hint" id="setup-no-match"${anyVisible ? " hidden" : ""}>No areas match the search.</p></div>` +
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
      const confirmed = s.adjacency.filter((e) => e.confirmed).length;
      const rows = s.adjacency.map((e, i) =>
        `<tr><td><select data-edge="${i}" data-field="a" aria-label="Connection ${i + 1} room A">${this._roomOptions(e.a, true)}</select></td>` +
        `<td><select data-edge="${i}" data-field="b" aria-label="Connection ${i + 1} room B">${this._roomOptions(e.b, true)}</select></td>` +
        `<td><select data-edge="${i}" data-field="type" aria-label="Connection ${i + 1} type">${typeOptions(e.type)}</select></td>` +
        `<td><input type="checkbox" data-edge="${i}" data-field="confirmed"${e.confirmed ? " checked" : ""} aria-label="Connection ${i + 1} confirmed"></td>` +
        `<td><button class="secondary" data-action="edge-remove" data-index="${i}" aria-label="Remove connection ${i + 1}">Remove</button></td></tr>`
      ).join("");
      return banner +
        title("Step 2: Room connections") +
        `<details><summary>About this step</summary><p>Add each walkable ` +
        `connection once. A pair with no row stays unknown; unknown is ` +
        `never treated as connected or as a wall. Only confirmed rows ` +
        `are stored as fact.</p></details>` +
        `<p class="hint" role="status">${confirmed} confirmed · ` +
        `${s.adjacency.length - confirmed} unconfirmed · ` +
        `${unknownPairCount} unknown pair(s)</p>` +
        `<div class="setup-table-wrap"><table><tr><th>Room A</th><th>Room B</th><th>Type</th><th>Confirmed</th><th></th></tr>${
          rows || '<tr><td colspan="5">No connections yet. All pairs unknown.</td></tr>'
        }</table></div>` +
        `<div><button class="secondary" data-action="edge-add">Add connection</button></div>` +
        nav(true, "Next: Proxy locations");
    }
    if (s.step === 3) {
      const profileRows = (s.profiles || []).map((profile, i) =>
        `<tr><td>${this._esc(profile.name)}</td>` +
        `<td><input type="number" step="0.5" min="-60" max="60" ` +
        `data-profile="${i}" data-field="rssi_offset_db" ` +
        `value="${this._esc(profile.rssi_offset_db)}" ` +
        `aria-label="${this._esc(profile.name)} horizontal RSSI offset dB"></td>` +
        `<td><input type="number" step="0.5" min="-60" max="60" ` +
        `data-profile="${i}" data-field="vertical_attenuation_db" ` +
        `value="${this._esc(profile.vertical_attenuation_db || 0)}" ` +
        `aria-label="${this._esc(profile.name)} vertical attenuation dB"></td>` +
        `<td>${s.proxies.filter((p) => p.profile_id === profile.id).length} prox${s.proxies.filter((p) => p.profile_id === profile.id).length === 1 ? "y" : "ies"}</td>` +
        `<td><button class="secondary" data-action="profile-remove" ` +
        `data-index="${i}" aria-label="Remove profile ${this._esc(profile.name)}">Remove</button></td></tr>`).join("");
      const profilesHtml =
        `<section class="setup-section" aria-labelledby="adjustment-profiles-heading"><h3 id="adjustment-profiles-heading">Adjustment profiles</h3>` +
        `<p class="hint">Horizontal offset is added to RSSI in Bermuda. ` +
        `Vertical attenuation applies only cross-floor in IRK distance ` +
        `and room scoring; positive increases cross-floor distance. ` +
        `Per-proxy overrides win over the profile.</p>` +
        `<div class="setup-table-wrap"><table class="profile-table"><tr><th>Profile</th><th>Horizontal dB</th><th>Vertical dB</th><th>Assigned</th><th></th></tr>${
          profileRows ||
          '<tr><td colspan="5">No profiles yet.</td></tr>'}</table></div>` +
        `<div><button class="secondary" data-action="profile-add-atom">` +
        `Add ATOM profile</button></div></section>`;
      const clientRows = (s.clientProfiles || []).map((profile, i) =>
        `<tr><td>${this._esc(profile.name)}</td>` +
        `<td>${this._esc(profile.kind || "-")}</td>` +
        `<td>${this._esc(profile.model || "-")}</td>` +
        `<td>${this._esc(profile.formula === "power_law"
          ? `power ${profile.scale}x^${profile.exponent}`
          : "constant dB")}</td>` +
        `<td><input type="number" step="0.5" min="-60" max="60" ` +
        `data-client-profile="${i}" data-field="tx_offset_db" ` +
        `value="${this._esc(profile.tx_offset_db)}" ` +
        `aria-label="${this._esc(profile.name)} client TX offset dB"></td>` +
        `<td><button class="secondary" data-action="client-profile-remove" ` +
        `data-index="${i}" aria-label="Remove client profile ${this._esc(profile.name)}">Remove</button></td></tr>`).join("");
      const clientProfilesHtml =
        `<section class="setup-section" aria-labelledby="client-profiles-heading"><h3 id="client-profiles-heading">Client device profiles</h3>` +
        `<p class="hint">TX offset for tracked clients (watch/phone/tablet), ` +
        `matched by model then kind. Positive = weaker transmitter, ` +
        `corrected distance shrinks before the 90 ft far-censor, ` +
        `so weak-transmitter sightings are used, not discarded. ` +
        `Galaxy Watch fitted +33.0 dB from 11 paired phone/watch ` +
        `medians; power-law exponent 1.003, so constant dB.</p>` +
        `<div class="setup-table-wrap"><table class="profile-table"><tr><th>Profile</th><th>Kind</th><th>Model match</th><th>Formula</th><th>TX offset dB</th><th></th></tr>${
          clientRows ||
          '<tr><td colspan="6">No client profiles yet.</td></tr>'}</table></div>` +
        `<div><button class="secondary" data-action="client-profile-add-watch">` +
        `Add Galaxy Watch seed (+33.0 dB)</button></div></section>`;
      const placed = s.proxies.filter(
        (p) => this._proxyPlacementState(p) === "Placed").length;
      const online = s.proxies.filter((p) => p.online === true).length;
      const offline = s.proxies.filter((p) => p.online === false).length;
      const statusUnknown = s.proxies.length - online - offline;
      const rows = s.proxies.map((p, i) => {
        const cls = p.online === true ? "online" : p.online === false ? "offline" : "";
        const fieldId = (field) => `setup-proxy-${i}-${field}`;
        const unknownProfile = p.profile_id &&
          !(s.profiles || []).some((profile) => profile.id === p.profile_id);
        const needsAttention =
          this._proxyPlacementState(p) !== "Placed" || unknownProfile;
        return `<details class="setup-proxy" aria-label="${this._esc(p.proxy_name)}"` +
          `${needsAttention ? " open" : ""}>` +
          `<summary><span class="dot ${cls}"></span>${this._esc(p.proxy_name)} ` +
          `<span class="badge">${this._proxyPlacementState(p)}</span> ` +
          `<span class="badge">${this._proxyStatusText(p)}</span> ` +
          `<span class="hint">Effective offset ${this._esc(this._effectiveOffsetText(p))}</span></summary>` +
          `<div class="setup-proxy-body">` +
          `<p class="hint">${p.heartbeat_age_s == null
            ? "Heartbeat unknown"
            : `Last heartbeat ${Math.round(p.heartbeat_age_s)}s ago`} · ` +
          `Effective offset ${this._esc(this._effectiveOffsetText(p))}` +
          `${p.bermuda_offset_db == null ? "" : ` · Bermuda now ${p.bermuda_offset_db} dB`}</p>` +
          `<div class="rowflex">` +
          `<div><label for="${fieldId("mode")}">Placement</label><select id="${fieldId("mode")}" data-proxy="${i}" data-field="mode">` +
          `<option value="room"${p.mode === "room" ? " selected" : ""}>In one room</option>` +
          `<option value="intersection"${p.mode === "intersection" ? " selected" : ""}>Intersection of two rooms</option>` +
          `</select></div>` +
          `<div><label for="${fieldId("room0")}">${p.mode === "intersection" ? "Room 1" : "Room"}</label>` +
          `<select id="${fieldId("room0")}" data-proxy="${i}" data-field="room0">${this._roomOptions(p.room_ids[0] || "", true)}</select></div>` +
          (p.mode === "intersection"
            ? `<div><label for="${fieldId("room1")}">Room 2</label><select id="${fieldId("room1")}" data-proxy="${i}" data-field="room1">${this._roomOptions(p.room_ids[1] || "", true)}</select></div>`
            : "") +
          ["x", "y", "z"].map((axis) =>
            `<div><label for="${fieldId(axis)}">${axis} (optional)</label>` +
            `<input id="${fieldId(axis)}" type="number" step="any" data-proxy="${i}" data-field="${axis}" value="${this._esc(p[axis])}"></div>`
          ).join("") +
          `<div><label for="${fieldId("profile")}">Adjustment profile</label>` +
          `<select id="${fieldId("profile")}" data-proxy="${i}" data-field="profile_id">` +
          `<option value=""${p.profile_id ? "" : " selected"}>None</option>` +
          (unknownProfile
            ? `<option value="${this._esc(p.profile_id)}" selected>Unknown profile "${this._esc(p.profile_id)}"</option>`
            : "") +
          (s.profiles || []).map((profile) =>
            `<option value="${this._esc(profile.id)}"${
              p.profile_id === profile.id ? " selected" : ""}>${
              this._esc(profile.name)} (${this._esc(profile.rssi_offset_db)} dB)</option>`
          ).join("") + `</select></div>` +
          `<div><label for="${fieldId("override")}">Horizontal offset override dB</label>` +
          `<input id="${fieldId("override")}" type="number" step="0.5" min="-60" max="60" ` +
          `data-proxy="${i}" data-field="rssi_offset_override_db" ` +
          `value="${this._esc(p.rssi_offset_override_db)}" ` +
          `placeholder="${p.bermuda_offset_db == null ? "" :
            `Bermuda ${p.bermuda_offset_db}`}"></div>` +
          `<div><label for="${fieldId("vertical")}">Vertical attenuation override dB</label>` +
          `<input id="${fieldId("vertical")}" type="number" step="0.5" min="-60" max="60" ` +
          `data-proxy="${i}" data-field="vertical_attenuation_override_db" ` +
          `value="${this._esc(p.vertical_attenuation_override_db)}" ` +
          `placeholder="Cross-floor only"></div>` +
          `</div></div></details>`;
      }).join("");
      return banner +
        title("Step 3: Proxy locations") +
        `<details><summary>About this step</summary><p>Each proxy sits in ` +
        `one room or at the intersection of two rooms; leave the room ` +
        `empty to leave a proxy unplaced. Coordinates are ` +
        `optional and only for a measured position; leave empty when ` +
        `unmeasured.</p></details>` +
        `<p class="hint" role="status">${placed} / ${s.proxies.length} placed · ` +
        `${online} online · ${offline} offline · ${statusUnknown} status unknown · ` +
        `${(s.profiles || []).length} profile(s)</p>` +
        profilesHtml + clientProfilesHtml +
        (rows || '<p class="hint">No proxies discovered yet.</p>') +
        nav(true, "Next: Review and save");
    }
    const confirmed = s.adjacency.filter((e) => e.confirmed).length;
    const placed = s.proxies.filter(
      (p) => this._proxyPlacementState(p) === "Placed").length;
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
      title("Step 4: Review and save") +
      this._statStrip([
        [s.selected.length, "Locating areas"],
        [`${confirmed}/${s.adjacency.length}`, "Connections confirmed"],
        [`${placed}/${s.proxies.length}`, "Proxies placed"],
        [(s.profiles || []).length, "Adjustment profiles"],
        [s.version == null ? "-" : this._esc(s.version), "Config version"],
      ]) +
      (s.selected.length ? "" :
        `<p class="warn">No locating areas selected: saving turns ` +
        `the room HMM off.</p>`) +
      (s.hasHouseMap
        ? `<p class="hint">A stored house map exists; saving merges ` +
          `these edits into it.</p>` : "") +
      `<div class="setup-table-wrap"><table><tr><th>Proxy</th><th>Status</th><th>Placement</th><th>Rooms</th><th>Effective offset</th><th>x / y / z</th></tr>${
        s.proxies.map((p) => `<tr><td>${this._esc(p.proxy_name)}</td>` +
          `<td>${this._proxyStatusText(p)}</td>` +
          `<td>${this._proxyPlacementState(p) === "Placed"
            ? (p.mode === "intersection" ? "Intersection of two rooms" : "In one room")
            : this._proxyPlacementState(p)}</td>` +
          `<td>${p.room_ids.filter(Boolean).map((id) => this._esc(this._areaName(id))).join(", ") || "Unplaced"}</td>` +
          `<td>${this._esc(this._effectiveOffsetText(p))}</td>` +
          `<td>${[p.x, p.y, p.z].every((v) => v === "" || v == null)
            ? "Unmeasured"
            : [p.x, p.y, p.z].map((v) => v === "" || v == null ? "-" : this._esc(v)).join(" / ")}</td></tr>`).join("")
      }</table></div>` +
      this._geometrySettingsHtml() +
      this._geometryPriorHtml(s.geometryPriors, "Floorplan calibration priors") +
      `<div class="setup-nav"><button class="secondary" data-action="setup-back">Back</button>` +
      `<button class="secondary" data-action="map-export">Export map</button>` +
      `<button class="secondary" data-action="map-import-btn">Import map (dry run)</button>` +
      `<span class="spacer"></span>` +
      `<span class="setup-step-count">Step 4 of 4</span>` +
      (s.dirty
        ? '<button class="secondary" data-action="setup-discard">Discard changes</button>'
        : "") +
      `<button class="primary" data-action="setup-save">Save locating config</button>` +
      `<input id="setup-import-file" type="file" accept="application/json" hidden></div>` +
      (importResult
        ? `<h3>${importResult.applied ? "Import applied" : "Import dry run"}</h3>` +
          (diffRows.length
            ? `<div class="setup-table-wrap"><table><tr><th>Diff</th><th>Count / value</th></tr>${diffRows.map(([k, v]) =>
                `<tr><td>${this._esc(k)}</td><td>${this._esc(v)}</td></tr>`).join("")}</table></div>`
            : '<p class="hint">No differences reported.</p>') +
          (reportRows.length
            ? `<div class="setup-table-wrap"><table><tr><th>Report</th><th></th></tr>${reportRows.map(([k, v]) =>
                `<tr><td>${this._esc(k)}</td><td>${this._esc(v)}</td></tr>`).join("")}</table></div>` : "") +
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
  // Replacing the step body drops focus to the HA frontend, whose
  // global key handler opens quick search; every user-driven
  // re-render therefore names where focus lands ("title",
  // "errors", or a selector). Poll/load renders pass nothing and
  // never steal focus.
  _renderSetup(focus) {
    const body = this.shadowRoot.getElementById("setup-body");
    if (!body) return;
    body.innerHTML = this._setupHtml();
    this._setupRenderedStep = this._setup.step;
    if (!focus) return;
    const target = focus && focus !== "title" && focus !== "errors"
      ? body.querySelector(focus) : null;
    if (target) {
      const details = target.closest && target.closest("details");
      if (details) details.open = true;
    }
    const el = focus === "title"
      ? body.querySelector("[data-setup-title]")
      : focus === "errors"
        ? body.querySelector("[data-setup-errors]") ||
          body.querySelector("[data-setup-title]")
        : body.querySelector(focus);
    if (el) el.focus();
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
      this._renderSetup(s.errors.length ? "errors" : "title");
      this._update();
    } else if (action === "setup-back") {
      s.errors = [];
      if (s.step > 1) s.step -= 1;
      this._renderSetup("title");
      this._update();
    } else if (action === "edge-add") {
      s.adjacency.push({ a: "", b: "", type: "door", confirmed: false });
      this._setupDirty();
      this._renderSetup(
        `[data-edge="${s.adjacency.length - 1}"][data-field="a"]`);
    } else if (action === "edge-remove") {
      s.adjacency.splice(Number(btn.dataset.index), 1);
      this._setupDirty();
      this._renderSetup('[data-action="edge-add"]');
    } else if (action === "profile-add-atom") {
      s.profiles = s.profiles || [];
      const added = !s.profiles.some((p) => p.id === "atom");
      if (added) {
        s.profiles.push({ id: "atom", name: "ATOM proxy",
          rssi_offset_db: 34, vertical_attenuation_db: 0 });
      }
      this._setupDirty();
      this._renderSetup(added
        ? `[data-profile="${s.profiles.length - 1}"]`
        : '[data-action="profile-add-atom"]');
    } else if (action === "profile-remove") {
      const removed = (s.profiles || [])[Number(btn.dataset.index)];
      s.profiles.splice(Number(btn.dataset.index), 1);
      if (removed) {
        for (const p of s.proxies) {
          if (p.profile_id === removed.id) p.profile_id = "";
        }
      }
      this._setupDirty();
      this._renderSetup('[data-action="profile-add-atom"]');
    } else if (action === "client-profile-add-watch") {
      s.clientProfiles = s.clientProfiles || [];
      const added = !s.clientProfiles.some((p) => p.id === "galaxy-watch");
      if (added) {
        s.clientProfiles.push({ id: "galaxy-watch", name: "Galaxy Watch",
          kind: "watch", model: "Galaxy Watch", tx_offset_db: 33.0,
          formula: "constant_db", scale: 1, exponent: 1 });
      }
      this._setupDirty();
      this._renderSetup(added
        ? `[data-client-profile="${s.clientProfiles.length - 1}"]`
        : '[data-action="client-profile-add-watch"]');
    } else if (action === "client-profile-remove") {
      (s.clientProfiles || []).splice(Number(btn.dataset.index), 1);
      this._setupDirty();
      this._renderSetup('[data-action="client-profile-add-watch"]');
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
      const row = el.closest ? el.closest("label") : null;
      if (row) row.classList.toggle("selected", el.checked);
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
        this._renderSetup(`#setup-proxy-${el.dataset.proxy}-mode`);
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
      let anyVisible = false;
      this.shadowRoot.querySelectorAll("[data-search]").forEach((row) => {
        const show = !query || row.dataset.search.includes(query);
        row.style.display = show ? "" : "none";
        if (show) anyVisible = true;
      });
      const noMatch = this.shadowRoot.getElementById("setup-no-match");
      if (noMatch) noMatch.hidden = anyVisible;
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
    if (el.dataset.clientProfile != null) {
      const profile = (s.clientProfiles || [])[
        Number(el.dataset.clientProfile)];
      if (profile) {
        profile[el.dataset.field] = el.value;
        this._setupDirty();
      }
      return;
    }
    if (el.dataset.proxy != null &&
        ["x", "y", "z", "rssi_offset_override_db",
         "vertical_attenuation_override_db"].includes(el.dataset.field)) {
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
        rssi_offset_db: Number(profile.rssi_offset_db),
        vertical_attenuation_db:
          Number(profile.vertical_attenuation_db || 0) })),
      proxy_adjustments: s.proxies
        .filter((p) => p.profile_id ||
          (p.rssi_offset_override_db !== "" &&
           p.rssi_offset_override_db != null) ||
          (p.vertical_attenuation_override_db !== "" &&
           p.vertical_attenuation_override_db != null))
        .map((p) => ({
          proxy_id: p.proxy_id,
          profile_id: p.profile_id || null,
          rssi_offset_override_db: num(p.rssi_offset_override_db),
          vertical_attenuation_override_db:
            num(p.vertical_attenuation_override_db) })),
      client_adjustment_profiles: (s.clientProfiles || []).map((p) => ({
        id: p.id, name: p.name, kind: p.kind || "",
        model: p.model || "", tx_offset_db: Number(p.tx_offset_db),
        formula: p.formula || "constant_db",
        scale: Number(p.scale == null ? 1 : p.scale),
        exponent: Number(p.exponent == null ? 1 : p.exponent) })),
      client_adjustments: s.clientAdjustments || [],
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
    // Validate through step 4 so geometry-prior ranges are checked
    // before save, not only rejected by the backend.
    s.errors = this._setupValidate(4);
    if (s.errors.length) {
      this._renderSetup("errors");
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
        // Locations reads the in-effect selection; a save reply
        // without a config payload still makes the draft in effect.
        s.effectiveSelected = [...s.selected];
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
    this._renderSetup(s.errors && s.errors.length ? "errors" : "title");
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
    this._renderSetup(s.errors.length ? "errors" : "title");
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
      this._renderSetup("errors");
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
    this._renderSetup("title");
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
        `${active.windows_collected} signal samples. Stay at the spot.`
      : cal.last_capture_error ||
        "No capture running. Start a capture at each spot.";
    root.getElementById("cal-start").disabled = Boolean(active) || this._busy;
    root.getElementById("cal-cancel").disabled = !active || this._busy;
    const sessionsEl = root.getElementById("cal-sessions");
    const sessions = cal.sessions || [];
    const html = sessions.length
      ? `<table><tr><th>Room</th><th>Spot</th><th>Signal samples</th>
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
      const summary = this._statStrip([
        [sessions.length, "Sessions"],
        [windows, "Signal samples"],
        [(cal.rooms || []).length, "HA areas"],
        [cal.shadow_mode ? "Shadow" : "-", "Mode"],
      ]);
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
        ? "unknown"
        : `${Math.floor(s.timeout_seconds_remaining / 60)}:${String(
            s.timeout_seconds_remaining % 60
          ).padStart(2, "0")}`;
    const setText = (id, value) => {
      const el = root.getElementById(id);
      if (el && el.textContent !== value) el.textContent = value;
    };
    setText("st-state", this._stateLabel(s.ceremony_state));
    setText("st-station", !this._status ? "unknown"
      : s.station_available ? "available" : "unavailable");
    setText("st-advertising", advertising);
    setText("st-profile", s.profile || "unknown");
    setText(
      "st-pending",
      s.pending_person ? `${s.pending_person} / ${s.pending_device}`
        : this._status ? "none" : "unknown"
    );
    setText("st-outcome", s.last_outcome
      ? this._outcomeLabel(s.last_outcome)
      : this._status ? "none recorded" : "unknown");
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
      const current = Number(span.dataset.step) === this._step;
      span.classList.toggle("current", current);
      if (current) span.setAttribute("aria-current", "step");
      else span.removeAttribute("aria-current");
    });
    setText("wizard-status",
      `Step ${this._step} of 4: ` +
      ["Select", "Confirm authorization", "Start and pair",
       "Verify connection"][this._step - 1]);
    // Step change hides the page holding focus (Next/Back/Start and
    // poll auto-advance alike): move focus to the new page title
    // instead of dropping it to the HA frontend. Polls with no step
    // change never move focus.
    if (this._step !== this._renderedStep) {
      const focused = root.activeElement;
      const fromPage = root.getElementById(`page-${this._renderedStep}`);
      this._renderedStep = this._step;
      if (focused && fromPage && fromPage.contains(focused)) {
        const title = root.getElementById(
          this._step === 3 ? "wait-title"
            : this._step === 4 ? "verify-title"
            : `page-${this._step}-title`);
        if (title) title.focus();
      }
    }
    const person = root.getElementById("person").value.trim();
    const device = root.getElementById("device").value.trim();
    const profile = root.getElementById("profile").value;
    const consentEl = root.getElementById("consent");
    const advertised =
      profile === "Heart Sensor" ? "IRK Capture" : "Logitech K380";
    const kind = root.getElementById("device-kind").value;
    const checklistEl = root.getElementById("setup-checklist");
    const setupItems = kind ? this._setupChecklist(kind) : [];
    if (checklistEl && this._checklistKind !== (kind || "")) {
      // Rebuild only when the kind changes. Rebuilding on every
      // check replaced the focused checkbox and dropped keyboard
      // focus; checked state is synced in place below instead.
      this._checklistKind = kind || "";
      checklistEl.innerHTML = setupItems.length
        ? "<p class=\"hint\" id=\"setup-checklist-progress\"></p>" +
          setupItems.map((item, index) => {
            const key = kind + ":" + index;
            const id = "setup-check-" + kind + "-" + index;
            return "<div class=\"consent\"><input type=\"checkbox\" " +
              "id=\"" + this._esc(id) + "\" " +
              "data-setup-check=\"" + this._esc(key) + "\"" +
              "><label for=\"" + this._esc(id) +
              "\" style=\"margin:0\">" + this._esc(item) +
              "</label></div>";
          }).join("")
        : "";
      checklistEl.querySelectorAll("[data-setup-check]").forEach((box) => {
        box.addEventListener("change", () => {
          this._setupChecked[box.dataset.setupCheck] = box.checked;
          this._update();
        });
      });
    }
    if (checklistEl) {
      checklistEl.querySelectorAll("[data-setup-check]").forEach((box) => {
        const checked = Boolean(this._setupChecked[box.dataset.setupCheck]);
        if (box.checked !== checked) box.checked = checked;
      });
      const doneCount = setupItems.filter(
        (_, index) => this._setupChecked[kind + ":" + index]).length;
      setText("setup-checklist-progress", setupItems.length
        ? `Setup checklist for ${this._kindLabel(kind)}: ` +
          `${doneCount} of ${setupItems.length} done`
        : "");
    }
    const setupDone = kind && setupItems.every(
      (_, index) => this._setupChecked[kind + ":" + index]);
    const setupSkip = root.getElementById("setup-skip");
    const watchKeyboard = profile === "Keyboard" &&
      ["wearos-watch", "apple-watch"].includes(kind);
    const profileOverride = Boolean(kind) && !watchKeyboard &&
      profile !== this._profileForKind(kind);
    setText(
      "profile-hint",
      kind || device
        ? `Suggested profile: ${kind
            ? this._profileForKind(kind)
            : this._suggestProfile(device)}. ` +
            `Station will advertise as ${advertised}. ` +
            (profileOverride
              ? `Profile override: pair with ${advertised}; ` +
                "checklist names may differ. "
              : "") +
            this._pairingInstructions(device, profile, kind || undefined)
        : ""
    );
    const missing = [
      person ? null : "person",
      kind ? null : "device kind",
      device ? null : "device",
    ].filter(Boolean);
    setText("next-hint", watchKeyboard
      ? "Watches do not show HID keyboards. Switch the profile to " +
        "Heart Sensor to continue."
      : active ? "A ceremony is already running."
      : this._busy ? "Working."
      : missing.length ? `Still needed: ${missing.join(", ")}.`
      : "Ready. Next confirms authorization and consent.");
    root.getElementById("next-1").disabled =
      Boolean(missing.length) || !profile || watchKeyboard ||
      active || this._busy;
    setText("sum-person", person || "-");
    setText("sum-kind", this._kindLabel(kind));
    setText("sum-device", device || "-");
    setText("sum-profile", profile);
    setText("sum-advertised", advertised);
    const startBlockers = [
      active ? "a ceremony is already running" : null,
      this._busy ? "working" : null,
      watchKeyboard ? "switch the profile to Heart Sensor" : null,
      consentEl && consentEl.checked ? null : "owner consent",
      setupDone || (setupSkip && setupSkip.checked)
        ? null : "setup checklist done or explicitly skipped",
    ].filter(Boolean);
    setText("start-hint", startBlockers.length
      ? "Start stays disabled until consent is checked. " +
        `Still needed: ${startBlockers.join(", ")}.`
      : "Ready to start. Pairing instructions for the selected " +
        "device kind stay on the next step.");
    root.getElementById("start").disabled = Boolean(startBlockers.length);
    root.getElementById("stop").disabled = !active || this._busy;
    // Wait page.
    const waiting = s.ceremony_state === "waiting_for_station";
    setText(
      "wait-title",
      waiting ? "Waiting for station"
        : active ? "Pair the device now"
        : "Ceremony not running"
    );
    setText(
      "wait-detail",
      waiting
        ? "Switching the station to capture mode. Advertising " +
            "turns on automatically when it attaches."
        : active
          ? "Station is advertising. This page advances automatically " +
            "when the capture lands."
          : "No ceremony is running. Go back to Select to start one."
    );
    const pendingAdvertised = s.pending_profile === "Heart Sensor"
      ? "IRK Capture"
      : s.pending_profile === "Keyboard" ? "Logitech K380" : null;
    setText("wait-advertised",
      s.advertised_name || pendingAdvertised ||
      (active ? advertised : "unknown"));
    setText(
      "wait-pending",
      s.pending_person ? `${s.pending_person} / ${s.pending_device}`
        : this._status ? "none" : "unknown"
    );
    // Selected device kind drives pairing steps, not a guess from
    // the label: a generic watch label must not lose the Gear
    // Tracker II / Health Devices instructions.
    const waitKind = this._ceremonyKind ||
      (s.pending_device && s.pending_device === device ? kind : "") ||
      undefined;
    setText(
      "wait-instructions",
      this._pairingInstructions(
        s.pending_device || device, s.pending_profile || profile,
        waitKind)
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
    const enrolledOutcome = ["enrolled",
      "private_ble_abort_already_configured"].includes(outcome);
    setText(
      "verify-title",
      !outcome ? "No result yet"
        : failed ? "Capture did not complete"
        : enrolledOutcome ? "Device enrolled"
        : outcome === "captured" ? "Capture recorded"
        : "Ceremony finished"
    );
    setText(
      "verify-detail",
      s.last_person
        ? `${s.last_person} / ${s.last_device || ""}`
        : "No ceremony result yet."
    );
    setText("verify-outcome", outcome
      ? `${this._outcomeLabel(outcome)} (${outcome})`
      : "unknown (not recorded)");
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
      }[s.last_verification] || s.last_verification ||
        "Unknown (not recorded)."
    );
    setText(
      "verify-private",
      !outcome ? "unknown"
        : s.private_ble_loaded ? "created and loaded" : "not loaded"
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
      !outcome ? "unknown"
        : s.bermuda_sensors_present ? "present" : "not present yet"
    );
    setText(
      "verify-guidance",
      !outcome
        ? "No ceremony result is recorded yet. Start a ceremony " +
          "from Select; this page fills in when it finishes."
        : outcome === "captured"
        ? "Capture recorded, but no Private BLE Device entry was " +
          "created (automatic creation is off). Forget the pairing " +
          "on the device."
        : outcome.startsWith("private_ble_validation_failed")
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
    // Setup Wizard: step strip + progress + badges only. The step
    // body renders on load/navigation/structural edits, never on a
    // poll, so unsaved edits and input focus survive refresh.
    const stepStates = this._setup.loaded ? this._setupStepStates() : null;
    root.querySelectorAll("#setup-steps button").forEach((btn) => {
      const step = Number(btn.dataset.setupStep);
      const state = stepStates ? stepStates[step - 1] : null;
      btn.classList.toggle("current", step === this._setup.step);
      btn.classList.toggle("done", Boolean(state && state.complete));
      if (step === this._setup.step) {
        btn.setAttribute("aria-current", "step");
      } else {
        btn.removeAttribute("aria-current");
      }
      const detail = btn.querySelector("[data-setup-detail]");
      if (detail && state && detail.textContent !== state.detail) {
        detail.textContent = state.detail;
      }
    });
    const donePill = root.getElementById("setup-done-pill");
    if (donePill) {
      donePill.hidden = !stepStates;
      if (stepStates) {
        donePill.textContent =
          `${stepStates.filter((state) => state.complete).length} of 4 done`;
      }
    }
    const progress = root.getElementById("setup-progress");
    const progressFill = root.getElementById("setup-progress-fill");
    if (progress) progress.setAttribute("aria-valuenow", this._setup.step);
    if (progressFill) {
      progressFill.style.width =
        `${this._setupProgressPct(this._setup.step)}%`;
    }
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
      .map((r) => {
        const when = r.finished_at || r.started_at || "";
        const verification = r.verification
          ? this._verificationLabel(
              r.verification, r.verification_evidence)
          : "Unknown (not recorded)";
        return `<tr>
          <td>${this._esc(r.person_label || "Unknown")}</td>
          <td>${this._esc(r.device_label || "Unknown")}</td>
          <td>${this._esc(r.profile || "Unknown")}</td>
          <td title="${this._esc(when)}">${this._esc(
            this._historyDate(when))}</td>
          <td>${this._esc(this._outcomeLabel(r.outcome))}` +
          (r.outcome && this._outcomeLabel(r.outcome) !== r.outcome
            ? `<span class="sub">${this._esc(r.outcome)}</span>` : "") +
          `</td>
          <td>${this._esc(verification)}` +
          (r.verification_at
            ? `<span class="sub">${this._esc(
                this._historyDate(r.verification_at))}</span>` : "") +
          `</td>
        </tr>`;
      })
      .join("");
    const summaryEl = root.getElementById("enrollments-summary");
    if (summaryEl) {
      const counts = this._enrollmentSummary(this._enrollments);
      const tiles = this._enrollments.length
        ? this._statStrip([
            [counts.records, "Records"], [counts.enrolled, "Enrolled"],
            [counts.verified, "Verified"],
            [counts.notVerified, "Not verified"],
          ])
        : "";
      if (summaryEl.innerHTML !== tiles) summaryEl.innerHTML = tiles;
    }
    const enrollmentsEl = root.getElementById("enrollments");
    if (enrollmentsEl) {
      const html = rows
        ? `<div class="history-wrap"><table>` +
          `<caption>Enrollment history, newest first</caption>` +
          `<thead><tr><th scope="col">Person</th>` +
          `<th scope="col">Device</th><th scope="col">Profile</th>` +
          `<th scope="col">Finished</th><th scope="col">Outcome</th>` +
          `<th scope="col">Verification</th></tr></thead>` +
          `<tbody>${rows}</tbody></table></div>`
        : '<p class="hint">No enrollments recorded yet. Finished ' +
          "ceremonies, including stopped and timed-out ones, " +
          "appear here.</p>";
      if (enrollmentsEl.innerHTML !== html) enrollmentsEl.innerHTML = html;
    }
  }
}

customElements.define("irk-enrollment-panel", IrkEnrollmentPanel);
