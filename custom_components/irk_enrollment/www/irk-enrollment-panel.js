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
    this._seenOutcomeKey = null;
    this._profileTouched = false;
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
    } catch (err) {
      this._error = (err && err.message) || "Could not load status";
    }
    this._autoAdvance();
    this._update();
    this._updatePickers(false);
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

  _renderShell() {
    if (this._shellRendered) return;
    this._shellRendered = true;
    const root = this.shadowRoot;
    root.innerHTML = `
      <style>
        :host { display: block; padding: 16px; color: var(--primary-text-color);
          background: var(--primary-background-color);
          font-family: var(--paper-font-body1_-_font-family, sans-serif); }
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
        .tabs { display: flex; gap: 4px; flex-wrap: wrap;
          border-bottom: 1px solid var(--divider-color);
          margin: 0 0 12px; }
        .tabs button { margin: 0; border-radius: 8px 8px 0 0;
          background: transparent; color: var(--secondary-text-color);
          border: 1px solid transparent; border-bottom: 0; }
        .tabs button[aria-selected="true"] {
          color: var(--primary-text-color);
          background: var(--secondary-background-color);
          border-color: var(--divider-color); }
        .tabs button:focus-visible { outline: 2px solid var(--primary-color);
          outline-offset: -2px; }
      </style>
      <div class="card">
        <h1>IRK Enrollment</h1>
        <div class="tabs" role="tablist" aria-label="IRK Enrollment">
          <button role="tab" id="tab-btn-locations" data-tab="locations"
            aria-controls="tab-locations" aria-selected="true">Device Locations</button>
          <button role="tab" id="tab-btn-enrollments" data-tab="enrollments"
            aria-controls="tab-enrollments" aria-selected="false" tabindex="-1">Enrollments / History</button>
          <button role="tab" id="tab-btn-wizard" data-tab="wizard"
            aria-controls="tab-wizard" aria-selected="false" tabindex="-1">New Enrollment</button>
        </div>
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
        <h2>Device Locations</h2>
        <p class="hint" id="verification-help-locations"></p>
        <div id="locations"><p class="hint">Loading locations.</p></div>
        <h2 style="margin-top:20px">Room calibration (shadow mode)</h2>
        <p class="hint">Classifier room is shown beside Bermuda area for
          comparison only. Bermuda stays authoritative; no automations
          use the classifier. Calibrate 3 spots per room, 60 seconds
          each: room center, far corner, and the spot actually occupied
          (couch arm, desk chair, counter). Repeat the couch spot last.</p>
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
        <div id="cal-sessions"></div>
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
            <option value="Heart Sensor">Heart Sensor - Apple devices and watches</option>
          </select>
          <p class="hint" id="profile-hint"></p>
          <button class="primary" id="next-1">Next</button>
        </div>
        <div id="page-2" hidden>
          <table>
            <tr><th>Person</th><td id="sum-person">-</td></tr>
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
          <p class="hint">Start stays disabled until consent is checked.</p>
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
          <button class="secondary" id="retry">Capture again</button>
          <button class="primary" id="done">Done</button>
        </div>
      </div>
      <div class="card" role="tabpanel" id="tab-enrollments"
        aria-labelledby="tab-btn-enrollments" hidden>
        <h2>Enrollments / History</h2>
        <div id="enrollments"><p class="hint">No enrollments recorded yet.</p></div>
      </div>`;
    const tabButtons = [...root.querySelectorAll(".tabs button")];
    const selectTab = (tab, focus) => {
      this._tab = tab;
      this._update();
      if (focus) {
        const btn = root.getElementById(`tab-btn-${tab}`);
        if (btn) btn.focus();
      }
    };
    tabButtons.forEach((btn, index) => {
      btn.addEventListener("click", () => selectTab(btn.dataset.tab, false));
      btn.addEventListener("keydown", (event) => {
        let next = null;
        if (event.key === "ArrowRight")
          next = tabButtons[(index + 1) % tabButtons.length];
        else if (event.key === "ArrowLeft")
          next = tabButtons[
            (index - 1 + tabButtons.length) % tabButtons.length
          ];
        else if (event.key === "Home") next = tabButtons[0];
        else if (event.key === "End") next = tabButtons[tabButtons.length - 1];
        if (next) {
          event.preventDefault();
          selectTab(next.dataset.tab, true);
        }
      });
    });
    const onFormInput = () => {
      const device = root.getElementById("device").value;
      if (!this._profileTouched) {
        root.getElementById("profile").value = this._suggestProfile(device);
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
    root.getElementById("done").addEventListener("click", () => {
      this._step = 1;
      this._tab = "locations";
      root.getElementById("consent").checked = false;
      this._update();
    });
    this._update();
  }

  _locationsHtml() {
    if (!this._locations.length) {
      return '<p class="hint">No IRK devices yet. Enroll a device in ' +
        "the New Enrollment tab and its room location will appear here.</p>";
    }
    const groups = new Map();
    for (const loc of this._locations) {
      const key = loc.area || "Awaiting Bermuda";
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(loc);
    }
    let html = "";
    for (const [area, locs] of groups) {
      const rows = locs
        .map((loc) => {
          const who = [loc.person_label, loc.device_label]
            .filter(Boolean)
            .join(" / ");
          const dist =
            loc.distance == null
              ? "-"
              : `${loc.distance} ${loc.distance_unit || ""}`.trim();
          const updated = loc.last_updated
            ? new Date(loc.last_updated).toLocaleTimeString()
            : "-";
          const classifier = loc.classifier_room
            ? `${loc.classifier_room} ${Math.round(
                (loc.classifier_confidence || 0) * 100
              )}%${loc.classifier_agrees === false ? " (differs)" : ""}` +
              (loc.classifier_runner_up
                ? `, next ${loc.classifier_runner_up}`
                : "")
            : loc.calibration_windows
              ? "no signal"
              : "not calibrated";
          const debounced = (loc.debounced_distances || [])
            .map((d) => `${d.proxy} ${d.distance_ft} ft`)
            .join(", ");
          return `<tr><td>${this._esc(who)}</td>
            <td>${this._esc(loc.floor || "-")}</td>
            <td>${this._esc(dist)}</td>
            <td>${this._esc(loc.nearest_scanner || "-")}</td>
            <td>${this._esc(classifier)}</td>
            <td>${this._esc(debounced || "-")}</td>
            <td>${this._esc(loc.tracker_state || "-")}</td>
            <td>${this._esc(this._verificationLabel(loc.verification, loc.verification_evidence))}</td>
            <td>${this._esc(updated)}</td></tr>`;
        })
        .join("");
      html += `<h3>${this._esc(area)}</h3>
        <table><tr><th>Device</th><th>Floor</th><th>Distance</th>
        <th>Nearest scanner</th><th>Classifier (shadow)</th>
        <th>Debounced per-proxy</th><th>Tracker</th><th>Verification</th>
        <th>Updated</th></tr>${rows}</table>`;
    }
    return html;
  }

  _updateCalibration(root) {
    const cal = this._calibration;
    const statusEl = root.getElementById("cal-status");
    if (!statusEl) return;
    if (!cal) {
      statusEl.textContent = "Calibration unavailable.";
      return;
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
    // Tabs: toggle visibility only; selected tab survives polls.
    for (const tab of ["locations", "enrollments", "wizard"]) {
      const panel = root.getElementById(`tab-${tab}`);
      if (panel) panel.hidden = tab !== this._tab;
      const btn = root.getElementById(`tab-btn-${tab}`);
      if (btn) {
        btn.setAttribute("aria-selected", String(tab === this._tab));
        btn.tabIndex = tab === this._tab ? 0 : -1;
      }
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
    setText(
      "profile-hint",
      device
        ? `Suggested for this device: ${this._suggestProfile(device)}. ` +
            `Station will advertise as ${advertised}.`
        : ""
    );
    root.getElementById("next-1").disabled =
      !(person && device && profile) || active || this._busy;
    setText("sum-person", person || "-");
    setText("sum-device", device || "-");
    setText("sum-profile", profile);
    setText("sum-advertised", advertised);
    root.getElementById("start").disabled =
      active || this._busy || !(consentEl && consentEl.checked);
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
      (s.pending_profile || profile) === "Heart Sensor"
        ? "On the device, open Bluetooth settings and pair with " +
            "IRK Capture. Confirm pairing, then forget the pairing " +
            "after capture."
        : "On the phone, open Bluetooth settings, Pair new device, " +
            "and tap Logitech K380. Confirm pairing; showing not " +
            "connected afterward is normal. Forget the pairing after " +
            "capture."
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
      failed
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
      const html = this._locationsHtml();
      if (locationsEl.innerHTML !== html) locationsEl.innerHTML = html;
    }
    this._updateCalibration(root);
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
