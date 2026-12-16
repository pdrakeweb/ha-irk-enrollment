# Calibration and walk test — Pete protocol

Date: 2026-12-15. Status: **shadow validation protocol.** This is the
exact sequence that takes the room classifier from placeholder to
promotable: confirm adjacency, calibrate, walk-test against labeled
ground truth, score against gates, then soak. Nothing here changes
HA state; capture and logging only. Automation examples that consume
the result: [`automation-examples.md`](automation-examples.md).
Design basis:
[`research-classification-sparse-transitions.md`](research-classification-sparse-transitions.md)
§4.5–§4.6, [`research-ha-surface.md`](research-ha-surface.md) §0.1/§3.5,
[`afk-integration-plan-2026-12-15.md`](afk-integration-plan-2026-12-15.md)
("Blocked on Pete: room adjacency, calibration walk (3 spots/room
60 s), walk test, latency budget, promotion out of shadow").

Panel implementation (v0.8.0): **Guided Calibration** tab, Room
calibration view sequences selected rooms/spots with move, settle,
capture, and result phases; Room transitions view derives the route
from confirmed connections and records threshold/arrival taps and
dwell labels; Readiness and results view reports coverage, missing
spots, edge coverage, gates, and exports. Unknown connections are
blocked. The protocol below remains the ground-truth procedure and
acceptance basis.

Time budget, per device: adjacency worksheet ~20 min once;
calibration ~6–8 min/room (3 spots × 60 s dwell + transit + settling),
splittable by floor; outside calibration ~10 min; walk test ~45–60 min
per pass, two passes on different days; stationary flap test 60 min
of normal couch sitting. "Good" target is 3 spots × 2 days = 6
sessions/room — the binding constraint is sessions, not signal samples
(5 s signal samples inside one 60 s dwell are ~1–2 effective samples, not 12).

Floorplan priors (v0.9.0): importing a measured irk-house-map seeds
weak geometry pseudo-evidence and shows proxy-room expected distances
in Setup Wizard step 4 / import dry-run. This does not replace the
calibration walk: geometry-only rooms cannot confirm, prior weight is
capped and falls as measured signal samples accumulate, and placeholder
geometry is blocked. Use the prior table to spot wrong proxy positions,
room mapping, or attenuation assumptions before calibrating.

## 0. Before anything: prechecks

Do these once, in order. A failed precheck invalidates sessions
recorded after it — fix first, calibrate second.

- [ ] **Proxy inventory verified.** Expected set as of 2026-12-15:
  tablet on the living-room/kitchen boundary, two GL-S10s in/near the
  kitchen, one GL-S10 in the attic, one basement USB adapter with
  external antenna (5 proxies, 3 floors). Confirm each is still where
  the inventory says; note any move — a moved proxy means §8, not a
  fresh calibration on top of stale sessions.
- [ ] **Proxy health clean.** Every expected proxy heard within the
  last hour (panel Proxies view). Tablet awake and forwarding —
  a backgrounded tablet is the known recurring failure, and its
  silence must read as "proxy offline", never as "Pete left".
- [ ] **Device enrolled and heard.** The phone being calibrated is
  IRK-enrolled, opted into room tracking, and heard by ≥ 2 proxies
  within the last 5 min.
- [ ] **HA areas/floors exist** for every room to classify. The
  integration never creates areas; room identity keys on `area_id`,
  sensor state is the area name. Rename areas *before* calibrating,
  not after.
- [ ] **No placeholder geometry in play.** If a map is imported, check
  its `placeholder` flags (§9). Placeholder polygons/adjacency are
  never fact.
- [ ] **Ground-truth method ready** for the walk test: panel tap or
  voice note with timestamps. Ground truth is Pete's room log, never
  the classifier, never Bermuda.

Record for every session: device, room, spot label, carry position,
door state, household activity (who else is moving, dog), proxy set
online. Unlabeled variation is what makes fingerprints lie.

## 1. Adjacency confirmation worksheet

Adjacency is Pete's knowledge; nobody else can supply it. Default for
every pair is `unknown`. A shared wall is **not** adjacency — adjoining
bedrooms with no door get no edge. Map geometry may *suggest* edges;
a suggestion is stored only after Pete confirms it. Hall, stairs, and
landing are nodes if Pete passes through them — transitions are
decided there.

### 1.1 Room list — fill one row per space

Include transit spaces and exterior entry points. `dwell_class`
drives the HMM exit hazard: `transit` (hall/stairs, mean dwell
0.5–1 min), `short` (bathroom/pantry, 3–10 min), `medium`
(kitchen/dining, 5–20 min), `long` (living/office/bedroom-day,
20–90 min), `sleep` (bedroom-night, 3–8 h).

| # | Room (exact HA area name) | area_id | Floor | Kind (enclosed/open/corridor/stairwell/closet/garage/exterior) | dwell_class | Entry-adjacent to outside? | Door? (normally closed?) | Calibrate? (Y / exclude + reason) | Occupied spot (couch/desk/counter/…) |
|---|---|---|---|---|---|---|---|---|---|
| 1 |  |  |  |  |  |  |  |  |  |
| 2 |  |  |  |  |  |  |  |  |  |
| 3 |  |  |  |  |  |  |  |  |  |
| 4 |  |  |  |  |  |  |  |  |  |
| 5 |  |  |  |  |  |  |  |  |  |
| 6 |  |  |  |  |  |  |  |  |  |
| 7 |  |  |  |  |  |  |  |  |  |
| 8 |  |  |  |  |  |  |  |  |  |
| 9 |  |  |  |  |  |  |  |  |  |
| 10 |  |  |  |  |  |  |  |  |  |
| 11 |  |  |  |  |  |  |  |  |  |
| 12 |  |  |  |  |  |  |  |  |  |

Add rows as needed. Rooms Pete rarely enters may stay at minimum
calibration — the credible set widens there honestly — but they still
belong in this list if he transits them. A missing room forces belief
into wrong rooms; an uncalibrated room at least reports `between`.

### 1.2 Adjacency pairs — one row per walkable connection

Walk the house mentally room by room from §1.1. For each room, list
every space reachable in one step without passing through another
listed room. Edge type: `door` / `open` (open-plan boundary, archway)
/ `stairs` / `exterior`. Open-plan living/kitchen is an `open` edge —
and its two rooms should be *expected* to confuse.

| Room A | Room B | Edge type | Normally closed? | Confirmed by Pete? (Y / N / unknown) | Notes (counter line, doorway, …) |
|---|---|---|---|---|---|
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |
|  |  |  |  |  |  |

Rules:

- Edges are symmetric; confirming A–B confirms B–A. Enter each pair once.
- `unknown` is a valid, permanent answer for a pair. It is never
  guessed, and the event payload reports `adjacent: null` for it.
- Mark which rooms are entry-adjacent to `outside_or_unseen`
  (§1.1 column) — outside entry/exit hazards attach there; elsewhere
  only a small epsilon escape exists so a wrong graph cannot trap belief.
- Every room must be reachable from every other through confirmed
  edges. An unreachable room is a worksheet bug or a sealed room —
  surface it, do not invent a door.
- Enter confirmed edges via the panel adjacency editor or
  `irk_enrollment.set_adjacency` (admin). Setting one pair never
  rewrites the graph.

## 2. Calibration walk — 3 spots/room, 60 s each

Per device, per room marked Calibrate = Y. Order rooms by floor to
minimize transit; transit data is never labeled (the wizard's
"Move to <spot>" state exists so walking data cannot enter a
fingerprint).

### 2.1 The three spots

| Spot | Where | Why |
|---|---|---|
| `center` | Middle of the room, standing or seated as Pete normally is there | Room-typical fingerprint |
| `far corner` | Corner farthest from the nearest proxy | Weak-signal / sparse edge of the room |
| `occupied` | Where Pete actually spends time: couch, desk, kitchen counter, bed | The spot automations care about; couch is its own spot, not a room average |

Add a 4th/5th spot for every boundary seat and doorway-adjacent spot
in boundary rooms. Spot labels are stable strings (`couch`, `desk`,
`counter`) — reuse the same label on repeat days so sessions pool by
spot, and never reuse a label for a different physical spot.

### 2.2 Per-spot procedure (exact)

1. Go to the spot. Settle: sit/stand as Pete normally would, phone in
   the carry position for this pass (§2.3), doors in the state for
   this pass (§2.4).
2. Wait 10 s after arriving before starting capture (debouncer
   settling; the first signal samples must not contain the walk in).
3. Start capture for that room + spot label. Dwell **60 s** (90 s for
   the "good" pass). Stay at the spot; normal small movements are
   fine, leaving the spot is not. Do not hold the phone up to "help"
   it hear proxies.
4. Confirm the capture recorded signal samples and note proxies heard. A
   spot where **no** proxy hears the device is still data — all-absent
   signal samples are retained, never dropped; they are what makes absence
   evidence and sparse narrowing work. Record it, do not redo it
   hoping for signal.
5. Move to the next spot (unlabeled transit), repeat from step 1.

Yield: 60 s at 5 s signal samples = 12 signal samples/spot, 36 signal samples/room per
pass at 3 spots (18/room is the plan target counting accepted
signal samples; ≥ 8 signal samples/room is the publish-gate minimum — a room under
8 accepted signal samples is not calibrated, whatever the session count).

**Invalid session — discard and redo, do not keep:** a proxy was
offline/backgrounded during capture; phone left at another spot;
capture ran during transit; wrong room/spot label; door state or
carry position not what the label says. Note the discard reason.

### 2.3 Carry positions

Body shadowing shifts every proxy's apparent distance at once
(5–17 dB); pocket vs hand is a common-mode offset the model can
absorb only if calibration shows it both.

- **Pass A (minimum, every room):** phone in pocket — same pocket,
  same orientation, every spot. Note which pocket.
- **Pass B (good, occupied spot at minimum; center too if time):**
  phone in hand, held naturally (not raised). Labelled separately.
- Couch-arm / desk / charger placement is a third carry if Pete
  routinely leaves the phone there — calibrate it at the occupied
  spot, labelled, or accept that belief will report the charger's
  room (device location ≠ Pete location; BLE cannot tell).

Never mix carry positions inside one capture, and never leave carry
unlabeled.

### 2.4 Door states

- **Minimum:** doors as-found, state noted per room.
- **Good:** for every room with a door, repeat the occupied spot
  60 s with the door in the opposite state (open ↔ closed), labelled.
  A closed door is an attenuation step-change on every path through
  the doorway; calibrating one state only makes the other state look
  like a different room.
- Exterior doors stay closed during indoor calibration except in
  §3. Note any door propped open for the session.

### 2.5 Household conditions

Note who else is home and moving. One repeat pass with the household
moving normally is the "good" target — other bodies shadow BLE paths
and trigger any future motion signals. Do not calibrate in an empty,
silent house and expect weekday accuracy.

### 2.6 Repeat day

Repeat the full walk on a different day (Pass A minimum). Target:
3 spots × 2 days = 6 sessions/room. After each room, check the
panel: signal samples/room vs the 8-signal sample threshold, model in use, and a
self-test classification at the occupied spot. Disagreement between
classifier and Bermuda at this stage is data, not failure — log it.

## 3. Outside calibration

The `outside_or_unseen` state is not optional: without it, silence
forces a confident far-room guess when Pete has left or the phone is
off. Hand-set prior is q ≈ 0.02 detection; measure it:

1. **Just outside each entry door** (§1.1 entry-adjacent rooms):
   step out, close the door, dwell **120 s**, phone in pocket,
   labelled `outside` + entry name. Note distance from the door
   (on the step vs down the drive are different fingerprints — pick
   the step, where Pete actually pauses).
2. **Re-entry:** walk back in and dwell 60 s in the entry room,
   labelled normally. This pair is the entered/exited training case.
3. **Phone-off / left-behind episode:** phone off (or left charging)
   for ≥ 10 min while Pete moves normally, labelled with start/end
   times. Expected behaviour: belief diffuses to `unknown`/`outside`,
   confidence decays, no confident room persists. A frozen confident
   room here is a defect (the zero-proxy freeze), not a calibration gap.
4. Garage / yard / vehicle spots Pete routinely occupies with the
   phone get their own `exterior` room row (§1.1) and 3-spot
   calibration, or they will read as whichever indoor room leaks most.

## 4. Placeholder map — what to do with it

- `docs/map-format/sample-house.json` geometry is **placeholder**:
  copy its shape, never its numbers. Any object with
  `placeholder: true` (and `metadata.placeholder: true` if any object
  is) is unmeasured.
- A placeholder map may be imported **dry-run** to exercise the
  import/validation path. It must not supply adjacency facts, proxy
  positions, calibration-spot coordinates, or map-dot positions.
  Adjacency from a placeholder map stays `unknown` until Pete
  confirms pairs in §1.2.
- Calibration room labels remain valid under a placeholder map if
  they key on the correct HA `area_id` — fingerprints do not depend
  on polygons. Spot *coordinates* from a placeholder map are invalid;
  spot *labels* (§2.1) are Pete's and stand.
- When a real map arrives (§5), replace the placeholder wholesale,
  review the diff (rooms added/removed, edges suggested), and
  re-confirm adjacency. Do not merge placeholder geometry into a
  real scan.

## 5. Quest 3 map import — summary

Full contract: [`map-format/quest3-emitter-guide.md`](map-format/quest3-emitter-guide.md)
and [`map-format/SPEC.md`](map-format/SPEC.md). Pete-side steps:

1. **Export** from the Quest 3 app in `irk-house-map` format,
   `schema_version: "1.0.0"`, full profile (floors, rooms, walls,
   openings, transitions, proxies, calibration spots). Stable slug
   IDs across rescans; new scan origin = new `frame_id` with all
   coordinates rewritten. Unknown values are `null`;
   `ha_area_id` / `ha_scanner_id` are `null` unless truly known —
   never guessed.
2. **Validate before import:**
   `python3 validate_map.py house.housemap.json --profile full`
   (exit 0 valid, 1 errors, 2 unreadable). Fix errors; read warnings —
   overlap, winding, unreachable room, and unmapped IDs are real
   signals. A mirrored plan (winding warnings on every room) is a
   transform bug in the app, not something to patch room by room.
3. **Dry-run import** in the panel (Calibration → Map & adjacency →
   Import map; `dry_run` defaults true on the service). Review the
   validation table: floors, rooms, polygon validity, proxies,
   adjacency entries. Errors block; warnings (room without polygon,
   proxy without position) do not.
4. **Match rooms to HA areas.** Exact-name matches auto-match; the
   rest are manual dropdowns. Unmatched rooms stay map-only
   (rendered, never classified into) or are dropped. The wizard never
   creates HA areas.
5. **Match proxies** to known Bermuda scanners by display name and
   confirm each. Boundary proxy (tablet) is flagged `boundary: true`
   with both room IDs, position on the shared edge. A guessed
   scanner ID silently joins live data to the wrong position — when
   in doubt, leave it unmatched and place by click.
6. **Confirm adjacency suggestions** edge by edge (shared-wall
   suggestions are suggestions). Cross-check against §1.2; the
   worksheet wins any conflict. Nothing is stored as confirmed
   without Pete's click.
7. **Save and review the diff** vs the previous map. Previous map is
   retained for one-click revert. Check `placeholder` flags are
   `false` only for geometry actually scanned/verified.
8. **Spot-check:** map dot sits at the published room's centroid with
   an uncertainty radius (never fake precision); proxy markers match
   physical positions; calibration spots lie inside their rooms.

## 6. Labeled walk test — route script

Ground truth = Pete's timestamped room log (panel tap or voice note
at each doorway crossing and each arrival/departure). Never the
classifier, never Bermuda. Route must follow confirmed adjacency
edges only (§1.2) — write Pete's room order into the script before
starting; bracketed names below are placeholders for that order.

**Pass 1:** phone in pocket, doors as-found. **Pass 2** (different
day): phone in hand, doored rooms in the opposite door state, route
in reverse order. Dwell 90 s at occupied spots, 60 s elsewhere.
Crossing timestamp = when Pete crosses the threshold, not when he
arrives at the spot.

| Planned T+ | Segment | Dwell | Label at |
|---|---|---|---|
| 00:00 | Start: [Living Room] couch (boundary seat), seated | 120 s | start |
| 02:00 | Cross to [Kitchen], counter spot | 90 s | threshold + arrival |
| 04:00 | Cross via [hall/stairs node] to next room on route | transit | each threshold |
| … | Every Calibrate = Y room, occupied spot, in adjacency order | 60–90 s each | threshold + arrival + departure |
| … | Boundary seats: couch again mid-route, doorway-adjacent spot | 90 s each | arrival |
| … | Stairs: up and down, pause 30 s on landing node if listed | 30 s | thresholds |
| … | Basement occupied spot; attic if a listed room (else skip, note) | 90 s | arrival |
| … | Doored room: enter, close door (Pass 1) / leave open (Pass 2) | 90 s | door state change |
| … | Outside: exit entry door, 120 s on step, re-enter, 60 s entry room | 180 s | thresholds |
| … | Phone left behind: set phone at [charger spot], Pete walks route segment without it, return | 5 min | set-down + pick-up |
| end | Return to couch, seated | 120 s | arrival |

Fill the actual log as Pete walks (one row per event):

| Actual clock time | Event (crossing / arrival / departure / door / set-down) | True room (from) | True room (to) | Spot | Carry | Door state | Notes (household, dog, proxy issue) |
|---|---|---|---|---|---|---|---|
|  |  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |  |

**Stationary flap test** (separate, same week): 60 min normal couch
sitting, phone in its usual couch carry, household normal. Count
confirmed transition events. Repeat 30 min at the desk/counter if
those rooms will ever drive automations. Belief may oscillate
`between` the whole hour — that is honest. Confirmed events are the
flap metric.

**Sparse check** (offline replay, not Pete walking): replay held-out
walk/calibration data masking proxies to force 2/1/0-heard ticks
(drop tablet; drop basement; drop both kitchen proxies; all-but-one).
A model that only works with 4–5 proxies heard fails regardless of
headline accuracy.

## 7. Scoring and acceptance gates

Score from stored observation/belief logs against Pete's labels.
Report per room and overall; belief argmax and confirmed room
separately. Exclusions, declared up front: transit between rooms is
excluded from dwell accuracy and scored as latency instead; report
dwell accuracy both all-dwell and settled (> 60 s after arrival) —
the settled number must not be the only one shown.

Metrics: time-weighted confirmed-room accuracy; confusion matrix
(seconds in true room i reported as j); 90% credible-set coverage and
mean set size (overall and by proxies-heard 0/1/2/3+); transition
latency (labeled threshold → confirmed event); flap rate (confirmed
events/hour stationary); impossible/unmodelled transition count;
confident-wrong rate (status `known` while wrong, % of dwell).

Suggested gates — **Pete sets the final numbers**; these are the
research starting points
([classification research](research-classification-sparse-transitions.md)
§4.6), not measured results:

| Gate | Suggested threshold |
|---|---|
| Confirmed accuracy, proxy-adjacent rooms (living/kitchen) | ≥ 90% time-weighted |
| Credible set contains true room, far rooms | ≥ 90% of dwell (`between` is a pass, confident-wrong is not) |
| Confident-wrong (`known` but wrong) | ≤ 5% of dwell |
| Flap rate, stationary at couch | < 1 confirmed event/hour |
| Transition latency | median ≤ 45 s; report p90 (proposed ≤ 90 s) |
| 90% credible-set coverage | 85–95% (≈90% is honest; 99% = sets too wide, 70% = confidence overclaimed) |
| Impossible confirmed transitions | 0 that are not logged as unmodelled |
| Sparse ablation, 1 proxy heard | credible set contains true room ≥ 85% of ticks |
| Outside detection | `outside`/`unknown` within 3 min of exit or phone-off; no confident room after that |

Publish gate (all required before entities are enabled for a device):
calibration ≥ 8 signal samples/room for every expected room, this walk test
reported per room, proxy health showing all expected proxies heard
in the last hour, adjacency confirmed for rooms in scope, and Pete's
explicit enable. Then 1–2 weeks shadow soak alongside Bermuda with
disagreement logging before promotion is considered
([automation examples](automation-examples.md) §7). A failed gate
means fix calibration/graph/proxies and re-walk — not lower the gate
quietly. Record the gate values Pete actually set, with the date,
alongside the results.

## 8. Re-calibration after a proxy move

Triggers: proxy moved / added / removed / replaced / firmware change;
furniture rearrangement in a boundary room; sustained kNN-vs-Bayes
disagreement (argmax differs, both ≥ 0.7, 2 min); rising
unmodelled-transition count.

1. **Stop promotion clock.** Classifier returns to shadow for
   affected rooms until this section completes.
2. **Mark the calibration epoch stale** for rooms that proxy hears
   (panel "Proxy moved" flow). Sessions are kept and down-weighted /
   excluded by epoch, never deleted. `calibration_status` reads
   `stale`; panel shows "calibration predates proxy move" as data.
3. **Spot-check (5 min):** couch, kitchen counter, desk (or Pete's
   chosen regression spots), 60 s each, Pass A carry. Compare
   posterior/status vs pre-move values at the same spots.
4. **Decide:** spot-check clean (same room, status `known` or honest
   `between`, no confident-wrong) → accept refit, new epoch, abbreviated
   walk test (boundary + affected rooms + outside) before soak resumes.
   Spot-check shifted or confident-wrong → full recalibration (§2)
   of every room the proxy hears; topology change (proxy added/
   removed, room list changed) → full recalibration all rooms.
5. **Update the map** if imported: same proxy `id`, new position;
   hardware replaced in the same spot keeps the `id`, scanner ID
   updated HA-side. Re-validate (§5 step 2).
6. **Re-run gates** (§7) on the abbreviated walk + flap test. A proxy
   move during the soak resets the soak for affected rooms.

Never recalibrate on top of a moved proxy without marking the epoch:
the fingerprint goes silently stale and reports confident wrong rooms,
which is the one failure mode worse than `unknown`.

## 9. Sign-off checklist

- [ ] §1.1 room list complete; §1.2 adjacency confirmed, unknowns explicit
- [ ] §2 calibration: 3 spots/room × 60 s, Pass A all rooms, Pass B occupied, door states labelled, repeat day done
- [ ] §3 outside calibration: each entry, re-entry, phone-off episode
- [ ] §4/§5 map: placeholder retired or flagged; Quest import validated, rooms/proxies matched, adjacency confirmed
- [ ] §6 walk test Pass 1 + Pass 2 labeled; flap test done; sparse replay done
- [ ] §7 scored per room; gates set by Pete and met (or failures logged with fix plan)
- [ ] Shadow soak 1–2 weeks, disagreements spot-checked
- [ ] Pete promotion decision recorded (date, device, scope) — see automation examples §7
