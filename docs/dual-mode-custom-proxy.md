# Dual-mode custom proxy + IRK capture

One ATOM Lite image, two mutually exclusive boot modes. Proxy is
normal duty; capture is a mode you switch into, not a second image
and not simultaneous operation.

## Behavior

|  | Proxy mode | Capture mode |
|---|---|---|
| LED | Green | Red |
| Default | Yes, when no mode is stored | No |
| Bluetooth owner | Custom NimBLE proxy | irk_capture |
| Scanning | Yes, passive until HA requests active | No |
| Active GATT slots | 3 | 0, feature flags report 0 |
| Capture advertising | Refused, switch stays off | Off until ceremony turns it on |
| Capture GATT services | Not registered | Registered, profile per NVS |
| Bermuda scanner | Present, stable public BT MAC | Absent |

- Button short press (under 2 s): LED blinks twice, nothing changes.
  This is the accidental-toggle guard.
- Button long press (2-10 s): mode flips, persists in NVS
  (`irk_dual`/`mode`), device reboots into the other mode.
- HA entities: `Firmware Mode`, `Capture Mode Active`, `Proxy Mode`
  switch, `Toggle Mode` button, `Mode Button`, plus the capture
  entities. `Status` reads `proxy mode` in proxy boots.
- Same device name, API key, Wi-Fi secrets in both modes: one HA
  ESPHome entry. Scanner identity is the public Bluetooth MAC in
  both modes, so Bermuda area assignment survives mode switches
  and reboots.
- Power cycle returns to the persisted mode. There is no timed
  auto-return in the one-image build; long-press back to proxy
  after a ceremony. Advertising exposure is bounded by the
  ceremony switch, not by the mode: capture mode alone does not
  advertise.

## Why a custom proxy

ESP-IDF compiles exactly one Bluetooth host stack per image
(Kconfig choice: Bluedroid or NimBLE). ESPHome's stock proxy is
Bluedroid; irk_capture needs NimBLE's bond store to read a peer
IRK, which Bluedroid's public API does not expose. A union image
with both stock stacks does not build (verified Dec 16, 2026:
sdkconfig resolves to NimBLE and `esp_gap_ble_api.h` is absent).

So `esphome/components/bluetooth_proxy/` is an override component
with the stock component's name, implementing the HA proxy
protocol on NimBLE: raw advertisement forwarding (batch 16, flush
5 Hz), scanner state/mode, and active connections - connect,
disconnect, pair, unpair, clear-cache, service/characteristic/
descriptor discovery, read, write, descriptor read/write, notify
via CCCD, connection params, connections-free. ESPHome's api
component dispatch and DeviceInfo feature flags work unchanged.

Feature flags in proxy mode: passive scan, active connections,
pairing, cache clearing, raw advertisements, state-and-mode,
connection-params. No remote caching: service tables are RAM-only
per connection and rediscovered; clear-cache drops the RAM table.
Legacy version 4 (active + pairing). Capture mode reports flags
0 and legacy version 0, so HA does not register a scanner.

Known limits vs stock proxy, to verify on hardware:

- Scan responses are forwarded unmerged (stock merges them into
  the advertisement). Bermuda RSSI is unaffected; HA device
  identification that needs scan-response data may differ.
- Characteristic reads/writes are single-ATT-operation: values
  longer than MTU-1 do not use read-long/write-long.
- One GATT procedure at a time per connection; a concurrent
  request gets a GATT error instead of queueing.
- Proxy pairings are RAM-only (below) and re-pair after reboot.

## Security analysis

Mutual exclusion is the security argument. Simultaneous
capture+proxy was rejected: a central that can pair and bond must
never share a boot with the capture ceremony.

- One stack owner per boot. Capture mode: the proxy component
  makes no Bluetooth calls, reports no scanner, and cannot scan
  or connect out. Proxy mode: irk_capture skips NimBLE init
  entirely (`dual_mode_gate` in the fork) - no advertising, no
  capture GATT services, advertising/identity/bond actions
  refuse with a log line.
- Bond isolation: `CONFIG_BT_NIMBLE_NVS_PERSIST` off in both
  modes, bond store cleared at every NimBLE init. A captured
  bond/IRK never reaches flash and cannot survive into a proxy
  boot; proxy bonds cannot survive into a capture boot. Cost:
  proxy devices that need bonding re-pair after each reboot.
- Capture unchanged: Just Works + Secure Connections, identity
  key distribution, random static identity with rotation, one
  pairing session, advertising off until the ceremony, bond
  clearing and history behavior as upstream v1.7.12. The fork
  patch adds the gate and, only under `dual_mode_gate`, compiles
  central+observer and sizes the connection pool to 3 (capture
  still uses one connection and never scans).
- Proxy central identity is the public BT MAC (stable scanner
  identity). Active scanning sends scan requests from it, same
  as a stock proxy.
- Advertisement forwarding goes to HA over the encrypted API,
  same exposure as a stock proxy. API encryption key is required
  in the YAML.
- Host-task callbacks never call the API or log per-advertisement;
  bounded queues drop-and-count under flood.

## Sizes (ESPHome 2026.10.2, ESP-IDF 5.5.6, ATOM Lite 4 MB)

| Image | Flash | IRAM | DRAM |
|---|---|---|---|
| One-image dual-mode | 1,117,159 (60.9%) | 108,527 (82.8%) | 61,504 (49.4%) |
| Capture-only (upstream v1.7.12) | 1,101,095 (60.0%) | 108,327 (82.65%) | 59,384 (47.7%) |
| Stock Bluedroid proxy (rollback) | 1,209,779 (65.9%) | 107,307 (81.87%) | 69,556 (55.8%) |

One-image delta over capture-only: flash +16,064, IRAM +200,
DRAM +2,120. The custom proxy is smaller than the stock proxy
image it replaces.

OTA partition is 1,835,008 bytes. IRAM is the binding constraint
on ESP32; the one-image build stays under the 90% line used as a
kill criterion for combined capture/proxy work.

## Install, rollback, recovery

Operator script: `esphome/install-dual-mode.ps1` (headers, step
counters, wait notes). It clones this branch, copies your local
secrets.yaml (values never printed), compiles, and flashes
`atom-lite-dual-mode.yaml` to `irk-capture.local`.

Manual equivalent:

```powershell
cd esphome   # secrets.yaml next to the configs
esphome.exe run atom-lite-dual-mode.yaml --device irk-capture.local
```

USB recovery: same with `--device COMx`, or
`.\install-dual-mode.ps1 -Device COMx`.

Rollback options, in order:

1. Two-image partition pair (stock Bluedroid proxy + authorized
   timed capture window): `.\install-dual-mode.ps1 -Rollback`, or
   OTA `atom-lite-dual-capture.yaml` then
   `atom-lite-dual-proxy.yaml` in that order. Do not OTA one of
   the pair alone; updating either means reinstalling both in
   order. Window rules (Dec 16, 2026 fix for a window that ended
   seconds after the button press): the proxy press writes an NVS
   authorization flag (`irk_dual`/`capture_auth`) before switching
   partitions; the authorized capture boot marks its OTA image
   valid immediately (bootloader rollback is enabled and ESPHome
   safe_mode would otherwise mark it valid only after 60 s, so any
   reboot inside that minute silently rolled back to proxy). The
   window then runs the full 300 s and ends only on a second
   press, a capture success (+15 s), or expiry. The second press
   must be a fresh press: the button is armed only after a stable
   release at least 3 s after capture boot, so the opening press,
   a held button, and bounce cannot end the window. A power-cycle
   boot of the capture partition returns to proxy with or without
   the flag; a software-reset capture boot with no flag is the OTA
   install boot and runs one bounded window so the proxy image can
   land. Crash/watchdog resumes of an authorized window are capped
   at 3 boots. HA entities in both images: `Firmware Mode`,
   `Capture Window Active`, `Capture Authorized`,
   `Capture Window Remaining`, `Toggle Capture Window` (guard
   bypass), `Simulate Mode Button` (physical-button code path,
   guard included, for verification without touching the device).
2. Capture-only station: OTA `atom-lite-irk-capture.yaml` alone.
3. Stock proxy only: any stock bluetooth_proxy config; the ATOM
   stops being a capture station.

Mode note: the persisted NVS mode survives OTA. If the device
boots red after an update, it was left in capture mode;
long-press to return to proxy.

## Ceremony integration

1. Long-press the button. Red LED, `Firmware Mode` = capture.
2. Start the ceremony in IRK Enrollment; it turns `BLE
   Advertising` on for pairing.
3. Long-press back to proxy when done. Scanner returns to
   Bermuda with the same identity and area.

Integration follow-up (not in this branch): `start_ceremony`
should check `Firmware Mode` and fail fast with "long-press the
station button" instead of timing out in proxy mode, where the
advertising switch refuses ON.

## Hardware test checklist (Pete)

Proxy mode:

1. Install; green LED; `Firmware Mode` proxy; HA shows the
   Bluetooth scanner, Bermuda distances populate, area assignable.
2. Reboot; scanner identity and area unchanged.
3. Active connection: HA integration reads/writes a BLE device
   through this proxy (force it by range or by disabling other
   proxies); 3 simultaneous connections hold, 4th is refused and
   connections-free recovers after disconnect.
4. Notify device streams; pairing device pairs, works, and
   re-pairs after a reboot (RAM bonds).
5. 24 h soak: API disconnects, watchdog, advertisement drop
   counter in dump_config, Bermuda distance vs a stock proxy.

Capture mode:

6. Short press: blink only, still proxy. Long press: red LED,
   scanner leaves Bermuda, `Status` not `proxy mode`, advertising
   still off.
7. Ceremony pair (iPhone + Android/watch): IRK captured and
   verified, same success as capture-only firmware.
8. In proxy mode, `BLE Advertising` ON is refused and logged.
9. Long-press back: green, scanner returns, same area.
10. Power cycle in each mode: returns to the same mode.

## Provenance

- `esphome/components/bluetooth_proxy/` - custom NimBLE proxy
  override, this repo.
- `esphome/components/dual_mode/` - mode persistence and toggle;
  also drives the rollback partition pair.
- irk_capture fork: github.com/pdrakeweb/irk-capture branch
  `dual-mode-gate`, based on DerekSeaman/irk-capture v1.7.12,
  pinned by commit in `atom-lite-dual-mode.yaml`. Upstream
  behavior is unchanged when `dual_mode_gate` is off.
- ESPHome pinned by the build environment: 2026.10.2. The api
  dispatch surface the override implements is version-specific;
  re-verify against `api_connection.cpp` on ESPHome upgrades.
