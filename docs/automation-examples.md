# Automation examples — room triangulation (shadow)

Date: 2026-12-15. Status: **shadow / experimental contract. Notify, log,
and helper writes only. No physical-state actions.**

These examples consume the classifier surface specified in
[`research-ha-surface.md`](research-ha-surface.md) §1–§2 and built per
[`afk-integration-plan-2026-12-15.md`](afk-integration-plan-2026-12-15.md)
step 6. Bermuda remains authoritative for presence/area until the
promotion gate in §6 passes and Pete explicitly promotes the classifier
out of shadow. Nothing here turns anything on or off, locks anything, or
sets climate — that is deliberate, and it stays true after promotion
until a separate decision says otherwise.

Calibration and the walk test that feed the gate:
[`calibration-and-walk-test.md`](calibration-and-walk-test.md).

## 1. The shadow contract these examples assume

Entity IDs below (`sensor.pete_phone_room`, …) are **examples**. HA
generates the real IDs from device + entity name at first registration
and may add an area prefix; pick your entities in the UI or substitute
your IDs. Blueprints (§4) exist precisely so IDs are selected, not typed.

| Surface | Example ID | State / payload |
|---|---|---|
| Room sensor | `sensor.pete_phone_room` | HA area name, or `unknown` when no room is defensible. Never `not_home`. Attributes include `area_id`, `floor_id`, `model`, `source: classifier`; shadow attributes may add `status` (`known`/`between`/`unknown`/`outside`), `credible_set`, `runner_up_room`, `bermuda_area`, `agrees_with_bermuda`, `shadow: true` |
| Confidence sensor | `sensor.pete_phone_room_confidence` | Integer 0–100, unit `%`. A temperature-softened posterior, **not** a calibrated probability until walk-test calibration says so |
| Floor sensor | `sensor.pete_phone_floor` | Floor name or `unknown` |
| Proxies heard | `sensor.pete_phone_proxies_heard` | Count of proxies with a fresh debounced distance |
| Last seen | `sensor.pete_phone_last_seen` | Timestamp of newest accepted Bermuda sample |
| Transition event entity | `event.pete_phone_room_transition` | Timestamp of last published transition; `event_type` is `entered`, `exited`, or `transition` (mutually exclusive — one physical move, one event) |
| Bus mirror | `irk_enrollment_event` | Same payload as the event entity, plus `event_kind`. For template-heavy automations |

Event payload fields the examples use: `transition_id` (dedupe key),
`from_room` / `to_room`, `from_area_id` / `to_area_id` (stable key —
match on this when you can), `confidence`, `runner_up_room`,
`reason` (`classifier` / `away` / `stale` / `low_confidence` /
`uncalibrated` / `refit` / `proxy_loss`), `adjacent`
(`true`/`false`/`null`; `null` = adjacency unknown, never guessed),
`dwell_seconds`, `proxies_heard`, `bermuda_area`,
`agrees_with_bermuda`, `credible_set`, `status`, `shadow`.

Contract rules that shape every example:

- **Trigger on the event entity _or_ the bus mirror, not both.** Both
  fire for the same move. If you truly need both routes, dedupe on
  `transition_id` (e.g. store the last handled ID in an `input_text`
  helper and condition on it changing).
- **Events fire on published (confirmed) state change only**, after
  classifier hysteresis / event-layer confirmation (entry ≥ 0.75 held
  10–20 s, minimum dwell 30–60 s). Raw posterior crossings never fire.
  A restored event timestamp after restart is inert — automations
  trigger on change.
- **`unknown` ≠ `unavailable`.** `unknown` = no defensible room (stale,
  away, low confidence, uncalibrated). `unavailable` = platform not
  running. Examples treat both as "do not act", but log them distinctly.
- **Confidence units are pinned (0.6.0).** Event `confidence` and
  the room-confidence sensor are percent (0–100);
  `confidence_probability` carries the 0–1 belief alongside so the
  unit is never ambiguous. Examples written before 0.6.0 normalized
  defensively; that is no longer needed.
- **Shadow attributes are experimental.** `status` / `credible_set`
  may be absent on early builds. Templates below fall back to
  room + confidence + runner-up when they are missing, so an example
  degrades to "less precise", never to "wrong room, confidently".

## 2. Flap guards — apply all of them

The known hard case is a boundary seat (couch on the living-room /
kitchen line): belief can legitimately sit near 50/50 for an hour.
The event layer should emit nothing then, and automations add a
second, independent layer of guards so a single bad minute cannot
notify, log-spam, or flip a helper:

| Guard | Where | Starting value |
|---|---|---|
| Sustain (`for:` on the state trigger) | Automation | 30 s for notify; 60 s for helper mirrors |
| Confidence floor | Condition on confidence sensor | `above: 70` (notify); `above: 60` (log-only) |
| Status is `known` (when the attribute exists) | Template condition | Reject `between` / `unknown` / `outside` for room-specific actions |
| Fresh data | Template condition on `last_seen` age | `< 180 s` (matches the stale threshold) |
| At least 2 proxies heard | Numeric condition | `above: 1` — a 1-proxy fix is a credible set, not a room |
| Physical moves only | Event condition | `reason == 'classifier'` (excludes `refit`, `proxy_loss`, …) |
| Cooldown | `mode: single` + optional `input_datetime` last-fired helper | ≥ 5 min between repeat notifications for the same room |

Tune from walk-test data, not by feel. If an example fires while Pete
is stationary, that is a flap-rate data point for the gate in §6 —
log it, do not just raise thresholds until it stops.

## 3. Automation examples

### 3.1 Room entered, sustained and confident → persistent notification

```yaml
alias: "Room (shadow): Pete phone in Kitchen — notify only"
description: >-
  Shadow classifier. Notify/log/helper only; no physical-state actions.
  Bermuda remains authoritative until promotion.
mode: single
triggers:
  - trigger: state
    entity_id: sensor.pete_phone_room   # example id; pick yours
    to: "Kitchen"
    for: "00:00:30"
conditions:
  - condition: numeric_state
    entity_id: sensor.pete_phone_room_confidence
    above: 70
  - condition: numeric_state
    entity_id: sensor.pete_phone_proxies_heard
    above: 1
  - condition: template
    value_template: >-
      {% set status = state_attr('sensor.pete_phone_room', 'status') %}
      {{ status is none or status == 'known' }}
  - condition: template
    value_template: >-
      {{ (now() - states.sensor.pete_phone_last_seen.last_changed)
         .total_seconds() < 180 }}
actions:
  - action: persistent_notification.create
    data:
      notification_id: room_shadow_kitchen
      title: "Room estimate (shadow)"
      message: >-
        Pete phone: Kitchen at
        {{ states('sensor.pete_phone_room_confidence') }}% confidence,
        {{ states('sensor.pete_phone_proxies_heard') }} proxies heard.
        Shadow only — Bermuda is authoritative.
```

Notes: a fixed `notification_id` replaces the previous notification
instead of stacking. The `status` condition passes when the attribute
does not exist yet (early shadow builds) and enforces `known` once it
does.

### 3.2 Transition event → logbook, disagreements only

The shadow-period job is auditing classifier vs Bermuda. Log only the
interesting rows:

```yaml
alias: "Room (shadow): log classifier/Bermuda disagreements"
mode: single
triggers:
  - trigger: event
    entity_id: event.pete_phone_room_transition
    event_type: transition
conditions:
  - condition: template
    value_template: >-
      {{ trigger.event.data.agrees_with_bermuda == false
         and trigger.event.data.reason == 'classifier' }}
actions:
  - action: logbook.log
    data:
      name: "Room classifier (shadow)"
      entity_id: sensor.pete_phone_room
      message: >-
        {{ trigger.event.data.from_room }} →
        {{ trigger.event.data.to_room }}
        (confidence {{ trigger.event.data.confidence }},
        dwell {{ trigger.event.data.dwell_seconds }}s,
        adjacent {{ trigger.event.data.adjacent }});
        Bermuda said {{ trigger.event.data.bermuda_area }}.
```

Drop the `agrees_with_bermuda` condition to log every confirmed
transition during the walk test; restore it for the soak period so
the logbook stays readable.

### 3.3 Bus mirror → helper + log (template-heavy route)

Use this route instead of §3.2 when one automation serves several
devices or matches on `area_id`. Do not run both routes for the same
device without `transition_id` dedupe (§1).

```yaml
alias: "Room (shadow): bus mirror to helper"
mode: queued
max: 10
triggers:
  - trigger: event
    event_type: irk_enrollment_event
    event_data:
      shadow: true        # stops matching on its own after promotion
conditions:
  - condition: template
    value_template: >-
      {{ trigger.event.data.event_kind in ['entered', 'transition']
         and trigger.event.data.reason == 'classifier'
         and trigger.event.data.to_area_id == 'kitchen' }}
  - condition: template
    # Dedupe: ignore a transition_id this automation already handled.
    value_template: >-
      {{ trigger.event.data.transition_id | string
         != states('input_text.room_shadow_last_transition_id') }}
actions:
  - action: input_text.set_value
    target:
      entity_id: input_text.room_shadow_last_transition_id
    data:
      value: "{{ trigger.event.data.transition_id }}"
  - action: input_boolean.turn_on
    target:
      entity_id: input_boolean.room_shadow_pete_in_kitchen
  - action: logbook.log
    data:
      name: "Room classifier (shadow)"
      message: >-
        Bus: {{ trigger.event.data.from_room }} →
        {{ trigger.event.data.to_room }}
        ({{ trigger.event.data.transition_id }}).
```

Helpers used (`input_text.room_shadow_last_transition_id`,
`input_boolean.room_shadow_pete_in_kitchen`) are created once in
Settings → Devices & services → Helpers. Helper writes are the
ceiling of what shadow automations may do. Note the helper above is
a *tracked-device* mirror — a phone on the couch is not a person in
the kitchen — and it needs a matching `exited`/other-room automation
(or the blueprint in §4, which handles both directions) before it
means anything on a dashboard.

The `shadow: true` match is intentional: when Pete promotes the
classifier, this automation stops firing instead of silently
becoming authoritative. Promotion includes reviewing every shadow
automation by hand (§6).

### 3.4 Stale data → notification

Uses `last_seen`; no `data_age` entity needed (it is disabled by
default because it writes forever).

```yaml
alias: "Room (shadow): Pete phone data stale"
mode: single
triggers:
  - trigger: template
    value_template: >-
      {{ states('sensor.pete_phone_room') not in ['unknown', 'unavailable']
         and (now() - states.sensor.pete_phone_last_seen.last_changed)
             .total_seconds() > 900 }}
actions:
  - action: persistent_notification.create
    data:
      notification_id: room_shadow_stale
      title: "Room estimate stale (shadow)"
      message: >-
        No fresh Bermuda distance for Pete phone in 15 minutes.
        Last room: {{ states('sensor.pete_phone_room') }}.
        Check proxy health (tablet backgrounded?) before trusting it.
```

A stale proxy is excluded from scoring, not counted as absence
evidence — but a stale *device* means the room sensor is coasting on
diffusion and its confidence should be decaying toward `unknown`.
If it is not, that is a bug to report, not a threshold to tune.

## 4. Blueprint — reusable room-entered mirror (helper + log)

Save as `blueprints/automation/irk_enrollment/room_entered_shadow.yaml`
in the HA config directory (HACS does not auto-install blueprints;
import or copy it manually). Entity inputs are picked in the UI, so
no example entity ID is ever trusted. Actions are fixed to a helper
write plus a logbook entry — there is no action-selector input, so
the blueprint cannot be pointed at a physical device.

```yaml
blueprint:
  name: "Room (shadow): entered-room helper mirror"
  description: >-
    Shadow classifier only. When the room sensor reports the chosen
    room, sustained and above the confidence floor, turn on a helper
    and log it; when it leaves that room, turn the helper off and log
    it. Notify/log/helper only — this blueprint performs no
    physical-state actions. Pick the Room sensor and Room confidence
    sensor on the Room classifier device.
  domain: automation
  input:
    room_sensor:
      name: Room sensor
      selector:
        entity:
          domain: sensor
    confidence_sensor:
      name: Room confidence sensor
      selector:
        entity:
          domain: sensor
    room_name:
      name: Room name
      description: Exact HA area name, as the room sensor reports it.
      selector:
        text: {}
    min_confidence:
      name: Minimum confidence (%)
      default: 70
      selector:
        number:
          min: 0
          max: 100
          step: 1
          unit_of_measurement: "%"
    sustain:
      name: Sustain before acting
      default:
        hours: 0
        minutes: 0
        seconds: 30
      selector:
        duration: {}
    helper:
      name: Helper to mirror into
      description: input_boolean created in Settings → Helpers.
      selector:
        entity:
          domain: input_boolean

variables:
  room_sensor: !input room_sensor
  confidence_sensor: !input confidence_sensor
  room_name: !input room_name

mode: single

triggers:
  - trigger: state
    entity_id: !input room_sensor
    to: !input room_name
    for: !input sustain
    id: entered
  - trigger: state
    entity_id: !input room_sensor
    from: !input room_name
    for: !input sustain
    id: left

actions:
  - choose:
      - conditions:
          - condition: trigger
            id: entered
          - condition: numeric_state
            entity_id: !input confidence_sensor
            above: !input min_confidence
          - condition: template
            value_template: >-
              {% set status = state_attr(room_sensor, 'status') %}
              {{ status is none or status == 'known' }}
        sequence:
          - action: input_boolean.turn_on
            target:
              entity_id: !input helper
          - action: logbook.log
            data:
              name: "Room classifier (shadow)"
              message: >-
                {{ room_name }} at
                {{ states(confidence_sensor) }}% confidence
                (sustained, helper on).
      - conditions:
          - condition: trigger
            id: left
        sequence:
          - action: input_boolean.turn_off
            target:
              entity_id: !input helper
          - action: logbook.log
            data:
              name: "Room classifier (shadow)"
              message: >-
                Left {{ room_name }}; now
                {{ states(room_sensor) }} (helper off).
```

Blueprint input selectors cannot filter by translation key, so the
description names the exact entities to pick. One automation per
(device, room, helper) triple; the helper name should say
"tracked-device" or "shadow" so nobody mistakes it for occupancy.

## 5. Template sensor — between / unknown, said honestly

The room sensor publishes one room or `unknown`. The belief layer
knows more: a 90% credible set and a status. This template sensor
renders that honestly for dashboards and notify text — "Between
Kitchen / Living Room" instead of a coin-flip room name. It is a
display sensor; automations that need a decision should condition on
room + confidence + status directly (§2), not parse this string.

Add under `template:` in `configuration.yaml` (or a package):

```yaml
template:
  - sensor:
      - name: "Pete phone room display (shadow)"
        unique_id: pete_phone_room_display_shadow
        state: >-
          {% set room = states('sensor.pete_phone_room') %}
          {% set conf = states('sensor.pete_phone_room_confidence')
                        | float(0) %}
          {% set status = state_attr('sensor.pete_phone_room', 'status') %}
          {% set credible = state_attr('sensor.pete_phone_room',
                                       'credible_set') or [] %}
          {% set runner = state_attr('sensor.pete_phone_room',
                                     'runner_up_room') %}
          {% if room == 'unavailable' %}
            unavailable
          {% elif status == 'outside' %}
            Outside / unseen
          {% elif status == 'between' and credible %}
            Between {{ credible | join(' / ') }}
          {% elif status == 'unknown' or room == 'unknown' %}
            Unknown
          {% elif status is none and conf < 50 %}
            Unknown
          {% elif status is none and conf < 70 and runner %}
            Between {{ room }} / {{ runner }}
          {% else %}
            {{ room }}
          {% endif %}
        attributes:
          shadow: true
          status: >-
            {{ state_attr('sensor.pete_phone_room', 'status')
               or 'not_published' }}
          credible_set: >-
            {{ state_attr('sensor.pete_phone_room', 'credible_set')
               or [] }}
          confidence: >-
            {{ states('sensor.pete_phone_room_confidence') }}
          runner_up_room: >-
            {{ state_attr('sensor.pete_phone_room', 'runner_up_room') }}
          bermuda_area: >-
            {{ state_attr('sensor.pete_phone_room', 'bermuda_area') }}
          agrees_with_bermuda: >-
            {{ state_attr('sensor.pete_phone_room',
                          'agrees_with_bermuda') }}
```

Fallback logic when `status`/`credible_set` are not published yet:
confidence < 50 → `Unknown`; 50–70 with a runner-up → `Between …`;
otherwise the room name. Those cut-offs mirror the published-state
rules (publish ≥ 50%) and the `known` threshold (top-1 ≥ 0.70,
singleton credible set); they are display heuristics, not a second
classifier.

## 6. Dashboard card — entities + markdown, no custom cards

Stock Lovelace only. Paste into a dashboard view's YAML:

```yaml
type: vertical-stack
cards:
  - type: markdown
    title: "Room classifier (shadow)"
    content: >-
      **{{ states('sensor.pete_phone_room_display_shadow') }}**
      at {{ states('sensor.pete_phone_room_confidence') }}% confidence
      ({{ states('sensor.pete_phone_proxies_heard') }} proxies heard).
      Bermuda: {{ state_attr('sensor.pete_phone_room', 'bermuda_area')
      or '—' }}.
      Shadow only — Bermuda is authoritative.
  - type: entities
    title: "Pete phone — classifier vs Bermuda"
    entities:
      - entity: sensor.pete_phone_room
        name: "Classifier room"
      - entity: sensor.pete_phone_room_display_shadow
        name: "Display (between/unknown aware)"
      - entity: sensor.pete_phone_room_confidence
        name: "Confidence"
      - entity: sensor.pete_phone_floor
        name: "Floor"
      - entity: sensor.pete_phone_proxies_heard
        name: "Proxies heard"
      - entity: sensor.pete_phone_last_seen
        name: "Last seen"
      - entity: event.pete_phone_room_transition
        name: "Last transition"
      - entity: input_boolean.room_shadow_pete_in_kitchen
        name: "Kitchen helper (shadow mirror)"
```

The markdown card is the honest one-line summary; the entities card
is the audit trail. If the two ever disagree, the template sensor
(§5) is wrong or stale — check its fallbacks before trusting either.

## 7. Promotion gate — leaving shadow

Promotion is Pete's explicit decision, per device. All of the
following, in order; no step substitutes for another:

1. **Calibration complete** for every room the device is expected in:
   ≥ 8 windows/room minimum, target 3 spots × 60 s (18 windows/room)
   per [`calibration-and-walk-test.md`](calibration-and-walk-test.md).
2. **Adjacency confirmed by Pete** for the rooms in scope — no
   placeholder edges, no map-suggested edge stored as fact without
   confirmation. Unknown pairs stay unknown.
3. **Labeled walk test reported per room** (ground truth = Pete's
   timestamped room log, never the classifier), meeting the
   acceptance gates in the calibration doc §7 — headline: confirmed
   accuracy ≥ 90% in proxy-adjacent rooms, flap < 1 confirmed
   event/hour stationary at the couch, median transition latency
   ≤ 45 s, 90% credible-set coverage within 85–95%, zero impossible
   confirmed transitions that are not logged as unmodelled.
4. **Proxy health clean**: all expected proxies heard within the
   last hour; no proxy offline/backgrounded during the walk test.
5. **Shadow soak**: 1–2 weeks alongside Bermuda with the §3.2
   disagreement log running; Pete spot-checks disagreements.
   Sustained kNN/Bayes disagreement or a rising unmodelled-transition
   count resets this step.
6. **Pete enables "Publish room entities"** for the device (per-device
   opt-in; entities appear only then) and reviews every shadow
   automation: `shadow: true` matches removed deliberately, flap
   guards re-tuned from walk-test numbers, helpers renamed out of
   `room_shadow_*` only where the mirror is now trusted.
7. **Physical-state actions are a separate, later decision.** Passing
   this gate promotes the *signal*. Any automation that drives the
   house needs its own design and approval, with the flap guards in
   §2 as the floor, not the ceiling.

Until step 6: Bermuda is authoritative, examples here stay
notify/log/helper, and any automation found doing more than that is
a bug.
