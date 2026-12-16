# Dual-mode custom proxy + IRK capture

Proxy normally, timed IRK capture on button press, automatic return to
proxy. No OTA swap to switch, no manual mode toggle, no server involved.

## Behavior

| State | LED | Image | Advertising | Exit |
|---|---|---|---|---|
| Proxy (normal) | Solid green when ready; blinking green while booting/returning | `atom-lite-dual-proxy.yaml` | None | Button press |
| Capture window | Solid red when ready; blinking red while booting/switching to capture | `atom-lite-dual-capture.yaml` | On, 5 min max | Button press, capture success + 15 s, or expiry |

- Button/HA toggle: blink target color for 1.2 s, set boot partition, reboot; boot blinks current-mode color until Wi-Fi connects and ready delay passes, then solid. Button press in proxy:
  advertising starts when NimBLE syncs. Proxy pauses for the window.
- Button press in capture: set boot partition to proxy image, reboot.
- Capture success: `esphome.irk_captured` event, 15 s grace for HA to
  create the Private BLE entry, then reboot to proxy.
- Expiry: reboot to proxy. Window is the `capture_window` substitution
  in the capture YAML (default 300 s from boot, so advertising time is
  window minus boot/connect time).
- HA entities both images: `Firmware Mode`, `Capture Window Active`,
  `Capture Window Remaining`, `Toggle Capture Window` button, Mode
  Button, Mode LED. Proxy image also publishes `Status` = `proxy mode`
  and a `BLE Advertising` switch that refuses ON, so HA cannot start
  capture advertising without the physical button (HA toggle button is
  the same action, for Pete's own use). Capture-only entities (profile
  select, name text, IRK sensors) are unavailable in proxy mode; set
  BLE Profile during a capture window, it persists in NVS.
- Same device name, API key, Wi-Fi secrets in both images: one HA
  ESPHome entry, one Bluetooth scanner identity.

## Why two images, not one, not simultaneous

Evidence, verified by build attempt on this branch:

- ESPHome `esp32_ble` on ESP32 is Bluedroid (`esp_ble_*`,
  `CONFIG_BT_BLUEDROID_ENABLED`). Tracker and bluetooth_proxy sit on it.
- `irk_capture` is NimBLE (`nimble_port_init`, `ble_store_read_peer_sec`)
  because peer IRK readout needs NimBLE's bond store. Bluedroid's public
  API does not expose a bonded peer's IRK.
- ESP-IDF Kconfig makes the host stack a compile-time choice
  (`components/bt/Kconfig`: "choose Bluetooth host stack", Bluedroid or
  NimBLE). A union image with both stacks compiled in does not build:
  sdkconfig resolves to NimBLE only and Bluedroid headers
  (`esp_gap_ble_api.h`) are absent. Simultaneous in one boot would
  require rewriting the proxy (scan + GATT client + HA proxy protocol)
  on NimBLE. That remains possible future work; it is a new stack to
  secure and maintain, not a config change.
- Two OTA partitions already exist on the ATOM. Putting one image in
  each and switching boot partition on button press gives the exact
  user experience with stock, proven stacks on both sides.

## Security analysis

- Bond isolation: capture bonds are NimBLE RAM-only
  (`CONFIG_BT_NIMBLE_NVS_PERSIST` off upstream, bond store cleared on
  capture boot, peer bond deleted after capture). Proxy GATT bonds live
  in Bluedroid's store in the other image and are never read by capture
  code. The stores never coexist.
- Roles/slots: capture image compiles NimBLE peripheral+broadcaster
  only, `MAX_CONNECTIONS 1`; it cannot scan or connect out. Proxy image
  keeps 3 active connection slots; no capture code runs there.
- Advertising exposure: only inside the button-opened window, 5 min
  max, auto-off by reboot to proxy. Just Works pairing unchanged from
  upstream; physical-presence window is the mitigation.
- Failure default: wrong install order is detected at boot (running
  partition equals other_partition) and logged as an error. A failed
  partition switch stays in the current image instead of reboot loop.
  Power-cycle returns to whichever image last set boot partition; if
  that is capture, the window timer returns it to proxy.
- Update hazard: OTA from a running image writes the other partition,
  overwriting its partner. Updating either image means reinstalling
  both in order (capture, then proxy) with the install script. Do not
  OTA a single image on its own.

## Ceremony integration

1. Press the ATOM button. Red LED, `Firmware Mode` = capture.
2. Start the ceremony in IRK Enrollment, pair inside the window.
   `Capture Window Remaining` is the budget.
3. Success returns to proxy by itself. Failure: press again for a
   fresh window. HA cannot extend the window remotely.

Integration follow-up (not in this branch): `start_ceremony` should
check `Firmware Mode` / `Capture Window Remaining` and fail fast with
"press the station button" instead of timing out in proxy mode.

## Install, rollback

Operator script: `esphome/install-dual-mode.ps1`. It OTAs the capture
image first, then the proxy image (boots to proxy).
Manual equivalent, in this order:

```powershell
esphome.exe run atom-lite-dual-capture.yaml --device irk-capture.local
esphome.exe run atom-lite-dual-proxy.yaml --device irk-capture.local
```

USB recovery: same commands with `--device COMx`, same order.
Rollback: OTA `atom-lite-irk-capture.yaml` alone (capture-only station)
or any single image; partition switching simply stops being used.

## Hardware test checklist (Pete)

1. Install script completes; blinking green during boot, solid green when ready; Firmware Mode proxy.
2. Bermuda sees office scanner; phone/watch distances populate.
3. Button: blinking red, then solid red when ready; Firmware Mode capture, remaining counts down,
   scanner absent from Bermuda during window.
4. Ceremony pair succeeds; station returns to proxy by itself;
   scanner back in Bermuda.
5. Button, then button again: immediate return to proxy.
6. Button, wait out window: auto-return to proxy.
7. Proxy mode BLE Advertising switch ON refused; Status proxy mode.
