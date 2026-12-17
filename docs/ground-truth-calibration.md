# Ground-truth calibration labels

Pete, Dec 16 2026: "whenever I have my phone out can I just tell you
'im in X room with my phone and watch' or similar and you collect
those timings and then later compare that with the collected
bluetooth advertisement distances/data in HA and build calibration
profiles to load into HA?"

Yes. That is exactly the workflow built here.

## Chat workflow (record immediately)

When Pete says he is in a room (with phone/watch/tablet), record the
label in the same turn, before replying:

- HA service `irk_enrollment.ground_truth_label` with
  `{text: "I'm in the upstairs/library with my phone and watch"}`,
  or explicit `{room: <area_id>, devices: ["phone", "watch"]}`.
- Until the release containing this is installed, append to
  `~/workspace/irk-ground-truth/labels.jsonl` (one JSON object per
  line: ts ISO, room text, devices, note) and import later.
- Unknown room name: ask Pete which room. Never guess.
- "Left / outside / done" closes the dwell. Otherwise dwell end is
  inferred from the next label.

Reply confirms room + devices + time in one line. No calibration
math in the moment.

## Retrospective compare + fit

`irk_enrollment.ground_truth_report` (service or websocket
`irk_enrollment/ground_truth_report`):

1. Dwell intervals from labels (30 s settle trim, 15 s tail trim,
   60 s minimum usable dwell).
2. Join to the IRK observation log by device (phone/watch/tablet
   matched to tracked device labels).
3. Per room: classifier accuracy, Bermuda area accuracy, samples.
4. Per proxy: same-room / same-floor / cross-floor median distance,
   heard rate, sample counts.
5. Fit suggestions (review-only):
   - Horizontal RSSI offset: shift so same-room median distance
     moves to 12 ft. `delta = 10*n*log10(median/12)`, n = Bermuda
     attenuation (3.0), clamped ±15 dB per fit.
   - Vertical attenuation: cross-floor sightings reporting closer
     than 10 ft (one floor) get
     `10*n*log10(10/median)`, clamped 0..15 dB. Pete's tablet case
     (4 ft reported, 10 ft true vertical) fits +11.9 dB.
   - Minimum 20 joined samples; confidence by weakest sample count.

Apply only after Pete reviews the table:
websocket `irk_enrollment/ground_truth_apply` with
`{suggestions, approved: true}`. Apply merges into locating-config
proxy adjustments and saves through the normal path (horizontal
offsets write through to Bermuda `rssi_offsets`).

## Does HA already gather retroactive data? (verified Dec 16 2026)

Yes, partially:

| Source | What | Depth verified | Limits |
|---|---|---|---|
| HA recorder, Bermuda `distance_to_<proxy>` per device | Debounced distance ft, ~10 s points (4,913 points/24 h for attic) | From Dec 12 2026 (Bermuda setup); recorder default purge 10 days not yet binding | Distance only, no per-proxy RSSI; unknown when not heard |
| HA recorder, Bermuda `area` / `floor` / `nearest_scanner` | Area name history (1,596 changes/24 h) | Same | Area is Bermuda's answer, not ground truth |
| HA recorder, Bermuda `nearest_rssi` | RSSI of nearest scanner only (9,320 points/24 h) | Same | Not per-proxy; cannot fit per-proxy offsets alone |
| IRK observation log | Per-proxy raw+debounced ft, heard/absent/offline, belief, Bermuda area, 5 s tick | In-memory ring, 2,000/device ≈ 2.8 h, lost on HA restart | Too short for day-scale label joins |

Gaps / collector needed:

1. Persist the observation log (or raise capacity + periodic
   snapshot to `.storage`) so labels from earlier in the day still
   join after restarts. Until then, run the report within ~2 h of
   labeling, or export observations first.
2. Per-proxy RSSI is not exposed by Bermuda entities; distance is
   the fitting input. RSSI can be approximated by inverting
   Bermuda's log-distance model, but fitting in distance space
   avoids that assumption.
3. Recorder history can backfill distance/area joins for labels
   up to the recorder retention window, but needs an importer
   mapping entity ids to proxies/devices. Worth building only if
   observation-log persistence lands too late for early labels.
4. Watch advertising is sparse; watch labels need longer dwells
   for the same sample count as phone.

## Settings

Stored with labels: settle_s 30, tail_trim_s 15, min_dwell_s 60,
attenuation 3.0, same_room_target_ft 12, cross_floor_min_ft 10,
min_samples 20, max_delta_db 15.
