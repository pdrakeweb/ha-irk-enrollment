# Quest 3 emitter guide — writing `irk-house-map` files

Audience: whoever (Claude) is building Pete's Quest 3 house-scan app. This is
the exact contract for the map file the app must emit so the Home Assistant
side (room classifier + floor-plan UI) can consume it. Full rationale:
[`SPEC.md`](SPEC.md). Machine contract: [`schema.json`](schema.json).
Worked full example: [`sample-house.json`](sample-house.json) — **all its
geometry is placeholder**; copy its shape, never its numbers.
Validator: [`validate_map.py`](validate_map.py) (stdlib Python 3).

## 0. Copy-paste brief (hand this to Claude verbatim)

> Add an export to the Quest 3 house-scan app that writes one JSON file in
> the `irk-house-map` format, `schema_version: "1.0.0"`, per
> `docs/map-format/SPEC.md` + `schema.json` + this guide. Coordinates are
> meters, right-handed, Z-up: +x right on the floor plan, +y up on the
> floor plan, +z up; z is absolute elevation in the map frame. Emit floors,
> rooms (closed CCW polygons viewed from above, shared edges with identical
> coordinates), walls as segments split around openings with an RF
> attenuation class, openings (door/open/window) naming the two rooms they
> join, explicit transitions (door/open/stair/hatch) with traversal_cost,
> BLE proxy positions (ha_scanner_id null unless you truly know the HA
> scanner MAC — never guess an id), and calibration spots. Ids are stable
> slugs that never change across rescans; a new scan origin means a new
> coordinate_system.frame_id UUID with all coordinates rewritten. Unknown
> values are null; unmeasured geometry is placeholder:true. Validate every
> export with validate_map.py --profile full and fix all errors before
> showing the user a success state.

## 1. Coordinate conventions (non-negotiable)

- Meters. Round to 3 decimals max (2 is honest). Never feet/centimetres.
- Right-handed, Z-up: `+x` plan-right, `+y` plan-up, `+z` up.
- Room polygon points are `[x, y]`. Proxy/spot/waypoint points are
  `[x, y, z]`, z = **absolute elevation in the map frame** (main floor
  ≈ 0–3, basement negative, attic positive if origin is main-floor level).
  Not height-above-floor.
- Origin: pick a physical, re-findable point — recommended inside face of a
  main-floor corner at finished-floor surface — and describe it in
  `coordinate_system.origin.description`. Set `origin.anchor_room_id`.
- `frame_id`: new UUID whenever origin/orientation changes (every fresh
  scan session that re-anchors). Same frame reused only if you can prove
  the transform is identical (persisted spatial anchor + same origin math).
- `north_offset_deg`: null unless actually measured. Never guess.
- Angles in degrees; `yaw_deg` counter-clockwise from `+x` viewed from above.

### Unity → map conversion

Unity is left-handed Y-up; the map is right-handed Z-up. Choose origin `O`
(a Unity point) and yaw `θ` = angle from Unity `+X` to map `+x`, measured
toward Unity `+Z` (θ = 0 if plan-right is Unity +X and plan-up is Unity +Z):

```csharp
// Unity (left-handed, Y-up, meters) -> irk-house-map (right-handed, Z-up)
static double[] ToMap(Vector3 p, Vector3 origin, double thetaDeg)
{
    double t = thetaDeg * Math.PI / 180.0;
    double dx = p.x - origin.x, dz = p.z - origin.z;
    return new[] {
        Math.Round(dx * Math.Cos(t) + dz * Math.Sin(t), 3),   // x plan-right
        Math.Round(-dx * Math.Sin(t) + dz * Math.Cos(t), 3),  // y plan-up
        Math.Round(p.y - origin.y, 3)                          // z up, absolute
    };
}
// Polygon points: take [0] and [1] of ToMap(...).
```

Sanity check before first export: pick one asymmetric known feature (an
L-shaped room, a door near one corner) and confirm the plan is not mirrored.
Mirroring = wrong sign on y/θ; the validator's winding warnings on every
room are the usual tell. Fix the transform, not the polygons.

## 2. Deriving the map from a scan

Work in this order; each step feeds the next.

1. **Floors first.** Group scanned spaces by floor plane height. One
   `floors[]` entry per storey: `level` basement −1, main 0, upstairs 1,
   attic 2; `elevation_m` = finished-floor z in map frame;
   `ceiling_height_m` if measured; `ha_floor_id: null` (HA side resolves).
   Slab class: `wood_floor` unless you know it's concrete
   (`concrete_floor`); `unknown` is acceptable.
2. **Rooms.** One `rooms[]` entry per enclosed/open space (MRUK room /
   Scene API room anchors, or your own segmentation). Polygon = floor
   outline projected to `[x, y]`, simplified (Douglas–Peucker ε ≈ 0.03 m),
   snapped to a 0.01 m grid, **closed** (first point repeated last),
   **counter-clockwise viewed from above**. Name rooms with the user
   ("Living Room"); `function` = lowercase purpose; `ha_area_id: null`,
   `ha_area_name_hint` = the name as Pete has it in HA if known.
   `kind`: `enclosed` normally; `open_area` for open-plan zones,
   `corridor`, `stairwell`, `closet`, `garage`, `exterior`.
   - **Shared edges:** where two rooms share a wall, both polygons must use
     the *identical* coordinates along that edge (reversed order). Snap
     near-identical vertices (≤ 0.02 m) to one value. This is what makes
     boundary detection and overlap checks exact.
   - **Open plan:** split living/kitchen-style zones at the natural line
     (counter edge, beam) into two `open_area` rooms sharing an edge, plus
     a `virtual_boundary` wall on that edge (attenuation `open`) and an
     `open` transition. Do not merge them into one room if HA treats them
     as separate areas.
   - Holes (stairwell void inside an outline): `polygon.holes`, clockwise.
3. **Walls.** Wall anchors → segments `[x, y]`–`[x, y]` on their floor,
   **split around door/window openings** (two segments, gap where the
   opening is). Set `kind` (`exterior`/`interior`/`partition`),
   `attenuation_class` by construction if known (`drywall` default
   interior, `insulated_drywall` exterior, `masonry`/`concrete` if
   scanned/known, else `unknown`), `thickness_m` if measured,
   `side_a_room_id`/`side_b_room_id` = rooms either side (`null` =
   outside). Side rooms matter: they record RF adjacency through walls
   with no door.
4. **Openings.** Door anchors → `kind: "door"` segment across the doorway
   in the shared wall; cased openings/archways → `open`/`archway`;
   windows → `window` (RF leak, never a transition). `connects_room_ids` =
   the two rooms the opening joins — determine by which room polygons lie
   within ~0.3 m on each side of the segment midpoint; a door to outside
   is one room + `exterior: true`. If you cannot determine both rooms,
   ask the user in-app; do not emit a one-room interior door.
   `normally_closed: true` for doors usually shut (bedrooms, bathrooms).
5. **Transitions (adjacency graph).** Emit one explicit edge per way a
   person moves between rooms: `door`/`open` matching each usable opening
   (`opening_id` set, endpoints = the opening's rooms), `stair`/`hatch`
   between floors (`opening_id: null`, `waypoints` along the stair if
   known), `exterior` for entrance doors if an exterior room exists.
   `traversal_cost`: open 0.5, door 1, exterior 1.5, stair 3, hatch 4.
   **Never infer a transition from a shared wall alone** — adjoining
   bedrooms with no door get no edge. If the graph leaves a room
   unreachable, that's a scan/segmentation bug or a sealed room: surface
   it to the user, don't invent a door.
6. **Proxies.** BLE proxy positions are user-placed (tap/point at the
   device in passthrough, or pick from a list and place on the plan):
   `position` absolute `[x, y, z]`, `room_id`/`floor_id`, `mount`,
   `antenna.notes`. If it sits on a room boundary (tablet between living
   room and kitchen), set `boundary: true`, `room_id: null`,
   `boundary_room_ids: [both]`, position on the shared edge.
   `ha_scanner_id: null` unless the app genuinely knows the HA scanner
   MAC/source — the HA side fills it; a guessed MAC silently joins live
   data to the wrong position. Put the display name in `name`, former
   names in `aliases`.
7. **Calibration spots.** Generate 3 per room where practical — `center`,
   far `corner`, and `occupied` (couch/desk/counter; ask the user to tap
   it) — plus `boundary` spots near boundary proxies. `position` z =
   device height during dwell (~1.0–1.1 m above that floor, absolute),
   `label` human ("couch arm"), `dwell_seconds: 60`. Spots must lie
   inside their room polygon; the validator errors otherwise.
8. **Metadata.** `map_id`: persist per house across exports (store it in
   app state; mint once). `revision`: +1 per export that changes anything.
   `source`: app name/version, device "Quest 3", `method: "scan"` (or
   `mixed` if hand-edited). Timestamps ISO 8601 with offset.
   `placeholder: false` only for geometry actually scanned/verified;
   anything estimated, defaulted, or carried over unverified is
   `placeholder: true`, and `metadata.placeholder: true` if any object is.

Deterministic output: sort arrays by floor level then id, stable key order,
2-space indent. Maps get diffed in git; noisy ordering hides real changes.

## 3. ID stability rules

- Ids are readable slugs minted once: `living_room`, `kitchen`,
  `ble_proxy_tablet`, `door_living_hall`, `cal_living_couch`.
  Pattern `^[a-z0-9][a-z0-9_-]*$`, unique within their array.
- **Persist ids across rescans** (match scanned rooms to previous export by
  name/overlap and reuse ids; ask the user on ambiguity). Calibration data
  and HA area mappings key on these ids — a rescan that renames
  `living_room` to `room_3` destroys both.
- Rename = change `name`, keep `id`. Split room: original id stays with the
  part keeping name/function. Merge: keep one id, retire the other.
  Deleted ids are never reused for a different thing.
- Proxy moved: same `id`, new position. Proxy hardware replaced in same
  spot: same `id`, `ha_scanner_id` updated HA-side.
- New scan origin: ids unchanged, `frame_id` new, all coordinates rewritten.
- Vendor data (MRUK room UUIDs, anchor ids, scan session ids) goes in
  `x-quest3-*` fields on the relevant object — preserved by consumers,
  ignored semantically. Never put vendor ids in core `id` fields.

## 4. Minimal vs full profile

**Minimal** (must): `format`, `schema_version`, `metadata`,
`coordinate_system`, `floors`, `rooms`. Renders a plan; no classifier
priors. Acceptable for a first export milestone only.

**Full** (target): minimal + non-empty `walls`, `openings`, `transitions`,
`proxies`, `calibration_spots`, every room reachable in the transition
graph, every proxy placed (boundary-flagged if applicable), 3 calibration
spots per main room. Validate with `--profile full`.

## 5. Minimal example (valid as-is)

```json
{
  "format": "irk-house-map",
  "schema_version": "1.0.0",
  "metadata": {
    "map_id": "11111111-2222-4333-8444-555555555555",
    "name": "Example house",
    "revision": 1,
    "created_at": "2026-12-15T22:00:00-05:00",
    "updated_at": "2026-12-15T22:00:00-05:00",
    "placeholder": true,
    "source": { "app": "quest3-scan", "app_version": "0.1.0",
                "device": "Quest 3", "method": "placeholder" },
    "notes": "Minimal-profile example; geometry is placeholder."
  },
  "coordinate_system": {
    "units": "m",
    "handedness": "right",
    "axes": { "x": "plan_right", "y": "plan_up", "z": "up" },
    "origin": {
      "description": "Inside face of SW corner of main floor, finished floor",
      "anchor_room_id": "living_room",
      "placeholder": true
    },
    "frame_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
    "north_offset_deg": null
  },
  "floors": [
    { "id": "main", "name": "Main floor", "level": 0, "elevation_m": 0.0,
      "ceiling_height_m": 2.7, "ha_floor_id": null,
      "slab_attenuation_class": "wood_floor", "placeholder": true }
  ],
  "rooms": [
    { "id": "living_room", "name": "Living Room", "floor_id": "main",
      "kind": "enclosed", "function": "living_room",
      "ha_area_id": null, "ha_area_name_hint": "Living Room",
      "polygon": { "exterior": [[0, 0], [5, 0], [5, 4], [0, 4], [0, 0]] },
      "label_position": [2.5, 2], "placeholder": true },
    { "id": "kitchen", "name": "Kitchen", "floor_id": "main",
      "kind": "open_area", "function": "kitchen",
      "ha_area_id": null, "ha_area_name_hint": "Kitchen",
      "polygon": { "exterior": [[5, 0], [9, 0], [9, 4], [5, 4], [5, 0]] },
      "label_position": [7, 2], "placeholder": true }
  ]
}
```

Note the shared edge `x = 5` with identical coordinates in both polygons,
CCW winding, closed rings, `null` HA ids, and `placeholder: true`
throughout. A full export adds `walls`, `openings`, `transitions`,
`proxies`, `calibration_spots` — see `sample-house.json` for every field
in context.

## 6. Validation loop

```sh
python3 validate_map.py house.housemap.json --profile full
echo $?   # 0 valid · 1 errors (or warnings with --strict) · 2 unreadable
```

Run it on every export during development; wire it into the app's export
path if a Python runtime is available, otherwise port the checks or run it
in CI on exported fixtures. Fix errors, read warnings (overlap, winding,
unreachable room, unmapped ids are all real signals). Common failures:

| Validator says | Usual cause | Fix |
|---|---|---|
| ring is not closed | Forgot to repeat first point | Append first point as last |
| winding is CW | Mirrored transform or traced clockwise | Check §1 mirror test; reverse ring if transform is right |
| rooms overlap | Each room traced its own wall line | Snap shared edge to identical coordinates |
| door must connect exactly 2 rooms | Opening room detection failed | Determine both sides (§2.4) or `exterior: true` |
| proxy outside its room | Boundary proxy not flagged, or z/xy transposed | Set `boundary` + `boundary_room_ids`, or fix position |
| calibration spot outside room | Spot generated from room bbox, not polygon | Test point-in-polygon before emitting |
| unknown field `foo` | Typo or vendor field in core | Rename to `x-quest3-foo` |
| room not reachable | Missing door/stair transition | Add the real edge; never invent one silently |

## 7. Versioning and migration

- Emit `schema_version: "1.0.0"` until told otherwise. Minor format bumps
  (1.1.0) are additive: old files stay valid, new optional fields may
  appear. The app must ignore unknown `x-` fields and preserve them if it
  ever re-exports a map it imported.
- A major bump (2.0.0) will ship with a migration transform in this guide;
  the app then either emits v2 or keeps emitting v1 — never emit v1-shaped
  data labeled v2, and never silently reinterpret coordinates.
- `metadata.revision` is the house's version, unrelated to format version:
  increment on every changed export, keep `map_id` constant.
- If a rescan changes the frame, that is a new `frame_id` at the same
  format version — coordinates change, ids and semantics don't. Flag it in
  the export UI: downstream calibration is frame-bound.
