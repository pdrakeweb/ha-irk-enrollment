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
| `custom_components/irk_enrollment/` | HACS integration: admin panel (device locations, calibration, guided calibration/transitions, Setup Wizard, enrollments, enrollment wizard), ceremony + room-triangulation services, capture handling, advertising watchdog, consent records |
| `esphome/atom-lite-irk-capture.yaml` | Capture station firmware config, M5Stack ATOM Lite |
| `esphome/atoms3-lite-irk-capture.yaml` | Capture station firmware config, M5Stack AtomS3 Lite |
| `blueprints/automation/irk_enrollment/` | 6 shadow-mode automation blueprints (notify/log/helper only). HACS does not install blueprints; copy into HA config — see `docs/watch-enrollment.md, docs/automation-examples.md` §4 |
| `docs/ceremony.md` | Enrollment ceremony and consent script |
| `docs/security-model.md` | Security model and residual recorder risk |
| `docs/automation-examples.md` | Shadow sensor/event/service contract, automation examples, blueprint import |
| `docs/sensor-automation-brainstorm.md` | Building blocks shipped vs deliberately not shipped, automation brainstorm |
| `docs/calibration-and-walk-test.md` | Calibration protocol and walk-test acceptance gates |
| `docs/map-format/SPEC.md` | irk-house-map format specification (rooms, adjacency, proxy locations) |

The capture firmware uses the
[DerekSeaman/irk-capture](https://github.com/DerekSeaman/irk-capture)
ESPHome package (MIT), pinned at v1.7.12. The station cannot act as a
Bluetooth proxy while running capture firmware. Keep it as a dedicated
spare, powered only during enrollment.

## Requirements

- Home Assistant 2025.12.0 or newer, with Bluetooth proxies
  (ESPHome or Shelly) covering the rooms you want presence in.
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
   and press **Start ceremony**. On a dual-mode station this
   switches it from proxy mode to capture mode itself (Toggle
   Capture Window), waits for it to attach, sets the profile, and
   turns advertising on; the panel shows "Switching station to
   capture mode" meanwhile (bounded at 150 seconds). No physical
   button press is needed. The panel shows live
   status and the enrollment list, and never displays the key.
   The `irk_enrollment.start_ceremony` / `stop_ceremony` services do
   the same thing for automations.
3. The owner pairs with the advertised name (`IRK Capture` or
   `Logitech K380`) and confirms pairing. Phones and Apple Watch
   use Bluetooth settings (Apple Watch: Settings, Bluetooth, under
   Health Devices). Android watches filter BLE sensors and HID
   keyboards out of Bluetooth settings, so neither profile appears
   there: use Heart Sensor and pair from the Gear Tracker II app
   on the watch (Devices, scan, IRK Capture). If the name does not
   appear, toggle Bluetooth off and on. If the device paired with
   the station before, forget that pairing first.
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



## Panel sections, wizard, and locations

One sidebar entry with five top-level sections in a
dashboard-style tab bar across the top of the content pane
(subview tabs in a second full-width row), each section
remembering its last subview: **Devices** (Locations, the landing view, and
Find Devices), **Enrollment** (New Enrollment, History),
**Calibration** (Guided, Manual), **Setup** (locating areas, room
connections, proxy locations, map import/export, floorplan
priors), and **Notifications**. Deep links use `#section/view`,
for example `#calibration/guided`.

**Find Devices** lists every enrolled device with search by
person/device/room: last confirmed room (classifier or Bermuda
fallback labeled as such), floor, confidence, status, nearest
proxy and distance, last seen, proxies heard, and guidance.
Stale and unknown states are shown honestly. No ring action is
offered unless a device platform provides one.

**Notifications** configures room-by-room rules per person/device
and room: enter, exit, or dwell triggers on confirmed room
transitions only, quiet hours, cooldown, and HA notify targets.
Notifications are off by default; the seeded example rule is
unarmed. Nothing sends until a rule is explicitly enabled with a
target.

**Guided Calibration** sequences the calibration and walk-test
protocol. Room calibration: choose person/device, selected rooms,
spots (center, far corner, occupied, boundary, or custom), capture
and settle durations, carry position, door state, and pass/day label.
The wizard then prompts room by room and spot by spot through move
(transit records nothing), settle countdown, capture countdown, and
result signal samples/proxies heard, with pause/resume, skip, redo, and
abandon. State is stored server-side, so panel reload resumes the
run; an HA restart pauses it at the same item for explicit resume.
Guided captures use the same calibration storage/refit as manual
captures and add carry, door, pass, area, and guided run/item
metadata. Existing sessions are preserved.

Room transitions: the route is derived only from confirmed Setup
Wizard room connections and covers each confirmed connection at
least once where the graph allows; reverse repeats are optional.
Unknown selected-room pairs are listed as blocked and route the
operator back to Room connections. Disconnected components use an
unscored relocation prompt. Each leg records start dwell, threshold
crossing tap, arrival tap, target dwell, carry/door prompts, and
5-second belief/confirmed-room snapshots. Transit samples are
excluded from room fingerprints. Results score transition latency,
confirmed and belief accuracy, confusion, credible-set coverage,
flap rate, and impossible transitions per room and connection, with
JSON export.

Readiness and results shows signal samples/sessions by room, spot, and
pass; missing center/far-corner/occupied spots; transition edge
coverage; explicit editable thresholds; gates; and recent guided
runs/exports. Thresholds do not promote the classifier. Promotion
remains a manual decision after calibration, walk test, soak, and
review.

Panel Person and Device fields are searchable selectors: people come
from Home Assistant `person.*` entities and devices from
mobile-app/Bluetooth device-registry entries, shown by display name
only. Typing a label manually always works for a person or device
that does not exist in Home Assistant yet.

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
verification, and last update, in list or map view, with the shadow
classifier room shown beside Bermuda for comparison. Devices Bermuda
has not picked up yet show under "Awaiting Bermuda". The
**Calibration** tab runs labeled room/spot captures and shows
sessions, signal samples per room, the walk-test checklist, and proxy
health. The **Setup Wizard** tab builds the locating config in four
steps: **1 Locating areas** (subset of all HA areas used as
classifier states), **2 Room connections** (adjacency edges with
type + confirmed flag), **3 Proxy locations** (one room, or the
intersection of two, optional precise x/y/z; device-type profiles
and per-proxy overrides carry separate horizontal RSSI offset and
vertical/floor attenuation), **4 Review and save** (floorplan prior status/settings,
proxy-room expected-distance heatmap, map import/export).
The **Enrollments / History** tab lists consent records with outcome
and verification state.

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

## Room triangulation (shadow mode, 0.6.0)

Bermuda reports the area of the nearest proxy. That misreads boundary
seats (a couch between living room and kitchen) and rooms with several
proxies. This integration complements Bermuda with a room-triangulation
stack over Bermuda's per-proxy distances. **Shadow mode:** Bermuda
stays authoritative, every sensor/event carries `shadow: true`, and no
physical-state automation is created or driven by this output.
Promotion needs wizard adjacency, calibration, a walk test, and an
explicit decision. Design and brainstorm:
`docs/sensor-automation-brainstorm.md`, `docs/automation-examples.md`.

- For IRK-tracked (consented) devices only, it enables Bermuda's
  per-proxy `distance_to_*` entities if they are disabled — except
  entities disabled by the user, which are never re-enabled. Entities
  it enables are recorded in a rollback list. Untracked devices are
  untouched. Proxy Health separately reports scanner connection,
  last BLE advertisement from any device (stationary Airthings /
  tank sensors count), last tracked-device sighting, and distinct
  devices heard in 5 minutes; untracked addresses are hashed in
  memory only for the count and never persisted or shown.
- Each per-proxy distance is debounced in the log domain: censoring
  above 90 ft, q35 warm-up seed, ratio gate with level-agreeing step
  confirmation, q35 signal sample + EMA, log-rate cap, stale/absent after
  60 s. The observed 15 -> 67 -> 131 ft noise trace stays in a sane
  band.
- A spot-mixture Bayesian observation model (per calibration spot,
  Beta-smoothed detection rates, absent evidence only from proxies
  known online by heartbeat, common-mode offset) feeds a graph HMM
  over the wizard-selected subset of HA areas plus
  `outside_or_unseen`. Output is a belief distribution, a 90%
  credible set, and a status (`known` / `between` / `unknown` /
  `outside`) that degrades honestly as proxies drop out — silence
  diffuses belief to unknown instead of freezing a stale room. A
  confirmed-room event layer (entry >= 0.75 held 15 s, minimum dwell
  45 s) is the only transition signal; there is no separate
  smoothing/hysteresis stack.
- Floorplan calibration priors (0.9.0): a measured irk-house-map
  seeds weak spot-Bayes pseudo-evidence per room/proxy/spot.
  Calibration spots are representative points when present; otherwise
  deterministic interior polygon samples are used. Physical 3D
  distance is adjusted by editable Bermuda/physical distance scale,
  path-loss exponent, and wall/opening/floor-slab attenuation
  estimates. Variance stays wide and detection probability is
  explicit. Prior strength defaults to 4 pseudo-signal samples, influence
  beside measured calibration is capped at 35%, and measured signal samples
  progressively dominate per room/proxy/spot. A geometry-only room
  may read between/unknown, with confidence capped, but cannot become
  the confirmed room or fire a transition event. Placeholder origin,
  room, floor, proxy, or spot geometry is blocked; placeholder
  walls/openings are ignored. With no measured map, classifier
  behavior is unchanged.
- Horizontal vs vertical proxy offsets (0.16.0): horizontal RSSI
  offset is written to Bermuda and affects same-floor distance.
  Vertical attenuation stays in IRK: if a proxy's saved room floor
  differs from the candidate/device floor, IRK multiplies that
  proxy's distance by
  `10 ** (attenuation_db / (10 * path_loss_exponent))` before
  nearest-proxy display and room scoring. Calibration fingerprints
  are refit in the same corrected space. Positive vertical dB is a
  distance correction: it makes a through-floor proxy read farther
  (for example a first-floor tablet hearing a phone directly
  upstairs) without making the tablet read farther for same-floor
  devices. Because calibration and live candidate observations use
  the same correction, calibrated fingerprint residuals are
  intentionally unchanged; the correction changes reported/nearest
  distance and geometry/uncalibrated-room evidence. It does not by
  itself distinguish two rooms on the same upstairs floor; that
  still needs occupied-spot calibration and transition/adjacency
  evidence.
- Wizard backend (panel): select the locating subset of all HA
  areas, build room connections (adjacency edges with type +
  confirmed flag; unconfirmed/absent pairs are unknown, never
  guessed walls), and place each proxy in one room or at the
  intersection of two rooms with optional precise x/y/z. Config is
  versioned in HA storage and exportable/importable as an
  irk-house-map document (dry-run diff before apply; wizard geometry
  is placeholder-labelled; format in
  [`docs/map-format/SPEC.md`](docs/map-format/SPEC.md)).
Entities per tracked device, on a "Room classifier (shadow)" device
(unique ids `irk_room_<device_ref>_<key>`; full contract, attributes,
and payload fields in `docs/automation-examples.md` §1):

| Entity | State | Default |
|---|---|---|
| `sensor.*_room` | Area name (status known/between) or `unknown` | Enabled |
| `sensor.*_confirmed_room` | Event-layer room or `unknown`; the stable signal | Enabled |
| `sensor.*_room_confidence` | Top-1 belief, integer % | Enabled |
| `sensor.*_floor` | Floor name or `unknown` | Enabled |
| `sensor.*_room_status` | `known` / `between` / `unknown` / `outside` | Enabled |
| `sensor.*_nearest_proxy`, `*_nearest_proxy_distance` | Proxy name, debounced ft | Diagnostic, enabled |
| `sensor.*_proxies_heard`, `*_last_seen` | Count; timestamp of newest sample | Diagnostic, enabled |
| `sensor.*_runner_up_room`, `*_calibration_status`, `*_data_age` | Runner-up area; `not_calibrated`/`collecting`/`ready`/`stale`; seconds | Diagnostic, disabled — enable before automations read them |
| `event.*_room_transition` | `entered` / `exited` / `transition` (mutually exclusive, no device class); payload in state attributes, mirrored on the `irk_enrollment_event` bus event | Enabled |

No device tracker: home/away stays with Private BLE + Bermuda.

Admin-only services (no service drives physical state):

| Service | Response |
|---|---|
| `start_calibration`, `stop_calibration`, `refit_classifier`, `import_map` (dry-run default), `set_adjacency` | Optional |
| `delete_calibration_session` | None |
| `export_map`, `get_adjacency`, `get_room_state`, `export_observations` (redacted observation log; no MAC/IRK/entry id) | Response-only — call with `response_variable` |

House-map import dry-run computes the floorplan prior table before
apply: eligible/blocked rooms and proxies, physical and expected
proxy-room distances, attenuation crossings, detection probability,
and measured-signal sample vs prior-weight bars. Applying the import keeps
local prior settings; Setup Wizard step 4 edits and disables them.
House-map import/export uses the irk-house-map format:
[`docs/map-format/SPEC.md`](docs/map-format/SPEC.md).

Shadow blueprints in `blueprints/automation/irk_enrollment/`
(notify/log/helper only, no action selector; copy into HA config,
HACS does not install them):

| Blueprint | Does |
|---|---|
| `room_entered_notification_shadow.yaml` | Notify on confirmed entry to a chosen area |
| `room_transition_log_shadow.yaml` | Logbook (+ optional notify) with from/to + confidence inputs |
| `outside_or_unseen_alert_shadow.yaml` | Notify when room status stays `outside` for a dwell |
| `calibration_reminder_shadow.yaml` | Daily notify while calibration is not `ready` |
| `stale_data_alert_shadow.yaml` | Notify when data age exceeds a threshold |
| `room_entered_helper_mirror_shadow.yaml` | Mirror confirmed room into an `input_boolean` + log |

Calibration: use Guided Calibration for the sequenced protocol, or
in the panel's Calibration tab, pick the device, label
the room and spot (ground truth), and start a capture (30/60/120 s
in the panel; 60 s recommended) while standing/sitting at that spot.
Three spots per room (center, far corner, occupied spot) is the
recommended session. Sessions are stored versioned in Home Assistant
storage, exportable/importable as JSON, and the classifier refits
from the raw signal samples — including all-absent signal samples, which are
detection-rate evidence, not failures.
