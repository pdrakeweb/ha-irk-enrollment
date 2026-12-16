# Watch enrollment paths

## Proven now

| Device | Profile | Pairing surface |
| --- | --- | --- |
| Galaxy / Wear OS watch | Heart Sensor | Gear Tracker II app on the watch, Devices, pair `IRK Capture` |
| Apple Watch | Heart Sensor | Settings, Bluetooth, Health Devices, `IRK Capture` |
| Android phone | Keyboard | Bluetooth settings, pair `Logitech K380` |
| iPhone / iPad | Heart Sensor | Bluetooth settings, pair `IRK Capture` |

Gear Tracker II is by LimeGreenV. Install it from the Play Store on
the watch (Wi-Fi or LTE), or from the Play Store on the phone by
choosing the watch as the install device. Open it on the watch,
allow Bluetooth / nearby-devices permission if asked, go to
Devices, scan, and pair `IRK Capture`. Remove the sensor in Gear
Tracker II after capture.

## Native Galaxy attempt (try first, unverified)

Upstream irk-capture notes some Android watches pair without the
app. The wizard therefore presents a native attempt first: watch
Settings, Bluetooth, look for `IRK Capture`. Galaxy Watch usually
filters BLE sensors out of that list, so absence is expected on
many models; Gear Tracker II is the fallback. Native enrollment is
not claimed to work on any specific watch until it is observed.

Samsung Health Accessories is phone-side: pairing there bonds the
phone, not the watch, so it cannot enroll the watch. Galaxy
Wearable and SmartThings Find are proprietary phone/watch
management paths and do not expose generic BLE sensor pairing.
Native cycling-sensor pairing exists only on certain models (for
example Galaxy Watch Ultra2 with a recent Samsung Health app) and
would need a cycling-profile station.

## Experimental, not available

- Reverse pairing: the station as BLE central initiates bonding to
  watch advertisements. Upstream lists this as unsupported; it
  needs station firmware work and hardware testing.
- Classic Bluetooth (BR/EDR) headphones pairing with CTKD
  (Cross-Transport Key Derivation): the Bluetooth specification
  requires identity address and IRK distribution when privacy and
  CTKD are used, so a dual-mode station could in theory capture a
  watch IRK from the native audio pairing flow. The current
  ESP32/ESPHome station cannot do this: ESP-IDF does not support
  CTKD (closed as won't-do). A Linux BlueZ dual-mode station or a
  BTstack/Zephyr-based station are the candidate hardware paths.
  Each needs implementation and testing with the actual watch
  before the wizard can offer it.
- BLE Audio / Hearing Access and Fast Pair: not available on the
  ESP32-PICO-D4 station (BLE 4.2, no isochronous channels), and
  neither watch OS documents generic pairing of that kind.

## Private BLE validation

Private BLE Device validates a captured IRK by seeing the device
broadcast a resolvable private address in range of a Bluetooth
proxy. The capture station is not a proxy. If validation cannot
see the device, the integration retries for up to 2 minutes and
notifies the owner to wake the device, remove the sensor from
Gear Tracker II if used (a connected sensor can suppress
advertising), and move near a proxy. A byte-reversed form of the
captured key is tried once, validation-gated, in case a stack
reports the key little-endian. The final outcome records the flow
error code (for example `private_ble_validation_failed:irk=...`)
so format failures and not-visible failures are distinguishable.
An all-zero key is rejected before the flow: it means no identity
key was distributed.

## Stale bond after a failed validation (observed 2026-12-16)

Galaxy Watch Ultra, Gear Tracker II: first capture landed and
Private BLE validation failed with `irk=irk_not_found` after the
full retry signal sample (both byte orders tried). Subsequent ceremonies
showed a memorized `IRK Capture` in Gear Tracker II; tapping it
errored and no capture event fired while the station advertised.
Renaming the station to `IRK HR 7F3A` and reverting did not fix
it. This is a stale Android bond / memorized profile mismatch
after the station identity refreshes between ceremonies.

Recovery: remove the device in Gear Tracker II, forget
`IRK Capture` in watch Bluetooth settings if listed, toggle
Bluetooth, restart Gear Tracker II, scan fresh. If the memorized
entry survives removal, clear the app storage or reinstall Gear
Tracker II, and restart the watch.

A unique advertised name per ceremony would avoid the memorized
profile collision, but the station firmware advertises a fixed
name per profile and the integration cannot rename it; that needs
ESPHome component support. Until then, validation retry without
recapture (15-minute in-memory hold) avoids needing a second
pairing after a not-visible failure.
