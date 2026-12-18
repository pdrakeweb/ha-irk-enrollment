"""Stage 2 slot-aware OTA for the dual-mode capture station.

Home Assistant drives the same protocol Stage 1 drives from a build
host (docs/stage2-ota.md; Stage 1 definition in the firmware repo's
docs/stage1-ota.md): preflight sanity checks before every upload,
proxy image first, verify, capture image second, verify, stop on the
first failure. Stock ESPHome OTA writes the inactive partition, so a
single-image update would destroy the partner mode; the pair sequence
is the only supported update.

Images come from a staged pair directory on the HA host (default
<config>/irk_ota): manifest.json plus the two role images, and an
optional rollback/ pair. The manifest is protocol 1, identical to the
Stage 1 manifest: build id, git head, sequence, per-role
file/size/SHA-256. Hashes are verified before any upload; image file
names must be plain basenames inside the pair directory. A pair can
also be pulled from a GitHub release (manifest.json asset, the two
role images it names, optional rollback-manifest.json plus its
images); downloaded bytes pass the same manifest validation before
anything is staged, and a failed pull leaves the previously staged
pair untouched. Fetching never installs: preflight and the pair
sequence run exactly as for a manually staged pair.

Upload uses the ESPHome OTA protocol v2 on port 3232. When the
station offers Noise encryption (firmware with `ota: encryption:`),
the session is Noise NNpsk0 with the station API key, prologue bound
to the negotiation transcript; a configured key with no encryption
offer fails closed instead of falling back to plaintext. Password
(SHA256/MD5 challenge) and plaintext stations are supported for
older firmware. The key is read by the manager from the station's
ESPHome config entry and never leaves this process: it is not logged,
stored, or sent to the panel.

This module is HA-free so the protocol, preflight, and sequencing are
unit-testable without a running Home Assistant.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import re
import secrets as _secrets
import shutil
import urllib.parse
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Shared Stage 1 / Stage 2 thresholds. Heap largest block is the
# session-failure predictor; the fragmentation guard trips at 10 KB,
# so preflight requires a wide margin above it.
MIN_HEAP_LARGEST_BLOCK = 32768
MIN_HEAP_FREE = 60000
MIN_HEAP_MIN_FREE = 20000
MIN_WIFI_SIGNAL_DBM = -75
MAX_HA_STATE_AGE_SECONDS = 600
SIZE_RANGES = {"capture": (900000, 1100000), "proxy": (1100000, 1400000)}
SANE_RESET_REASONS = {
    "poweron", "software", "external", "watchdog", "brownout", "deepsleep",
}
ROLES = ("proxy", "capture")

OTA_PORT = 3232
_MAGIC = bytes([0x6C, 0x26, 0xF7, 0x5C, 0x45])
_RESP_OK = 0x00
_RESP_REQUEST_AUTH = 0x01
_RESP_REQUEST_SHA256_AUTH = 0x02
_RESP_AUTH_OK = 0x41
_RESP_UPDATE_PREPARE_OK = 0x42
_RESP_BIN_MD5_OK = 0x43
_RESP_RECEIVE_OK = 0x44
_RESP_UPDATE_END_OK = 0x45
_RESP_SUPPORTS_COMPRESSION = 0x46
_RESP_CHUNK_OK = 0x47
_RESP_FEATURE_FLAGS = 0x48
_CLIENT_COMPRESSION = 0x01
_CLIENT_SHA256_AUTH = 0x02
_CLIENT_EXTENDED = 0x04
_CLIENT_ENCRYPTION = 0x08
_SERVER_COMPRESSION = 0x01
_SERVER_ENCRYPTION = 0x04
_UPLOAD_BLOCK = 8192
_NOISE_MAX_PLAINTEXT = 1008
_ERROR_NAMES = {
    0x80: "invalid magic byte",
    0x81: "could not prepare flash (image too big?)",
    0x82: "authentication invalid",
    0x83: "writing flash failed",
    0x84: "finishing update failed",
    0x85: "manual reset required after USB flash",
    0x86: "wrong current flash config",
    0x87: "wrong new flash config",
    0x88: "not enough space (ESP8266)",
    0x89: "OTA partition too small",
    0x8A: "no update partition",
    0x8B: "MD5 mismatch",
    0x8D: "signature invalid",
    0x8E: "unsupported OTA type",
    0xFF: "unknown device error",
}


class OtaError(Exception):
    """OTA failed; message names the observed failure only."""


def _check(checks: list[dict], name: str, ok: bool, detail: str) -> bool:
    checks.append({"check": name, "ok": bool(ok), "detail": str(detail)})
    return bool(ok)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


class PairImages:
    """A validated staged pair: manifest plus role image bytes."""

    def __init__(self, manifest: dict, images: dict[str, bytes]) -> None:
        self.manifest = manifest
        self.images = images

    @property
    def build_id(self) -> str:
        return str(self.manifest.get("build_id") or "")


def validate_manifest(
    manifest: Any,
    images: dict[str, bytes | None],
    label: str,
    checks: list[dict],
) -> bool:
    """Manifest structure, roles, sizes, hashes (shared protocol)."""
    if not isinstance(manifest, dict):
        return _check(checks, f"{label}_manifest_parses", False,
                      "manifest is not a JSON object")
    ok = True
    ok &= _check(checks, f"{label}_manifest_protocol",
                 manifest.get("protocol") == 1,
                 f"protocol={manifest.get('protocol')}")
    ok &= _check(checks, f"{label}_manifest_sequence",
                 manifest.get("sequence") == ["proxy", "capture"],
                 f"sequence={manifest.get('sequence')}")
    ok &= _check(checks, f"{label}_manifest_build_id",
                 bool(manifest.get("build_id")),
                 f"build_id={manifest.get('build_id')}")
    ok &= _check(checks, f"{label}_manifest_git_head",
                 bool(manifest.get("git_head")),
                 f"git_head={manifest.get('git_head')}")
    declared = manifest.get("images") or {}
    hashes: dict[str, str] = {}
    for role in ROLES:
        image = declared.get(role) or {}
        data = images.get(role)
        if not _check(checks, f"{label}_{role}_image_present",
                      data is not None, str(image.get("file"))):
            ok = False
            continue
        assert data is not None
        lo, hi = SIZE_RANGES[role]
        ok &= _check(
            checks, f"{label}_{role}_size",
            lo <= len(data) <= hi and len(data) == image.get("size"),
            f"size={len(data)} expected {lo}-{hi} "
            f"manifest={image.get('size')}",
        )
        digest = sha256_hex(data)
        hashes[role] = digest
        ok &= _check(
            checks, f"{label}_{role}_sha256",
            digest == str(image.get("sha256", "")).upper(),
            f"sha256={digest}",
        )
    if len(hashes) == 2:
        ok &= _check(checks, f"{label}_role_hashes_differ",
                     hashes["proxy"] != hashes["capture"],
                     "proxy and capture images must not be identical")
    return bool(ok)


def load_pair(directory: Path, label: str,
              checks: list[dict]) -> PairImages | None:
    """Load manifest.json + role images from a pair directory.

    Image file names in the manifest must be plain basenames; anything
    path-like is refused so a staged manifest cannot point the
    uploader at arbitrary files on the HA host.
    """
    manifest_path = directory / "manifest.json"
    if not _check(checks, f"{label}_manifest_present",
                  manifest_path.is_file(), str(manifest_path)):
        return None
    try:
        manifest = json.loads(
            manifest_path.read_text(encoding="utf-8-sig"))
    except Exception as err:  # noqa: BLE001 - reported as a check
        _check(checks, f"{label}_manifest_parses", False,
               f"{type(err).__name__}: {err}")
        return None
    images: dict[str, bytes | None] = {}
    declared = (manifest.get("images") or {}) if isinstance(
        manifest, dict) else {}
    for role in ROLES:
        name = str((declared.get(role) or {}).get("file") or "")
        if not name or Path(name).name != name:
            images[role] = None
            continue
        path = directory / name
        images[role] = path.read_bytes() if path.is_file() else None
    if not validate_manifest(manifest, images, label, checks):
        return None
    return PairImages(
        manifest, {role: data for role, data in images.items()
                   if data is not None})


# -- GitHub release pull ----------------------------------------------
# Release asset layout: manifest.json, the two role images it names,
# and optionally rollback-manifest.json plus the images it names.
# Downloads are size-capped and hash-verified against the manifest
# before staging; the manifest is the trust anchor, so a release
# whose images do not match its own manifest stages nothing.

RELEASE_MANIFEST_ASSET = "manifest.json"
RELEASE_ROLLBACK_MANIFEST_ASSET = "rollback-manifest.json"
MAX_MANIFEST_BYTES = 65536
MAX_IMAGE_BYTES = 2000000
_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*/"
                      r"[A-Za-z0-9][A-Za-z0-9_.-]*$")
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-/]*$")


def parse_github_repo(value: str) -> str:
    """Validate an owner/repo slug; returns it normalized."""
    repo = str(value or "").strip().strip("/")
    if not _REPO_RE.match(repo) or ".." in repo:
        raise OtaError(
            f"GitHub repository must look like owner/repo, "
            f"got {value!r}")
    return repo


def github_release_api_url(repo: str, tag: str | None) -> str:
    repo = parse_github_repo(repo)
    if tag:
        tag = str(tag).strip()
        if not _TAG_RE.match(tag) or ".." in tag:
            raise OtaError(f"invalid release tag {tag!r}")
        return (f"https://api.github.com/repos/{repo}/releases/tags/"
                + urllib.parse.quote(tag, safe=""))
    return f"https://api.github.com/repos/{repo}/releases/latest"


def select_release_assets(release: Any) -> dict[str, dict]:
    """Asset name -> asset record, plain basenames only."""
    if not isinstance(release, dict) \
            or not isinstance(release.get("assets"), list):
        raise OtaError("GitHub release response has no asset list")
    assets: dict[str, dict] = {}
    for asset in release["assets"]:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        if not name or Path(name).name != name:
            continue
        if name in assets:
            raise OtaError(
                f"release carries duplicate asset {name!r}")
        assets[name] = asset
    return assets


def _release_plan(manifest_bytes: bytes, assets: dict[str, dict],
                  label: str) -> tuple[dict, dict[str, str]]:
    """Parse a downloaded manifest and map roles to asset names."""
    if len(manifest_bytes) > MAX_MANIFEST_BYTES:
        raise OtaError(f"{label} manifest exceeds "
                       f"{MAX_MANIFEST_BYTES} bytes")
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8-sig"))
    except Exception as err:  # noqa: BLE001
        raise OtaError(
            f"{label} manifest is not valid JSON: {err}") from err
    if not isinstance(manifest, dict):
        raise OtaError(f"{label} manifest is not a JSON object")
    declared = manifest.get("images") or {}
    plan: dict[str, str] = {}
    for role in ROLES:
        image = declared.get(role) or {}
        name = str(image.get("file") or "")
        if not name or Path(name).name != name:
            raise OtaError(
                f"{label} manifest {role} file name is not a plain "
                f"basename: {name!r}")
        if name not in assets:
            raise OtaError(
                f"release has no {label} {role} asset {name!r}")
        asset_size = assets[name].get("size")
        if isinstance(asset_size, int) \
                and asset_size != image.get("size"):
            raise OtaError(
                f"{label} {role} asset size {asset_size} does not "
                f"match manifest size {image.get('size')}")
        plan[role] = name
    if plan["proxy"] == plan["capture"]:
        raise OtaError(
            f"{label} manifest names one file for both roles")
    return manifest, plan


def stage_release_pair(
    directory: Path,
    manifest: dict,
    images: dict[str, bytes],
    rollback_manifest: dict | None,
    rollback_images: dict[str, bytes] | None,
    source: dict,
) -> dict:
    """Stage a verified pair into the pair directory.

    Writes go to an incoming subdirectory first and are revalidated
    from disk; only then do they replace the staged pair, so a bad
    pull cannot destroy a previously staged (known-good) pair. The
    manifest moves last: a crash mid-swap leaves either the old
    manifest with old images or a manifest whose hashes fail
    preflight, never a silent mix.
    """
    directory.mkdir(parents=True, exist_ok=True)
    incoming = directory / ".incoming"
    if incoming.exists():
        shutil.rmtree(incoming)
    incoming.mkdir()
    try:
        (incoming / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8")
        for role in ROLES:
            name = manifest["images"][role]["file"]
            (incoming / name).write_bytes(images[role])
        if rollback_manifest is not None:
            rollback_dir = incoming / "rollback"
            rollback_dir.mkdir()
            (rollback_dir / "manifest.json").write_text(
                json.dumps(rollback_manifest, indent=2),
                encoding="utf-8")
            for role in ROLES:
                name = rollback_manifest["images"][role]["file"]
                (rollback_dir / name).write_bytes(
                    (rollback_images or {})[role])
        checks: list[dict] = []
        if load_pair(incoming, "staged", checks) is None:
            failed = [c["check"] for c in checks if not c["ok"]]
            raise OtaError(
                "downloaded pair failed validation: "
                + ", ".join(failed))
        if rollback_manifest is not None:
            checks = []
            if load_pair(incoming / "rollback", "rollback",
                         checks) is None:
                failed = [c["check"] for c in checks if not c["ok"]]
                raise OtaError(
                    "downloaded rollback pair failed validation: "
                    + ", ".join(failed))
        keep = {manifest["images"][role]["file"] for role in ROLES}
        for old in directory.glob("*.ota.bin"):
            if old.name not in keep:
                old.unlink()
        for role in ROLES:
            name = manifest["images"][role]["file"]
            shutil.move(str(incoming / name), str(directory / name))
        if rollback_manifest is not None:
            target = directory / "rollback"
            if target.exists():
                shutil.rmtree(target)
            shutil.move(str(incoming / "rollback"), str(target))
        shutil.move(str(incoming / "manifest.json"),
                    str(directory / "manifest.json"))
        (directory / "source.json").write_text(
            json.dumps(source, indent=2), encoding="utf-8")
    finally:
        if incoming.exists():
            shutil.rmtree(incoming, ignore_errors=True)
    return {
        "build_id": manifest.get("build_id"),
        "git_head": manifest.get("git_head"),
        "rollback_build_id": (rollback_manifest or {}).get(
            "build_id"),
        "pair_dir": str(directory),
    }


async def fetch_release_pair(
    *,
    repo: str,
    tag: str | None,
    directory: Path,
    fetch_json: Callable[[str], Awaitable[Any]],
    fetch_asset: Callable[[dict, int], Awaitable[bytes]],
    stage: Callable[..., dict] | None = None,
) -> dict:
    """Download, verify, and stage a release pair. Never installs.

    fetch_json(url) returns parsed JSON; fetch_asset(asset, cap)
    returns at most cap bytes or raises. Both are injected so the
    manager owns HTTP/auth and this stays unit-testable.
    """
    repo = parse_github_repo(repo)
    release = await fetch_json(github_release_api_url(repo, tag))
    assets = select_release_assets(release)
    release_tag = str(release.get("tag_name") or tag or "")
    if RELEASE_MANIFEST_ASSET not in assets:
        raise OtaError(
            f"release {release_tag or '(latest)'} of {repo} has no "
            f"{RELEASE_MANIFEST_ASSET} asset; it does not carry a "
            "station firmware pair")

    async def download_pair(manifest_asset: str, label: str):
        manifest_bytes = await fetch_asset(
            assets[manifest_asset], MAX_MANIFEST_BYTES)
        manifest, plan = _release_plan(manifest_bytes, assets, label)
        images: dict[str, bytes] = {}
        for role in ROLES:
            data = await fetch_asset(assets[plan[role]],
                                     MAX_IMAGE_BYTES)
            if len(data) > MAX_IMAGE_BYTES:
                raise OtaError(
                    f"{label} {role} image exceeds "
                    f"{MAX_IMAGE_BYTES} bytes")
            images[role] = data
        checks: list[dict] = []
        if not validate_manifest(manifest, images, label, checks):
            failed = [c["check"] for c in checks if not c["ok"]]
            raise OtaError(
                f"downloaded {label} pair failed validation: "
                + ", ".join(failed))
        return manifest, images

    manifest, images = await download_pair(
        RELEASE_MANIFEST_ASSET, "staged")
    rollback_manifest = rollback_images = None
    if RELEASE_ROLLBACK_MANIFEST_ASSET in assets:
        # A rollback manifest without its images is a broken
        # release; fail the pull rather than stage without it.
        rollback_manifest, rollback_images = await download_pair(
            RELEASE_ROLLBACK_MANIFEST_ASSET, "rollback")
    source = {
        "source": "github_release",
        "repo": repo,
        "tag": release_tag,
        "build_id": manifest.get("build_id"),
        "rollback_build_id": (rollback_manifest or {}).get(
            "build_id"),
        "fetched_utc": datetime.now(timezone.utc).isoformat(),
    }
    stage_fn = stage or stage_release_pair
    summary = stage_fn(directory, manifest, images,
                       rollback_manifest, rollback_images, source)
    if asyncio.iscoroutine(summary):
        summary = await summary
    return {**source, **summary}


def validate_ha_state(
    ha: dict,
    phase: str,
    manifest: dict | None,
    expected_bssids: list[str],
    allow_degraded_bermuda: bool,
    checks: list[dict],
) -> None:
    """Protocol-1 HA-state gates, identical names/thresholds to
    Stage 1 (esphome/ota_preflight.py)."""
    _check(checks, "ha_state_protocol", ha.get("protocol") == 1,
           f"protocol={ha.get('protocol')}")
    try:
        checked = datetime.fromisoformat(
            str(ha["checked_utc"]).replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - checked).total_seconds()
        _check(checks, "ha_state_fresh",
               0 <= age <= MAX_HA_STATE_AGE_SECONDS,
               f"age_seconds={age:.0f} max={MAX_HA_STATE_AGE_SECONDS}")
    except Exception as err:  # noqa: BLE001
        _check(checks, "ha_state_fresh", False,
               f"checked_utc unusable: {err}")
    _check(checks, "ha_reachable", ha.get("ha_reachable") is True,
           f"ha_reachable={ha.get('ha_reachable')}")
    _check(checks, "no_ha_restart",
           ha.get("ha_restart_in_progress") is False,
           f"ha_restart_in_progress={ha.get('ha_restart_in_progress')}")
    _check(checks, "ceremony_idle", ha.get("ceremony_state") == "idle",
           f"ceremony_state={ha.get('ceremony_state')}")
    _check(checks, "proxy_mode", ha.get("firmware_mode") == "proxy",
           f"firmware_mode={ha.get('firmware_mode')}")
    _check(checks, "advertising_off", ha.get("advertising") is False,
           f"advertising={ha.get('advertising')}")
    _check(checks, "capture_window_off",
           ha.get("capture_window_active") is False,
           f"capture_window_active={ha.get('capture_window_active')}")
    active, total = ha.get("bermuda_active"), ha.get("bermuda_total")
    bermuda_ok = (isinstance(active, int) and isinstance(total, int)
                  and active == total and total > 0)
    _check(
        checks, "bermuda_all_active",
        bermuda_ok or allow_degraded_bermuda,
        f"bermuda {active}/{total}"
        + (" (degraded accepted explicitly)"
           if allow_degraded_bermuda and not bermuda_ok else ""),
    )
    bssid = str(ha.get("wifi_bssid") or "").upper()
    if expected_bssids:
        _check(checks, "wifi_bssid_expected",
               bssid in [b.upper() for b in expected_bssids],
               f"bssid={bssid} expected one of {expected_bssids}")
    else:
        _check(checks, "wifi_bssid_present", bool(bssid),
               f"bssid={bssid}")
    signal = ha.get("wifi_signal_dbm")
    _check(checks, "wifi_signal_sane",
           isinstance(signal, (int, float))
           and signal >= MIN_WIFI_SIGNAL_DBM,
           f"signal_dbm={signal} min={MIN_WIFI_SIGNAL_DBM}")
    for name, key, minimum in (
        ("heap_largest_block_healthy", "heap_largest_block",
         MIN_HEAP_LARGEST_BLOCK),
        ("heap_free_healthy", "heap_free", MIN_HEAP_FREE),
        ("heap_min_free_healthy", "heap_min_free", MIN_HEAP_MIN_FREE),
    ):
        value = ha.get(key)
        _check(checks, name,
               isinstance(value, (int, float)) and value >= minimum,
               f"{key}={value} min={minimum}")
    _check(checks, "boot_count_sane",
           isinstance(ha.get("boot_count"), int)
           and ha["boot_count"] >= 1,
           f"boot_count={ha.get('boot_count')}")
    _check(checks, "reset_reason_sane",
           str(ha.get("reset_reason") or "").lower()
           in SANE_RESET_REASONS,
           f"reset_reason={ha.get('reset_reason')}")
    if phase == "capture" and manifest:
        # Capture phase runs from the NEW proxy; its build must
        # already be the manifest build, proving proxy landed.
        _check(checks, "running_build_is_manifest",
               ha.get("firmware_build") == manifest.get("build_id"),
               f"firmware_build={ha.get('firmware_build')} "
               f"manifest={manifest.get('build_id')}")


def preflight(
    *,
    phase: str,
    ha_state: dict,
    pair: PairImages | None,
    pair_checks: list[dict],
    rollback: PairImages | None,
    rollback_checks: list[dict],
    expected_bssids: list[str] | None = None,
    allow_degraded_bermuda: bool = False,
    allow_no_rollback: bool = False,
    station_reachable: bool | None = None,
) -> dict:
    """Full preflight result: {ok, phase, failed, checks}."""
    checks = list(pair_checks)
    if rollback is not None:
        checks.extend(rollback_checks)
    else:
        _check(checks, "rollback_manifest_available",
               allow_no_rollback,
               "no rollback pair staged"
               + (" (accepted explicitly)" if allow_no_rollback else ""))
    validate_ha_state(
        ha_state, phase, pair.manifest if pair else None,
        expected_bssids or [], allow_degraded_bermuda, checks)
    if station_reachable is not None:
        _check(checks, "ota_port_reachable", station_reachable,
               "station OTA port 3232")
    failed = [c["check"] for c in checks if not c["ok"]]
    return {"ok": not failed, "phase": phase, "failed": failed,
            "checks": checks}


def noise_prologue(magic: bytes, ack: bytes, client_features: int,
                   feature_ack: bytes) -> bytes:
    """Prologue bound to the negotiation transcript, as the device
    builds it: "NoiseOTAInit" + magic + ack + client features +
    feature ack. Built from the bytes actually exchanged so no
    constant has to be guessed."""
    return (b"NoiseOTAInit" + magic + ack
            + bytes([client_features]) + feature_ack)


class _Transport:
    """Byte stream over the OTA socket, plaintext or Noise-framed.

    Control units are one frame each in Noise mode; data is framed in
    <=1008-byte plaintext frames. Reads return exact byte counts from
    a decrypted buffer.
    """

    def __init__(self, reader: asyncio.StreamReader,
                 writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        self._proto: Any = None
        self._buffer = bytearray()

    @property
    def encrypted(self) -> bool:
        return self._proto is not None

    async def write_raw(self, data: bytes) -> None:
        self._writer.write(data)
        await self._writer.drain()

    async def read_raw(self, amount: int) -> bytes:
        try:
            return await asyncio.wait_for(
                self._reader.readexactly(amount), 30)
        except (asyncio.IncompleteReadError, TimeoutError,
                ConnectionError) as err:
            raise OtaError(
                f"connection closed reading {amount} bytes "
                f"({type(err).__name__})") from err

    async def start_noise(self, psk_b64: str, prologue: bytes) -> None:
        try:
            from noise.connection import NoiseConnection
        except ImportError as err:
            raise OtaError(
                "noiseprotocol is not available in this Home "
                "Assistant; encrypted OTA cannot run") from err
        try:
            psk = base64.b64decode(psk_b64)
        except Exception as err:  # noqa: BLE001
            raise OtaError("station API key is not valid base64") \
                from err
        if len(psk) != 32:
            raise OtaError("station API key is not 32 bytes")
        proto = NoiseConnection.from_name(
            b"Noise_NNpsk0_25519_ChaChaPoly_SHA256")
        proto.set_as_initiator()
        proto.set_psks(psk)
        proto.set_prologue(prologue)
        proto.start_handshake()
        # NNpsk0: initiator writes, responder writes, done. The
        # frame payload is a handshake status byte (0 = ok) plus
        # the Noise message, matching espota2; the device rejects
        # a frame whose first payload byte is not the status.
        await self._write_frame(b"\x00" + proto.write_message())
        payload = await self._read_frame()
        if not payload or payload[0] != 0:
            reason = payload[1:].decode("utf-8", "replace") \
                if len(payload) > 1 else "no reason given"
            raise OtaError(f"device rejected Noise handshake: {reason}")
        try:
            proto.read_message(payload[1:])
        except Exception as err:  # noqa: BLE001
            raise OtaError(
                "Noise handshake failed (wrong station key?)") from err
        if not proto.handshake_finished:
            raise OtaError("Noise handshake did not finish")
        self._proto = proto

    async def _write_frame(self, payload: bytes) -> None:
        header = bytes([0x01, (len(payload) >> 8) & 0xFF,
                        len(payload) & 0xFF])
        await self.write_raw(header + payload)

    async def _read_frame(self) -> bytes:
        header = await self.read_raw(3)
        if header[0] != 0x01:
            raise OtaError(
                f"bad Noise frame indicator 0x{header[0]:02X}")
        return await self.read_raw((header[1] << 8) | header[2])

    async def write(self, data: bytes) -> None:
        if self._proto is None:
            await self.write_raw(data)
            return
        for offset in range(0, len(data), _NOISE_MAX_PLAINTEXT):
            chunk = data[offset:offset + _NOISE_MAX_PLAINTEXT]
            await self._write_frame(self._proto.encrypt(chunk))

    async def read_exactly(self, amount: int, what: str,
                           expect: int | None = None) -> bytes:
        while len(self._buffer) < amount:
            if self._proto is None:
                self._buffer += await self.read_raw(
                    amount - len(self._buffer))
            else:
                frame = await self._read_frame()
                try:
                    self._buffer += self._proto.decrypt(frame)
                except Exception as err:  # noqa: BLE001
                    raise OtaError(
                        f"decrypt failed reading {what}") from err
        data = bytes(self._buffer[:amount])
        del self._buffer[:amount]
        if data and data[0] in _ERROR_NAMES:
            raise OtaError(
                f"device error reading {what}: "
                f"{_ERROR_NAMES[data[0]]} (0x{data[0]:02X})")
        if expect is not None and (not data or data[0] != expect):
            got = f"0x{data[0]:02X}" if data else "nothing"
            raise OtaError(
                f"unexpected response reading {what}: {got}, "
                f"expected 0x{expect:02X}")
        return data

    def close(self) -> None:
        self._writer.close()


async def upload_image(
    host: str,
    image: bytes,
    *,
    password: str | None = None,
    noise_psk: str | None = None,
    allow_plaintext: bool = False,
    progress: Callable[[int, int], None] | None = None,
    port: int = OTA_PORT,
) -> dict:
    """Upload one app image via ESPHome OTA v2. Returns a summary.

    Fails closed: with a noise key configured, a station that does
    not offer encryption is refused unless allow_plaintext was an
    explicit decision for this run.
    """
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port), 15)
    transport = _Transport(reader, writer)
    try:
        await transport.write_raw(_MAGIC)
        ack = await transport.read_raw(2)
        if ack[0] != _RESP_OK:
            raise OtaError(
                f"unexpected OTA greeting 0x{ack[0]:02X}")
        version = ack[1]
        if version not in (1, 2):
            raise OtaError(f"unsupported OTA version {version}")
        features = _CLIENT_COMPRESSION | _CLIENT_SHA256_AUTH \
            | _CLIENT_EXTENDED
        if noise_psk:
            features |= _CLIENT_ENCRYPTION
        await transport.write_raw(bytes([features]))
        first = await transport.read_raw(1)
        feature_ack = first
        server_features = 0
        extended = False
        if first[0] == _RESP_FEATURE_FLAGS:
            flags = await transport.read_raw(1)
            feature_ack = first + flags
            server_features = flags[0]
            extended = True
        elif first[0] == _RESP_SUPPORTS_COMPRESSION:
            server_features = _SERVER_COMPRESSION
        encrypted = False
        if noise_psk and server_features & _SERVER_ENCRYPTION:
            await transport.start_noise(
                noise_psk,
                noise_prologue(_MAGIC, ack, features, feature_ack))
            encrypted = True
        elif noise_psk and not allow_plaintext:
            raise OtaError(
                "station did not offer OTA encryption and a key is "
                "configured; refusing plaintext upload")
        # Auth: encrypted sessions authenticate by the handshake and
        # the device sends AUTH_OK inside the channel; password
        # stations challenge here.
        auth = await transport.read_exactly(1, "auth", None)
        if auth[0] in (_RESP_REQUEST_AUTH, _RESP_REQUEST_SHA256_AUTH):
            if encrypted:
                raise OtaError(
                    "device requested password auth inside an "
                    "encrypted session")
            if not password:
                raise OtaError(
                    "device requests an OTA password, none configured")
            sha = auth[0] == _RESP_REQUEST_SHA256_AUTH
            nonce_size = 64 if sha else 32
            nonce = (await transport.read_exactly(
                nonce_size, "auth nonce")).decode()
            cnonce = _secrets.token_hex(nonce_size // 2)
            await transport.write(cnonce.encode())
            hasher = hashlib.sha256() if sha else hashlib.md5()
            hasher.update(password.encode())
            hasher.update(nonce.encode())
            hasher.update(cnonce.encode())
            await transport.write(hasher.hexdigest().encode())
            await transport.read_exactly(1, "auth result",
                                         _RESP_AUTH_OK)
        elif auth[0] != _RESP_AUTH_OK:
            raise OtaError(
                f"unexpected auth response 0x{auth[0]:02X}")
        if extended:
            await transport.write(bytes([0x00]))  # OTA type: app
        payload = image
        compressed = False
        if server_features & _SERVER_COMPRESSION:
            payload = gzip.compress(image, compresslevel=9)
            compressed = True
        await transport.write(len(payload).to_bytes(4, "big"))
        await transport.read_exactly(1, "update prepare",
                                     _RESP_UPDATE_PREPARE_OK)
        await transport.write(
            hashlib.md5(payload).hexdigest().encode())
        await transport.read_exactly(1, "file checksum",
                                     _RESP_BIN_MD5_OK)
        offset = 0
        while offset < len(payload):
            chunk = payload[offset:offset + _UPLOAD_BLOCK]
            await transport.write(chunk)
            offset += len(chunk)
            if version >= 2:
                await transport.read_exactly(1, "chunk ack",
                                             _RESP_CHUNK_OK)
            if progress is not None:
                progress(offset, len(payload))
        await transport.read_exactly(1, "receive result",
                                     _RESP_RECEIVE_OK)
        await transport.read_exactly(1, "update end",
                                     _RESP_UPDATE_END_OK)
        try:
            await transport.write(bytes([_RESP_OK]))
        except OtaError:
            pass  # device already rebooting; espota2 treats as ok
        return {"bytes": len(image), "uploaded_bytes": len(payload),
                "compressed": compressed, "encrypted": encrypted,
                "ota_version": version}
    finally:
        transport.close()


async def run_pair_update(
    *,
    pair: PairImages,
    pair_checks: list[dict],
    rollback: PairImages | None,
    rollback_checks: list[dict],
    state_provider: Callable[[], Awaitable[dict]],
    uploader: Callable[[str, bytes], Awaitable[dict]],
    verify: Callable[[str, dict], Awaitable[bool]],
    expected_bssids: list[str] | None = None,
    allow_degraded_bermuda: bool = False,
    allow_no_rollback: bool = False,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    """Proxy first, verify, capture second, verify. Stop on failure.

    state_provider returns a fresh protocol-1 HA-state document;
    verify(phase, state) is polled by the caller-provided callable
    until it returns True or raises/times out (the manager owns the
    polling loop and timeout). Between phases the capture preflight
    additionally requires the running build to be the manifest build.
    """
    result: dict[str, Any] = {
        "ok": False, "build_id": pair.build_id, "phases": {},
        "failed_phase": None, "error": None,
    }

    def emit(event: dict) -> None:
        if progress is not None:
            progress(event)

    for phase in ROLES:
        emit({"event": "phase_start", "phase": phase})
        ha_state = await state_provider()
        gate = preflight(
            phase=phase, ha_state=ha_state, pair=pair,
            pair_checks=pair_checks, rollback=rollback,
            rollback_checks=rollback_checks,
            expected_bssids=expected_bssids,
            allow_degraded_bermuda=allow_degraded_bermuda,
            allow_no_rollback=allow_no_rollback)
        result["phases"][phase] = {"preflight": gate}
        if not gate["ok"]:
            result["failed_phase"] = phase
            result["error"] = (
                f"{phase} preflight failed: "
                + ", ".join(gate["failed"]))
            emit({"event": "failed", **result})
            return result
        try:
            summary = await uploader(phase, pair.images[phase])
        except Exception as err:  # noqa: BLE001 - reported, not hidden
            result["failed_phase"] = phase
            result["error"] = f"{phase} upload failed: {err}"
            emit({"event": "failed", **result})
            return result
        result["phases"][phase]["upload"] = summary
        emit({"event": "uploaded", "phase": phase, **summary})
        try:
            verified = await verify(phase, ha_state)
        except Exception as err:  # noqa: BLE001
            verified = False
            result["error"] = f"{phase} verification failed: {err}"
        result["phases"][phase]["verified"] = bool(verified)
        if not verified:
            result["failed_phase"] = phase
            result["error"] = result["error"] or (
                f"{phase} image uploaded but the station did not "
                "return as expected; do not toggle capture, check "
                "live state before any retry")
            emit({"event": "failed", **result})
            return result
        emit({"event": "verified", "phase": phase})
    result["ok"] = True
    emit({"event": "complete", **result})
    return result
