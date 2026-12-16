# IRK Enrollment for Home Assistant and Bermuda

Consent-based enrollment of phone and watch Identity Resolving Keys
(IRKs) into Home Assistant's Private BLE Device integration, for
room-level presence with Bermuda. An ESP32 capture station pairs with
the device once; this integration receives the capture event, creates
the Private BLE Device entry without the key ever being copied by
hand, and records consent and outcome without storing the key.

## Components

| Part | What it does |
|---|---|
| `custom_components/irk_enrollment/` | HACS integration: admin panel with ceremony wizard and device locations, ceremony services, capture handling, advertising watchdog, consent records |
| `esphome/atom-lite-irk-capture.yaml` | Capture station firmware config, M5Stack ATOM Lite |
| `esphome/atoms3-lite-irk-capture.yaml` | Capture station firmware config, M5Stack AtomS3 Lite |
| `docs/ceremony.md` | Enrollment ceremony and consent script |
| `docs/security-model.md` | Security model and residual recorder risk |

The capture firmware uses the
[DerekSeaman/irk-capture](https://github.com/DerekSeaman/irk-capture)
ESPHome package (MIT), pinned at v1.7.12. The station cannot act as a
Bluetooth proxy while running capture firmware. Keep it as a dedicated
spare, powered only during enrollment.

## Requirements

- Home Assistant with Bluetooth proxies (ESPHome or Shelly) covering
  the rooms you want presence in.
- Bermuda installed for room presence. Bermuda tracks Private BLE
  devices automatically; no device selection step is needed for IRK
  devices.
- A spare ESP32 board for the capture station. ATOM Lite and AtomS3
  Lite configs are included; AtomS3 Lite is the better buy for new
  builds (8 MB flash, Bluetooth 5 LE, native USB).
- ESPHome 2026.9.0 or newer to build the station firmware.

## Install

### Capture station

1. Copy `esphome/secrets.example.yaml` to `secrets.yaml` next to the
   config for your board and fill in your values. Generate the API
   key locally; never commit the real file.
2. First flash over USB:
   `esphome run atom-lite-irk-capture.yaml --device COMx`
   (use the AtomS3 file for that board). Later updates go OTA:
   `esphome run atom-lite-irk-capture.yaml --device irk-capture.local`
3. Adopt the device in Home Assistant (Settings, Devices & services,
   ESPHome) and enter the API key.
4. On the ESPHome device, enable **Allow the device to perform Home
   Assistant actions** so the capture event can fire.

### Integration

1. HACS, Integrations, custom repositories: add this repository as an
   Integration, then install **IRK Enrollment** and restart Home
   Assistant.
2. Settings, Devices & services, Add integration, **IRK Enrollment**.
   Pick the capture station device and entities. Defaults match the
   included firmware configs.
3. At setup the integration disables the key-bearing capture entities
   (`sensor.irk_capture_irk` and related sensors) in the entity
   registry so they produce no state history. This is reversible in
   the entity settings.

## Enroll a device

1. Get the owner's consent first. The panel's **Owner consent
   (required)** checkbox records that the device owner agreed to
   this enrollment: Home Assistant stores the device's IRK
   (Identity Resolving Key) in Private BLE Device so Bermuda can
   detect which room the device is in, in this home only. Home
   Assistant admins and backups can recover the IRK. Deleting the
   Private BLE Device entry stops tracking immediately, but does
   not rotate the device's IRK. Start stays disabled until the
   checkbox is checked. Full consent script: `docs/ceremony.md`.
2. Open **IRK Enrollment** in the sidebar (admin users only). Fill in
   person, device, and profile (Heart Sensor for Apple devices and
   watches, Keyboard for Android phones), tick **Owner consent (required)**,
   and press **Start ceremony**. This sets the profile and turns
   advertising on. A profile change reboots the station; the panel
   shows "Waiting for station" and enables advertising automatically
   when it returns (bounded at 90 seconds). The panel shows live
   status and the enrollment list, and never displays the key.
   The `irk_enrollment.start_ceremony` / `stop_ceremony` services do
   the same thing for automations.
3. The owner opens Bluetooth settings, taps the advertised name
   (`IRK Capture` or `Logitech K380`), and confirms pairing. If the
   name does not appear, toggle Bluetooth off and on. If the device
   paired with the station before, forget that pairing first.
4. On capture, the integration creates the Private BLE Device entry,
   turns advertising off, purges key-entity history, and notifies you
   of the outcome. The key is never shown.
5. The owner forgets the pairing on their device. Verify Bermuda
   area/distance sensors appear for the device, then unplug the
   station until the next enrollment.

Advertising left on past the configured timeout (default 10 minutes)
is turned off automatically with a notification.

Test first with your own phone as a sacrificial enrollment: capture,
verify the Private BLE entry resolves and Bermuda sensors appear,
then delete the Private BLE entry and forget the pairing if you do
not want that device tracked by IRK. Do not track the same phone by
both Companion iBeacon and IRK without a reason; Bermuda treats them
as two devices.

## Security model

Summary; full text in `docs/security-model.md`.

- The IRK moves from the capture event into the Private BLE Device
  config flow in memory only. It is never written to logs,
  notifications, diagnostics, or this integration's storage.
- Key-bearing ESPHome entities are disabled at setup, so they write
  no state history. Their prior history is purged after each capture.
- Residual risk: Home Assistant's recorder records the
  `esphome.irk_captured` event itself by default, and a custom
  integration cannot add recorder exclusions or purge individual
  event types. The event payload, including the IRK, therefore sits
  in the recorder database until it ages out (10 days by default),
  unless you add the optional recorder exclusion in
  `docs/security-model.md`. No `configuration.yaml` change is
  required to use this integration; the exclusion is the only way to
  close that one gap.
- HA admins and HA backups can recover IRKs from Private BLE Device
  config. State this during consent.
- Revocation: delete the Private BLE Device entry. Tracking stops
  immediately. The IRK itself remains valid until the device
  identity rotates.

## Rollback

Remove the integration entry, then uninstall in HACS. Re-enable the
capture entities in the entity registry if you want the raw sensors
back. Private BLE Device entries created during enrollment are
independent and keep working; delete them separately to stop
tracking a device.

## License

MIT. The upstream irk-capture package is MIT. Bermuda is GPL-3.0;
this project is a companion that interoperates through Home
Assistant's public config-flow and event interfaces and copies no
Bermuda code, so MIT is compatible for this codebase. If Bermuda
code is ever vendored or adapted here, that part would need GPL-3.0
terms.


Panel Person and Device fields are searchable selectors: people come from Home Assistant `person.*` entities and devices from mobile-app/Bluetooth device-registry entries, shown by display name only. Typing a label manually always works for a person or device that does not exist in Home Assistant yet.

## Panel tabs, wizard, and locations

The admin panel has three top tabs: **Device Locations** (the landing
tab), **Enrollments / History**, and **New Enrollment**.

The New Enrollment tab runs enrollment as a four-page wizard that advances
automatically: **1 Select** (person/device pickers, profile suggested
from the device), **2 Confirm authorization** (owner consent, Start
disabled until checked), **3 Start and pair** (waiting-for-station on
profile-change reboot, then the exact advertised name, pairing
instructions, and timeout countdown), **4 Verify connection**
(verified vs paired-unverified in plain words, Private BLE entry,
tracker, and Bermuda sensor checks; failures get a retry page).

The **Device Locations** tab lists every IRK device grouped by
Bermuda area, with floor, distance, nearest scanner, tracker state,
verification, and last update. Devices Bermuda has not picked up yet
show under "Awaiting Bermuda". The **Enrollments / History** tab
lists consent records with outcome and verification state.

## Verification

Verification is the capture station's check during pairing: does the
captured IRK resolve the Bluetooth address the device connected from?
Android phones often connect from their identity address instead of a
rotating one, so the check is inconclusive and the result is paired,
unverified. That is a verification gap, not a failure.

Live tracking is stronger evidence. When the Private BLE tracker
reads home or Bermuda places the device in a room, with a recent
update, the IRK is resolving the device's rotating advertisements and
the enrollment is marked **verified by tracking** automatically, with
the evidence type and timestamp recorded. Verified and mismatch
results never change. To re-verify manually, forget the pairing on
the device and run the ceremony again.

## Room classifier (shadow mode, 0.5.0)

Bermuda reports the area of the nearest proxy. That misreads boundary
seats (a couch between living room and kitchen) and rooms with several
proxies. This integration complements Bermuda with a room classifier
over Bermuda's per-proxy distances:

- For IRK-tracked devices only, it enables Bermuda's per-proxy
  `distance_to_*` entities if they are disabled. Untracked devices are
  untouched.
- Each per-proxy distance is debounced (sanity cap, outlier/step
  confirmation, rolling median, EMA, walking-speed jump limit, stale
  proxy treated as absent) because raw Bermuda distances can swing
  tens of feet in seconds indoors.
- A Bayesian classifier over debounced log-distance (weighted kNN
  fallback while calibration is sparse) produces a room plus
  confidence, shown on **Device Locations** beside Bermuda area.
  Bermuda stays authoritative; no automations use the classifier.

Calibration: in the panel's Room calibration section, pick the device,
label the room and spot (ground truth), and start a 60-second capture
while standing/sitting at that spot. Three spots per room (center, far
corner, occupied spot) is the recommended session. Sessions are stored
versioned in Home Assistant storage, exportable/importable as JSON,
and the classifier refits from the raw windows.
