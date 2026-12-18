#!/usr/bin/env python3
"""Enforced preflight sanity checks for the dual-mode OTA pair update.

Shared protocol: this check list and result schema are the single
definition both Stage 1 (Prometheus SSH tool) and Stage 2 (Home
Assistant extension) must implement. See docs/stage1-ota.md
"Preflight sanity checks (shared Stage 1 / Stage 2 protocol)".

The orchestrator (Muse in Stage 1, the HA extension in Stage 2)
collects Home Assistant state into a JSON document; this helper
validates that document, the staged-image manifest, the rollback
manifest, and the live device (API Noise handshake with the staged
secrets, device identity, OTA port) before any upload is allowed.
Every check is explicit and reported; any failure exits nonzero and
the upload must not run.

HA state document schema (protocol 1):
{
  "protocol": 1,
  "checked_utc": "2026-12-18T15:30:00Z",
  "ha_reachable": true,
  "ha_restart_in_progress": false,
  "ceremony_state": "idle",
  "firmware_mode": "proxy",
  "firmware_build": "03fa2b6" | null,
  "advertising": false,
  "capture_window_active": false,
  "bermuda_active": 6,
  "bermuda_total": 6,
  "wifi_bssid": "E4:38:83:E9:C8:F6",
  "wifi_signal_dbm": -65,
  "heap_free": 75528,
  "heap_min_free": 51624,
  "heap_largest_block": 65536,
  "boot_count": 30,
  "reset_reason": "poweron"
}

Result schema: one JSON object per check on stdout, prefixed
OTA_PREFLIGHT, then a summary object:
{"event": "preflight_check", "check": <name>, "ok": bool,
 "detail": <string>}
{"event": "preflight_summary", "ok": bool, "phase": <phase>,
 "failed": [<check names>]}
Secret values are never printed.
"""

import argparse
import asyncio
import hashlib
import json
import re
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path

# Thresholds. Heap largest block is the session-failure predictor;
# the fragmentation guard trips at 10 KB, so preflight requires a
# wide margin above it.
MIN_HEAP_LARGEST_BLOCK = 32768
MIN_HEAP_FREE = 60000
MIN_HEAP_MIN_FREE = 20000
MIN_WIFI_SIGNAL_DBM = -75
MAX_HA_STATE_AGE_SECONDS = 600
SIZE_RANGES = {"capture": (900000, 1100000), "proxy": (1100000, 1400000)}
SANE_RESET_REASONS = {"poweron", "software", "external", "watchdog", "brownout", "deepsleep"}

RESULTS = []


def check(name, ok, detail):
    RESULTS.append({"check": name, "ok": bool(ok), "detail": str(detail)})
    print("OTA_PREFLIGHT " + json.dumps(
        {"event": "preflight_check", "check": name, "ok": bool(ok), "detail": str(detail)}))
    return bool(ok)


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def validate_manifest(path, label):
    """Manifest structure, roles, sizes, hashes. Returns manifest or None."""
    p = Path(path)
    if not check(f"{label}_manifest_present", p.is_file(), path):
        return None
    try:
        manifest = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:
        check(f"{label}_manifest_parses", False, f"{type(e).__name__}: {e}")
        return None
    check(f"{label}_manifest_protocol", manifest.get("protocol") == 1,
          f"protocol={manifest.get('protocol')}")
    check(f"{label}_manifest_sequence", manifest.get("sequence") == ["proxy", "capture"],
          f"sequence={manifest.get('sequence')}")
    check(f"{label}_manifest_build_id", bool(manifest.get("build_id")),
          f"build_id={manifest.get('build_id')}")
    check(f"{label}_manifest_git_head", bool(manifest.get("git_head")),
          f"git_head={manifest.get('git_head')}")
    images = manifest.get("images") or {}
    hashes = {}
    for role in ("proxy", "capture"):
        image = images.get(role) or {}
        f = Path(image.get("file", ""))
        if not check(f"{label}_{role}_image_present", f.is_file(), str(f)):
            continue
        size = f.stat().st_size
        lo, hi = SIZE_RANGES[role]
        check(f"{label}_{role}_size", lo <= size <= hi and size == image.get("size"),
              f"size={size} expected {lo}-{hi} manifest={image.get('size')}")
        digest = sha256_of(f)
        hashes[role] = digest
        check(f"{label}_{role}_sha256", digest == str(image.get("sha256", "")).upper(),
              f"sha256={digest}")
    if len(hashes) == 2:
        check(f"{label}_role_hashes_differ", hashes["proxy"] != hashes["capture"],
              "proxy and capture images must not be identical")
    return manifest


def validate_ha_state(path, phase, manifest, expected_bssids, allow_degraded_bermuda):
    p = Path(path)
    if not check("ha_state_present", p.is_file(), path):
        return
    try:
        ha = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:
        check("ha_state_parses", False, f"{type(e).__name__}: {e}")
        return
    check("ha_state_protocol", ha.get("protocol") == 1, f"protocol={ha.get('protocol')}")
    try:
        checked = datetime.fromisoformat(str(ha["checked_utc"]).replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - checked).total_seconds()
        check("ha_state_fresh", 0 <= age <= MAX_HA_STATE_AGE_SECONDS,
              f"age_seconds={age:.0f} max={MAX_HA_STATE_AGE_SECONDS}")
    except Exception as e:
        check("ha_state_fresh", False, f"checked_utc unusable: {e}")
    check("ha_reachable", ha.get("ha_reachable") is True, f"ha_reachable={ha.get('ha_reachable')}")
    check("no_ha_restart", ha.get("ha_restart_in_progress") is False,
          f"ha_restart_in_progress={ha.get('ha_restart_in_progress')}")
    check("ceremony_idle", ha.get("ceremony_state") == "idle",
          f"ceremony_state={ha.get('ceremony_state')}")
    check("proxy_mode", ha.get("firmware_mode") == "proxy",
          f"firmware_mode={ha.get('firmware_mode')}")
    check("advertising_off", ha.get("advertising") is False,
          f"advertising={ha.get('advertising')}")
    check("capture_window_off", ha.get("capture_window_active") is False,
          f"capture_window_active={ha.get('capture_window_active')}")
    active, total = ha.get("bermuda_active"), ha.get("bermuda_total")
    bermuda_ok = isinstance(active, int) and isinstance(total, int) and active == total and total > 0
    check("bermuda_all_active", bermuda_ok or allow_degraded_bermuda,
          f"bermuda {active}/{total}" + (" (degraded accepted explicitly)" if allow_degraded_bermuda and not bermuda_ok else ""))
    bssid = str(ha.get("wifi_bssid") or "").upper()
    if expected_bssids:
        check("wifi_bssid_expected", bssid in [b.upper() for b in expected_bssids],
              f"bssid={bssid} expected one of {expected_bssids}")
    else:
        check("wifi_bssid_present", bool(bssid), f"bssid={bssid}")
    signal = ha.get("wifi_signal_dbm")
    check("wifi_signal_sane", isinstance(signal, (int, float)) and signal >= MIN_WIFI_SIGNAL_DBM,
          f"signal_dbm={signal} min={MIN_WIFI_SIGNAL_DBM}")
    check("heap_largest_block_healthy",
          isinstance(ha.get("heap_largest_block"), (int, float))
          and ha["heap_largest_block"] >= MIN_HEAP_LARGEST_BLOCK,
          f"heap_largest_block={ha.get('heap_largest_block')} min={MIN_HEAP_LARGEST_BLOCK}")
    check("heap_free_healthy",
          isinstance(ha.get("heap_free"), (int, float)) and ha["heap_free"] >= MIN_HEAP_FREE,
          f"heap_free={ha.get('heap_free')} min={MIN_HEAP_FREE}")
    check("heap_min_free_healthy",
          isinstance(ha.get("heap_min_free"), (int, float)) and ha["heap_min_free"] >= MIN_HEAP_MIN_FREE,
          f"heap_min_free={ha.get('heap_min_free')} min={MIN_HEAP_MIN_FREE}")
    check("boot_count_sane", isinstance(ha.get("boot_count"), int) and ha["boot_count"] >= 1,
          f"boot_count={ha.get('boot_count')}")
    check("reset_reason_sane", str(ha.get("reset_reason") or "").lower() in SANE_RESET_REASONS,
          f"reset_reason={ha.get('reset_reason')}")
    if phase == "capture" and manifest:
        # Capture phase runs from the NEW proxy; its build must already
        # be the manifest build, proving the proxy phase landed.
        check("running_build_is_manifest", ha.get("firmware_build") == manifest.get("build_id"),
              f"firmware_build={ha.get('firmware_build')} manifest={manifest.get('build_id')}")


async def device_checks(device, secrets_path, expected_mac):
    text = Path(secrets_path).read_text(encoding="utf-8-sig")
    m = re.search(r"^irk_capture_api_key:\s*(\S+)", text, re.M)
    if not check("secrets_api_key_present", bool(m), "irk_capture_api_key in secrets file"):
        return
    key = m.group(1).strip("\"'")
    # OTA port reachable (connect only; sends nothing).
    try:
        with socket.create_connection((device, 3232), timeout=5):
            check("ota_port_reachable", True, f"{device}:3232")
    except Exception as e:
        check("ota_port_reachable", False, f"{device}:3232 {type(e).__name__}: {e}")
    # API Noise handshake with the staged secrets. This is the check
    # that catches a secrets mismatch before upload: OTA encryption
    # derives from the same API key, so a key the device rejects here
    # would also close the OTA handshake (observed 2026-12-18).
    try:
        from aioesphomeapi import APIClient
    except ImportError as e:
        check("api_key_matches_device", False, f"aioesphomeapi unavailable: {e}")
        return
    client = APIClient(device, 6053, None, noise_psk=key)
    try:
        await asyncio.wait_for(client.connect(login=True), 15)
        info = await client.device_info()
        check("api_key_matches_device", True, f"Noise handshake ok, device={info.name}")
        check("device_identity", "irk" in info.name.lower() or "office" in info.name.lower(),
              f"name={info.name} esphome={info.esphome_version} mac={info.mac_address}")
        if expected_mac:
            check("device_mac_expected",
                  info.mac_address.replace(":", "").upper() == expected_mac.replace(":", "").upper(),
                  f"mac={info.mac_address} expected={expected_mac}")
        await client.disconnect()
    except Exception as e:
        check("api_key_matches_device", False,
              f"{type(e).__name__}: {str(e)[:160]} - staged secrets likely do not match the running image; do not upload")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--phase", required=True, choices=["proxy", "capture"])
    ap.add_argument("--ha-state", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--rollback-manifest", default="")
    ap.add_argument("--allow-no-rollback", action="store_true",
                    help="explicit degraded decision: no rollback pair available")
    ap.add_argument("--allow-degraded-bermuda", action="store_true",
                    help="explicit degraded decision: Bermuda not all-active")
    ap.add_argument("--secrets", required=True)
    ap.add_argument("--device", required=True)
    ap.add_argument("--expected-bssid", action="append", default=[])
    ap.add_argument("--expected-mac", default="")
    ap.add_argument("--offline", action="store_true",
                    help="validate documents only; never used by the OTA script")
    args = ap.parse_args()

    manifest = validate_manifest(args.manifest, "staged")
    if args.rollback_manifest:
        validate_manifest(args.rollback_manifest, "rollback")
    else:
        check("rollback_manifest_available", args.allow_no_rollback,
              "no rollback manifest supplied" + (" (accepted explicitly)" if args.allow_no_rollback else ""))
    validate_ha_state(args.ha_state, args.phase, manifest,
                      args.expected_bssid, args.allow_degraded_bermuda)
    if args.offline:
        check("device_checks_skipped_offline", True, "offline validation only")
    else:
        asyncio.run(device_checks(args.device, args.secrets, args.expected_mac))

    failed = [r["check"] for r in RESULTS if not r["ok"]]
    print("OTA_PREFLIGHT " + json.dumps(
        {"event": "preflight_summary", "ok": not failed, "phase": args.phase, "failed": failed}))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
