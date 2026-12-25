# Changelog

## 0.23.4 — 2026-12-24

- Boundary discriminator for intersection proxies. When an
  intersection proxy (the tablet proxy between the kitchen and
  the living room) is heard at least 2.5x closer than a proxy
  placed solely in one of its rooms, the device is probably on
  the far side of the intersection from that room, so log-odds
  shift toward the other intersection room(s), scaled with the
  ratio and age-decayed with the intersection reading. Dec 24
  2026 evidence: phone and watch together on Pete's lap in the
  living room, tablet ~2.3 ft vs Kitchen gateway ~8.7 ft; the
  symmetric proxy-location term alone favored the kitchen. The
  2.5 threshold sits above the kitchen eat-in-border
  calibration ratio (~2.2), so kitchen-side geometry does not
  trip it. In-sample replay over all calibration windows:
  phone unchanged (Kitchen 12/16, Living Room 52/60), watch
  Kitchen 22/24 (was 23/24), Living Room 46/47 unchanged.

## 0.23.3 — 2026-12-20

- Home Assistant 2026.12 device-registry deprecation fix. A
  device now belongs to a single config entry, and reading the
  deprecated `DeviceEntry.config_entries` compatibility property
  runs deprecation frame inspection on every access. The room
  tracker read it for every registry device on its 2-second
  tick, which pinned the HA event loop at 98-100% CPU after
  upgrading to 2026.12.3. The Private BLE device join now
  compares `config_entry_id` and iterates
  `device_registry.devices` directly instead of using it as a
  mapping (also deprecated); the station OTA ESPHome-entry
  lookup makes the same change. No behavior change: the same
  devices join the same entries. Requires Home Assistant
  2026.12 or later.

## 0.23.2 — 2026-12-19

- Recency-weighted, faster room location: classifier tick and
  panel poll 2 s, HMM evidence time constant 30 s -> 12 s,
  confirmation sustain 15 s -> 10 s, debounce window 70 s ->
  35 s with faster EMA/step/rate response, and proxy-location
  evidence age-decayed as exp(-age/30 s) so fresh close-proxy
  readings outweigh stale readings from rooms just left.
  Collector/observation-log cadence stays about 5 s. Panel
  percentage now names the top belief room. Entry threshold,
  minimum dwell, outlier gate, and step confirmation are
  unchanged. PARAMS_VERSION bumped for replay separation.

## 0.23.1 — 2026-12-18

- Fix Noise OTA handshake frame: payload is a status byte plus
  the Noise message (espota2 wire format). Live same-build proof
  on v0.23.0 failed at the proxy upload with the device closing
  the connection; station unchanged. Also send the end
  acknowledgement after update-end, as espota2 does.

## 0.23.0 — 2026-12-18

- Stage 2 slot-aware station OTA in Home Assistant: Setup →
  Station Firmware panel tab plus admin services
  `ota_preflight` / `ota_update`. Same shared protocol as the
  Stage 1 build-host tool: staged protocol-1 pair manifest
  (default `<config>/irk_ota`, optional `rollback/` pair),
  identical preflight gates before each upload (ceremony idle,
  proxy mode, Bermuda all-active, expected BSSID/signal, heap
  thresholds, manifest hashes, rollback present), proxy image
  first with live verification, capture image second, stop on
  first failure. Upload is ESPHome OTA v2 with gzip and chunk
  acks; Noise NNpsk0 encryption with the station API key read
  from its ESPHome config entry (never logged or sent to the
  panel), plaintext refused when a key is configured unless
  explicitly allowed for that run. Ceremony and update exclude
  each other. See docs/stage2-ota.md. Not yet exercised against
  a live station; first live use should be a same-build pair.
- GitHub release firmware pull: panel Fetch button and admin
  service `ota_fetch_release` download a release's
  `manifest.json`, the role images it names, and an optional
  `rollback-manifest.json` pair; sizes and SHA-256 hashes are
  verified before staging into the pair directory, and a failed
  pull leaves the previously staged pair untouched. Options
  `ota_github_repo` / `ota_github_token` (private repos).
  Fetching never installs; preflight and install are unchanged.

## 0.22.2 — 2026-12-17

- Station sibling discovery fallback: when device lookup finds
  no Firmware Mode / Toggle entity, fall back to a unique
  registry-wide domain+suffix match. Live v0.22.1 still reported
  firmware_mode null with the entities registered on the same
  device as the advertising switch.

## 0.22.1 — 2026-12-17

- Fix station sibling discovery live: HA's entity registry
  container is mapping-like, not a dict, so iterating it yielded
  entity_id keys and Firmware Mode / Toggle discovery returned
  nothing (status firmware_mode was null and the wizard would
  have taken the single-mode legacy path). Discovery now uses
  async_entries_for_device.

## 0.22.0 — 2026-12-17

- Wizard performs the capture switch: Start ceremony now checks
  Firmware Mode and, from proxy mode, presses Toggle Capture
  Window itself, waits for capture-mode attach, sets the BLE
  profile (capture-only entity; a profile reboot back to proxy
  re-toggles), and turns advertising on, bounded at 150 s.
  Firmware Mode / Toggle entities are discovered as siblings of
  the advertising switch on the station device, with optional
  config-flow overrides; single-mode stations keep the legacy
  profile-then-advertise flow. Start fails fast with a
  press-the-button message when in proxy mode with no toggle
  button found, or when the station is unavailable, instead of
  sitting at "Station is advertising" with nothing advertising.
  Stopping a ceremony the wizard switched returns the station
  to proxy mode instead of leaving it in capture until expiry.

## 0.21.1 — 2026-12-17

- Scanner-alias identity split fix (phone at office desk still
  unknown / uniform belief after 0.21.0): Bermuda retains two
  scanner addresses for one physical gateway (Attic, Kitchen,
  Barn), and calibration windows heard the old alias while live
  ticks hear the new one, so hearing that gateway scored as a
  near-impossible event for every calibrated room and 18
  uncalibrated rooms split belief uniformly. Proxy identity is
  now canonicalized deterministically (saved-location alias
  first, then stable id) at calibration fit, classification
  tick, capture windows, and self-calibration batch; duplicate
  aliases in one vector merge keeping the minimum distance.
  Existing calibration windows are repaired at fit time; no
  recalibration needed.

## 0.21.0 — 2026-12-17

- Classifier model-comparison fix (phone at office desk reported
  unknown / last-confirmed Upstairs Bedroom): outlier mixture
  weight 0.03 -> 0.10 (an uncalibrated spot in a calibrated room
  is routine, not a 3% outlier), and proxy-location evidence is
  now symmetric log-odds for every room (a proxy heard 1.5 ft
  away favors its placed room ~+1.0 and counts ~-1.0 against
  every other room, capped +/-1.6/tick) instead of a bonus-only
  term for uncalibrated rooms that left 18 broad-model rooms
  outscoring calibrated Office and splitting belief uniformly.
- Watch uncalibrated-room fix: same symmetric adjustment; a
  watch 1.5 ft from the office proxy and 36 ft from the attic
  proxy now scores Office strongly instead of attic history
  outvoting the close sighting. A contradicted confirmed room
  (belief < 0.10) no longer refreshes last-known or shadows a
  live classifier room; last-known confidence is the confirmed
  room's own belief, not the best room's.
- Offline-proxy reading retention: a recent reading from a
  proxy that goes offline stays in classifier/display evidence
  until the proxy returns, 3+ other proxies report fresh with
  one within 12 ft (same-room-scale evidence elsewhere), or
  30 min pass. Retained values never enter calibration capture,
  the snapshot collector, the observation log, or
  self-calibration (fresh readings only). If every proxy is
  offline, retained readings are not scored and belief diffuses
  as before. Shadow payload lists `retained_offline_proxies`.
- Device card title de-duplication: title is the short device
  name + location only ("Pixel 10 Pro · In the Office");
  person, device, and model are properties in the Details tab.
  Device rows and the house-map label use the short name.
- PARAMS_VERSION bumped to
  `0.21.0/hmm-1/debounce-log-1/spot-bayes-2/geometry-prior-1/proxy-location-1/retention-1`
  so observation-log replay can separate model generations.
- Fixed the 3 pre-existing test failures: stale-window tests
  now assert the shipped 180 s recency window (not 60 s), and
  the legacy hysteresis test now asserts the instant classifier
  has no stacked smoothing/hysteresis (temporal hysteresis is
  the HMM/confirmed-room layer's job).

## 0.20.0 — 2026-12-17

- Client profile formulas: `constant_db` (default) or
  `power_law` (`corrected = scale * reported ** exponent`).
  Fitted on the Galaxy Watch Dec 17, 2026 from 11 paired
  phone/watch same-room medians (Living Room, Kitchen, Master
  Bedroom evening + overnight, office desk): ratio median 12.6
  = +33.0 dB, power-law exponent 1.003 — constant dB is the
  right formula; Bermuda distance is already exponential in
  RSSI, so a constant TX-power gap is a constant ratio.
  `fit_client_formula` compares both from paired medians and
  only recommends power law on a clear win.
- Client correction now applies at feed time, before the
  debouncer's 90 ft far-censor. Previously correction ran
  after debounce, so raw watch distances over 90 ft (Master
  Bedroom median 131 ft to tablet) were discarded as absent
  before any profile could rescue them. Stored calibration
  windows stay raw-scale (capture inverts), so profile changes
  refit fingerprints; changing a profile resets that device's
  debounce bank instead of mixing scales.
- Galaxy Watch seed updated to the fitted +33.0 dB.

## 0.19.1 — 2026-12-16

- Locations design fix: no device/signal text overlap, signal
  distance bars, empty selected rooms collapsed.

## 0.19.0 — 2026-12-16

- Client device adjustment profiles: per-client TX/RSSI offset
  matched by model then kind (watch/phone/tablet), per-device
  override wins. Applied to IRK distance, nearest proxy, and
  classifier scoring (calibration windows transformed the same
  way); Bermuda unchanged (no per-client offset there). Setup
  step 3 gains its own Client device profiles section with a
  Galaxy Watch seed button: watch 264 ft vs phone 20 ft same
  desk = +33.6 dB at n=3, review before saving, never
  auto-applied. Ground-truth fitting suggests per-client offsets
  from same-room medians, review-only apply.

## 0.18.0 — 2026-12-16

- Calibration confirmation mode (default off, no targets):
  actionable "Are you in room X?" notifications to chosen
  phone/watch/tablet targets when a stable fix is in the useful
  confidence band. Actions Center/Corner/Edge record a
  ground-truth label with spot; No records a negative; NA and
  no-answer timeout are discarded. Guards: per-room cooldown
  60 min minimum (persisted), global cooldown 60 min, max
  6/day, quiet hours 22:00-07:00, one pending prompt at a time.
  Toggle + targets in panel Notifications section.

## 0.17.0 — 2026-12-16

- Ground-truth calibration labels: say "I'm in X room with my
  phone and watch" in chat/panel/service; label recorded
  immediately, dwell inferred from next label, joined
  retrospectively to collected snapshots, per-proxy horizontal
  offset + vertical attenuation fitted review-only, applied only
  on explicit approval.
- Persistent snapshot collector: every 5 s tick stores per-device
  per-proxy distance + estimated RSSI, Bermuda area, classifier
  room/confidence; 72 h retention with age/count pruning, saved
  to .storage every 5 min, JSONL/JSON export. Replaces the
  in-memory-only ~2.8 h observation window for label joins.

## 0.16.7 — 2026-12-16

- Mobile CSS fixes: signal axis labels, Locations device row overlap, Adjustment profiles table fit.

## 0.16.6 — 2026-12-16

- Details tab room belief is a top-5 bar chart; other rooms collapsed aggregate. Uniform belief labeled no evidence. Credible-set narrative removed.

## 0.16.5 — 2026-12-16

- Panel websocket-name test covers self-calibration commands.

## 0.16.4 — 2026-12-16

- Last-known room never expires. Confidence decays to a 0.05 floor; freshness fresh <30 min, stale 30–60 min, low-confidence >60 min. Unknown only never-seen or fresh contradictory evidence.

## 0.16.3 — 2026-12-16

- Room recency hysteresis: distance stale 180s, absent-evidence grace 180s, last-known room persists with decaying confidence.

## 0.16.2 — 2026-12-16

- Preserve floor-corrected distance metadata through panel payload
  sanitization so Find Devices/Locations detail tables show the
  corrected cross-floor distance, not only the raw debounced value.

## v0.16.1

- Fix Diagram/Details device-detail tabs doing nothing (device key contains `|`; tab parsing now splits on last separator).
- Mobile device detail containment: stacked signal bars with visible RSSI/distance labels, 2-column KPI blocks, no horizontal overflow, compact instrument table.
- Weak classifier reads Location uncertain / last confirmed instead of presenting last confirmed room as current.
- Adjustment profiles are their own Setup section.

# Changelog

## 0.16.0 — 2026-12-16

- Separate horizontal and vertical proxy offsets. Horizontal RSSI
  offset is the existing Bermuda per-scanner offset. Vertical/floor
  attenuation is IRK-only: when the candidate/device floor differs
  from the proxy's saved room floor, reported distance is multiplied
  by `10 ** (attenuation_db / (10 * path_loss_exponent))`, so a
  positive value makes a through-floor proxy read farther without
  changing same-floor Bermuda distance. Profiles and per-proxy
  overrides are edited in Setup Wizard step 3; calibration
  fingerprints and live candidate-room observations are transformed
  into the same floor-corrected space, so calibrated fingerprint
  residuals do not change merely from relabeling distance. Unknown
  proxy/room floors are
  not corrected. Vertical-only adjustments do not overwrite Bermuda
  horizontal offsets.

## 0.15.0 — 2026-12-16

- Self-reinforcing calibration (shadow): high-confidence pseudo-labeled
  signal samples recorded only when classifier, Bermuda, nearest-proxy
  room, and a 120 s stable dwell agree (>=90% confidence, margin
  >=0.50, manual seed required). Separate store/provenance, caps and
  30-day decay. Periodic batch validates against held-out manual
  samples (accuracy/log-loss/confusion/drift/outliers); pseudo samples
  join the classifier only after owner promotion, at effective weight
  capped at 50% of manual per room. Panel controls/status in
  Calibration. See docs/self-reinforcing-calibration.md.

## 0.14.6 — 2026-12-16

- Calibration selected-room schematic diagram: center, corners,
  edges/boundary, occupied spot, and door/transition points with
  measured/skipped/missing status and signal samples per spot.
  Tap a spot to calibrate only that spot; tap a transition to open
  transition calibration. Schematic only, not floor-plan positions.

## 0.14.5 — 2026-12-16

- Mobile calibration table hides floor/last/connections so
  progress, quality, and spots fit without horizontal scroll.

## 0.14.4 — 2026-12-16

- Per-room calibration progress bar: signal samples vs target
  (18 per device), Not started / Partial / Calibrated status,
  spots completed/skipped, last calibrated date.
- Per-room calibration quality score/grade from measured data:
  samples, spots, proxy coverage/diversity, signal stability,
  freshness; classifier confidence excluded until walk test.
- User-facing "windows" renamed to "signal samples" in panel
  and docs, with a definition tooltip.

## 0.14.2 — 2026-12-16

- Compact panel layout: Calibration rooms are one dense table
  (run checkbox, room, floor, signal samples, confirmed, unknown) with
  selected-room detail only; connection pairs are counts with
  collapsed lists, never a chip per pair. Empty Locations rooms
  collapse to one compact section; Map rooms are a table; Setup
  proxies are collapsed rows; count tiles panel-wide are one-line
  stat strips.
- Guided Calibration poll re-renders preserve scroll position and
  focus without scrolling; action buttons are a sticky footer so
  Start stays reachable.

## 0.14.1 — 2026-12-16

- Panel module URL is content-hash versioned. Browsers and the HA
  service worker no longer keep serving the previous panel build
  after an update; redesigns appear without a hard-refresh.

## 0.14.0 — 2026-12-16

- Selected page designs: Locations room cards with devices nested
  and empty selected rooms at bottom; Find Devices HA-native
  searchable list; Proxy Health HA-native with connected, last BLE
  advertisement, last tracked device, and devices heard separate;
  Enrollment HA-native wizard/history; Setup HA-native step wizard.
- Calibration room/connection diagram beside the guided wizard.
  Clicking a room targets it; one or more devices can calibrate
  simultaneously at each spot, saving one session per device.
- Notifications rule-flow cards with large Off/On state; enabled
  rules without a target read On unarmed and never send.

## 0.13.0 — 2026-12-16

- Shared Locations/Find Devices detail card: large location title,
  Signal chart default, in-card Diagram and Details tabs. Diagram
  is schematic room grouping from saved proxy rooms, not a floor
  plan. Details is dense instrument gauge/readouts/table. RSSI
  chart uses fixed -100..-50 dBm scale with -80 weak threshold when
  per-proxy RSSI exists; otherwise estimated-distance log chart,
  no fabricated RSSI.

## 0.12.1 — 2026-12-16

- Proxy Health scanner matching covers ESP32 Bluetooth interface
  MAC offsets; last BLE advertisement/devices heard read scanner
  discovered-device timestamps, not changed-advertisement callbacks
  only.

## 0.12.0 — 2026-12-16

- Proxy Health separates Connected, Last BLE advertisement (any
  device; stationary Airthings/Mopeka count), Last tracked device,
  devices heard in 5 minutes, and tracked devices. No tracked
  sighting no longer reads stale when scanner is connected/hearing
  BLE advertisements.
- Locations grouped by location and Find Devices share identical
  expandable device detail.

## 0.11.9 — 2026-12-16

- Alias expansion includes ESP32 consecutive interface MACs
  (Wi-Fi base +1/+2); Bermuda keys `rssi_offsets` by the BLE
  scanner MAC at base+2, which no distance entity carries.

## 0.11.8 — 2026-12-16

- Bermuda offset read/write covers every alias scanner id of a
  physical proxy: canonical id can be the Wi-Fi MAC while Bermuda
  keys `rssi_offsets` by BLE scanner MAC.

## 0.11.7 — 2026-12-16

- Device-type RSSI adjustment profiles in Setup Wizard > Proxy
  locations: reusable profiles (ATOM proxy preset, +34 dB) with
  per-proxy profile assignment and override. Saving writes each
  managed proxy's effective offset to Bermuda's per-scanner
  `rssi_offsets`; unmanaged scanners (attic/global calibration)
  are untouched. Locating payload reports adjustment, effective
  offset, and current Bermuda offset per proxy.

## 0.11.6 — 2026-12-16

- Setup Wizard proxy locations collapse stale Bermuda scanner
  aliases to one canonical proxy per physical gateway. Saved
  locations migrate from alias refs to the canonical ref on
  payload/save; panel also dedupes by normalized proxy name.

## 0.11.5 — 2026-12-16

- Device detection and proxy health are separate. Per-device
  detail shows Device detection by proxy only: heard, not heard,
  or no recent sighting, with distance and last detected age. No
  proxy online/heartbeat chips on device rows. New Devices >
  Proxy Health view: Bermuda active/total proxies and devices,
  heartbeat state/age, scanner registration, devices heard,
  accepted/rejected/censored counts, and location.

## 0.11.4 — 2026-12-16

- Pass visibility and distance_available through the locations
  payload cleaner so panel sighting labels use backend state.

## 0.11.3 — 2026-12-16

- Device visibility semantics: per-device proxy chips now read
  "Device visibility by proxy" and show heard with distance, not
  heard, or no recent sighting. Green means that proxy heard that
  device; a healthy proxy that does not hear the device is no
  longer shown as green health. Duplicate stale scanner records
  collapse by proxy name in per-device rows too. Diagnostics
  renamed to proxy sightings with tracked-device heartbeat age.

## 0.11.2 — 2026-12-16

- Find Devices list is collapsed by default to device name,
  signal (nearest-proxy distance), and location. Each row expands
  (keyboard-accessible toggle, aria-expanded) to the full detail:
  person, room source, floor, confidence, status, nearest proxy,
  last seen, proxies heard, guidance. Expansion state survives
  polling; search unchanged; table fits mobile width.

## 0.11.1 — 2026-12-16

- Validation retry without recapture: a captured key that fails
  Private BLE validation is held in memory only for 15 minutes;
  the result page offers Retry validation. No persistence, no
  logging of key material.
- Stale-bond recovery guidance in the Wear OS checklist and on
  the failure page: memorized Gear Tracker II device that errors
  on tap means remove it there, forget in watch Bluetooth
  settings, toggle Bluetooth, restart the app, scan fresh.
  Renaming the station does not clear a stale bond.

## 0.11.0 — 2026-12-16

- Enrollment wizard asks device kind first (Android phone,
  iPhone/iPad, Galaxy/Wear OS watch, Apple Watch, other) and shows
  a setup checklist for that kind before Start. Galaxy/Wear OS
  presents the native Bluetooth-settings attempt first, then Gear
  Tracker II install/pairing fallback with exact steps. Start
  needs consent plus checklist done or explicitly skipped.
- Private BLE validation: all-zero keys rejected; flow error codes
  recorded in the outcome; not-visible failures retry for up to
  2 minutes with a wake/move-near-proxy notification; a
  byte-reversed key form is tried once, validation-gated.
- Proxy health collapses duplicate stale scanner records by name
  and labels heartbeat state unknown instead of offline when no
  tracked device has been heard.
- Watch enrollment paths documented in docs/watch-enrollment.md,
  including native Samsung alternatives and Classic/CTKD as
  experimental only.

## 0.10.1 — 2026-12-16

- Panel tabs moved out of the header card into a dashboard-style
  top bar: section tabs span the full width of the content pane
  at the very top (sticky, HA app-header colors, underline active
  state), subview tabs are a second full-width row below, and
  content cards start underneath. Mobile scrolls the tab rows
  horizontally. All views, state, deep links, keyboard navigation,
  focus-safe polling, and the unsaved-setup guard are unchanged.

## 0.10.0 — 2026-12-16

- Panel restructured into top-level sections: Devices (Locations,
  Find Devices), Enrollment (New Enrollment, History), Calibration
  (Guided, Manual), Setup, Notifications. One sidebar entry, each
  section remembers its last subview, `#section/view` deep links,
  single-view sections hide the subview bar. All existing views,
  state, and polling behavior preserved.
- Watch pairing guidance corrected from primary sources: neither
  watch OS shows HID keyboards; Galaxy Watch also filters BLE
  sensors out of Bluetooth settings, so Android watches use Heart
  Sensor paired from the Gear Tracker II app, and Apple Watch
  uses Heart Sensor under Settings, Bluetooth, Health Devices.
  The enrollment wizard now shows device-specific pairing steps
  and warns if Keyboard is selected for a watch. No new capture
  profile: audio pairing on watches is Bluetooth Classic, which
  does not distribute an IRK, and BLE Audio is unavailable on the
  ESP32 station.

## 0.9.0 — 2026-12-16

- Floorplan-based calibration priors from measured irk-house-map
  geometry: room polygons/floors, proxy x/y/z, calibration spots,
  wall/opening/floor-slab attenuation estimates, representative
  physical distances, expected Bermuda distances, wide log-distance
  variance, and detection probabilities per room/proxy/spot.
- Geometry is weak pseudo-evidence only. Prior weight is capped at
  35% beside measured calibration and falls as measured signal samples grow;
  matched spots blend per proxy. Geometry-only rooms can read
  between/unknown but cannot confirm a room or fire transition
  events. Placeholder origin/room/floor/proxy/spot geometry is
  blocked and never seeds the classifier. No map means prior behavior
  is unchanged.
- Setup Wizard step 4 and map import dry-run show prior status,
  per-room measured signal samples vs prior weight bars, proxy-room expected
  distance/detection heatmap, blocked placeholder rows, enable/disable,
  and editable strength, distance scale, path-loss exponent, sigma,
  and attenuation-class estimates. Settings persist in locating config
  and survive map import.

## 0.8.0 — 2026-12-16

- Guided Calibration panel tab with three views: room calibration,
  room transitions, and readiness/results. Calibration sequences
  selected rooms and spots with move, settle, capture, result,
  pause/resume, skip, redo, and abandon; transit records nothing.
  Guided sessions use existing calibration storage and record carry,
  door state, pass label, area, and guided run/item metadata.
- Guided transition route covers each confirmed room connection at
  least once where the graph allows, with optional reverse repeats,
  disconnected-component relocation, threshold and arrival taps,
  dwell labels, belief snapshots, latency/accuracy/confusion/
  credible-coverage/flap/impossible-transition scoring, and JSON
  export. Unknown room pairs are blocked, never invented.
- Readiness view: signal samples/sessions by room, spot, and pass; missing
  center/far-corner/occupied spots; transition edge coverage;
  explicit editable thresholds; recent runs and exports. No
  automatic promotion. Shadow mode and default-off notifications
  are unchanged.

## 0.7.0 — 2026-12-15

- Find Devices panel tab: search by person/device/room, last
  confirmed room with labeled classifier/Bermuda fallback, floor,
  confidence, status, nearest proxy/distance, last seen, proxies
  heard, guidance. Honest stale/unknown; no invented ring action.
- Room-by-room notifications: per person/device/room rules,
  enter/exit/dwell on confirmed transitions only, quiet hours,
  cooldown, HA notify targets, admin UI. Default off; seeded
  example rule unarmed; nothing sends until explicitly enabled.

## 0.6.2 — 2026-12-15

- Evidence gate: uncalibrated, single-selected-area, or model-none
  states publish status unknown with confidence capped at 50%,
  credible set widened to every state, no confirmed room, and no
  room-transition events. Fixes the Dec 15 defect where a default
  single-area selection published known at 99% for the wrong room.
- Sparse seed rooms no longer force kNN for the whole classifier:
  spot Bayes runs once at least half the rooms have 8+ signal samples;
  sparse spots get a widened sigma floor and Beta-smoothed
  detection rates. Enables importing Saturday Dec 12 seed
  calibration (kitchen 4 signal samples) beside fuller rooms.
- Regression tests: Dec 15 master-bedroom fixture gate; Saturday
  seed + tonight bedside spot classifies Master Bedroom.

## 0.6.1 — 2026-12-15

- Panel: websocket contract aligned with backend (locating,
  locating_save, map_export, map_import); credible-set/belief room
  names; all backend adjacency edge types re-savable; unplaced proxy
  no longer blocks wizard save.
- Panel Map view: 2D SVG floor plan from the house-map document
  (floor selector, room polygons, measured proxy markers, device
  dots with uncertainty ring scaled by 1 - confidence); honest
  no-geometry empty state with room confidence tiles when geometry
  is placeholder or absent — placeholder geometry is never drawn.
- Six shadow blueprints (room entered notify, transition logbook,
  outside/unseen alert, calibration reminder, stale-data alert,
  helper mirror); automation examples audited against shipped
  sensor/event/service contracts.

## 0.6.0 — 2026-12-15

Room triangulation core (shadow/experimental; Bermuda authoritative,
no physical-state automations):

- Log-domain debounce: censor > 90 ft, q35 warm-up/re-warm-up seed,
  ratio gate x2.2 with level-agreeing 3-sample step confirm, q35
  signal sample + EMA 0.50, log-rate cap, confidence decay 25 s / absent
  60 s. Phase-2 API preserved.
- Spot-mixture Bayes observation model (Beta-smoothed detection
  rates, common-mode offset, outlier mixture) feeding a graph HMM
  over the wizard-selected subset of HA areas + outside_or_unseen:
  belief, credible set, status, confirmed-room events. Single stack,
  no separate smoothing/hysteresis. Empty ticks classify: absent
  evidence only from heartbeat-online proxies, otherwise diffusion
  to unknown.
- Defect fixes: proxy-online heartbeat set gates the absent term;
  `_rediscover` respects `disabled_by: user`, tracked devices only,
  persisted rollback list; calibration fit keeps all-absent signal samples
  and the known-proxy universe; capture keeps all-absent signal samples.
- Wizard backend storage + websocket: locating config
  (selected areas, adjacency edges, proxy room/intersection
  locations with optional x/y/z), house-map export/import with
  dry-run diff, room state, proxy health. Proxy ids in payloads are
  hashed refs, never MACs.
- Sensor/event platforms per tracked device (room, confirmed room,
  confidence, floor, status, nearest proxy/distance, proxies heard,
  last seen, runner-up, calibration status, data age;
  room_transition event + `irk_enrollment_event` bus mirror).
  Hashed unique ids, shadow attributes, no device tracker.
- Admin services: calibration start/stop/delete, refit, map
  import/export, set/get adjacency, get room state, export
  observations (redacted). Services registered in `async_setup`.
- Raw observation log wired per tick with redacted export.
- `docs/sensor-automation-brainstorm.md`: sensors x automations
  mapped to shipped blocks; device triggers deliberately not
  shipped (event entity is the HA-preferred contract).

## 0.5.1 — 2026-12-15

- Calibration session summaries sent to the panel carry a proxy count,
  not proxy addresses.

## 0.5.0 — 2026-12-15

Room classifier shadow mode, complementing Bermuda:

- Ingests Bermuda per-proxy `distance_to_*` entities for IRK-tracked
  devices only (enables them if disabled; untracked devices untouched).
- Per-proxy distance debouncing: sanity cap, outlier/step confirmation,
  rolling median, EMA, walking-speed jump limit, stale-proxy absence.
  The observed 15 -> 67 -> 131 ft noise trace stays in a sane band.
- Bayesian room classifier over debounced log-distance with weighted
  kNN fallback, smoothing, hysteresis, and confidence. Displayed on
  Device Locations beside Bermuda area; Bermuda stays authoritative
  and no automations consume classifier output.
- Calibration capture in the panel: room + spot label, 60 s dwell,
  signal samples stored versioned in HA `.storage`, export/import JSON,
  session delete, refit from raw signal samples.
