# Room triangulation — design

Date: 2026-12-15. Status: phase 2 built (0.5.0) — Bermuda-complement
extension on per-proxy debounced distances, shadow mode. Phase 1
sections below are the original design record; the phase 2 update at
the end records Pete's direction change and what shipped.
Live numbers below were read read-only from HA at about 22:00 EST, 2026-12-15
(HA 2026.9.2, Bermuda v0.8.7).

## 1. Data inventory (verified live)

### Proxies actually present (5 active, Bermuda global count = 5/5)

| Proxy | Source | Notes |
|---|---|---|
| BLE Proxy Tablet | ESPHome app, between living room and kitchen | Returned to its spot Dec 15 evening |
| Bluetooth Proxy 058978 | GL-S10, kitchen | |
| Bluetooth Proxy 868420 | GL-S10 ("Kitchen Bluetooth Gateway" in Bermuda naming) | |
| attic-s10-bt-proxy-d084ec | GL-S10, attic | |
| Basement Bluetooth Adapter | Realtek USB, big external antenna | Bermuda name; "HA Bluetooth Adapter" in some entity ids |

Stale names also exist in the entity registry (Barn Bluetooth Gateway,
Attic Bluetooth Gateway, Espressif, GL-inet) from earlier proxy setups;
their entities are restored/unavailable. Any design must key proxies by
scanner MAC/source, not display name, and tolerate proxies vanishing.

### What Bermuda exposes today

- Bermuda tracks 93 devices, 52 visible at read time, but only a handful
  have sensor sets: Pete's iBeacon identity
  (`bermuda_e0780b08..._100_40004`), his Private BLE device
  (`private_ble_device_7cf6ab`, same phone), Airthings, Fico, and one
  MAC-only device with distance entities only.
- Per tracked device, enabled by default: `area`, `floor`, `distance`
  (nearest proxy, ft), `nearest_scanner`, `nearest_rssi`,
  device tracker with `scanner` + `area` attributes, and a
  `calibration_ref_power_at_1m` number.
- Per-proxy `distance_to_<proxy>` and `unfiltered_distance_to_<proxy>`
  entities exist in the registry for every proxy that has ever heard
  the device, but almost all are `disabled_by: integration`. For
  Pete's phone, the only enabled per-proxy distance is
  `distance_to_ble_proxy_tablet`; basement is enabled but `unknown`,
  barn/attic are restored-unavailable, kitchen proxies are disabled.
  For the Private BLE identity, every `distance_to_*` is disabled.
- There is no per-proxy RSSI entity at any level. Distance is derived
  from RSSI by Bermuda's path-loss model, and it is noisy: at read
  time Pete's phone showed nearest RSSI −93 dBm and distance 130.6 ft
  indoors; in the preceding minutes `distance_to_ble_proxy_tablet`
  jumped 15 ft → 67 ft → 131 ft in 20 seconds. Distance is the wrong
  input signal; RSSI is the raw measurement.
- Cadence: Bermuda updates roughly every 10 s (224 nearest-RSSI points
  in 30 min of recorder history; distance_to points about every 10 s
  while the proxy hears the device). Recorder holds these entities, so
  history-based calibration mining is possible for enabled entities
  only.

### Gaps and cheapest closures

| Gap | Cheapest closure |
|---|---|
| No per-proxy RSSI entities | Don't use entities. Subscribe inside the IRK integration to HA's Bluetooth advertisement callback (`homeassistant.components.bluetooth.async_register_callback`); each advertisement carries device address, RSSI, and scanner source. This is the same feed Bermuda consumes. Zero HA config change. |
| Per-proxy distance entities disabled | Enabling them is possible but pointless if we take the callback feed; distances are a lossy transform of RSSI. Only enable if a fallback entity-based mode is wanted. Needs Pete approval (entity registry change). |
| Rotating private addresses (IRK phones) | Resolve advertisement addresses against enrolled IRKs the same way Bermuda/Private BLE does, inside the integration; calibration is stored per enrolled device, not per MAC. |
| Proxy online/offline state | Track last-advertisement time per scanner source from the same callback; a proxy silent for >60 s is excluded from scoring (`active_proxies`), so a backgrounded tablet does not become false "not heard" evidence. |
| Recorder history for calibration mining | Only nearest-proxy RSSI/distance is recorded today; not enough to reconstruct fingerprints retroactively. Calibration must be collected live (protocol below) or from the callback feed going forward. |

## 2. Algorithm comparison

House facts that decide this: 5 proxies, 3 floors, walls/floors
attenuate paths unevenly, one proxy sits on a room boundary (tablet),
devices have different TX power (phone vs tag vs Airthings), proxies
drop out (tablet backgrounding), and the output needed is a room
label with confidence, not coordinates.

| Approach | Strengths here | Weaknesses here | Verdict |
|---|---|---|---|
| (a) Fingerprint weighted kNN | No distributional assumptions; captures boundary weirdness exactly; trivial to explain/debug | Needs dense calibration grid to beat Bayes; distance metric over missing proxies is ad hoc; confidence is vote share, poorly calibrated; storage grows with samples | Fallback while calibration is sparse |
| (b) Bayesian Gaussian per room/proxy | Works with ~10-20 signal samples per room; missing-proxy (not-heard) is first-class evidence; per-device calibration absorbs TX power; posterior = confidence; degrades gracefully when a proxy drops out | Independence assumption overstates confidence (mitigated with temperature softening); Gaussian is an approximation of multipath RSSI | **Primary** |
| (c) Geometric trilateration | Gives coordinates; no per-room calibration | Path-loss exponent varies per wall/floor/path; Bermuda's own distances swung 15→131 ft in 20 s; proxy coordinates would need surveying; room label still needs a polygon step on top of noisy coordinates | Rejected for room label; revisit only if a floor-plan view is wanted |

Recommendation: (b) primary, (a) fallback until every room has at
least 8 calibration signal samples, nearest-proxy (Bermuda area) as the
display fallback when there is no calibration at all.

Cross-cutting pieces, all in the prototype:

- Observation signal sample: median RSSI per proxy over a rolling 10 s
  signal sample (matches Bermuda cadence; median kills advertisement spikes).
- Smoothing: exponential posterior smoothing (alpha 0.35).
- Hysteresis: challenger must beat incumbent by 0.15 posterior for 3
  consecutive signal samples (~30 s) before the reported room switches.
  Boundary seats (couch) stay put; real room changes land within
  about half a minute.
- Missing proxies: detection-rate miss term in Bayes; offline proxies
  excluded entirely via active-proxy set.
- Per-device calibration: models are fitted per enrolled device.
  A shared "house prior" model from Pete's phone can seed a new
  device with a per-device RSSI offset, but that is phase 3.
- Confidence: smoothed posterior of the reported room, temperature-
  softened; UI shows room + confidence + runner-up when close.

Language split: classifier core is pure Python inside the IRK
integration (HA platform necessity; it must run in-process to receive
the Bluetooth callback). No standalone Rust component is justified
unless calibration analysis tooling grows; if it does, that tooling
(not the live classifier) is the Rust candidate.

## 3. Prototype

- `custom_components/irk_enrollment/room_classifier.py` — pure Python,
  no HA imports: `fit_room`, `bayes_posteriors`, `knn_posteriors`,
  stateful `RoomClassifier` (model selection, smoothing, hysteresis).
- `tests/test_room_classifier.py` — 7 tests, all passing 2026-12-15
  (run directly; pytest is not installed on this VM). Includes the
  Dec 15 couch fixture: Living Room posterior 0.998 vs Kitchen 0.002,
  and the same result with the tablet excluded (the original failure
  mode, where nearest-proxy said Kitchen).

## 4. Calibration protocol for Pete

One session, about 25-35 minutes, phone in hand, normal carry
position (pocket or hand — pick one and stay consistent; note which).

Per room (living room, kitchen, dining, office, basement, upstairs
bedrooms/hall, bathrooms as Pete defines the room list — use HA area
names so output matches Bermuda areas):

1. Stand/sit at 3 spots per room: center, far corner from nearest
   proxy, and the spot Pete actually occupies (couch arm, desk chair,
   kitchen counter). Boundary spots matter most.
2. At each spot, dwell 60 s. The panel (phase 2) records a labeled
   signal sample every 10 s, giving 6 signal samples per spot, 18 per room.
3. Labeling: Pete taps the room name in the IRK panel before each
   dwell (phase 2 UI), or, for a pre-UI session, says the room and
   spot and the timestamps are logged. Ground truth is Pete's label,
   never the sensor estimate.
4. Walk normally between rooms; transit data is discarded by the
   dwell timer, not labeled.
5. Repeat the couch spot last, phone on couch arm, as the regression
   fixture against Dec 15.

Storage: calibration signal samples stored per device in HA `.storage`
(versioned JSON: schema version, device id, proxy MACs, room, spot,
timestamp, per-proxy median RSSI), exportable/importable from the
panel so a reinstall or a second device does not lose the session.
Models are refit from stored signal samples on load; raw signal samples are kept,
not just fitted parameters, so the algorithm can change without
recalibrating.

Repeatability: a 5-minute spot-check (couch, kitchen counter, desk)
after any proxy move; full recalibration only if a proxy is added,
removed, or relocated.

## 5. Integration plan

- Runs inside the IRK enrollment integration: Bluetooth callback
  subscription, IRK address resolution, 10 s observation signal samples,
  classifier per enrolled device.
- Feeds the Device Locations tab: room (classifier) next to Bermuda
  area, confidence, runner-up room when posterior margin < 0.2, and
  per-proxy RSSI sparklines for debugging. Bermuda area stays visible
  as the comparison/fallback; disagreements are the interesting rows.
- Optional entities per device (phase 3, Pete approval): `room`
  sensor + `room_confidence`, so automations can use classifier room
  instead of Bermuda area.
- Update cadence: classify every 10 s signal sample; panel pushes on room
  change or confidence change > 0.05.

Phases:

- Phase 2: callback ingestion + calibration capture UI in the panel +
  live classifier in shadow mode (display only, Bermuda still
  authoritative). Completion check: Pete's phone shows classifier
  room on Device Locations, couch reads Living Room, calibration
  session data stored and refit survives HA restart.
- Phase 3: confidence tuning against a labeled walk test (temperature,
  hysteresis margins), optional room entities, second-device seeding.
  Completion check: walk test room accuracy reported per room;
  Pete decides whether automations switch from Bermuda area.

## 6. Proposed HA changes needing Pete's approval

None required for phase 2 if the callback route is taken. Optional:

1. Enable `distance_to_*` entities for Pete's phone (entity registry
   change) — only if an entity-based fallback/comparison is wanted.
   Recommendation: skip; RSSI callback is strictly better.
2. Phase 3 room/confidence entities per enrolled device.
3. Any Bermuda option changes (update interval, smoothing) — not
   proposed; Bermuda stays untouched as the fallback.


## 7. Phase 2 update (Dec 15, 2026): debounced distances, shadow mode

Pete's direction, verbatim: "lets build ours as an extension that
compliments bermuda and uses per-proxy debounced distnaces". This
overrides the phase 1 RSSI-callback input recommendation. Bermuda
stays authoritative; the classifier is display-only shadow mode.

Ingestion chosen: enabling Bermuda per-proxy `distance_to_*` entities
for IRK-tracked devices only. Rejected: `bermuda.dump_devices`
(~880 KB per poll, every device/scanner address, undocumented shape)
and Bermuda coordinator internals (private API). The entity interface
is public, push-based, and scoped to enrolled devices.

Debounce (`distance_debounce.py`), per device per proxy: sanity cap
150 ft; outlier/step gate (ratio > 2.2 held as pending, promoted only
by agreeing samples, so 15 -> 67 -> 131 ft in 20 s is discarded as
noise and output stays near 15 ft); rolling median (60 s signal sample);
EMA alpha 0.35; jump limit 6 ft/s radial; stale after 60 s = proxy
absent, excluded from scoring rather than treated as far.

Classifier adapted to log10(feet) features (sigma floor 0.08, cap
0.60; kNN missing penalty 0.5). Couch fixture still Living Room
(posterior 0.999 vs Kitchen 0.001 on synthetic calibration), including
with the tablet excluded.

Built in 0.5.0: ingestion + entity enabling for tracked devices,
debounce bank, classifier tick (5 s), calibration capture UI in the
panel (device/room/spot/dwell, 5 s signal samples, versioned `.storage`,
export/import/delete, refit from raw), shadow columns on Device
Locations (classifier room + confidence + runner-up, debounced
per-proxy distances, differs flag). Tests: debounce noise trace,
classifier couch fixture, calibration round-trip, panel payloads.

Phase 3 (not built): labeled walk-test accuracy per room, confidence
tuning, optional room/confidence entities for automations, Pete's
decision on whether automations switch from Bermuda area.
