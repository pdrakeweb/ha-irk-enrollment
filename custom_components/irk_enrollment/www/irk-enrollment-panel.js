// IRK Enrollment admin panel. Single self-contained web component, no
// build step, no external requests. Talks to the integration over the
// admin-only websocket commands irk_enrollment/*. The panel never
// receives or displays an IRK, a device address, or any key material.
//
// The form is rendered exactly once. Status polls update only the
// status/enrollment DOM nodes by id and never replace form inputs:
// replacing the focused input drops keyboard focus to the HA frontend,
// whose global key handler then opens quick search while typing.
class IrkEnrollmentPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._status = null;
    this._enrollments = [];
    this._error = null;
    this._pollTimer = null;
    this._busy = false;
    this._shellRendered = false;
    this._pickerSignature = "";
    this._deviceLabels = [];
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
        const isMobile = ids.includes("mobile_app");
        const isBluetooth = ids.includes("bluetooth");
        if (!isMobile && !isBluetooth) continue;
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

  // Datalist options are display labels only: no entity ids, addresses,
  // or key material. Options refresh only when the label set changes and
  // never while a picker input is focused, so search typing keeps focus.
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
      const [status, enrollments] = await Promise.all([
        this._hass.callWS({ type: "irk_enrollment/status" }),
        this._hass.callWS({ type: "irk_enrollment/enrollments" }),
      ]);
      this._status = status;
      this._enrollments = enrollments.enrollments || [];
      this._error = null;
    } catch (err) {
      this._error = (err && err.message) || "Could not load status";
    }
    this._update();
    this._updatePickers(false);
  }

  async _start() {
    const root = this.shadowRoot;
    const person = root.getElementById("person").value.trim();
    const device = root.getElementById("device").value.trim();
    const profile = root.getElementById("profile").value;
    const consent = root.getElementById("consent").checked;
    this._busy = true;
    this._error = null;
    this._update();
    try {
      this._status = await this._hass.callWS({
        type: "irk_enrollment/start_ceremony",
        person_label: person,
        device_label: device,
        profile,
        consent_confirmed: consent,
      });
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

  _esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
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
      </style>
      <div class="card">
        <h1>IRK Enrollment</h1>
        <table>
          <tr><th>Status</th><td id="st-state">-</td>
              <th>Station</th><td id="st-station">-</td></tr>
          <tr><th>Advertising</th><td id="st-advertising">-</td>
              <th>Profile</th><td id="st-profile">-</td></tr>
          <tr><th>Pending</th><td id="st-pending">-</td>
              <th>Last outcome</th><td id="st-outcome">-</td></tr>
          <tr><th>Advertising timeout</th><td id="st-timeout">-</td>
              <th></th><td></td></tr>
        </table>
        <div class="error" id="error" hidden></div>
      </div>
      <div class="card">
        <h2>Capture and load an IRK</h2>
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
        <label>Owner consent (required)</label>
        <div class="consent">
          <input id="consent" type="checkbox">
          <label for="consent" id="consent-label" style="margin:0">The device owner agreed to this enrollment.</label>
        </div>
        <p class="hint" id="consent-scope"></p>
        <p class="hint">Start stays disabled until consent is checked.</p>
        <button class="primary" id="start">Start ceremony</button>
        <button class="secondary" id="stop" disabled>Stop</button>
        <p class="hint">After Start, the owner pairs from Bluetooth settings
          (advertised as Logitech K380 or IRK Capture), then forgets the
          pairing. The key is loaded into Private BLE Device automatically
          and is never shown here.</p>
      </div>
      <div class="card">
        <h2>Enrollments</h2>
        <div id="enrollments"><p class="hint">No enrollments recorded yet.</p></div>
      </div>`;
    root.getElementById("consent").addEventListener("change", () => this._update());
    root.getElementById("start").addEventListener("click", () => this._start());
    root.getElementById("stop").addEventListener("click", () => this._stop());
    this._update();
  }

  // Poll/start/stop updates touch only status, error, enrollment, and
  // button nodes. Form inputs are never replaced, so focus, selection,
  // and typed values survive indefinitely across polls.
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
    const startBtn = root.getElementById("start");
    const stopBtn = root.getElementById("stop");
    const consentEl = root.getElementById("consent");
    if (startBtn)
      startBtn.disabled = active || this._busy || !(consentEl && consentEl.checked);
    if (stopBtn) stopBtn.disabled = !active || this._busy;
    const rows = this._enrollments
      .map(
        (r) => `<tr>
          <td>${this._esc(r.person_label)}</td>
          <td>${this._esc(r.device_label)}</td>
          <td>${this._esc(r.profile || "-")}</td>
          <td>${this._esc((r.finished_at || r.started_at || "").slice(0, 10))}</td>
          <td>${this._esc(r.outcome)}</td>
          <td>${this._esc(r.verification || "-")}</td>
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
