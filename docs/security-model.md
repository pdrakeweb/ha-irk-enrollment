# Security model

## What an IRK is

An Identity Resolving Key is a permanent tracking key for one
device. Whoever holds it can recognize that device's rotating
Bluetooth addresses anywhere, until the device identity rotates.
Treat it like a password that cannot be changed on demand.

## Where the key goes in this project

1. The device shares its IRK with the capture station during BLE
   pairing. The station holds it in RAM and in its bond store until
   reboot; reboot clears pairings and session history.
2. The station fires `esphome.irk_captured` with the IRK, the device
   BLE address, a verification result, and the station device ID.
3. This integration validates the payload and passes the IRK to the
   Private BLE Device config flow in memory only.
4. Private BLE Device stores the IRK in Home Assistant config
   storage. HA admins and backups can recover it. This is inherent
   to the integration and is stated during consent.

The key is never written to this integration's storage, logs,
notifications, or diagnostics. Diagnostics are redacted by
construction and covered by tests.

## Recorder residual risk

Home Assistant's recorder has two relevant behaviors:

- Entity state history: the capture station's key-bearing sensors
  would write the IRK into history on every change. This
  integration disables those entities in the entity registry at
  setup; disabled entities produce no state history. It also calls
  `recorder.purge_entities` for them after each capture to remove
  anything recorded before they were disabled.
- Event history: the recorder stores events, one row per event
  except `state_changed`, which includes `esphome.irk_captured`
  with its full payload. A custom integration cannot add recorder
  exclusions programmatically, and `recorder.purge_entities` only
  purges by entity, domain, or entity glob, not by event type.

Residual risk, stated plainly: with no `configuration.yaml` change,
each capture event payload, including the IRK, remains in the
recorder database until it ages out under `purge_keep_days`
(10 days by default) and the nightly purge runs. Anyone with access
to the recorder database or a backup containing it in that signal sample
can read the key. The Activity panel reads from the same database.

Optional closure, if you accept one YAML block:

```yaml
recorder:
  exclude:
    event_types:
      - esphome.irk_captured
    entity_globs:
      - sensor.irk_capture_*
      - switch.irk_capture_*
      - select.irk_capture_*
      - button.irk_capture_*
      - text.irk_capture_*
```

Merge into an existing `recorder:` section if present, then restart
Home Assistant. Exclusions stop new rows only; existing rows age out
or can be removed with a purge and repack.

Other traces to be aware of: ESPHome device logs during a ceremony
can contain key material. Do not stream or save station logs during
enrollment, and delete any log captures afterward. Do not publish
captures to MQTT retained topics. Do not put IRKs in chat, git,
notes, or screenshots.

## Revocation

Delete the Private BLE Device entry and tracking stops immediately.
The IRK remains valid until the device identity rotates: new
hardware always means a new IRK; factory reset behavior varies by
vendor and is not guaranteed. Re-enrollment after a new device is a
fresh ceremony with fresh consent.
