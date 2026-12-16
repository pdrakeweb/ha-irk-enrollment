# Button/LED dual-mode: investigation

Question: can the ATOM Lite button switch one firmware between IRK
capture and Bluetooth proxy, with LED red for capture and green for
proxy?

## Verdict

Not with ESPHome-native configuration. The button/LED half is easy
and is implemented in both shipped configs (red LED + `Firmware
Mode: capture`, green LED + `Firmware Mode: proxy`, button exposed
to Home Assistant). The firmware-switch half cannot be done by the
button in either config, because each firmware contains only one
BLE stack role set, and a device cannot OTA itself to the other
config without a server handing it the image.

Mode switching today is the OTA swap in
`docs/firmware-size-and-proxy.md`: one `esphome run` command per
direction, same device name/API key/scanner identity, LED color and
`Firmware Mode` sensor confirm which firmware is running after the
reboot. Capture advertising stays off until a ceremony starts it,
in both firmwares (proxy firmware has no capture code at all).

## Why single-firmware mode switch is fork-heavy

Evidence from the pinned irk-capture v1.7.12 component and ESPHome
2026.10.2:

- `irk_capture` declares
  `CONFLICTS_WITH = ["esp32_ble", "esp32_ble_tracker",
  "bluetooth_proxy"]`; ESPHome validation rejects the combination
  before code generation. Removing the declaration is necessary but
  nowhere near sufficient.
- The component compiles NimBLE peripheral+broadcaster only:
  central and observer roles disabled, `MAX_CONNECTIONS 1`,
  security manager legacy+SC, NVS persistence off. A proxy needs
  the opposite: observer scanning plus central GATT connections.
  Unioning roles changes sdkconfig, connection counts, and the
  security posture the capture design depends on (bond table
  cleared per ceremony, no persisted bonds).
- Both sides initialize NimBLE themselves (`irk_capture` directly,
  proxy via `esp32_ble`). ESPHome has no runtime component
  enable/disable: every compiled component's `setup()` runs at
  boot. Gating one stack by an NVS mode flag means patching both
  components' setup paths, entity registration (capture entities
  must not appear in proxy mode and vice versa), and the
  advertisement/GATT callback ownership, then rebooting on toggle
  so only one stack initializes.
- That is a maintained fork of `irk_capture` plus patches against
  ESPHome core BLE components, re-validated for pairing security
  after every upstream release of either. Estimated effort: days
  to first working build, permanent rebase cost after.

Flash is not the blocker: stripped capture is estimated around
1.0 MB and the proxy firmware is smaller; a union image would fit
the 1,835,008-byte OTA partition. IRAM and maintenance are the
blockers. A second ATOM-class board, or the OTA swap, costs less
than one rebase.

## Decision point

If button-switching is still wanted knowing the fork cost, the
sane shape is: fork `irk_capture` only, keep ESPHome proxy
components stock, NVS mode flag read in a patched setup gate,
button long-press toggles flag and reboots, LED red/green as
shipped here. Budget a dedicated build session plus a security
re-check of the pairing flow before any family enrollment uses it.
Until then, OTA swap plus LED/mode-sensor indication is the
supported dual-mode.
