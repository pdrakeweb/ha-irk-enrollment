# IRK House Map format — specification

**Format name:** `irk-house-map` · **Version:** 1.0.0 · **Encoding:** JSON (UTF-8)
**Suggested filename:** `<house>.housemap.json` · **Schema:** [`schema.json`](schema.json)
(JSON Schema draft 2020-12) · **Sample:** [`sample-house.json`](sample-house.json)
(all geometry placeholder) · **Validator:** [`validate_map.py`](validate_map.py)
· **Emitter guide:** [`quest3-emitter-guide.md`](quest3-emitter-guide.md)

Status: design, 2026-12-15. Nothing in Home Assistant reads this yet; no HA
changes are proposed by this document. It is the contract between three
parties that do not share code:

1. **Emitter** — Pete's Quest 3 app (built with Claude) that scans the house
   and writes the map; later, hand edits or other importers.
2. **Classifier** — the IRK enrollment extension in HA, complementing Bermuda:
   room classification, adjacency-aware transition priors, calibration spots.
3. **UI** — a 2D floor-plan view with device dots + uncertainty, proxy
   positions, and calibration spots.

Design centre of gravity: **rooms and transitions are the product; geometry
serves them.** The classifier output is a room label with confidence, not
coordinates (see `../room-triangulation-design.md`). The map therefore makes
rooms, doors, adjacency, proxies, and calibration spots first-class and
keeps walls as RF-relevant segments — it is deliberately not a CAD/BIM model,
not a mesh, and not a drawing.

## 1. Why a new format (research summary)

Existing formats were reviewed 2026-12-15. None carries the combination this
project needs — room polygons + traversable adjacency + RF attenuation
classes + BLE proxy identity/position + calibration spots + HA area mapping —
and several are far heavier than a Quest app should emit or an HA integration
should parse. What each does well was borrowed explicitly.

| Format | What it is | Why not adopt wholesale | What we borrow |
|---|---|---|---|
| GeoJSON (RFC 7946, Aug 2016) | JSON geospatial features; WGS 84 lon/lat degrees; polygon = array of closed linear rings, exterior CCW / holes CW (right-hand rule) | Coordinates are geographic degrees, not local meters; no floors, doors, adjacency, proxies, or versioning semantics for a house | Closed-ring polygons, CCW exterior / CW holes, `[x, y]` position arrays, foreign-member extension idea (here: `x-` fields) |
| OpenStreetMap Simple Indoor Tagging (2014–) | Tagging schema: `indoor=room/area/corridor/wall` areas, `level=*` per element, doors as shared nodes between rooms | A tagging convention over a global geo database, not a self-contained file; no RF, proxy, or calibration concepts; level is a tag, not an elevation | Rooms/corridors/areas as distinct kinds; every element bound to a level; door = the connection between exactly the rooms it joins; `indoor=area` (no walls) → our `open_area` / `virtual_boundary` |
| IFC / buildingSMART (IFC 4.3, ISO 16739-1:2024) | Full BIM object model: `IfcProject → IfcSite → IfcBuilding → IfcBuildingStorey → IfcSpace`, walls/doors/openings as typed objects with property sets and GlobalIds | Enormous schema (EXPRESS/STEP encoding), construction semantics we don't need, no BLE/RF/calibration model, unreasonable for a Quest emitter and an HA-side parser | Spatial hierarchy (floor → space), stable object identity across revisions, spaces as volumes associated to a storey with elevation, openings as first-class objects hosted between spaces |
| Sweet Home 3D `.sh3d` | ZIP containing `Home.xml` (since v5.3; older files Java-serialized `Home`) + furniture models/textures; levels, walls, rooms in centimetres | A furnishing/design project file: furniture, textures, cameras; no adjacency graph, RF classes, proxy identity, or HA mapping; ZIP+XML is heavier to emit/validate than one JSON file | Level/elevation model, wall segments with thickness, room outlines as polygons — and a cautionary tale: two parallel serializations (`Home` + `Home.xml`) is exactly the drift a single canonical JSON avoids |
| glTF 2.0 (Khronos) | Runtime 3D asset delivery; JSON + binary buffers; right-handed, +Y up, meters, radians | A mesh/scene format: rooms would be unnamed geometry; no semantics for doors, transitions, areas, calibration. The Quest app may *also* export glTF for 3D viewing — as a companion, not the map | Meters, explicit handedness/axis declaration, JSON-with-schema discipline. Axis choice deliberately differs (see §3) |
| HA floorplan (ha-floorplan) | SVG drawing + YAML rules binding SVG element ids to HA entities, CSS styling | Presentation only: the SVG *is* the data, in drawing coordinates; nothing machine-readable about rooms, adjacency, or RF; every house hand-draws its own | The lesson that UI wants stable ids to bind to — our room/proxy ids are that binding; the panel can render SVG from this map instead of the map being an SVG |
| HA areas/floors (core) | Areas = logical grouping of devices/entities matching physical rooms; areas assigned to floors; floors have a numeric level; area registry exposes `id`, `name`, `floor_id`, aliases | Logical grouping only — no geometry at all. But it is the namespace classifier output must land in | `ha_area_id` / `ha_floor_id` mapping fields, floor `level` convention (basement −1, main 0, …), name hints for resolution. Areas belong to the user; the map references, never creates |
| Matter / Thread (CSA) | Matter: IP smart-home application layer (devices, clusters, semantic tags incl. location/area/level namespaces, Matter 1.4.1 namespaces doc 2025-03-17). Thread: low-power IP mesh transport | Neither defines house geometry: no rooms-as-polygons, doors, adjacency, or floor plans in the public material reviewed. Thread is a radio mesh, not a map | Semantic-tag thinking for room function; nothing structural. If Matter area tags ever need mapping, `x-matter-*` extension fields are the place |
| Bermuda (HA custom integration) | BLE room presence: proxies assigned to HA areas, nearest-scanner area/distance/floor per device; 2D trilateration/map explicitly "not yet a thing" in its wiki | It is the thing we complement, not a format. Its model is scanner→area, with no geometry or adjacency | Proxy identity keyed by scanner source (MAC), not display name; area/floor vocabulary; the gap this format fills is precisely Bermuda's missing map |

**JSON vs alternatives.** YAML was rejected: no schema tooling as strong as
JSON Schema, indentation-sensitive hand edits, and HA/Quest/Claude all emit
JSON natively. Protobuf/CBOR were rejected: binary opacity hurts hand
inspection, diffing in git, and Claude-authored emission; a house map is
kilobytes. GeoJSON-as-container was rejected (degrees, feature soup) while
its ring conventions were adopted. A ZIP bundle (map + mesh + textures, SH3D
style) is a possible v2 *packaging*, with this JSON as the manifest inside —
not needed until a mesh companion exists.

### Sources (accessed 2026-12-15 EST)

- GeoJSON, RFC 7946 (Aug 2016): <https://www.rfc-editor.org/info/rfc7946>
- OpenStreetMap, Simple Indoor Tagging (created 2014):
  <https://wiki.openstreetmap.org/wiki/Simple_Indoor_Tagging>
- buildingSMART IFC 4.3, spatial composition / `IfcSpace`:
  <https://standards.buildingsmart.org/IFC/DEV/IFC4_3/HTML/concepts/Object_Composition/Aggregation/Spatial_Composition/content.html>,
  <https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcSpatialStructureElement.htm>
- Sweet Home 3D file format (SH3D = ZIP, `Home.xml` since 5.3):
  <https://www.sweethome3d.com/support/forum/viewtopic.php?t=8431>
- glTF 2.0 specification, §3.4 coordinate system and units:
  <https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html>
- ha-floorplan: <https://github.com/pkozul/ha-floorplan>
- Home Assistant areas / area registry:
  <https://www.home-assistant.io/docs/organizing/areas>,
  <https://contributors.home-assistant.io/core/integrations/area-registry/>
- Matter semantic tag namespaces 1.4.1 (2025-03-17) and Matter FAQ:
  <https://csa-iot.org/wp-content/uploads/2025/05/23-31936-004_matter-1-4-1-standard-namespaces.pdf?ver=1762804125>,
  <https://csa-iot.org/all-solutions/matter/matter-faq/>
- Bermuda wiki: <https://github.com/agittins/bermuda/wiki>
- JSON Schema draft 2020-12 (published 2022-06-16):
  <https://json-schema.org/draft/2020-12>
- Meta Quest Unity coordinate conversion (native right-handed vs Unity
  left-handed): <https://developers.meta.com/vr/reference/unity/v78/class_o_v_r_extensions/>
- 2.4 GHz wall attenuation typical values (two independent compilations;
  ranges disagree, which is the point — §7):
  <https://ondaluxheatmap.com/articles/wall-attenuation-by-material/>,
  <https://applied-ee.github.io/ee-notebook/docs/radio-rf/propagation/indoor-vs-outdoor-propagation/>

## 2. File structure

Top level (required: `format`, `schema_version`, `metadata`,
`coordinate_system`, `floors`, `rooms`; the rest default to empty):

```json
{
  "format": "irk-house-map",
  "schema_version": "1.0.0",
  "metadata": { "...": "§4" },
  "coordinate_system": { "...": "§3" },
  "floors": [ "..." ],
  "rooms": [ "..." ],
  "walls": [ "..." ],
  "openings": [ "..." ],
  "transitions": [ "..." ],
  "proxies": [ "..." ],
  "calibration_spots": [ "..." ]
}
```

Two conformance **profiles**:

- **Minimal** — metadata, coordinate system, floors, rooms. Enough to render
  a floor plan and name rooms. A Quest emitter must produce at least this.
- **Full** — minimal plus non-empty `walls`, `openings`, `transitions`,
  `proxies`, `calibration_spots`. This is what the classifier wants.
  `validate_map.py --profile full` enforces it.

Every object in every array carries: `id` (stable slug,
`^[a-z0-9][a-z0-9_-]*$`, unique within its array; globally unique
recommended), `placeholder` (boolean, §9), and may carry `notes` and `x-`
extension fields (§8). Unknown non-`x-` fields are schema errors — that is
deliberate typo-catching for emitters; forward compatibility is handled by
versioning (§10), not by silently accepting anything.

## 3. Coordinate system

Fixed for all of major version 1 — declared in the file so a reader never
has to guess, but not negotiable per-file:

- **Units:** meters (`"units": "m"`). Round to 3 decimals (mm) at most;
  2 decimals (cm) is honest scan precision.
- **Handedness:** right-handed.
- **Axes:** `+x` = right on the floor plan, `+y` = up on the floor plan
  (toward the back of the house as drawn; north if the emitter aligns it),
  `+z` = up. A room polygon is therefore plain 2D plan coordinates
  `[x, y]`, and a 3D point is `[x, y, z]` with **z = absolute elevation in
  the map frame**, never height-above-floor. (Height above floor is
  `z − floor.elevation_m`; storing absolute z is what makes cross-floor
  geometry and stair waypoints unambiguous.)
- **Origin:** `(0, 0, 0)` is wherever the emitter put it, described in
  `coordinate_system.origin.description` precisely enough to re-find
  physically ("inside face of SW corner of main floor, finished floor").
  Recommended: a main-floor corner at finished-floor surface, so main-floor
  z ≈ 0–3, basement negative, attic positive. `origin.anchor_room_id` names
  the room containing/nearest the origin.
- **`frame_id`:** UUID identifying this exact origin+orientation. **Any**
  origin move or axis rotation — e.g. a fresh Quest scan that re-anchors —
  mints a new `frame_id`. Calibration data, proxy positions, and spots are
  only meaningful within one frame; consumers must refuse to mix frames
  without an explicit transform. This is the single most important rule for
  keeping calibration valid across rescans.
- **`north_offset_deg`:** optional bearing of `+y`, degrees clockwise from
  true north; `null` if unknown. Never guess — nothing in v1 needs north.
- **Angles:** degrees. `yaw_deg` is counter-clockwise from `+x` viewed from
  above (standard math convention in the x/y plane).

Why Z-up instead of glTF/Unity Y-up: the primary consumers are a 2D plan UI
and room polygons. Z-up makes polygons `[x, y]` in drawing order, winding
checks trivial, and floor elevation a single z. Y-up would make every room
polygon an `[x, z]` pair — a permanent source of transposition bugs in
hand-written and Claude-written code. Conversion at the emitter boundary is
one documented formula (§11, emitter guide), paid once, instead of a tax on
every consumer forever.

## 4. Metadata

| Field | Meaning |
|---|---|
| `map_id` | UUID for this house map; stable across all revisions |
| `name` | Human name ("Pete's house") |
| `revision` | Monotonic integer, +1 on every published edit (not semver; `schema_version` versions the format, `revision` versions this house) |
| `created_at`, `updated_at` | ISO 8601 date-times with offset |
| `placeholder` | `true` if *any* geometry in the file is placeholder (§9) |
| `source.app`, `source.app_version`, `source.device` | Emitter identity, e.g. Quest app name/version, "Quest 3" |
| `source.method` | `scan` \| `manual` \| `import` \| `placeholder` \| `mixed` |
| `notes` | Free-form |

Privacy: a floor plan with proxy/calibration positions is sensitive household
data. The format carries no address, no geolocation, and no occupant data by
design; keep it that way in `notes`/`x-` fields, and treat the file like a
house key diagram when sharing.

## 5. Floors and rooms

**Floor:** `id`, `name`, `level` (integer sort key: basement −1, main 0,
upstairs 1, attic 2 — HA floor convention), `elevation_m` (finished-floor z),
optional `ceiling_height_m`, `ha_floor_id` (exact HA floor registry id or
`null`), `slab_attenuation_class` + optional `slab_attenuation_db_estimate`
(the floor/ceiling assembly above this floor, for cross-floor RF priors),
`placeholder`, `notes`.

**Room:** `id`, `name`, `floor_id`, `polygon`, `placeholder`, plus optional:

- `kind`: `enclosed` (default), `open_area` (no walls on some sides —
  OSM `indoor=area`), `corridor`, `stairwell`, `closet`, `garage`,
  `exterior`, `virtual` (a logical zone with a polygon but no physical
  space; excluded from connectivity checks).
- `function`: free-form purpose ("kitchen", "bedroom") for display/icons.
- `ha_area_id`: exact HA area registry id, or `null` if unmapped. **Never
  synthesize one from the name** — HA generates ids, and a guessed id that
  happens to collide is worse than `null`. `ha_area_name_hint` carries the
  expected area name so a human or the HA side can resolve it.
  Many rooms → one HA area is allowed (open-plan split) with a validator
  warning, because classifier output merges in HA. One room → many areas is
  not representable; split the room instead.
- `ceiling_height_m`, `label_position` (`[x, y]` where the UI puts the room
  name/device dot anchor; default: polygon centroid).

**Polygon:** `{ "exterior": [[x, y], ...], "holes": [[[x, y], ...]] }`.
Rings are **closed** (first point repeated last, ≥ 4 points), exterior
**counter-clockwise viewed from above**, holes clockwise — GeoJSON
right-hand rule. Holes model stairwell voids, chimney chases, etc. Named
`exterior`/`holes` instead of GeoJSON's nested coordinate arrays: one less
level of nesting for an emitter author to get wrong, same geometry.
Adjacent rooms should **share the exact edge coordinates** (same numbers,
reversed order) rather than each tracing its own near-miss line — shared
edges are what make overlap checks, boundary proxies, and door placement
exact instead of fuzzy. Rooms on the same floor must not overlap in area;
the validator warns (shared edges/corners are fine).

## 6. Walls, openings, transitions

These three are separate concepts and must not be conflated:

- A **wall** is an RF/physical barrier segment. It says nothing about
  whether a person can pass.
- An **opening** is a hole in a wall (door, archway, window). It says where
  passage/light/RF leaks, and which rooms it joins.
- A **transition** is a traversable edge in the adjacency graph. It is what
  the classifier's transition prior and any path logic consume.

**Wall:** `id`, `floor_id`, `start`/`end` (`[x, y]` segment; split the
segment around openings rather than drawing through them), `kind`
(`exterior` | `interior` | `partition` | `virtual_boundary` — a plan line
with no physical wall, attenuation `open`), `attenuation_class` (§7),
optional `attenuation_db_estimate`, `thickness_m`, `z_bottom_m`/`z_top_m`
(absolute; default floor elevation to ceiling), `side_a_room_id` /
`side_b_room_id` (nullable; `null` = exterior/unknown — this pair is the
RF-adjacency record: rooms that hear each other through a wall even with no
door), `material`, `placeholder`, `notes`.

**Opening:** `id`, `floor_id`, `kind` (`door` | `open` | `archway` |
`window` | `gate` | `hatch` | `stair_opening`), `start`/`end` segment in
the shared wall, `connects_room_ids` (exactly 2, or exactly 1 with
`exterior: true` for a door/window to outside), `exterior`, optional
`wall_id` (host wall if the emitter tracks it; `null` when walls are split
around the opening), `sill_height_m` / `header_height_m` (above the floor),
`normally_closed` (a usually-shut door attenuates more and transitions
slower), `attenuation_class`, `placeholder`, `notes`.
A window is an opening but never a transition; the validator errors if a
transition references one.

**Transition:** `id`, `from_room_id`, `to_room_id`, `kind` (`door` |
`open` | `stair` | `hatch` | `elevator` | `exterior` | `virtual`),
`traversal_cost`, `placeholder`, plus optional `bidirectional` (default
`true`; `false` for one-way oddities), `opening_id` (the opening used, or
`null` for stairs/hatches spanning floors), `distance_m` (path length
through the opening/stair), `typical_seconds`, `waypoints`
(`[[x, y, z], ...]` path polyline, mainly for stair rendering/UI),
`notes`.

Rules that matter:

- **Transitions are explicit and authoritative.** Consumers must not infer
  traversability from shared walls or touching polygons. Two bedrooms
  sharing a wall with no door have wall RF-adjacency and *no* transition —
  the sample map includes exactly this case. Conversely every door/open
  opening that a person uses should have a matching transition whose
  endpoints equal the opening's `connects_room_ids` (validator warns on
  mismatch).
- **`traversal_cost` is a dimensionless relative penalty** for transition
  priors — not seconds, not meters. Suggested scale: open/archway 0.5,
  door 1, exterior door 1.5, stair 3, hatch 4. A classifier can use e.g.
  `exp(-cost)` as an unnormalized prior weight for "device moved to that
  room in one window" vs staying. `typical_seconds`/`distance_m` carry the
  physical quantities separately if known.
- Stair/hatch/elevator transitions connect rooms on different floors;
  door/open transitions connect rooms on the same floor. The validator
  warns when that pattern is violated (split-level houses may legitimately
  warn).

## 7. RF attenuation classes

Walls, openings, and floor slabs carry an `attenuation_class`: a coarse
prior for 2.4 GHz (BLE) loss crossing that barrier once, roughly
perpendicular. Typical published values disagree by several dB between
compilations and real walls vary with thickness, moisture, studs, and
embedded metal — so the format stores a **class**, with an optional
`attenuation_db_estimate` override, and consumers must treat both as priors
that calibration data overrides, never as measurements.

| Class | Typical 2.4 GHz prior | Use for |
|---|---|---|
| `open` | 0 dB | Archway, open plan, virtual boundary |
| `glass` | ~2–3 dB (low-E/coated: 10–20 dB — use `metal` or an explicit estimate) | Plain glazing, glass partition |
| `light_partition` | ~1–4 dB | Hollow door, cubicle/office partition |
| `drywall` | ~3 dB | Standard stud + drywall interior wall |
| `insulated_drywall` | ~3–6 dB | Insulated interior wall, exterior wall assembly |
| `masonry` | ~6–10 dB | Brick, concrete block |
| `concrete` | ~10–18 dB | Poured/reinforced concrete |
| `metal` | ≥ 20 dB, reflective | Metal door/panel, foil-backed insulation, low-E glass |
| `wood_floor` | ~4–10 dB | Wood joist floor/ceiling assembly (slab class) |
| `concrete_floor` | ~10–20 dB | Concrete slab between floors |
| `unknown` | — | Emitter could not tell; consumer uses its own default |

### Consumer geometry priors (irk_enrollment 0.9.0)

The HA consumer may derive weak calibration priors from measured
(non-placeholder) room polygons, floors, proxy positions, and
calibration spots. Representative points are calibration spots when
present, otherwise deterministic interior polygon samples. For each
room/proxy/spot it computes 3D physical distance, wall/opening and
floor-slab crossings, expected Bermuda distance from editable scale,
path-loss, and attenuation estimates, plus wide log-distance variance
and detection probability. These are pseudo-evidence only: influence
is capped beside measured calibration, measured windows dominate as
they accumulate, and geometry alone cannot confirm a room. Placeholder
origin/room/floor/proxy/spot objects block affected rows; placeholder
walls/openings are ignored. Import dry-run must show the computed
table and blocked rows before apply.

## 8. Proxies and calibration spots

**Proxy:** `id` (stable map id for this proxy *position/role*), `name`,
`position` (`[x, y, z]` absolute), `placeholder`, plus:

- `ha_scanner_id`: the exact HA Bluetooth scanner source identity (usually
  the proxy MAC as reported in advertisement callbacks / Bermuda), or
  `null` while unmapped. **This is the join key to live data.** Display
  names change and stale names linger in registries; scanner source is
  identity. `aliases` records former/other names ("Kitchen Bluetooth
  Gateway") for human debugging only — consumers must not join on aliases.
  Keeping `id` separate from `ha_scanner_id` means replacement hardware in
  the same spot keeps the map id while the scanner id changes (and that
  change is visible in the diff, which is when recalibration should be
  considered).
- `ha_device_id`, `ha_area_id`: HA registry ids or `null`.
- `room_id`, `floor_id`: where it sits (nullable only for boundary proxies).
- `boundary` + `boundary_room_ids`: set when the proxy sits on/near a room
  boundary so nearest-room attribution is ambiguous by design (the living
  room/kitchen tablet). The validator requires the point to actually be
  near the named rooms, and errors on a non-boundary proxy outside its
  declared room.
- `orientation`: `yaw_deg` (facing direction, CCW from `+x` from above),
  `pitch_deg`, `notes` — antenna pattern direction, for future scoring.
- `mount`: `ceiling` | `wall` | `shelf` | `counter` | `floor` |
  `usb_host` | `unknown`.
- `antenna`: `type`, `gain_dbi`, `notes` (e.g. "big external antenna").

**Calibration spot:** `id`, `room_id`, `position` (`[x, y, z]`; z = device
height during the dwell, absolute), `label` ("couch arm", "kitchen
counter"), `placeholder`, optional `floor_id`, `kind` (`center` | `corner`
| `occupied` | `boundary` | `doorway` | `other`), `dwell_seconds`
(recommended dwell; 60 s matches the phase-1 calibration protocol),
`notes`. The validator errors if a spot lies outside its room — a mislabeled
dwell poisons that room's model. Spots are *places to stand*, not stored
measurements; measurements live in the classifier's calibration storage,
keyed by room/spot id and `frame_id`.

## 9. Placeholder semantics

`placeholder: true` means "this object's geometry/values are invented or
unverified — do not calibrate, classify, or navigate against them as if
measured." Rules:

- Every object carries the flag; `metadata.placeholder` is `true` if any
  object is placeholder. There is no "mostly real" — per-object flags say
  which parts are real (e.g. real proxy names, placeholder positions).
- Unknown values are `null` (ids, north, gain) or `unknown` enum, never
  plausible-looking inventions. An invented HA area id or MAC is a bug, not
  a placeholder.
- Consumers should surface placeholder state in UI (hatched rooms, badge)
  and the validator aggregates placeholder objects into one warning.
- Clearing a flag is a claim: geometry was measured/verified in the current
  `frame_id`.

## 10. Extensions and versioning

**Extensions:** any object may carry fields prefixed `x-`, namespaced by
owner: `x-quest3-room-uuid`, `x-ha-...`, `x-matter-...`. Consumers must
ignore `x-` fields they don't understand and **preserve them on round-trip
rewrite** (an HA-side editor must not strip the Quest app's data, and vice
versa). `x-` fields must never change the meaning of core fields; if a
consumer needs an `x-` field to interpret the map correctly, that field
belongs in the core spec and a version bump.

**Versioning:** `schema_version` is semver for the format.

- **Patch** (1.0.x): documentation/clarification, no file changes.
- **Minor** (1.x.0): additive optional fields/enum values. A 1.0 consumer
  reading a 1.1 file must not crash: ignore unknown `x-` fields, treat
  unknown enum values as `unknown`, warn on unknown core fields. Emitters
  should write the oldest minor version that expresses their data.
- **Major** (2.0.0): breaking change (axis/unit/meaning changes). Consumers
  reject unknown majors with a clear error. This schema's pattern pins
  major 1; a v2 ships a new schema file alongside, and migration is a
  documented transform (emitter guide §7), never silent reinterpretation.
- `metadata.revision` versions the house, not the format (§4). Ids are
  stable across revisions (§12); deleted ids are never reused.

## 11. Coordinate conversion reference

Emitter-side conversions into the map frame (full procedure in the emitter
guide):

- **Unity / Quest (left-handed, Y-up, meters):** choose origin `O` and yaw
  `θ` = angle from Unity `+X` to map `+x`, measured toward Unity `+Z`.
  For a Unity point `P`: `dx = P.x − O.x`, `dz = P.z − O.z`,
  `x = dx·cosθ + dz·sinθ`, `y = −dx·sinθ + dz·cosθ`, `z = P.y − O.y`.
  With `θ = 0` this is `map = (P.x, P.z, P.y)` relative to origin. The
  handedness flip is inherent (Unity left-handed, map right-handed);
  verify with one known asymmetric corner — if the plan is mirrored, the
  sign of `y` (equivalently `θ`) is wrong, and polygon winding warnings
  from the validator are the tell.
- **glTF (right-handed, Y-up, meters):** if map `+y` is glTF `−Z`
  (glTF front faces `+Z`), `map = (x, −z, y)` relative to origin.
- **Sweet Home 3D:** centimetres → divide by 100; level elevation becomes
  floor `elevation_m` offset; verify plan-axis direction against a known
  corner before trusting `y` sign.
- **GeoJSON export** (if ever needed for external tools): only meaningful
  with a surveyed origin lat/lon + `north_offset_deg`; local meters →
  degrees is a projection step outside this format. Do not store degrees
  in map fields.

## 12. Identity and stability rules

1. Room/floor/proxy/spot ids are **stable identity**, chosen once as
   readable slugs (`living_room`, `ble_proxy_tablet`). Renaming changes
   `name`, never `id`. Calibration data and HA mappings key on ids.
2. A room that is split: keep the original id on the part that keeps the
   name/function, mint a new id for the other part, note the split.
   A merged room keeps one predecessor id; the other is retired, not reused.
3. Moving a proxy: same proxy `id`, new `position`, `revision` +1 — and
   expect recalibration. Replacing hardware: same `id` if same spot/role,
   new `ha_scanner_id`.
4. Rescan with a new origin: new `frame_id`, all coordinates rewritten,
   ids unchanged. Consumers keyed to the old frame must re-derive.
5. `map_id` never changes for the same house, even across a full rescan.

## 13. Validation

Two layers, both required before a map is trusted:

1. **Schema** (`schema.json`, draft 2020-12): types, required fields,
   enums, id patterns, closed-object typo-catching with `x-` escape.
2. **Semantic** (`validate_map.py`, stdlib-only prototype implementing the
   schema subset used here plus): duplicate ids; dangling references;
   polygon closure, winding (warning), zero area, self-intersection;
   same-floor room overlap (warning — shared edges OK); door/opening room
   pairing (2 rooms, or 1 + exterior); transition/opening consistency and
   window-transition error; proxy inside its room or explicit boundary
   flag near the named rooms; calibration spot inside its room; floor
   level/elevation ordering and z-span sanity (warnings); transition-graph
   connectivity (warning); aggregated placeholder / unmapped-HA-id
   warnings.

Exit codes: `0` valid (warnings allowed), `1` errors (or warnings under
`--strict`), `2` unreadable/unparseable input. Error messages name the
object, the field, and the fix, because the reader is often Claude
iterating on emitter code.

## 14. Consumer notes (classifier + UI)

- **Classifier:** rooms are the label set; `ha_area_id` maps the winning
  room to HA. Transitions give the movement prior; walls/openings/slabs
  give RF-leakage priors between wall-adjacent rooms (including
  non-traversable pairs via wall side rooms). Boundary proxies must not be
  treated as evidence for either boundary room by proximity alone.
  Placeholder geometry must not seed priors silently — warn or refuse.
- **UI:** render per floor (`level` order), rooms from polygons, walls as
  segments, openings as gaps/door swings, proxies as markers (boundary
  proxies on the edge), calibration spots as dwell targets, device dot at
  label/centroid of the winning room with uncertainty shown as
  runner-up room shading/ring — not a fake-precise point. A dot position
  inside a room is display layout, not a coordinate estimate, unless a
  future trilateration phase earns it.
- **Round-trip:** preserve unknown `x-` fields and object order where
  practical; bump `metadata.revision` and `updated_at` on any rewrite.

## 15. Open questions / future work

- Mesh companion (glTF) packaging and room↔mesh-node binding via `x-`
  fields; revisit if the Quest app exports 3D.
- Surveyed origin (lat/lon) + north for GeoJSON/OSM export.
- Per-wall measured attenuation learned from calibration, written back as
  `attenuation_db_estimate` with provenance in `x-` fields.
- Multi-building (barn/garage apartment) — likely one map per building with
  `exterior` transitions, or a v2 `buildings` level; not in v1.
- Whether HA-side storage is a file in `.storage`, an upload in the panel,
  or both — phase-2 decision, format-neutral.
