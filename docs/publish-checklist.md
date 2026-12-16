# Publish checklist

Repo name proposal: `irk-enrollment`. Alternatives considered:
`ha-irk-enrollment` (clearer in search), `bermuda-irk-enrollment`
(implies Bermuda project ownership; avoid). Recommendation:
`ha-irk-enrollment` if discoverability matters, `irk-enrollment`
for brevity.

Before publishing:

- [ ] Replace `OWNER` in `custom_components/irk_enrollment/manifest.json`
      documentation and issue tracker URLs with the GitHub owner.
- [ ] Add `codeowners` in manifest.json.
- [ ] Confirm LICENSE copyright holder and year.
- [ ] Scrub check: grep the tree for personal names, hostnames,
      private IP ranges, and secret-looking values. Only placeholders
      (`CHANGE_ME`) may remain.
- [ ] Run unit tests: `python3 -m unittest discover tests`
- [ ] Validate JSON files parse and Python compiles.
- [ ] Tag a release (HACS installs from releases or the default
      branch). Version in manifest.json must match the tag.
- [ ] HACS validation action and hassfest in CI.
- [ ] Install test: add as HACS custom repository on a test HA,
      restart, run config flow, sacrificial capture, verify Private
      BLE entry, Bermuda sensors, advertising watchdog, rollback.
- [ ] Panel install test: IRK Enrollment appears in the sidebar for
      admin users and not for non-admin users; websocket commands
      reject non-admin connections; form start with consent unchecked
      is rejected server-side; profile change shows waiting-for-
      station, then advertising turns on after reboot; station
      powered off during wait produces the unavailable outcome after
      the bounded timeout; Stop ends a ceremony; enrollment table
      lists records with no key or address anywhere; panel survives
      integration reload and disappears on unload.
- [ ] Credit DerekSeaman/irk-capture (MIT) and Bermuda in README.
      No Bermuda code is included; license stays MIT.

Install after publish: HACS custom repository, install, restart,
add integration, enable "Allow the device to perform Home Assistant
actions" on the ESPHome station, sacrificial test, then enroll.
