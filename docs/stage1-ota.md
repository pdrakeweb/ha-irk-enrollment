# Stage 1 Muse-driven OTA (Prometheus SSH)

Stage 1 removes USB from routine Office Proxy updates. Muse drives
the update from an SSH session on Prometheus; Pete does not run
commands. A later Home Assistant extension can orchestrate the same
protocol from the IRK panel. This document is that protocol.

## Why the sequence is slot-aware

Stock ESPHome OTA always writes the inactive app partition. The ATOM
carries proxy in one slot and capture in the other, so:

| Running image | OTA image sent | Lands in | Boots as |
|---|---|---|---|
| proxy | proxy | capture slot | new proxy |
| new proxy | capture | old proxy slot | capture install boot, flagless, returns to new proxy |

Updating the pair is therefore always **proxy first, then capture**,
starting from proxy mode. Roles swap slots on every pair update;
nothing may assume proxy is app0. Capture-first leaves two proxy
images and no capture. A single-image OTA outside the pair sequence
destroys the partner image. Partition-table or bootloader changes
still need USB; OTA cannot update either.

Firmware exposes the protocol state in both images as diagnostic
entities: `Firmware Mode`, `Firmware Build`, `Running Partition`,
`Other Partition`, `OTA Target Role` (the role an OTA received now
would install), plus `Wi-Fi BSSID`, heap free/min/largest block, boot
count, and reset reason. Both images are compiled with the same
`firmware_build_id` substitution (the git short SHA by default), so
the pair is identifiable as one build.

## Execution path

Compile, staging, and OTA upload run on Prometheus over SSH
(`Peter@100.102.115.106` through the tunnel proxy), in a governor
worktree under `C:\Users\Peter\Source\.muse-worktrees\` with
artifacts under `C:\Users\Peter\Source\.muse-artifacts\`; canonical
clones stay untouched. Muse records a governor remote lease for the
compile/OTA execution, orchestrates the phases, and verifies Home
Assistant between them. Secrets come from the private-config checkout
on Prometheus and are copied next to the configs; values are never
printed or committed.

Script: `esphome/update-dual-mode-ota.ps1` (Windows PowerShell 5.1),
three phases, JSON `OTA_EVENT` lines for the orchestrator:

1. `-Phase Prepare` — compiles capture, stages and hashes it, then
   compiles proxy and stages and hashes it (shared ESPHome build
   directory, so staging between compiles is mandatory). Size guards
   distinguish the roles (capture 0.9–1.1 MB, proxy 1.1–1.4 MB);
   identical hashes abort. Writes `manifest.json` (protocol 1, build
   id, git head, per-role file/size/SHA-256). Nothing is uploaded.
2. `-Phase Proxy` — verifies manifest and staged hash, checks the
   device API port, uploads the proxy image, waits for the API port
   to return. After this phase the capture slot holds the new proxy;
   capture is temporarily absent.
3. `-Phase Capture` — same checks, uploads the capture image from
   the new proxy. Its flagless install boot returns to proxy at
   once, leaving the pair intact with roles swapped between slots.

## Preflight sanity checks (shared Stage 1 / Stage 2 protocol)

This check list, the HA-state document schema, and the result schema
are the single shared definition. Stage 1 enforces them in
`esphome/ota_preflight.py`, invoked by `update-dual-mode-ota.ps1`
before every upload; the Stage 2 HA extension must reuse the exact
same gates and schemas, not a divergent copy. Any failed check stops
the update before upload. Degraded Bermuda and missing rollback pair
are the only waivable checks, and only by explicit decision recorded
in the run (`-AllowDegradedBermuda`, `-AllowNoRollback`).

The orchestrator (Muse in Stage 1, the extension in Stage 2)
collects HA state into a protocol-1 JSON document no older than
600 s: `checked_utc`, `ha_reachable`, `ha_restart_in_progress`,
`ceremony_state`, `firmware_mode`, `firmware_build` (null on images
without the entity), `advertising`, `capture_window_active`,
`bermuda_active`, `bermuda_total`, `wifi_bssid`, `wifi_signal_dbm`,
`heap_free`, `heap_min_free`, `heap_largest_block`, `boot_count`,
`reset_reason`. Full schema in `esphome/ota_preflight.py`.

Enforced checks before Proxy and again before Capture:

- HA reachable, state fresh, no HA restart in progress, ceremony
  idle, Firmware Mode proxy, advertising off, capture window off.
- Bermuda all-active (6/6) unless degraded operation was explicitly
  accepted for this run.
- Wi-Fi BSSID is an expected Office AP radio and signal at least
  -75 dBm (wrong-AP association is a known drop cause).
- Heap largest block at least 32,768 B, heap free at least
  60,000 B, heap min free at least 20,000 B; boot count and reset
  reason sane.
- Staged manifest: protocol 1, sequence proxy then capture, build
  id and git head present, both role images present with role size
  guards, SHA-256 matching the manifest, role hashes different.
- Rollback manifest present and passing the same manifest checks,
  unless no-rollback was explicitly accepted for this run.
- Target device: OTA port 3232 reachable, API Noise handshake with
  the staged secrets succeeds, device identity matches (name, and
  MAC when expected). The handshake check exists because OTA
  encryption derives from the API key: on 2026-12-18 the first proof
  run compiled with a stale Prometheus `secrets.yaml` whose key did
  not match the laptop-compiled running image, and the device closed
  the OTA handshake 3/3 with heap and BSSID healthy. That failure is
  now caught in preflight, before upload.
- Capture phase additionally: running Firmware Build already equals
  the manifest build id, proving the proxy phase landed.

Results are emitted as `OTA_PREFLIGHT` JSON lines, one per check
(`preflight_check` with name/ok/detail) plus a `preflight_summary`
with the failed check names. Secret values are never printed.

Between phases the orchestrator also verifies: new proxy attached,
Running Partition changed to the former capture slot, BSSID still
the Office AP, Bermuda back to 6/6. After Capture: device back in
proxy mode on the new build, Bermuda 6/6, advertising off, ceremony
idle. Capture itself is proven only by an authorized wizard
Start/Stop test; that remains a separate Pete go-ahead because it
opens the advertising window.

## Failure and rollback

- Prepare failure: nothing uploaded; fix and rerun Prepare.
- Proxy OTA failure before write: old pair intact; diagnose from HA
  logs, BSSID, and heap before any retry. Never retry unchanged.
- Failure between phases: device is new-proxy-only. Rerun Capture
  after diagnosis; do not toggle capture (there is none).
- Capture OTA failure: new proxy still runs; rerun Capture after
  diagnosis, or roll back the pair.
- Rollback: keep the previous pair's staged images and manifest.
  Rolling back is the same two phases with the previous manifest
  (proxy, then capture). If the new proxy cannot attach to Wi-Fi/API
  at all, OTA rollback is impossible and USB recovery is required;
  that is the residual risk the preflight gates exist to minimize.
- A bad capture image that passes OTA is only detected by the wizard
  test; proxy duty is unaffected meanwhile.

## HA extension later

The extension needs no firmware change beyond what Stage 1 ships:
read the diagnostic entities into the same protocol-1 HA-state
document, run the identical preflight check list and result schema
defined above (one shared definition, not a divergent copy), fetch
or build the pair manifest, run Proxy then Capture, and surface
phase state in the panel. Signed manifests and release hosting are
extension concerns; Stage 1 trusts the Prometheus checkout and the
hash-pinned manifest.
