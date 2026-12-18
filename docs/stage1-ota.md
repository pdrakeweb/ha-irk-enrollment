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

## Orchestrator gates (Muse now, HA extension later)

Before Proxy: ceremony idle, Firmware Mode proxy, advertising off,
Wi-Fi BSSID is the expected Office AP, heap largest block healthy
(tens of KB, not near the 10 KB guard), Bermuda 6/6, no HA restart or
enrollment in progress, Pete go-ahead for the update window.

Between phases: new proxy attached, Firmware Build equals the
manifest build id, Running Partition changed to the former capture
slot, BSSID still the Office AP, heap values sane, Bermuda back to
6/6. Only then run Capture.

After Capture: device back in proxy mode on the new build, Bermuda
6/6, advertising off, ceremony idle. Capture itself is proven only
by an authorized wizard Start/Stop test; that remains a separate
Pete go-ahead because it opens the advertising window.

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
read the diagnostic entities for preflight, fetch or build the pair
manifest, run Proxy then Capture with the same gates, and surface
phase state in the panel. Signed manifests and release hosting are
extension concerns; Stage 1 trusts the Prometheus checkout and the
hash-pinned manifest.
