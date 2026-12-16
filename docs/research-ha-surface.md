# HA surface research — room triangulation extension

Date: 2026-12-15 (EST). Status: design research only. No HA changes, no
code edits. External sources accessed 2026-12-15; full URLs in §8.

Scope: the Home Assistant-facing surface for the room classifier that
complements Bermuda — sensors, device tracker decision, events,
services (actions), panel tabs/wizards, map view, ingestion mechanics,
storage, HACS release, and test strategy. Classifier algorithm,
debounce, and map file format are covered by sibling research; this
document consumes their outputs (room posterior, debounced per-proxy
distances, map polygons, adjacency graph) and specifies how HA sees
them.

## 0. Snapshot of what exists, and the decisions this document makes

Read read-only on 2026-12-15 evening while phase-2 build was editing
concurrently; line-level facts may drift, structure is what matters.

| Fact (verified in tree) | Consequence for this design |
|---|---|
| `manifest.json` v0.4.0, `integration_type: service`, `iot_class: local_push`, dependencies `frontend`, `panel_custom`, `websocket_api`, no requirements | No entity platforms exist yet. Adding sensors/events is a new platform surface, not an extension of one |
| No `sensor.py` / `event.py` / `binary_sensor.py` / `device_tracker.py`; no `async_setup`, no platform forwarding | §4.3 specifies platform setup from scratch |
| Services `start_ceremony` / `stop_ceremony` registered in `async_setup_entry`, names/descriptions inside `services.yaml`, no `strings.json` service section, no `icons.json` | Current HA guidance is register in `async_setup`, names in `strings.json`, icons in `icons.json` [HA-ACTIONS]. Fix as part of adding services, §2.3 |
| Panel: one self-contained JS web component, `require_admin=True`, `embed_iframe=False`, `trust_external=False`, static path with `cache_headers=False`, shell rendered once, 3 s poll of 4 websocket commands | Keep shell-once/focus rule. Polling 4 commands is the thing to replace with one subscription, §4.5 |
| Panel tabs: Device Locations (landing, calibration form embedded), Enrollments / History, New Enrollment (4-page wizard) | §3 keeps 3 top tabs, adds segmented views and a Calibration tab; calibration form outgrows Device Locations |
| Panel styling uses HA theme variables (`--primary-background-color`, `--card-background-color`, …). No Refined Instrument Dark tokens in tree | Refined Instrument Dark is Pete's design of record from the tablet proxy (Dec 14, 2026), not yet in this panel. §3.1: extract exact tokens from the tablet app/mock-ups; do not invent hex values here |
| `room_tracking.py`: shadow mode, 5 s tick, enables Bermuda per-proxy `distance_to_*` entities for Private BLE devices, debounces, classifies, calibration capture, `.storage` calibration store v1 | Ingestion choice already made in code; §4.1 ratifies it with guardrails and names two defects to fix before entities publish |
| `room_classifier.py`: Bayes/kNN posterior, smoothing alpha 0.35, hysteresis margin 0.15 × 3 signal samples; `distance_debounce.py`: median+EMA+step gate, stale after 60 s | Event firing and sensor write policy build on hysteresis output, not raw posterior, §1.4/§2.1 |
| Calibration stored per `device_key` = Private BLE config entry id, room as a name string; export JSON contains the entry id | Rename/orphan risks, §4.4. Rooms must key on HA `area_id`, not name |
| Enrollment labels join to Private BLE entries by creation order (records store no key/address) | Entity naming can attach the wrong person label after a delete/recreate. §1.3 requires a stored tracked-device registry before entities publish |
| `docs/room-triangulation-design.md`: Bermuda authoritative, classifier shadow, entities were phase 3 with Pete approval; 5 proxies, 3 floors, Bermuda ~10 s cadence, distances noisy (15→131 ft in 20 s) | Publish gate in §0.1. Nothing in this document switches automations off Bermuda |

### 0.1 Decisions (recommendations, for Pete/council confirmation)

| # | Decision | Recommendation |
|---|---|---|
| D1 | Publish entities/events | Yes, but behind a per-device opt-in and a walk-test gate. Shadow display first; entities appear only when Pete enables "Publish room entities" for that device. Bermuda stays authoritative until walk-test accuracy is reported per room |
| D2 | Device tracker | Do not create one. Room is a sensor; home/away stays with Private BLE + Bermuda trackers. §1.5 |
| D3 | Canonical transition signal | One `event` entity per tracked device (`entered` / `exited` / `transition`, mutually exclusive) plus a bus mirror `irk_enrollment_event` for template-heavy automations. Document "trigger on one, not both" |
| D4 | Device association | One new device per tracked device, owned by this integration (`Room classifier` model), not merged into the Private BLE or Bermuda device. §1.3 |
| D5 | Room identity | HA `area_id` is the key everywhere (calibration, map, adjacency, event payload). Sensor state is the area name, matching Bermuda's area sensor contract |
| D6 | Ingestion | Keep entity-state tracking of Bermuda `distance_to_*` for tracked devices only, with the guardrails in §4.1. `dump_devices` and coordinator internals rejected for the loop; Bluetooth RSSI callback deferred |
| D7 | Adjacency default | All pairs `unknown` until Pete confirms. Map shared-wall geometry may *suggest* edges in the wizard; a suggestion is never stored as fact without confirmation |
| D8 | Map dot honesty | With only a room posterior, the dot sits at the room polygon centroid with an uncertainty radius. No fake precise position. §3.4 |

Publish gate (all required before D1 entities are enabled for a device):
calibration ≥ 8 signal samples/room for every room the device is expected in,
labeled walk test with per-room accuracy reported, proxy-health view
showing all expected proxies heard in the last hour, and Pete's
explicit enable. Until then the classifier is panel-only shadow, as
today.

## 1. Sensor surface

### 1.1 Per tracked device

One set per IRK-enrolled device that Pete has opted in (D1). "Enabled"
is the entity-registry default on first registration; users can disable
any of them and the integration must respect that (§4.2).

| Entity (translation key) | State | Device / state class | Category | Enabled by default | Write policy |
|---|---|---|---|---|---|
| `sensor.<device>_room` (`room`) | HA area name, exactly as in area registry; `unknown` when no defensible room (§1.4) | none / none. Not `enum` (§1.2) | none | yes | On published-room change or availability change only |
| `sensor.<device>_room_confidence` (`room_confidence`) | Integer 0–100, unit `%` | none / none (§1.2) | none | yes | Quantized: change ≥ 2 points, room change, or 60 s heartbeat while fresh |
| `sensor.<device>_floor` (`floor`) | Floor name from area's `floor_id` [HA-AREA]; `unknown` if room unknown or area has no floor | none / none | none | yes | On change only |
| `sensor.<device>_nearest_proxy` (`nearest_proxy`) | Proxy display name (never MAC) | none / none | diagnostic | yes | On change only |
| `sensor.<device>_nearest_proxy_distance` (`nearest_proxy_distance`) | Debounced distance, native unit ft (`UnitOfLength.FEET`), HA converts for display | `distance` / none | diagnostic | yes | Quantized: ≥ 0.5 ft or ≥ 5 % change |
| `sensor.<device>_proxies_heard` (`proxies_heard`) | Count of proxies with fresh debounced distance | none / none | diagnostic | yes | On count or set change |
| `sensor.<device>_last_seen` (`last_seen`) | Timestamp of newest accepted Bermuda sample for this device | `timestamp` / none | diagnostic | yes | When newest sample advances ≥ 10 s |
| `sensor.<device>_data_age` (`data_age`) | Seconds since `last_seen`, unit `s` | `duration` / none | diagnostic | **no** | 5 s tick, quantized to 5 s. Disabled by default because it writes forever; panel computes age from `last_seen` instead |
| `sensor.<device>_runner_up_room` (`runner_up_room`) | Second-ranked room name | none / none | diagnostic | **no** | On change only |
| `sensor.<device>_calibration_status` (`calibration_status`) | `not_calibrated` / `collecting` / `ready` / `stale` | `enum` with those fixed options / none | diagnostic | **no** | On change only |
| `event.<device>_room_transition` (`room_transition`) | Timestamp of last transition (§2.1) | none (no fitting `EventDeviceClass`) | none | yes | On published transition only |

Optional, later, off by default:

| Entity | State | Notes |
|---|---|---|
| `binary_sensor.<room>_tracked_occupancy` per mapped room | `on` if ≥ 1 opted-in device publishes that room at confidence ≥ threshold (default 55 %) | `device_class: occupancy`, on the hub device (§1.3), disabled by default. Name must say "tracked-device" — a phone on the couch is not a person, and untracked people are invisible. Attributes: device labels currently counted, unrecorded |
| `sensor.<device>_calibration_windows` | Total signal samples | Diagnostic, disabled. Panel already shows per-room counts; entity only if automations need a recalibration reminder trigger |

Not created: per-proxy distance sensors of our own (Bermuda already has
`distance_to_*`; duplicating them doubles recorder load for the same
numbers — panel shows debounced values), RSSI sensors (no RSSI source
in the chosen ingestion), latitude/longitude (no coordinates; inventing
them from a room centroid would poison zone logic).

### 1.2 Device class, state class, enum — why these choices

- Sensor state class opts a sensor into long-term statistics compiled
  every 5 minutes; `measurement` keeps min/max/mean [HA-SENSOR].
  Confidence and distance get **no state class**: hourly mean
  confidence is not a meaningful statistic, and recorder state history
  (default 10 days) already covers debugging and graphs. If Pete later
  wants long-term confidence trends, adding `measurement` is a
  one-line, backwards-compatible change.
- Confidence gets no device class. `humidity`/`battery` would be lies
  that leak into dashboards, voice, and area sensor pickers. Plain
  `%` sensor, `suggested_display_precision: 0`.
- Room is **not** `SensorDeviceClass.ENUM`. Enum requires a fixed
  `options` list [HA-SENSOR]; rooms are user data — areas get added,
  renamed, and deleted. A stale options list either rejects a valid
  room or needs registry churn on every area edit. Plain text sensor
  with state = area name matches Bermuda's area sensor, so existing
  automation patterns (`trigger: state, to: "Kitchen"`) transfer
  unchanged. The stable key rides in attributes (§1.6).
- `duration` device class documentation warns the value "should only
  change when the device reports a new value, not because time passes"
  [HA-SENSOR] — another reason `data_age` is disabled by default and
  `last_seen` (timestamp) is the primary freshness entity. Automations
  that need staleness use a template/numeric trigger on `last_seen`
  age or enable `data_age` knowingly.
- Sensors can never have the `config` entity category; `diagnostic`
  is the category for signal-strength-like entities [HA-SENSOR].
  Room/confidence/floor are primary (no category) so they appear on
  default dashboards and in voice; everything else is diagnostic.
- Noisy or rarely used entities are disabled by default; the setting
  only applies at first registration [HA-DISABLED]. Hence
  `data_age`, `runner_up_room`, `calibration_status` start disabled.

### 1.3 Naming, unique IDs, device association

- `has_entity_name = True` on every entity, names via `translation_key`
  in `strings.json` (`entity.sensor.room.name = "Room"`, etc.), never
  hardcoded English in Python [HA-NAMING]. Friendly name becomes
  "<device> Room"; entity ID is generated by HA from device + entity
  name at first registration and may gain an area prefix — docs and
  blueprints must never promise a literal entity ID; use selectors.
- Unique ID: `irk_room_<hash>_<key>` where `<hash>` is the first 16 hex
  chars of SHA-256 of the Private BLE entry id. Stable across restarts
  and renames, unique within domain+platform [HA-REGISTRY], and does
  not embed the entry id, a MAC, or key material anywhere it could be
  copied from diagnostics. If the Private BLE entry is deleted and
  recreated, the hash changes and entities are new — correct, because
  calibration is orphaned at the same moment (§4.4 handles remapping).
- Device: one device per tracked device, `DeviceInfo` identifiers
  `{(DOMAIN, "room:<hash>")}`, name "<Person> <Device>" from the
  tracked-device registry below, manufacturer "IRK Enrollment", model
  "Room classifier", `entry_type: service`,
  `configuration_url: homeassistant://irk-enrollment`. Plus one hub
  device "IRK Enrollment" for integration-level entities (room
  occupancy binary sensors, proxy count) if/when they exist.
- Why not attach to the existing Private BLE/Bermuda device: device
  registry identifiers are unique *within a config entry*, and the
  registry matches an existing device of the *same* config entry
  [HA-DEVICE]. Our entities belong to the `irk_enrollment` entry;
  reusing Bermuda/Private BLE identifiers would at best create a
  parallel device anyway and at worst fight another integration's
  device ownership, name, and area. The current code already joins
  three device records by shared identifiers server-side
  (`_private_ble_devices`); that join stays server-side. A separate,
  clearly named classifier device is honest about provenance:
  Bermuda area and classifier room are different estimates and their
  entities should not pretend to be one device's readings. Verify the
  merge behavior in the HA test harness (§5.2) before revisiting.
- Tracked-device registry (new storage, §4.4): map
  `private_ble_entry_id → {person_label, device_label, room_enabled,
  first_seen, label_source}` written at enrollment completion or first
  discovery, editable in the panel. This replaces creation-order label
  joining for anything user-visible. If the user renames our device in
  HA (`name_by_user`), HA's name wins for friendly names; the registry
  label remains the panel label. Never overwrite `name_by_user`.
- `suggested_area` is never set on the classifier device: the device
  moves; suggesting the current room as its area would fight the user
  and pollute area device lists.

### 1.4 Published-state rules: unknown vs unavailable, restore

| Situation | Room state | Confidence | Event |
|---|---|---|---|
| Fresh data (≤ 60 s), calibrated, confidence ≥ 50 % | Room name | Posterior % | On change, §2.1 |
| Fresh data, confidence < 50 % | Previous room held for up to 60 s grace, then `unknown` | Actual posterior | `exited` with `reason: low_confidence` when grace expires |
| No fresh sample 60–180 s | Previous room held, `data_age` growing | Last posterior, decaying display in panel only | none yet |
| No fresh sample > 180 s, or tracker `not_home` with no proxies heard | `unknown` | 0 | `exited` with `reason: stale` or `away` |
| Not calibrated / calibration deleted | `unknown` | 0 | `exited` with `reason: uncalibrated` if a room was published |
| Bermuda absent or ingestion broken (no distance entities at all) | `unknown`, entities still `available` | 0 | none; panel/proxy-health shows source problem |
| Integration unloaded / entry disabled | `unavailable` (HA standard) | `unavailable` | none |

Rules that matter:

- `unknown` = we cannot defensibly name a room. `unavailable` = the
  entity platform is not running. Never collapse stale/away into a
  confident room, and never publish `not_home` as a room state — that
  breaks the area-name contract; away is `unknown` plus the `exited`
  event reason. (Same distinction the HA change-validation skill
  requires for presence: unknown/unavailable/off/away stay distinct.)
- Thresholds (50 % publish, 60 s fresh, 180 s stale) are options with
  these defaults, not constants. Hysteresis in the classifier
  (margin + dwell) runs before these rules; published state changes
  at most once per dwell period.
- Restore: room/confidence/floor use `RestoreSensor`
  (`async_get_last_sensor_data`, native value + unit [HA-SENSOR]).
  Restored values are a placeholder only: if restored `last_seen` is
  older than 120 s at startup, publish `unknown` immediately and do
  not seed the classifier's current room. If fresh (< 60 s), seed
  hysteresis incumbent so a restart mid-dwell does not flap. A restore
  never fires a transition event. The event entity restores its last
  event by itself [HA-EVENT]; automations trigger on state *change*,
  so a restored timestamp is inert — document that.
- Availability is not tied to a coordinator poll failure. There is no
  poll; entities stay available with `unknown` state when data stops.
  `CoordinatorEntity`-style unavailable-on-failure would make every
  automation distinguish two kinds of "no room" for no benefit (§4.3).

### 1.5 Device tracker: options and pitfalls

| Option | Mechanics | Verdict |
|---|---|---|
| No tracker (recommended) | Room/floor/confidence sensors + transition event. Home/away remains Private BLE tracker + Bermuda tracker | No new presence semantics to fight |
| `BaseScannerEntity`, `source_type: BLUETOOTH_LE`, `is_connected` = heard recently | State `home`/`not_home`/`unknown` [HA-TRACKER] | Duplicates two existing trackers for the same phone. If attached to a `person`, stationary trackers win by most-recent update [HA-PERSON] — a 5 s classifier tick would out-shout Bermuda and the Companion app, and a stale classifier would hold a person "home" or drop them. This is fighting Private BLE/Bermuda, explicitly out of scope |
| `TrackerEntity` with `in_zones=[zone.home]` | Zone-based state; `location_name` is deprecated, removed 2027.7 [HA-TRACKER] | Rooms are areas, not zones. Encoding "Kitchen" as a zone name corrupts zone automations and map behavior |
| `ScannerEntity` keyed on MAC | Unique ID is the MAC [HA-TRACKER] | The whole point of IRK enrollment is the MAC rotates. Wrong identity model, and it would leak a rotating address into the registry |

If Pete later demands a tracker for a person-entity experiment: create
it disabled by default, name it "<device> Room presence (classifier)",
`is_connected=None` (→ `unknown`) when stale rather than `False`, and
document in the panel that attaching it to a person changes presence
priority. Default remains: no tracker.

### 1.6 Attributes and recorder load

Attributes are for stable context, not a second data channel. Every
state write with changed attributes is recorded; frequently changing
values belong in their own sensor [HA-SENSOR, HA-ATTRS]. Attributes
larger than 16 KiB total are dropped with a log warning [HA-ATTRS] —
posteriors dicts and per-proxy lists never go in attributes unrecorded.

| Entity | Attributes (recorded) | Attributes (unrecorded, `_unrecorded_attributes`) |
|---|---|---|
| room | `area_id`, `floor_id`, `model` (`bayes`/`knn`), `source: classifier` | `runner_up_room`, `bermuda_area`, `agrees_with_bermuda`, `calibration_windows`, `last_transition_at` — snapshot at write time; label in docs as "as of last room change" |
| room_confidence | — | `runner_up_room`, `runner_up_confidence` |
| floor | `floor_id`, `floor_level` | — |
| nearest_proxy | — | `proxy_area`, `debounced_distance_ft` |
| proxies_heard | — | `proxies` (display names, sorted) |
| last_seen | — | `proxies_heard`, `data_age_seconds` at write |
| event | `event_type` + payload (§2.1) | — (payload is the point; transitions are rare) |

Recorder arithmetic, per opted-in device. Bermuda cadence ~10 s,
classifier tick 5 s (current `ROOM_TICK_SECONDS`).

| Write policy | Writes/day/device | Rows/day (states + attributes) |
|---|---|---|
| Naive: 8 entities every 5 s tick | 8 × 17,280 = 138,240 | ~138k — unacceptable |
| This design, device home and moving normally: confidence ~1/min, distance ~1/min, last_seen ~1/10 s while heard capped by ≥10 s advance, rest on change | ≈ 1,440 + 1,440 + 8,640 + ~100 | ~12k, dominated by `last_seen` |
| This design with `last_seen` advance threshold raised to 30 s | ≈ 1,440 + 1,440 + 2,880 + ~100 | ~6k |
| Device away all day | heartbeat suppressed when stale; room/confidence write once to `unknown`/0 | < 50 |

Recommendations: `last_seen` threshold 30 s (freshness decisions use
internal timestamps, not the entity), confidence/distance quantization
as in §1.1, no state class anywhere (§1.2), dynamic attributes
unrecorded. For comparison, enabling Bermuda `distance_to_*` for one
device already records ~5 entities × ~8,640 = ~43k rows/day at 10 s
cadence — the classifier surface should stay well under the ingestion
surface it depends on, and the panel's proxy-health view should show
both numbers so Pete sees the cost of opting a device in.

## 2. Events and services

### 2.1 Transition events: event entity primary, bus mirror secondary

HA guidance: the preferred way to offer device events is an event
entity — discoverable, usable in automations like any entity; bus
events are hard to discover and device triggers are no longer accepted
for new integrations [HA-EVENTS]. Room transitions are exactly the
momentary, no-lasting-state signal event entities exist for [HA-EVENT],
with the room sensor carrying the lasting state.

One event entity per opted-in device, three event types, mutually
exclusive firing rules so one physical move produces exactly one event:

| `event_type` | Fires when | `from_room` | `to_room` |
|---|---|---|---|
| `transition` | Published room A → published room B | A | B |
| `entered` | `unknown` → published room B (arrival, wake, calibration completed) | `null` | B |
| `exited` | Published room A → `unknown` (away, stale, low confidence, uncalibrated) | A | `null` |

Payload (event entity attributes; identical dict on the bus mirror,
plus `event_kind`):

| Field | Type | Notes |
|---|---|---|
| `event_kind` | `entered`/`exited`/`transition` | Bus mirror only; event entity uses `event_type` |
| `transition_id` | UUID string | Dedupe key if a user triggers on both entity and bus |
| `device_id` | HA device registry id of the classifier device | Standard for bus events [HA-EVENTS] |
| `entity_id` | Room sensor entity id | Lets one automation serve all devices |
| `person_label`, `device_label` | strings | From tracked-device registry. Recorded in history — same exposure as friendly names; never MAC/IRK/entry id |
| `from_room`, `to_room` | area name or `null` | Display + template matching |
| `from_area_id`, `to_area_id` | area id or `null` | Stable key; templates should match this when possible |
| `from_floor`, `to_floor` | floor name or `null` | |
| `confidence` | 0–100 int | Posterior of `to_room` (or last room for `exited`) |
| `runner_up_room`, `runner_up_confidence` | string/null, int | Boundary context |
| `model` | `bayes`/`knn` | |
| `reason` | `classifier`/`away`/`stale`/`low_confidence`/`uncalibrated`/`refit`/`proxy_loss` | Why the published state changed |
| `adjacent` | `true`/`false`/`null` | `null` = adjacency unknown (D7), never guessed |
| `dwell_seconds` | int or `null` | Time in `from_room` before this change |
| `proxies_heard` | int | At decision time |
| `nearest_proxy` | display name or `null` | Never MAC |
| `data_age_seconds` | int | Age of newest sample at decision time |
| `bermuda_area` | string or `null` | Bermuda's estimate at the same moment, for disagreement logging |
| `agrees_with_bermuda` | bool or `null` | |
| `occurred_at` | ISO 8601 UTC | Decision time; event entity state is its own timestamp |

Firing rules:

- Fire only on *published* state change (§1.4), i.e. after classifier
  hysteresis. Raw posterior crossings never fire.
- Minimum published dwell 20 s between events for one device; a
  faster A→B→A sequence publishes the net state and one event with
  `reason: classifier`, rather than three events automations must
  debounce themselves. (Classifier dwell is already ~15 s at 3 × 5 s
  signal samples; this is a floor, not the primary debounce.)
- Refit/recalibration that changes the current room fires `transition`
  with `reason: refit` — automations that only care about physical
  moves can condition on `reason == 'classifier'`.
- Bus mirror: `hass.bus.async_fire("irk_enrollment_event", payload)`
  from the manager, not from entity code [HA-EVENTS]. Recorder records
  bus events by default; payload is small and transitions are rare, so
  history cost is negligible — but it is another copy of person/device
  labels in the database, same as entity history. Document both
  trigger routes and the `transition_id` dedupe.
- No event for confidence-only changes, proxy heard/lost, or capture
  progress. Those are sensor/panel data. Event spam is how users learn
  to ignore an integration.

### 2.2 Services (actions)

Existing: `start_ceremony`, `stop_ceremony` (keep names; they are
already in README and possibly automations). New services below.
"Admin" = register with `async_register_admin_service` [HA-ACTIONS];
configuration-changing and floorplan-exporting actions are admin-only.
Read-only response actions that expose labels/rooms are also admin —
room history of named people is sensitive even inside one HA instance.

| Service | Admin | Target / fields | Response | Notes |
|---|---|---|---|---|
| `irk_enrollment.start_calibration` | yes | `device_id` (selector filtered to this integration), `room` (area selector), `spot` (text), `duration_seconds` (number, 10–180, default 60) | optional: `{session_id, ends_at}` | Same validation as websocket path; one capture at a time per device, error if busy |
| `irk_enrollment.stop_calibration` | yes | `device_id` optional | none | Stops and *discards* partial capture; finishing early with ≥ 3 signal samples is a separate explicit `finish` flag, never implicit |
| `irk_enrollment.delete_calibration_session` | yes | `session_id` (text) | none | Panel is the primary UI; service exists for scripts/cleanup |
| `irk_enrollment.refit_classifier` | yes | `device_id` optional (all devices if omitted — but required-target guidance says don't fall back silently [HA-ACTIONS]; make omission an explicit `all_devices: true` boolean) | optional: per-device `{rooms, signal samples, model}` | No physical effect; safe to call from automations after a proxy move is confirmed |
| `irk_enrollment.import_map` | yes | `map_json` (multiline text), `dry_run` (bool, default true) | optional: validation summary `{floors, rooms, proxies, errors[]}` | HA services have no file upload; panel file-drop is primary, service is for scripts. Dry-run default prevents a paste error replacing a good map |
| `irk_enrollment.export_map` | yes | — | only: `{map_json}` | Floorplan is sensitive; admin + response-only [HA-ACTIONS] |
| `irk_enrollment.set_adjacency` | yes | `area_a`, `area_b` (area selectors), `adjacent` (bool), `edge_type` (`door`/`open`/`stairs`/`unknown`, optional) | none | Symmetric write; setting one pair never rewrites the graph |
| `irk_enrollment.get_adjacency` | yes | — | only: `{edges: [{area_a, area_b, adjacent, edge_type, confirmed}]}` | |
| `irk_enrollment.import_calibration` | yes | `calibration_json` (multiline text), `dry_run` (bool, default true) | optional: `{sessions, devices_matched, devices_unmatched}` | Import remaps devices by label/hash, never by raw entry id (§4.4) |
| `irk_enrollment.export_calibration` | yes | — | only: `{calibration_json}` | Redacted export format (§4.4) |
| `irk_enrollment.get_room_state` | yes | `device_id` optional | only: snapshot dict per device (room, confidence, runner-up, proxies, data age, bermuda area) | For templates that need more than entity state; not a substitute for sensors [HA-ACTIONS] |

Registration mechanics (fixing current pattern):

- Register in `async_setup` via `services.py: async_setup_services`,
  with `CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)`,
  so actions exist and validate even with no entry loaded [HA-ACTIONS].
  Current registration inside `async_setup_entry` plus removal on
  unload breaks automation editing when the entry is disabled.
- `services.yaml` carries only `target`/`fields`/selectors; every
  action and field name/description moves to `strings.json` under
  `services`, icons to `icons.json` [HA-ACTIONS]. The current
  `services.yaml` name/description style is legacy.
- Target the level the action needs [HA-ACTIONS]: device actions take
  `device_id`, not a room-sensor entity id as a stand-in. Resolve with
  `service.async_get_device_and_config_entry` so a foreign device id
  raises a translated `ServiceValidationError`, not a traceback.
- Errors are exceptions (`ServiceValidationError` for user error,
  `HomeAssistantError` otherwise), never error codes in responses
  [HA-ACTIONS]. Response data is a JSON-serializable dict; datetimes
  as ISO strings.
- Schema library: current code uses voluptuous. Current HA docs use
  probatio in examples [HA-ACTIONS]. Whichever the pinned minimum HA
  version supports is the one to use — check against `hacs.json`
  minimum before switching; do not mix.

### 2.3 Automation and blueprint examples (no physical state changes)

All examples only notify, log, or write helpers. None turn anything
on/off, lock, or set climate. That is deliberate for the publish gate
period: prove the signal before it drives the house.

Room entered, sustained, confident → persistent notification:

```yaml
alias: "Room: Pete phone in Kitchen (notify only)"
triggers:
  - trigger: state
    entity_id: sensor.pete_phone_room   # example id; pick yours in UI
    to: "Kitchen"
    for: "00:00:30"
conditions:
  - condition: numeric_state
    entity_id: sensor.pete_phone_room_confidence
    above: 60
actions:
  - action: persistent_notification.create
    data:
      title: "Room estimate"
      message: >-
        Pete phone: Kitchen at
        {{ states('sensor.pete_phone_room_confidence') }}% confidence.
```

Transition event with payload → logbook (disagreement audit):

```yaml
alias: "Room: log classifier/Bermuda disagreements"
triggers:
  - trigger: event
    entity_id: event.pete_phone_room_transition
    event_type: transition
conditions:
  - condition: template
    value_template: >-
      {{ trigger.event.data.agrees_with_bermuda == false }}
actions:
  - action: logbook.log
    data:
      name: "Room classifier"
      message: >-
        {{ trigger.event.data.from_room }} →
        {{ trigger.event.data.to_room }}
        ({{ trigger.event.data.confidence }}%);
        Bermuda said {{ trigger.event.data.bermuda_area }}.
```

Stale data → notification (uses `last_seen`, no `data_age` entity
needed):

```yaml
alias: "Room: Pete phone data stale"
triggers:
  - trigger: template
    value_template: >-
      {{ (now() - states.sensor.pete_phone_last_seen.last_changed)
         .total_seconds() > 900 }}
actions:
  - action: persistent_notification.create
    data:
      title: "Room estimate stale"
      message: "No fresh Bermuda distance for Pete phone in 15 minutes."
```

Blueprints ship in the repo under
`blueprints/automation/irk_enrollment/` (HACS integrations do not
auto-install blueprints; README links the import URL / copy path).
Blueprint schema: metadata + inputs with selectors, referenced with
`!input` [HA-BLUEPRINT].

| Blueprint | Inputs (selectors) | Action |
|---|---|---|
| `room_entered_notify.yaml` | room sensor (entity, domain sensor), room name (text), min confidence (number 0–100), sustain (duration), notify action (action selector) | Runs the chosen notify/log action only |
| `room_transition_log.yaml` | transition event entity (entity, domain event), only disagreements (boolean) | `logbook.log` with payload fields |
| `room_stale_notify.yaml` | last_seen sensor (entity, domain sensor, device_class timestamp), stale minutes (number), notify action | Runs chosen notify action |
| `room_occupancy_mirror.yaml` | room sensor(s) (entity, multiple), room name (text), helper (entity, domain input_boolean) | Mirrors tracked occupancy into a helper for dashboard use; helper writes are not physical state |

Blueprint input selectors cannot filter by translation key, so entity
inputs filter by domain (and device class where one exists) and the
blueprint description names the exact entity to pick ("the Room sensor
on the Room classifier device"). That limitation is another reason
entity naming (§1.3) must be unambiguous.

## 3. Panel UI and wizards

### 3.1 Style and interaction rules

- Refined Instrument Dark is the design of record (Pete, Dec 14,
  2026, tablet proxy). This panel does not implement it yet. Build
  step: extract the exact token set (backgrounds, surfaces, borders,
  accent, text tiers, radius, type scale) from the tablet app /
  mock-ups into CSS custom properties scoped to the panel host, with
  HA theme variables as fallback for light themes. Do not invent a
  palette in this document or in code review; a screenshot comparison
  against the tablet design is the acceptance check (§5.3).
- Instrument character, from the tablet design direction: stat tiles
  with large numbers for the few values that matter (room, confidence,
  proxies heard, data age), dense tables for the rest, counters as
  design elements, no paragraph of metrics at the top.
- Declarative labels only ("Room", "Confidence", "Proxies heard").
  Explanation lives behind help affordances: `?` icon buttons with
  `aria-describedby` tooltips and `<details>` expanders. The current
  panel's standing hint paragraphs (calibration instructions,
  verification help) move behind help controls; the one exception is
  consent scope text in the enrollment wizard, which is a legal/
  consent surface and stays visible.
- Warning styling (amber/red) only for real abnormal conditions:
  proxy offline beyond threshold, capture failed, map invalid,
  ingestion broken. Low confidence, classifier/Bermuda disagreement,
  and "not calibrated" are data, shown neutrally with numbers.
- Controls exist only while relevant: Cancel capture only during a
  capture, Delete session only on session rows, map-edit controls
  only in edit mode. Counts on the primary view match active items.
- Existing hard rules stay: shell rendered once, polls/subscription
  updates touch only data nodes, form inputs are never replaced
  (focus loss opens HA quick search), selected tab survives updates,
  keyboard tab navigation (arrows/Home/End) as already implemented.
- Every visual encodes data: confidence bars are posterior values,
  map tint is posterior per room, proxy table reject % is computed.
  No decorative gauges.

### 3.2 Tab structure

Keep three top tabs; add one. Six top tabs would bury the landing
view; segmented controls inside tabs carry the rest.

| Tab | Contents | Default view |
|---|---|---|
| Device Locations | Segmented: **Devices** \| **Map** \| **Proxies**. Devices = classifier-vs-Bermuda table (§3.3). Map = 2D floor view (§3.4). Proxies = health/debounce diagnostics (§3.7) | Devices |
| Calibration | Segmented: **Capture** (wizard §3.5) \| **Map & adjacency** (import/edit §3.6) \| **Sessions** (list, export/import, delete) | Capture |
| Enrollments / History | Existing consent records table, unchanged | — |
| New Enrollment | Existing 4-page ceremony wizard, plus a post-verify "Calibrate this device" step (§3.8) | — |

First-run setup (§3.8) is a checklist card at the top of Device
Locations until dismissed/complete, not a fifth tab. Deep links via
panel `route` property (`/irk-enrollment/map`,
`/irk-enrollment/calibration`) so notifications and docs can link to a
view; route parsing must not break the shell-once rule.

### 3.3 Device Locations: classifier vs Bermuda

One row per tracked device, grouped by classifier room (Bermuda area
grouping today becomes a column, since the classifier is the subject;
devices with no classifier room group under "No room estimate", never
"Awaiting Bermuda" once Bermuda data exists but calibration does not).

| Column | Content |
|---|---|
| Device | Person / device labels; opt-in state chip ("Shadow" / "Published") |
| Classifier room | Room name + confidence bar + %; runner-up shown when margin < 20 points ("next: Dining 31 %") |
| Bermuda area | Area name; neutral "Differs" chip when it disagrees |
| Floor | Classifier floor |
| Nearest proxy | Name + debounced distance (ft, 1 decimal) |
| Proxies heard | `n / total known`, stale proxies excluded |
| Data age | Seconds since newest sample, ticking in panel from timestamp |
| Updated | Last published change time |

Row expansion (tap/Enter): posterior top-3 bar chart, per-proxy table
(raw last Bermuda distance vs debounced, accepted/rejected counts),
calibration signal samples per room as mini bars against the 8-signal sample Bayes
threshold, last 5 transitions (from stored transition log, §4.4), and
actions: Calibrate, Publish/Unpublish entities, Proxy moved (§3.8).
Disagreement rows are the interesting rows; a filter toggle "Only
disagreements" serves the shadow-mode comparison job directly.

### 3.4 Map view (2D SVG)

- Source: imported map file polygons per floor (§3.6), keyed by
  `area_id`. Floor selector segmented control; floors from HA floor
  registry, map floors matched to them at import.
- Rendering: inline SVG in the shadow DOM, `viewBox` from map bounds,
  `preserveAspectRatio="xMidYMid meet"`, no external assets, no
  canvas. Polygons are validated and point-capped at import (§4.4);
  labels are escaped text, never injected HTML.
- Room fill: neutral surface; when a device is selected, fill opacity
  encodes that device's posterior per room (heat view). Selected
  device defaults to the first opted-in device; device picker above
  the map.
- Device dot: at the published room's polygon centroid (D8).
  Uncertainty radius: scaled from confidence and runner-up margin —
  e.g. radius fraction of room bounding diagonal = `1 − confidence`,
  clamped 0.15–0.9 — drawn as a translucent circle with a dashed
  edge, labeled in the legend "uncertainty (confidence)". If a future
  position estimate exists, dot moves to the estimate and the circle
  becomes its error radius; the legend text changes accordingly. The
  dot never implies surveyed precision it does not have.
- Proxy markers: small squares at imported proxy positions with name
  tooltip; offline proxies hollow. Proxies without imported positions
  list under the map ("No map position: Basement adapter") rather
  than being placed by guess.
- Adjacency overlay toggle: lines between room centroids for confirmed
  edges; unknown pairs draw nothing. Placeholder/unconfirmed edges
  never render as fact (D7).
- Calibration spots toggle: spot markers from sessions (room + spot
  label) when the map carries spot coordinates; otherwise spots list
  in the Sessions view only.
- Accessibility: each room polygon is focusable with
  `role="button"`-equivalent labeling ("Kitchen, 82 % for Pete
  phone"), Enter selects the room and shows its detail card; a table
  fallback under the map carries the same numbers. Color is never the
  only encoding — confidence % is text on the selected room.
- Numeric verification (§5.3): centroid and radius are checked against
  polygon coordinates in tests, not eyeballed. A misplaced dot is a
  failed build, same rule as chart threshold lines.

### 3.5 Calibration wizard

Replaces the single capture form currently embedded in Device
Locations. Existing capture mechanics (device/room/spot/duration,
5 s signal samples, export/import, session delete) carry over.

| Step | Content | Gate to advance |
|---|---|---|
| 1 Device | Pick tracked device; shows current signal samples/room bars, model in use, publish state | Device heard in last 5 min, or explicit "continue anyway" |
| 2 Plan | Room checklist from HA areas (map rooms first if imported): per room, 3 spots (center, far corner, occupied spot) with signal sample counts and target 18/room; rooms can be excluded with reason | ≥ 1 room selected |
| 3 Capture | Current room/spot, dwell countdown (60 s default), signal samples collected, proxies heard live with debounced distances, "Stay at the spot" state, Cancel. Auto-advances to next spot; transit time between spots is a separate "Move to <spot>" state with its own Start button so walking data is never labeled | Capture completes or is cancelled per spot |
| 4 Review | Sessions added, signal samples accepted/rejected (empty-distance signal samples dropped, as today), per-room totals vs 8-signal sample threshold, self-test: classify current observation and show posterior | — |
| 5 Done | Refit result, model now in use, link to Device Locations, publish-gate checklist state for this device | — |

Spot-check mode (after proxy move, §3.8) is the same wizard with plan
preset to 3 spots (couch, counter, desk or Pete's chosen regression
spots) and review comparing pre/post posteriors at those spots.

### 3.6 Map import/edit and adjacency editor

Map import wizard (Calibration → Map & adjacency → Import map):

| Step | Content |
|---|---|
| 1 Source | File drop / paste JSON. Schema version detected; unsupported version is a hard error with the supported range, no partial import |
| 2 Validate | Table of findings: floors, rooms, polygon validity (closed, ≥ 3 points, no self-intersection check beyond bounding sanity in v1), proxy entries, adjacency entries, size/point caps. Errors block; warnings (room without polygon, proxy without position) do not |
| 3 Match rooms | Each map room matched to an HA area: exact name auto-matched, others manual dropdown, unmatched rooms can be kept as map-only (rendered, never classified into) or dropped. The wizard never creates HA areas — area creation is Pete's, in HA settings |
| 4 Proxies | Each map proxy matched to a known Bermuda scanner by name; click-on-map placement for proxies missing coordinates; floor assignment. Proxy identity stored by scanner source hash server-side, name in panel |
| 5 Adjacency | Suggested edges from shared polygon walls listed as suggestions with Confirm/Reject per edge; confirmed graph shown as neighbor chips per room. Nothing is stored as confirmed without a click (D7) |
| 6 Save | Diff summary vs current map (rooms added/removed, polygons changed, edges confirmed), previous map retained in storage history for one-click revert |

Edit mode v1: room↔area remapping, proxy placement by click,
adjacency chip editor (per room: neighbor list, add/remove, edge type
door/open/stairs, symmetric by construction), map JSON download.
Polygon vertex dragging is explicitly later; v1 geometry changes come
from re-import (the Quest/layout tool owns geometry). Adjacency
editor distinguishes three states per pair — confirmed adjacent,
confirmed not adjacent, unknown — and only confirmed-adjacent edges
feed any transition prior.

### 3.7 Proxy health and debounce diagnostics

Device Locations → Proxies. One row per known scanner (from Bermuda
distance entities of tracked devices, plus map proxies):

| Column | Source |
|---|---|
| Proxy | Display name; duplicate names disambiguated with a short hash suffix, never MAC |
| Area / floor | From Bermuda scanner device area if known, else map assignment, else "—" |
| Last heard | Newest sample across tracked devices; age ticking |
| Devices heard | Count in last 5 min |
| Accepted / rejected | `DebounceBank.stats()` summed across devices; reject % |
| State | `Heard` / `Stale` (> 60 s) / `Offline` (> 5 min, warning styling) / `No data` |

Per-device expansion: raw vs debounced distance per proxy, pending
step state, last accepted timestamp. This view is where "tablet
backgrounded" becomes visible as data instead of a wrong room: a
stale proxy is excluded from scoring (§4.1 fix) and shown stale here.
Warning styling only at Offline or reject % > 50 % sustained 10 min.

### 3.8 First-run, add-device, proxy-move flows

First-run checklist (Device Locations card, each row live-checked,
re-runnable, dismissible only when complete or explicitly skipped):

1. Bermuda installed and loaded — check config entries.
2. At least one Private BLE device enrolled — link to New Enrollment.
3. Proxies heard ≥ 2 in last hour — link to Proxies view.
4. Areas/floors defined for rooms to classify — read-only check,
   link to HA area settings; integration never creates areas.
5. Map imported (optional) — link to import wizard.
6. Adjacency confirmed (optional) — link to editor; skipping leaves
   all pairs unknown.
7. Calibration per device — link to calibration wizard with plan.
8. Publish entities per device — explicit toggle, publish gate (§0.1)
   state shown; enabling is the moment entities/events appear.

Add-device: existing ceremony wizard steps 1–4 unchanged; verify page
gains "Calibrate this device" (primary when Bermuda sensors present)
and "Later". If Bermuda has not picked the device up, verify page
shows awaiting state with a re-check, and calibration step 1 gate
(§3.5) explains why capture would record nothing.

Proxy moved: entry points in Proxies view ("Proxy moved" per proxy)
and Device Locations row actions. Flow: select proxy → mark current
calibration epoch stale for rooms that proxy hears (sessions kept,
down-weighted/excluded by epoch, never deleted) → spot-check wizard
(§3.5) → review posterior shift at regression spots → accept refit
(new epoch) or full recalibration plan. Until accepted, panel shows
"Calibration predates proxy move" as neutral data on affected
devices, and `calibration_status` reads `stale`.

## 4. Integration mechanics

### 4.1 Bermuda data ingestion: options and recommendation

| Option | What it gives | Costs / risks | Verdict |
|---|---|---|---|
| A. Entity state tracking of Bermuda `distance_to_*` (current phase-2 code) | Public entity interface, push via `async_track_state_change_event`, Bermuda's own filtering and scanner offsets already applied, scoped to tracked devices by enabling only their entities | Distance is a lossy transform of RSSI; no per-proxy RSSI exists. Enabling entities is an entity-registry side effect on another integration's entities. Proxy identity parsed from unique ID (`_<MAC>_range`) — a Bermuda internal format that can change. Recorder records every enabled distance entity | **Keep**, with guardrails below |
| B. `bermuda.dump_devices` service poll | Full internal state incl. per-scanner RSSI/distances | Bermuda README: structure is internal, may change any release without breaking-change flag [BERMUDA]. Observed ~880 KB per full dump (room_tracking docstring); payload contains device addresses. Polling it at 5–10 s is heavy and broad | Diagnostics only, manual, redacted; never the loop |
| C. Bermuda coordinator internals | Direct objects, no entity overhead | Private API, breaks on Bermuda updates, couples to Bermuda's object model; Bermuda is GPL-3.0 and this project is MIT precisely because it interoperates through public interfaces and copies no Bermuda code (README) | Reject |
| D. HA Bluetooth advertisement callback (`bluetooth.async_register_callback`) | Raw RSSI per scanner source, same feed Bermuda consumes [HA-BT] | Rotating addresses must be resolved to enrolled devices. That requires IRK access or a resolved-identity API from Private BLE; extracting IRKs from Private BLE config entries would break this integration's security model (key never stored/shown). Callback runs per scanner per packet, including dropped advertisements [HA-BT] — real load to manage. Scanner source → proxy name/area mapping to rebuild | Defer. Revisit only if Private BLE/Bermuda expose a resolved-identity callback. Abstract ingestion (§4.3) so D can replace A without touching classifier/entities |
| E. Bermuda area/distance/nearest-scanner only | Already enabled, zero side effects | Nearest-proxy is the failure mode being fixed (couch reads Kitchen). No per-proxy vector, no classifier | Display fallback only, as today |

Guardrails for option A (two are defects in current phase-2 code to
fix before publishing entities):

1. **Respect `disabled_by: user`.** Current `_rediscover` enables any
   disabled distance entity. HA distinguishes `user`, `integration`,
   and `device` as disablers [HA-REGISTRY]. Only enable
   `disabled_by == integration` (Bermuda's disabled-by-default), and
   only for devices Pete opted into room tracking. A user-disabled
   entity stays disabled; panel shows "distance entities disabled by
   user" for that device instead of fighting them every minute.
2. **Active-proxy set must mean "proxy online", not "proxy heard this
   device".** Current tick passes `active_proxies=set(distances)`, so
   a missing proxy is always excluded from scoring and the
   classifier's miss term (not-heard as evidence) never fires live.
   Correct set: proxies heard from *any* tracked device or known
   scanner state within the stale signal sample. A proxy online but not
   hearing this device is evidence; a proxy offline for everyone is
   excluded. This is the difference between the design doc's
   algorithm and the current live wiring.
3. Record which entities we enabled (entity ids in storage) and offer
   rollback: panel button + service-less action "Disable distance
   entities we enabled", which disables exactly that list (only those
   still `disabled_by: None` and not user-modified since). Uninstall
   docs mention it. For public HACS users, enabling another
   integration's entities must be opt-in with the recorder cost stated
   (§1.6), default off outside Pete's install.
4. Rediscovery: current code rescans all Private BLE entries, devices,
   and entities every ~60 s (`_private_ble_devices` full registry
   walk). Replace with cached joins invalidated by entity/device
   registry update events, plus a 5-minute safety rescan. Registry
   helpers exist precisely to avoid full scans on a timer
   [HA-EVENTS].
5. Unique-ID parsing (`proxy_id_from_unique_id`) is a Bermuda format
   dependency. Wrap it: if parsing fails for a `distance_to_*` entity,
   log once, skip that proxy, surface "unrecognized Bermuda entity
   format" in proxy health — never guess a proxy identity from the
   entity id slug (names collide and rename).
6. Unit handling stays: Bermuda distance unit follows HA unit system;
   convert m→ft at ingestion as today, internal unit is feet
   everywhere, entity native unit ft with HA conversion (§1.1).

### 4.2 Enabling entities, tracked devices only

- Discovery scope is exactly: Private BLE config entries × Bermuda
  platform entities on their joined devices × `distance_to_*` × not
  `unfiltered`. Untracked Bermuda devices (the other ~90 Bermuda sees)
  are never enabled, subscribed, or stored.
- Opt-in per device (`room_enabled` in tracked-device registry,
  §1.3). Shadow display for a non-opted device uses only already-
  enabled Bermuda entities; enabling distance entities is part of
  opting in, with the recorder cost shown before the toggle.
- Our own entities follow the same rule: created only for opted-in
  devices, dynamic add when opt-in flips or a new enrollment appears,
  removal when opt-in flips off or the Private BLE entry is deleted.
  Entity registry entries for removed entities: let HA handle orphan
  cleanup via platform unload/`async_remove`; do not delete registry
  entries behind the user's back — a user-renamed entity that returns
  on re-opt-in with its name intact is a feature.

### 4.3 Platform setup and update plumbing

- New files: `sensor.py`, `event.py`, `binary_sensor.py` (occupancy,
  later), `entity.py` (base class: `has_entity_name`, device info,
  snapshot subscription), `services.py` (§2.2). `PLATFORMS` forwarded
  with `hass.config_entries.async_forward_entry_setups` after manager
  load; unload with `async_unload_platforms` and existing panel/
  service teardown. Platforms are how an integration provides entity
  types; each platform file has its own `async_setup_entry`
  [HA-CONCEPTS].
- Runtime data: move manager from `hass.data[DOMAIN][entry_id]` to
  typed `entry.runtime_data` [HA-RUNTIME] as part of this work;
  websocket/panel/service handlers read it from there. Single-instance
  config flow stays.
- Update model: `RoomTracker` becomes a snapshot publisher. Each tick
  (and each capture/transition) builds an immutable per-device
  snapshot dataclass (room, confidence, runner-up, floor, nearest
  proxy + distance, proxies heard set, last_seen, model, bermuda
  area, agrees) and notifies listeners. Entities subscribe in
  `async_added_to_hass` via `async_on_remove` [HA-EVENT]; entity
  properties read the snapshot; write policy (§1.1) is diffed in the
  base entity so recorder behavior is one code path, unit-testable
  without HA (§5.1).
- Not `DataUpdateCoordinator`: it is built for polling fetches with
  failure→unavailable semantics [HA-FETCH]. This is local push with
  unknown-state semantics (§1.4). A custom observable is smaller and
  honest. If a future ingestion source polls, revisit.
- Tick only when ≥ 1 opted-in device exists; capture sampling rides
  the same tick. Rediscovery on registry events (§4.1.4).
- Manifest: keep dependencies `frontend`, `panel_custom`,
  `websocket_api`. Do **not** add `bermuda` or `private_ble_device`
  as dependencies — `dependencies` must set up before this loads and
  would block the enrollment panel on installs without Bermuda;
  `after_dependencies` only orders setup and installs requirements
  [HA-MANIFEST], and for custom integrations not present it buys
  nothing. Runtime presence checks (already in code) are the right
  mechanism. Add `bluetooth`/`bluetooth_adapters` only if option D
  (§4.1) is ever taken [HA-BT]. Revisit `integration_type: service`
  vs `hub` when entities ship — a hub gateways multiple devices
  [HA-MANIFEST]; test how each renders in Devices & services before
  changing, since it is user-visible grouping. `iot_class: local_push`
  remains accurate.

### 4.4 Storage: versioning, migration, export redaction

Current stores: records (`irk_enrollment.records` v1), calibration
(`irk_enrollment.calibration` v1, inner `schema: 1`). HA `Store`
versions data, migrates on version change, coalesces writes, and
refuses newer major versions by default [HA-STORAGE]. `.storage`
files are internal; users should not hand-edit them [HA-STORAGE] —
export/import in the panel is the supported path, as today.

New/changed stores:

| Store | Contents | Versioning |
|---|---|---|
| `irk_enrollment.room` (new) | Tracked-device registry (§1.3), map (schema-versioned payload + previous-map history, cap 3), adjacency edges with confirmed flags, enabled-distance-entity list, settings (thresholds, publish opt-ins), transition log (cap 200/device, for panel history) | Store v1, inner `schema: 1`; subclass `Store` with `_async_migrate_func` from day one so v2 has a tested path |
| Calibration (existing) | Sessions/windows as today, plus: `area_id` alongside room name, `epoch` (proxy-layout version), `proxy_layout` fingerprint | Inner schema 2 with migration: v1 room name → area_id by exact area-name match at load, unmatched sessions kept with `area_id: null` and shown in panel for manual remap, never dropped silently |

Rules:

- Validate on load and import like `calibration.validate_store`:
  unknown fields dropped, size/count caps, no value echo in errors.
  Map payload caps: file ≤ 2 MB (same as calibration import),
  polygons ≤ 200 rooms, ≤ 2,000 points/room, coordinates finite.
- Config entry version vs storage version are separate axes. Options
  shape changes bump config flow `VERSION`/`MINOR_VERSION` with
  `async_migrate_entry` [HA-CONFIG]; storage shape changes bump the
  Store version. Do not conflate them.
- Export redaction: calibration export today contains Private BLE
  entry ids as `device_key`. New export format replaces it with
  `{person_label, device_label, device_hash}`; import matches by hash
  first, then label, and reports unmatched devices for manual mapping
  in the wizard (§2.2 dry-run). Map export contains floorplan
  geometry — admin-only service, panel download with a plain-language
  note that the file describes the home layout.
- Delayed save for transition log and settings
  (`Store.async_delay_save`), immediate save for calibration/map/
  adjacency writes. Backup-before-change for map/adjacency/calibration
  imports: previous payload retained in-store, revert in panel.
  This mirrors the HA ops rule: snapshot before change, restore
  instead of layering fixes.
- Diagnostics (`diagnostics.py`, currently records-only): add room
  snapshot summary, calibration counts per room, map schema/room
  count, adjacency confirmed count, proxy health summary, enabled
  entity count — through existing `redact()`, labels included only as
  they already are in records, never entry ids/MACs/hashes beyond
  short suffixes.

### 4.5 Websocket and panel mechanics

Current: 11 admin-only commands, panel polls 4 of them every 3 s.
Target:

| Command | Type | Notes |
|---|---|---|
| `irk_enrollment/subscribe_locations` | subscription | First message full snapshot (locations + calibration summary + proxy health + checklist state), then diffs on tick/transition/capture progress. Store unsubscribe in `connection.subscriptions`; HA calls it on disconnect [HA-WS]. Panel uses `hass.connection.subscribeMessage` [HA-WS] |
| Existing status/enrollments/start/stop | request | Unchanged semantics |
| `irk_enrollment/calibration_*` (existing 6) | request | Unchanged; capture progress arrives via subscription instead of poll |
| `irk_enrollment/map_get`, `map_import`, `map_revert` | request, admin | Import returns validation report; save is a separate confirmed call |
| `irk_enrollment/adjacency_get`, `adjacency_set` | request, admin | |
| `irk_enrollment/device_set_room_enabled`, `device_set_labels` | request, admin | Opt-in toggle + tracked-device registry edits |
| `irk_enrollment/proxy_moved` | request, admin | Starts epoch-stale flow (§3.8) |

- All commands `require_admin`, schema-validated, structured
  `send_error` codes (`not_set_up`, `invalid_request`, `busy`,
  `validation_failed` with findings list). Hiding the sidebar entry
  is not the boundary; the websocket layer is [HA-WS-SECURITY].
- Device addressing: replace `device_index` (order-dependent; a new
  enrollment reshuffles indices mid-wizard) with opaque `device_ref`
  (the §1.3 hash) in all payloads. Server maps ref → entry id;
  entry id, MACs, and proxy MACs never reach the browser, as today.
- Panel registration stays `panel_custom.async_register_panel` with
  `require_admin=True`, `embed_iframe=False`, `trust_external=False`
  [HA-PANEL]. Fix cache: `cache_headers=False` on the static path
  means browsers may serve a stale panel after HACS update; version
  the module URL with the manifest version
  (`/irk_enrollment/irk-enrollment-panel.js?v=0.5.0`) and keep
  no-cache headers, or serve under a versioned path. Verify update
  behavior in the install test (§5.4).
- Panel receives `hass`, `route`, `panel` properties [HA-PANEL];
  current code uses only `hass` and only on first set. Route drives
  initial tab/view (§3.2); `hass.states`/`hass.areas`/`hass.floors`
  [HA-HASS] can supply area/floor names for pickers without extra
  websocket calls, but server payload remains source of truth for
  classifier data.

### 4.6 HACS release pattern

From README + `docs/publish-checklist.md`, extended for the entity
surface:

- Structure already HACS-shaped: root `hacs.json`
  (`content_in_root: false`, `render_readme: true`, minimum HA
  `2025.12.0`), one integration under `custom_components/`, MIT
  license, panel JS inside the integration so HACS copies it.
  HACS requires root `hacs.json` with `name`, manifest with domain/
  documentation/issue_tracker/codeowners/name/version, and uses the
  latest GitHub release tag as remote version — tags alone are not
  enough [HACS].
- Minimum HA version: `hacs.json` says 2025.12.0, design doc live HA
  was 2026.9.2, and current HA docs describe APIs that changed in
  2026.11 (DeviceInfo dataclass, ScannerEntity defaults) and
  deprecations landing 2027.7 (`location_name`) [HA-TRACKER,
  HA-DEVICE]. Decide the supported floor from what CI actually tests
  (§5.2), set `hacs.json` to that, and write code to the floor — not
  to the newest docs. Probatio-vs-voluptuous (§2.2) is decided by
  this floor.
- Release checklist additions: manifest version == release tag,
  `strings.json`/`icons.json` complete for new entities/services
  (hassfest validates), brand icon added
  (`custom_components/irk_enrollment/brand/icon.png` — absent from
  the current tree; publish checklist predates the local-brand
  requirement),
  HACS validation action + hassfest green, blueprint files parse,
  panel install test extended: entities appear only after opt-in,
  event fires on walk test, map import/revert, adjacency edit,
  non-admin websocket rejection, panel survives reload and disappears
  on unload.
- Changelog must call out: new entities (recorder cost), distance-
  entity enabling behavior, storage schema bump, and any entity
  unique-id changes (there must be none after first publish).
- No `persistent_directory` needed; `.storage` survives HACS updates.
  Rollback story extends README: removing the integration leaves
  Private BLE entries, Bermuda entities (including ones we enabled —
  listed in panel for manual disable), and orphaned classifier
  entities that HA marks unavailable; calibration/map exports are the
  reinstall path.

## 5. Test strategy

### 5.1 Unit (no HA)

Existing pattern is right: pure modules (`core`, `room_classifier`,
`distance_debounce`, `calibration`) loaded by path in tests, no HA
imports. Gaps to close:

- Mixed runners: `test_core.py`/`test_panel.py` are `unittest`;
  `test_room_classifier.py`/`test_distance_debounce.py`/
  `test_calibration.py` are plain `test_*` functions that
  `python3 -m unittest discover` (publish checklist) does not collect.
  Pick pytest as a dev dependency and run everything under it, or
  convert. A suite that silently skips the classifier tests is worse
  than no suite.
- New pure logic to extract and test: snapshot diff/write quantization
  (§1.1), published-state rules (§1.4 table as test cases), transition
  derivation + payload shape + dwell floor (§2.1), adjacency
  suggestion from shared walls + three-state edges, map validation
  (polygon closure, caps, area matching), centroid/uncertainty radius
  math (§3.4), storage migration fixtures (calibration v1→v2, room
  store v1), export redaction (no entry id/MAC in output — assert by
  scanning serialized text), service/websocket payload validators.
- Fixtures: Dec 15 couch trace (exists), 15→67→131 ft noise trace
  (exists), tablet-offline trace (proxy silent > 60 s while others
  hear), boundary dwell, away-and-return, refit-changes-room.
  Assert events fired, not just final room.

### 5.2 HA integration harness

Core now publishes its test fixtures as `pytest-homeassistant`
(version-locked to HA, `hass` fixture loads custom integrations,
`MockConfigEntry`, `hass_ws_client`, registry fixtures); the older
community `pytest-homeassistant-custom-component` provides the same
fixtures and must not be installed alongside it [HA-TESTING]. Pin the
package to the minimum HA version from §4.6 and also run against
current HA in CI.

Test cases that need real HA:

| Area | Cases |
|---|---|
| Setup/unload | Entry loads with no Bermuda, with Bermuda but no Private BLE, full stack mocked; unload removes panel/services/entities; reload preserves calibration/map |
| Entity registry | Opt-in creates entities with expected unique ids/device; opt-out removes; user-disabled distance entity is **not** re-enabled (§4.1.1); integration-disabled one is; rollback disables only ours |
| Device registry | Classifier device created per tracked device; no merge/move of Bermuda/Private BLE devices (§1.3 verification); rename by user survives restart |
| State behavior | Mock Bermuda distance entities + registry join; drive state changes; assert room/confidence/floor states, unknown/unavailable distinctions, restore behavior with fresh/stale `last_seen` |
| Events | Walk sequence A→B→unknown→B fires transition/exited/entered exactly once each, payload fields present, no MAC/entry id anywhere; bus mirror matches entity payload + `transition_id` |
| Services | Admin vs non-admin rejection; dry-run import changes nothing; set_adjacency symmetric; refit response shape; foreign `device_id` raises validation error |
| Websocket | Non-admin rejected on every command; subscription delivers snapshot + diff and unsubscribes cleanly; payloads contain no entry id/MAC (scan serialized messages) |
| Areas/floors | Area rename keeps calibration (area_id key); area delete → sessions unmatched, panel remap path; floor derivation from area |
| Recorder | State-write counts over a simulated hour within §1.6 budget; unrecorded attributes absent from recorder rows (where harness supports it) |

Mocking boundary: mock Bermuda/Private BLE as registry entries +
states, never by importing their code. That keeps the test honest
about the public-interface contract (§4.1) and catches unique-id
format assumptions when fixtures are updated from a real dump.

### 5.3 Panel smoke and screenshot verification

- Static harness: serve the panel JS with a mock `hass` object
  (`callWS`/`connection.subscribeMessage` returning fixture payloads
  for devices/map/proxies/calibration states) from a local server on
  **localhost ports 45211–45220 only**; check the port is free first,
  all ten busy → file-based rendering, no new ports.
- Screenshots: desktop + mobile widths, dark (Refined Instrument
  Dark tokens) + light fallback, each tab/segment, map with heat +
  dot + uncertainty, calibration wizard steps, proxy offline warning,
  first-run checklist. Compare against tablet design tokens (§3.1).
- Numeric checks, not legibility: SVG dot position equals polygon
  centroid under the viewBox transform; uncertainty radius equals the
  §3.4 formula for fixture confidence; confidence bar widths equal
  posterior values; table numbers equal fixture payload. Screenshot
  of the map itself is evidence; a misplaced dot fails the build.
- Interaction checks: keyboard tab navigation, focus survives
  subscription updates while typing in spot/room fields, controls
  present only while active (capture cancel, session delete), no
  console errors, help tooltips reachable by keyboard.
- Existing `test_panel.py` static assertions (shell-once, tabs,
  wizard pages, consent gating) extend to new tabs/wizards; they are
  a floor, not a substitute for rendered screenshots.

### 5.4 Live HA validation (when Pete approves implementation)

Per HA ops rules: design approval first (this document), timestamped
backup of every involved config before change, observable behaviors
recorded before and verified after, description docs updated and
re-uploaded after. Specifics for this surface:

- Shadow first: entities opt-in off, panel comparison only, labeled
  walk test (ground truth = Pete's room labels with timestamps, never
  sensor estimate), per-room accuracy + disagreement log reported.
- Flag before any test that could notify: predicted event/notification
  counts named in advance, actual counts compared after. Example
  automations (§2.3) are notify/log only; no physical-state automation
  is part of validation.
- Proxy-move drill: move one proxy, run §3.8 flow, spot-check
  regression spots (couch last, per calibration protocol).
- Install test on a test HA via HACS custom repository: fresh install,
  upgrade from v0.4.0 (storage migration), panel cache behavior after
  update, rollback/uninstall leftovers as documented (§4.6).

## 6. Risks and open questions

| Risk / question | Impact | Mitigation / decision needed |
|---|---|---|
| Enrollment label join by creation order attaches wrong person to entities | Privacy + trust; wrong-room automations for a named person | Tracked-device registry (§1.3) before entities publish; panel label correction flow |
| Bermuda unique-id format changes | Ingestion silently loses proxies | Parse-failure surfacing (§4.1.5); fixture from real dump in tests; Bermuda changelog watch |
| Enabling Bermuda entities surprises public users / recorder growth | HACS reputation, database bloat | Opt-in with cost shown, rollback list (§4.1.3, §4.2) |
| Confidence is temperature-softened posterior, not calibrated probability | Users/automations over-trust "82 %" | Label as confidence, publish threshold + hysteresis, walk-test calibration report; never present as probability in UI copy |
| Adjacency facts only Pete knows | Guessed graph presented as fact would poison transition priors | D7: unknown default, suggestions require confirmation |
| Map format owned by sibling research / Quest tool | Import wizard built against a moving schema | Schema version gate + validation report (§3.6); wizard consumes versioned JSON only |
| HA API drift vs `hacs.json` minimum 2025.12.0 | Code written to 2026.11 docs breaks older installs | Decide tested floor, CI both ends (§4.6, §5.2) |
| Person/device labels in events, exports, diagnostics | Room history of named people in recorder/backups | Admin-only services/websocket, redacted exports, consent scope already covers room detection; panel copy states history is recorded |
| Phone left behind reads as person in room | Occupancy automations wrong | "Tracked-device" naming (§1.1), no physical automations in validation, confidence + dwell gates in blueprints |
| Panel single-file JS grows past maintainability | Wizard/map code in one 900+ line file | Split into modules served from `www/` with versioned path, or accept single file with section discipline; decide before map view lands. No build step either way (HACS constraint) |

Open for Pete: publish-gate thresholds (§0.1/§1.4 defaults), hub vs
service integration type (§4.3), occupancy binary sensors wanted at
all, blueprint list (§2.3), minimum HA version to support (§4.6).

## 7. Recommended surface, summarized

- **Sensors per opted-in device:** room, room confidence, floor
  (primary); nearest proxy, nearest proxy distance, proxies heard,
  last seen (diagnostic, enabled); data age, runner-up room,
  calibration status (diagnostic, disabled by default). No device
  tracker. Optional per-room tracked-occupancy binary sensors, off by
  default.
- **Events:** one `room_transition` event entity per device
  (`entered`/`exited`/`transition`, mutually exclusive) + bus mirror
  `irk_enrollment_event`, payload per §2.1.
- **Services:** existing ceremony pair plus start/stop calibration,
  delete calibration session, refit classifier, import/export map,
  set/get adjacency, import/export calibration, get room state —
  admin-only, registered in `async_setup`, response where §2.2 says.
- **UI:** tabs Device Locations (Devices/Map/Proxies), Calibration
  (Capture wizard/Map & adjacency/Sessions), Enrollments / History,
  New Enrollment; first-run checklist card; SVG map with centroid dot
  + uncertainty radius; proxy health/debounce diagnostics.
- **Ingestion:** Bermuda `distance_to_*` entity tracking for opted-in
  tracked devices only, respecting user-disabled entities, active-
  proxy set = online proxies. `dump_devices`/coordinator internals
  rejected for the loop; Bluetooth RSSI callback deferred pending a
  resolved-identity API.

## 8. Sources

External, accessed 2026-12-15 (EST). HA contributor docs are living
documents; API details were checked against the minimum-version
caution in §4.6.

- [HA-SENSOR] Sensor entity — https://contributors.home-assistant.io/core/entities/sensor/
- [HA-TRACKER] Device tracker entity — https://contributors.home-assistant.io/core/entities/device-tracker/
- [HA-EVENT] Event entity — https://contributors.home-assistant.io/core/entities/event/
- [HA-EVENTS] Events in integrations — https://contributors.home-assistant.io/core/integrations/events/
- [HA-ACTIONS] Actions in integrations — https://contributors.home-assistant.io/core/integrations/actions/
- [HA-REGISTRY] The entity registry — https://contributors.home-assistant.io/core/entities/registry/
- [HA-DEVICE] Device registry — https://contributors.home-assistant.io/core/integrations/device-registry/
- [HA-NAMING] Naming entities — https://contributors.home-assistant.io/core/entities/naming/
- [HA-DISABLED] Disable noisy or less popular entities — https://contributors.home-assistant.io/core/quality-scale/entity-disabled-by-default/
- [HA-ATTRS] State and attributes — https://contributors.home-assistant.io/core/entities/state-attributes/
- [HA-PANEL] Custom panels — https://contributors.home-assistant.io/frontend/custom-ui/panel/
- [HA-WS] Add a WebSocket command — https://contributors.home-assistant.io/frontend/extending/websocket-api/
- [HA-WS-SECURITY] Secure integrations — https://contributors.home-assistant.io/security/guides/integrations/
- [HA-HASS] The hass object in the frontend — https://contributors.home-assistant.io/frontend/reference/hass-object/
- [HA-STORAGE] Registries and storage — https://contributors.home-assistant.io/architecture/core/registries/
- [HA-CONFIG] Config entries — https://contributors.home-assistant.io/core/integrations/config-entries/
- [HA-CONCEPTS] How an integration fits in — https://contributors.home-assistant.io/core/integrations/concepts/
- [HA-FETCH] Fetching data — https://contributors.home-assistant.io/core/integrations/fetching-data/
- [HA-RUNTIME] Store runtime data in runtime_data — https://contributors.home-assistant.io/core/quality-scale/runtime-data/
- [HA-MANIFEST] The integration manifest — https://contributors.home-assistant.io/core/integrations/manifest/
- [HA-BT] Bluetooth integrations — https://contributors.home-assistant.io/core/integrations/bluetooth/
- [HA-AREA] Area registry — https://contributors.home-assistant.io/core/integrations/area-registry/
- [HA-BLUEPRINT] About the blueprint schema — https://www.home-assistant.io/docs/blueprint/schema
- [HA-PERSON] Person integration (tracker priority) — https://deploy-preview-46475--home-assistant-docs.netlify.app/integrations/person
- [HA-TESTING] Test a custom integration — https://contributors.home-assistant.io/marketplace/guides/testing/
- [BERMUDA] Bermuda README/wiki (`dump_devices` internal-format warning) — https://github.com/agittins/bermuda and https://github.com/agittins/bermuda/wiki
- [HACS] HACS publish requirements — https://www.hacs.dev/docs/publish/start/

Internal: `custom_components/irk_enrollment/` (all `.py`, panel JS,
`manifest.json`, `services.yaml`), `docs/room-triangulation-design.md`,
`docs/publish-checklist.md`, `README.md`, `tests/`,
`~/workspace/context/agents/home-assistant-ops.md`,
`~/workspace/custom-skills/home_control_ha_change_validation/SKILL.md`.
