# Capture firmware size and Bluetooth proxy dual-mode

Measured on ESPHome 2026.10.2, ESP32 (ATOM Lite, 4 MB flash,
1,835,008-byte OTA partition), irk-capture package v1.7.12.

## What was measured, and the one limit

The full capture firmware was compiled by the device owner:
1,101,123 bytes flash (60.0% of the OTA partition), RAM 47.7%,
IRAM 82.65%, with captive portal, DEBUG logging, OTA password, and
the upstream base package diagnostics.

The stripped variants below were measured as stock-only shell builds
in a VM: identical ESPHome components minus the `irk_capture`
external component, which this build environment does not execute.
Shell deltas transfer to the full firmware by subtraction; the
resulting full-firmware numbers are therefore labelled estimates,
and they are conservative because DEBUG-to-INFO and silent assertions
also remove log/assert strings inside `irk_capture` and NimBLE that
the shell does not contain. One owner compile of the shipped config
confirms the exact total:

```sh
esphome compile atom-lite-irk-capture.yaml
```

## Stripped capture config

`esphome/atom-lite-irk-capture.yaml` now:

- drops `captive_portal:` (and with it the web-server OTA page that
  only existed on the fallback AP; the fallback AP itself remains),
- overrides the base package logger from DEBUG to INFO (capture
  ceremony lines are INFO and stay; DEBUG strings leave the image),
- uses encrypted OTA with the API key instead of an OTA password,
- sets `assertion_level: SILENT` and `enable_lwip_assert: false`
  (assertions still abort, message strings are dropped),
  `compiler_optimization: SIZE` stated explicitly (already the
  ESPHome default),
- removes the two base-package entries that carry an `id` and are
  not needed for capture, via package merging:
  `wifi_disconnects_since_boot_sensor` and `sntp_time`.

Already optimal upstream, nothing to strip there: the component
compiles NimBLE peripheral+broadcaster only, Bluedroid (Classic
Bluetooth) disabled, central/observer roles out, one connection.
ESPHome 2026 also defaults to size optimization and excludes unused
ESP-IDF components and TLS/VFS/debug code; the remaining
`sdkconfig_options` knobs are either already set by the component
(and would be overridden) or unsafe to guess at.

Not removable from the device YAML: the base package diagnostics
`wifi_info` (BSSID/IP/MAC/SSID), uptime, internal temperature, and
Wi-Fi signal carry no `id`, so `!remove` cannot reach them. Measured
cost of all of them together is small (table below), so vendoring a
forked base package to drop them is not worth the drift. If upstream
adds ids or toggles, they can go then.

Capture function, API encryption, OTA, and advertising-off default
are unchanged. The integration uses none of the removed entities.

### Measured shell builds

| Variant | Flash bytes | DRAM bytes | IRAM bytes |
|---|---:|---:|---:|
| Baseline shell (captive portal, DEBUG, OTA password, diagnostics, SNTP) | 849,411 | 47,616 | 77,239 |
| Package-allowed strip (also no mDNS, 768-byte log buffer) | 744,075 | 43,504 | 74,931 |
| Shipped strip shell (mDNS and 2,048-byte log buffer kept) | 744,079 | 44,784 | 74,931 |
| Vendored-base strip (diagnostics also dropped) | 740,299 | 43,060 | 74,931 |
| Vendored-base strip at WARN instead of INFO | 738,443 | 43,060 | 74,931 |

Reading the table:

- The shipped strip saves 105,332 flash bytes, 2,832 DRAM bytes,
  and 2,308 IRAM bytes against the baseline shell. Applied to the
  owner's full build, estimated stripped capture firmware is
  about 995,791 bytes (54.3% of the OTA partition), before the
  small red-LED/button/mode block added on this branch. One owner
  compile confirms the exact total.
- Dropping the package diagnostics as well would save only a
  further 3,776 flash bytes and 444 DRAM bytes. Not worth forking
  the upstream base package.
- WARN instead of INFO would save a further 1,856 flash bytes in
  the shell. Not worth losing the ceremony log lines.

## Bluetooth proxy: verdict

**Simultaneous proxy + capture in one firmware: not possible with
the existing components.** Evidence, from the pinned v1.7.12 source:

- `irk_capture` declares `CONFLICTS_WITH = ["esp32_ble",
  "esp32_ble_tracker", "bluetooth_proxy"]`; ESPHome validation
  rejects the combination outright.
- The component initializes and owns NimBLE itself, compiled
  peripheral+broadcaster only, central and observer roles disabled,
  `MAX_CONNECTIONS 1`. A Bluetooth proxy needs the opposite roles:
  observer scanning plus central GATT connections, owned by
  `esp32_ble_tracker`/`bluetooth_proxy`.
- Upstream README states the package cannot pull double duty as a
  Bluetooth proxy.

**Single-firmware mode switch: possible in principle, not worth
it.** It means forking `irk_capture` to compile both role sets,
tearing down and reinitializing NimBLE (or the whole stack) on mode
change, unioning both entity sets, and re-validating pairing
security after every upstream release. Flash would fit (below), but
IRAM is the binding constraint and the maintenance is permanent.
A second ATOM-class board costs less than one rebase.

**OTA-swap dual config: recommended, and shipped.**
`esphome/atom-lite-bluetooth-proxy.yaml` uses the same device name,
API key, and Wi-Fi secrets as the capture config, so Home Assistant
keeps one ESPHome device entry and one scanner identity. Swap in
either direction with one command; after the first compile each
direction is cached, so a swap is an OTA upload plus reboot
(minutes, most of it compile-cache checks):

```sh
esphome run atom-lite-bluetooth-proxy.yaml --device irk-capture.local
esphome run atom-lite-irk-capture.yaml --device irk-capture.local
```

While proxy firmware runs, capture entities are unavailable and no
ceremony can start. While capture firmware runs, this scanner is
absent from Bermuda. Plan enrollments accordingly: swap to capture,
enroll, swap back.

Measured proxy firmware: the exact shipped config (active proxy,
3 connection slots, green mode LED, button, mode sensor) compiled
in the VM: 1,201,951 flash bytes (65.5% of the OTA partition),
67,620 DRAM bytes (54.3%), 107,307 IRAM bytes (81.9%). The proxy
is larger than capture because ESPHome's esp32_ble uses Bluedroid
on the original ESP32. Advertisement-only (`active: false`, the
current spelling of connections: 0, enough for Bermuda presence)
was not separately measured; the shipped config uses
`active: true` so the office node can also serve active GATT
devices; flip to `active: false` if only Bermuda presence is
wanted.

## Office multi-purpose headroom

Free budget after the shipped strip (estimates from the table
above): about 839,000 flash bytes in the OTA partition. IRAM is
the constraint to watch; flash and DRAM are not close.

Measured increments on the stripped shell, cumulative:

Per-peripheral increments were not separately measured (build
time in the VM); the LED/button/mode block is already included in
the measured proxy build above and in the shipped capture config.
Each of IR transmitter, SHT40, LD2410, and PIR is a small ESPHome
component (single-digit KB flash class) against roughly 800 KB
free flash and 23 KB free IRAM in the proxy build, more in
capture. All of it fits alongside capture with room to spare;
verify with the owner compile if several are added at once. Pin notes for
the ATOM Lite: IR GPIO12, LED GPIO27, button GPIO39 are built in.
The Grove port is GPIO26/GPIO32 (5 V power). SHT40 on Grove I2C and
an LD2410 on Grove UART cannot share the port; put the SHT40 on the
side-pin I2C pair (SCL GPIO21, SDA GPIO25) if both are wanted, or
use a PIR on any free GPIO (GPIO19/22/23/33). Add the same office
block to both the capture and proxy configs so the office entities
stay available in both modes; the default configs in this repo do
not include it.

## Updating the station

Config-only change; no integration update or Home Assistant restart
is needed for the firmware. From the folder holding the config and
`secrets.yaml`:

```sh
esphome run atom-lite-irk-capture.yaml --device irk-capture.local
```

The running firmware (ESPHome 2026.9.0+, API key, OTA password)
already offers encrypted OTA, so this one install both strips the
firmware and moves OTA from password to encryption. Afterwards the
OTA password secret is unused. Verify in the device log:
`Encryption: required`, advertising off, profile unchanged.
