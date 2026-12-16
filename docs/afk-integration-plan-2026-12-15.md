# AFK integration plan — council verdict implementation

Council medium: A + reduced C shadow. Map spec/validator/Quest guide delivered as docs; map editor deferred.

## Build order
1. Fix phase-2 defects found in research:
   - `active_proxies=set(distances)` makes absent term unreachable -> proxy-online set from heartbeat (any tracked device heard recently / entity available + fresh), absent gated off on stale heartbeat.
   - Empty distances freezes -> classify every tick; HMM diffusion to unknown/outside.
   - `_rediscover` enables regardless of disabled_by -> respect `disabled_by: user`, tracked opt-in only, record rollback list.
   - Calibration fit drops all-absent signal samples / proxy universe -> keep signal samples, universe from known proxies.
2. Debounce upgrade per research-noise: log domain, censor >90 ft raw, q35 warm-up seed, ratio gate x2.2 + level-agree step confirm, q35 signal sample + EMA a=.50, stale decay 25s/absent 60s, log-rate cap. Keep phase-2 API if possible; tests incl 15->67->131 trace peak <20 ft, step midpoint ~+20 s.
3. HMM layer new module `room_hmm.py`: rooms + outside_or_unseen, generic transition (self-loop + epsilon teleport, adjacency edges when confirmed), continuous-time dt scaling, spot-mixture observation likelihood from classifier posteriors or direct, tempering, belief + credible set + status known/between/unknown/outside. No separate hysteresis. Event layer: entry >=0.75 confirm 10-20 s min dwell 30-60 s, shadow-namespaced.
4. Raw observation logging: ring buffer + .storage export (ts, device ref hashed, per-proxy raw/debounced, heartbeat, belief, params version) for replay. No MAC/IRK in exports.
5. Adjacency store: editable, placeholder default labeled, confirmed flag per edge; services get/set adjacency; map import (rooms/adjacency/proxies subset of irk-house-map v1) with validator logic ported, dry-run diff.
6. Sensors/event: sensor.py + event.py platforms, tracked opted-in devices, shadow attributes, room/confidence/floor/nearest/proxies_heard/last_seen + room_transition event entity + bus mirror `irk_enrollment_event`. No device tracker.
7. Services: start/stop calibration, delete session, refit, import/export map+calibration, set/get adjacency, get_room_state. Admin only.
8. Panel: Device Locations classifier vs Bermuda + confidence/credible set/status, Calibration tab (capture wizard, sessions, adjacency editor, proxy health/debounce diagnostics), first-run checklist, help tooltips only. Declarative labels.
9. Tests all modules + panel smoke screenshot numeric check (ports 45211-45220).
10. Release/install: backup HA, HACS pattern, restart if required, verify panel/sensors/shadow/persistence. Version bump beyond phase-2 0.5.0.

## Blocked on Pete (validation, not build)
Room adjacency, calibration walk (3 spots/room 60 s), walk test, latency budget, promotion out of shadow.
