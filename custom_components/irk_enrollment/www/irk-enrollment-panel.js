// IRK Enrollment admin panel. Single self-contained web component, no
// build step, no external requests. Talks to the integration over the
// admin-only websocket commands irk_enrollment/*. The panel never
// receives or displays an IRK, a device address, or any key material.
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
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) {
      this._render();
      this._refresh();
    }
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
    this._render();
  }

  async _start() {
    const root = this.shadowRoot;
    const person = root.getElementById("person").value.trim();
    const device = root.getElementById("device").value.trim();
    const profile = root.getElementById("profile").value;
    const consent = root.getElementById("consent").checked;
    this._busy = true;
    this._error = null;
    this._render();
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
    this._render();
    this._refresh();
  }

  async _stop() {
    this._busy = true;
    this._render();
    try {
      this._status = await this._hass.callWS({
        type: "irk_enrollment/stop_ceremony",
      });
    } catch (err) {
      this._error = (err && err.message) || "Stop failed";
    }
    this._busy = false;
    this._render();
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

  _render() {
    // Preserve form values across status polls.
    const root = this.shadowRoot;
    const prev = {
      person: root.getElementById("person")?.value || "",
      device: root.getElementById("device")?.value || "",
      profile: root.getElementById("profile")?.value || "Keyboard",
      consent: root.getElementById("consent")?.checked || false,
    };
    const s = this._status || {};
    const active = s.ceremony_state && s.ceremony_state !== "idle";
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
          <tr><th>Status</th><td>${this._esc(this._stateLabel(s.ceremony_state))}</td>
              <th>Station</th><td>${s.station_available ? "available" : "unavailable"}</td></tr>
          <tr><th>Advertising</th><td>${advertising}</td>
              <th>Profile</th><td>${this._esc(s.profile || "-")}</td></tr>
          <tr><th>Pending</th><td>${this._esc(
            s.pending_person ? `${s.pending_person} / ${s.pending_device}` : "-"
          )}</td>
              <th>Last outcome</th><td>${this._esc(s.last_outcome || "-")}</td></tr>
          <tr><th>Advertising timeout</th><td>${timeout}</td><th></th><td></td></tr>
        </table>
        ${this._error ? `<div class="error">${this._esc(this._error)}</div>` : ""}
      </div>
      <div class="card">
        <h2>Capture and load an IRK</h2>
        <label for="person">Person</label>
        <input id="person" type="text" maxlength="80" autocomplete="off">
        <label for="device">Device</label>
        <input id="device" type="text" maxlength="80" autocomplete="off">
        <label for="profile">Profile</label>
        <select id="profile">
          <option value="Keyboard">Keyboard - Android phones</option>
          <option value="Heart Sensor">Heart Sensor - Apple devices and watches</option>
        </select>
        <div class="consent">
          <input id="consent" type="checkbox">
          <label for="consent" style="margin:0">${this._esc(
            s.consent_scope ||
              "The device owner consents to room-level presence tracking in this home."
          )}</label>
        </div>
        <button class="primary" id="start" ${active || this._busy ? "disabled" : ""}>
          Start ceremony</button>
        <button class="secondary" id="stop" ${!active || this._busy ? "disabled" : ""}>
          Stop</button>
        <p class="hint">After Start, the owner pairs from Bluetooth settings
          (advertised as Logitech K380 or IRK Capture), then forgets the
          pairing. The key is loaded into Private BLE Device automatically
          and is never shown here.</p>
      </div>
      <div class="card">
        <h2>Enrollments</h2>
        ${
          rows
            ? `<table><tr><th>Person</th><th>Device</th><th>Profile</th>
               <th>Date</th><th>Outcome</th><th>Verification</th></tr>${rows}</table>`
            : '<p class="hint">No enrollments recorded yet.</p>'
        }
      </div>`;
    root.getElementById("person").value = prev.person;
    root.getElementById("device").value = prev.device;
    root.getElementById("profile").value = prev.profile;
    root.getElementById("consent").checked = prev.consent;
    root.getElementById("start").addEventListener("click", () => this._start());
    root.getElementById("stop").addEventListener("click", () => this._stop());
  }
}

customElements.define("irk-enrollment-panel", IrkEnrollmentPanel);
