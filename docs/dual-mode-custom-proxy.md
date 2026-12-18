# Dual-mode custom proxy + IRK capture

Proxy normally, timed IRK capture on button press, automatic return to
proxy. No OTA swap to switch, no manual mode toggle, no server involved.

## Behavior

| State | LED | Image | Advertising | Exit |
|---|---|---|---|---|
| Proxy (normal) | Solid green only with a verified HA API session (state subscription); blinking yellow booting/returning/disconnected | `atom-lite-dual-proxy.yaml` | None | Button press |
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
- Always boot proxy: proxy toggle writes a one-time capture
  authorization flag to NVS; capture boot consumes it immediately.
  Any capture boot without the flag (power cycle, crash, OTA install
  boot) switches straight back to proxy. Normal boots end in proxy.
- HA watchdog (proxy image): HA session state is authoritative, polled
  from the API server (`is_connected_with_state_subscription`), not
  per-client connect hooks — a log/OTA probe client must not read as
  HA. Disconnect blinks yellow; Wi-Fi reconnect nudge with bounded
  exponential backoff 15/30/60/120/240/480 s cap. Final stage follows
  the official ESPHome proxy pattern: `api: reboot_timeout` (official
  default 15 min; proxy image 5 min, capture image 15 min) reboots a
  node no authenticated client reaches, so a wedged network stack
  recovers without a button press. Solid green means HA session live.
- Failure default: a failed partition switch stays in the current
  image instead of reboot loop.
- Update hazard: OTA from a running image writes the other partition,
  overwriting its partner. Updating either image means reinstalling
  both with the install script, proxy first, then capture: the new
  proxy boots as normal duty, then the capture OTA lands in the other
  slot and its flagless install boot returns to proxy at once, leaving
  the pair intact. Capture-first is wrong with always-boot-proxy: the
  capture install boot returns to the old proxy immediately, and the
  following proxy OTA overwrites the new capture slot, leaving two
  proxy images and no capture. Do not OTA a single image on its own.

## Lean images and heap budget (2026-12-17)

The PICO-D4 heap is the binding constraint. Under the DEBUG build the
proxy's heap min free collapsed to 72 B overnight (transient large
allocation, recovered without reboot), and OTA/API handshakes from the
running image closed before responding. The shipped configs are
therefore lean by default:

- INFO logging, 768 B task log buffer, no `debug:` component.
- No fallback AP (without a captive portal it cannot configure
  anything; USB reflash is the recovery path).
- API `max_connections: 8`. 4 starved HA when probe clients held
  slots; 6 exhausted during capture attach on 2026-12-18 when HA
  reconnect retries over a roaming link left half-open slots.
- Wi-Fi `fast_connect: false` in both images. With fast_connect the
  fresh heap-guard boot joined the distant Sunroom AP at -91 to
  -86 dBm instead of the Office AP at -53 to -58 dBm, roamed, and
  HA dropped the encrypted hello one second later (2026-12-18).
  Full scan joins the strongest AP; boot is a few seconds slower.
  A diagnostic Wi-Fi BSSID text sensor makes association visible
  in HA.
- Capture image inlines only the ceremony entities instead of the
  upstream `irk-capture-base` package (which added SNTP, internal
  temperature, wifi_info, uptime, disconnect counters, fallback AP
  and DEBUG logging). Entity names are unchanged, so HA ids are too.
- Heap Free / Heap Min Free / Heap Largest Block / Boot Count / Reset
  Reason / Last Mode Switch Reason stay in both images: cheap template
  sensors, and they are how the next wedge gets diagnosed.
- Fragmentation guard (proxy image): total free heap lies after a
  transient large allocation. On 2026-12-17 heap min free collapsed
  61,168 -> 148 B in one minute while heap free stayed ~79 KB; the
  live HA session kept working, but after HA restarted every new
  API/OTA connection closed in ~0.1 s (no contiguous block for a
  Noise session), and neither the Wi-Fi watchdog nor
  `api: reboot_timeout` fired because the stale subscribed session
  still counted as connected. Only a power cycle recovered it.
  `dual_mode` now checks the largest contiguous internal block every
  10 s in proxy mode (after 3 min uptime); three consecutive readings
  under 10 KB log the heap values, record
  `heap_fragmentation_guard` as the switch reason, and reboot to
  defragment under control instead of waiting to be stranded.
- Verbose diagnosis is an overlay, not the default:
  `atom-lite-dual-proxy-debug.yaml` and
  `atom-lite-dual-capture-debug.yaml` include the lean config and add
  DEBUG logging, the debug component, a 2048 B log buffer, and (proxy)
  the API disconnect / watchdog nudge counters. Return to the lean
  pair for normal duty; debug logging on a BLE proxy is itself a heap
  load (per-advertisement formatting and queueing).

Measured 2026-12-17, ESPHome 2026.10.2, partition 1,835,008 B,
static RAM pool 124,580 B:

| Image | Flash B | Static RAM B |
|---|---:|---:|
| Proxy lean | 1,160,567 | 68,540 |
| Proxy debug overlay | 1,174,031 | 70,020 |
| Proxy previous debug | 1,229,595 | ~70,500 |
| Capture lean | 979,927 | 56,536 |
| Capture debug overlay | 994,427 | 57,912 |
| Capture previous debug | 1,062,231 | ~60,300 |

Static RAM is only part of the win: the larger runtime savings are
the log buffer (-1,280 B), no softAP buffers, fewer API connection
buffers, and INFO instead of per-advertisement DEBUG formatting.
Verify on device via Heap Free / Heap Min Free after install and
again after 24 h; heap min free should stay in the tens of KB.

Install note: OTA from the running pre-lean images closes before
responding with its version, from both slots, even immediately after
a restart. The lean pair therefore lands by USB first
(`install-dual-mode.ps1` order: proxy, then capture OTA), after which
OTA should work from the lean proxy.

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

Routine updates are Stage 1 Muse-driven OTA from Prometheus over
SSH: `esphome/update-dual-mode-ota.ps1` in Prepare/Proxy/Capture
phases with HA verification between phases. Protocol, gates, and
rollback: `docs/stage1-ota.md`. The older operator script
`esphome/install-dual-mode.ps1` OTAs the proxy image first, then the
capture image (whose flagless install boot returns to proxy at
once); keep it only as a manual fallback.
Manual equivalent, in this order:

```powershell
esphome.exe run atom-lite-dual-proxy.yaml --device irk-capture.local
esphome.exe run atom-lite-dual-capture.yaml --device irk-capture.local
```

USB recovery: same commands with `--device COMx`, same order.
Rollback: OTA `atom-lite-irk-capture.yaml` alone (capture-only station)
or any single image; partition switching simply stops being used.

## Hardware test checklist (Pete)

1. Install script completes; blinking yellow during boot, solid green when HA session live; Firmware Mode proxy.
2. Bermuda sees office scanner; phone/watch distances populate.
3. Button: blinking red, then solid red when ready; Firmware Mode capture, remaining counts down,
   scanner absent from Bermuda during window.
4. Ceremony pair succeeds; station returns to proxy by itself;
   scanner back in Bermuda.
5. Button, then button again: immediate return to proxy.
6. Button, wait out window: auto-return to proxy.
7. Proxy mode BLE Advertising switch ON refused; Status proxy mode.
