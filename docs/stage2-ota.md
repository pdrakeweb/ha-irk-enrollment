# Stage 2 HA-driven OTA (slot-aware pair update)

Stage 2 moves the Stage 1 pair update into Home Assistant: the IRK
Enrollment panel (Setup → Station Firmware) and the admin services
`irk_enrollment.ota_preflight` / `irk_enrollment.ota_update` run the
same protocol Stage 1 drives from a build host. The check list,
thresholds, manifest format, and sequence are the shared definition
in the firmware repo's `docs/stage1-ota.md`; this document covers
only what HA adds.

## Why the sequence is slot-aware

Stock ESPHome OTA writes the inactive app partition. The station
carries proxy in one slot and capture in the other, so an update is
always **proxy image first, verify, capture image second, verify**,
starting from proxy mode. Roles swap slots on every pair update;
nothing assumes proxy is app0. A single-image OTA destroys the
partner mode and is not offered. Partition-table or bootloader
changes still need USB.

## Staging a pair

HA does not compile firmware. Stage a built pair in the pair
directory (option `ota_pair_dir`, default `<config>/irk_ota`):

```
irk_ota/
  manifest.json            protocol 1, build_id, git_head,
                           sequence ["proxy", "capture"],
                           per-role file/size/sha256
  proxy-<build>.ota.bin
  capture-<build>.ota.bin
  rollback/                optional previous pair, same layout
    manifest.json
    proxy-<old>.ota.bin
    capture-<old>.ota.bin
```

This is the exact artifact set Stage 1 Prepare produces, so a pair
built on the build host can be copied over unchanged. Image file
names in the manifest must be plain basenames inside the pair
directory. Sizes and SHA-256 hashes are verified before any upload;
the two role hashes must differ.

## Pulling a pair from a GitHub release

Instead of copying, HA can fetch the pair from a GitHub release:
panel Setup → Station Firmware → **Fetch from GitHub release**, or
the admin service `irk_enrollment.ota_fetch_release` (optional
`repo`, `tag`; defaults are the `ota_github_repo` option and the
latest release). A private repository needs the
`ota_github_token` option; the token is used only for the GitHub
API/asset requests and is never logged or sent to the panel.

Release asset layout:

```
manifest.json               protocol 1, as above
proxy-<build>.ota.bin       file names exactly as the manifest
capture-<build>.ota.bin     names them
rollback-manifest.json      optional; same manifest format
proxy-<old>.ota.bin         rollback images, named by the
capture-<old>.ota.bin       rollback manifest
```

The pull downloads the manifest first, then only the images it
names (size-capped: 64 KB manifest, 2 MB per image), and verifies
protocol, sequence, role sizes, and SHA-256 hashes before staging
anything. A rollback manifest whose images are missing or invalid
fails the whole pull. Staging writes to an incoming subdirectory,
revalidates from disk, then swaps into the pair directory with the
manifest moving last, and records `source.json` (repo, tag, build,
fetch time) beside the pair. A failed pull leaves the previously
staged pair untouched.

Fetching never installs. After a fetch, run preflight and install
exactly as for a manually staged pair; the same gates and sequence
apply. Note the trust model: hashes verify the images match the
release's own manifest, so the release itself is the trust anchor —
publish firmware releases only from the build pipeline you trust,
and prefer a token scoped to read-only contents access.

## Preflight (before Proxy, and again before Capture)

Identical gates to Stage 1, collected from live HA state: ceremony
idle, proxy mode, advertising and capture window off, Bermuda
all-active, Wi-Fi BSSID expected (option `ota_expected_bssids`,
comma-separated; empty means present-only) and signal at least
-75 dBm, heap largest block at least 32,768 B, heap free at least
60,000 B, heap min free at least 20,000 B, sane boot count and reset
reason, staged and rollback manifests valid, OTA port reachable.
The capture phase additionally requires the running Firmware Build
to already equal the manifest build, proving the proxy phase landed.

Waivable only by explicit decision recorded in the run:
degraded Bermuda (`allow_degraded_bermuda`) and missing rollback
pair (`allow_no_rollback`). Everything else stops the update before
upload. A ceremony cannot start while an update runs, and an update
cannot start while a ceremony is pending.

One Stage 1 check has no HA equivalent: counting stale build-host
`esphome logs` clients holding API slots. HA is the API client here;
slot exhaustion by other hosts still shows up as station entities
going unavailable, which fails the mode/heap gates. Close leftover
log sessions on build hosts before updating.

## Upload transport

ESPHome OTA protocol v2 on port 3232, gzip when the station offers
compression, chunk acknowledgements verified. When the station
offers Noise encryption (`ota: encryption:` in firmware), the
session is Noise NNpsk0 with the station API key, prologue bound to
the negotiation transcript. The key is read from the station's
ESPHome config entry (matched through the device registry; option
`ota_host` overrides the host only) and never leaves the HA process:
not logged, not stored, not sent to the panel. With a key configured
and no encryption offered, the upload refuses plaintext unless
`allow_plaintext` was an explicit decision for that run (migration
installs). Password-auth stations (SHA256/MD5 challenge) are
supported for older firmware.

## Verification and failure

After the proxy upload the manager polls live state until the
station is back in proxy mode on the manifest build, advertising
off, ceremony idle, and running from the other partition (the new
proxy lands in the former capture slot). After the capture upload
it polls for proxy mode on the manifest build with Bermuda
all-active (unless degraded was accepted). Each phase allows
240 s. Stop on the first failure; the panel and a persistent
notification report which phase failed and why. Capture itself is
proven only by an authorized wizard Start/Stop test afterward,
because that opens the advertising window.

Rollback is the same pair update with the rollback pair staged as
the main pair. If a new proxy cannot attach to Wi-Fi/API at all,
OTA rollback is impossible and USB recovery is required; the
preflight gates exist to minimize that risk.

## Status

Built, unit-tested, and live-proven 2026-12-18: v0.23.0 fetched
the same-build `5f50cf9` pair plus `18ec765` rollback from its
GitHub release, preflight passed, and the first proxy upload
failed because the Noise handshake frame lacked the status byte
espota2 sends (station unchanged). v0.23.1 fixed that; the
same-build pair then installed encrypted end to end (proxy
verified from the other partition, capture verified, Bermuda
6/6), and the wizard Start/Stop test passed on the installed
pair. First live use of a new pair should still keep USB
recovery available.
