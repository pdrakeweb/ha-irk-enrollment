"""Stage 2 OTA: manifest/preflight gates, pair sequence, espota2."""

import asyncio
import gzip
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1]
        / "custom_components" / "irk_enrollment"),
)

import ota  # noqa: E402


def _image(role: str, size: int) -> bytes:
    seed = role.encode()
    return (seed * (size // len(seed) + 1))[:size]


def _pair(build="abc1234"):
    images = {"proxy": _image("proxy", 1_161_312),
              "capture": _image("capture", 980_720)}
    manifest = {
        "protocol": 1, "build_id": build, "git_head": build + "f" * 33,
        "sequence": ["proxy", "capture"],
        "images": {role: {"file": f"{role}-{build}.ota.bin",
                          "size": len(data),
                          "sha256": ota.sha256_hex(data)}
                   for role, data in images.items()},
    }
    return ota.PairImages(manifest, images)


def _ha_state(**overrides):
    state = {
        "protocol": 1,
        "checked_utc": datetime.now(timezone.utc).isoformat(),
        "ha_reachable": True, "ha_restart_in_progress": False,
        "ceremony_state": "idle", "firmware_mode": "proxy",
        "firmware_build": "old9999", "advertising": False,
        "capture_window_active": False,
        "bermuda_active": 6, "bermuda_total": 6,
        "wifi_bssid": "E4:38:83:E9:C8:F6", "wifi_signal_dbm": -65,
        "heap_free": 78028, "heap_min_free": 66396,
        "heap_largest_block": 69632, "boot_count": 36,
        "reset_reason": "software",
    }
    state.update(overrides)
    return state


def test_manifest_validation_and_tamper():
    pair = _pair()
    checks = []
    assert ota.validate_manifest(
        pair.manifest, pair.images, "staged", checks)
    tampered = dict(pair.images)
    tampered["proxy"] = _image("proxy", 1_161_312)[:-1] + b"X"
    checks = []
    assert not ota.validate_manifest(
        pair.manifest, tampered, "staged", checks)
    assert "staged_proxy_sha256" in [
        c["check"] for c in checks if not c["ok"]]


def test_load_pair_rejects_path_like_names(tmp_path):
    pair = _pair()
    manifest = json.loads(json.dumps(pair.manifest))
    manifest["images"]["proxy"]["file"] = "../proxy.ota.bin"
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    checks = []
    assert ota.load_pair(tmp_path, "staged", checks) is None


def test_preflight_gates_and_waivers():
    pair = _pair()
    rollback = _pair("old9999")
    ok = ota.preflight(
        phase="proxy", ha_state=_ha_state(), pair=pair,
        pair_checks=[], rollback=rollback, rollback_checks=[],
        expected_bssids=["E4:38:83:E9:C8:F6"],
        station_reachable=True)
    assert ok["ok"], ok["failed"]

    degraded = ota.preflight(
        phase="proxy",
        ha_state=_ha_state(bermuda_active=5, heap_largest_block=9000,
                           wifi_bssid="60:22:32:2D:31:B5",
                           ceremony_state="advertising"),
        pair=pair, pair_checks=[], rollback=None, rollback_checks=[],
        expected_bssids=["E4:38:83:E9:C8:F6"])
    assert not degraded["ok"]
    for name in ("bermuda_all_active", "heap_largest_block_healthy",
                 "wifi_bssid_expected", "ceremony_idle",
                 "rollback_manifest_available"):
        assert name in degraded["failed"]

    waived = ota.preflight(
        phase="proxy", ha_state=_ha_state(bermuda_active=5),
        pair=pair, pair_checks=[], rollback=None, rollback_checks=[],
        allow_degraded_bermuda=True, allow_no_rollback=True)
    assert waived["ok"], waived["failed"]

    # Capture phase requires the running build to be the manifest
    # build, proving the proxy phase landed.
    capture = ota.preflight(
        phase="capture", ha_state=_ha_state(), pair=pair,
        pair_checks=[], rollback=rollback, rollback_checks=[])
    assert "running_build_is_manifest" in capture["failed"]
    capture_ok = ota.preflight(
        phase="capture",
        ha_state=_ha_state(firmware_build=pair.build_id),
        pair=pair, pair_checks=[], rollback=rollback,
        rollback_checks=[])
    assert capture_ok["ok"], capture_ok["failed"]


def test_pair_sequence_proxy_then_capture():
    pair = _pair()
    uploads = []
    states = [_ha_state(), _ha_state(firmware_build=pair.build_id)]

    async def state_provider():
        return states.pop(0)

    async def uploader(phase, image):
        uploads.append((phase, len(image)))
        return {"bytes": len(image)}

    async def verify(phase, _state):
        return True

    result = asyncio.run(ota.run_pair_update(
        pair=pair, pair_checks=[], rollback=_pair("old9999"),
        rollback_checks=[], state_provider=state_provider,
        uploader=uploader, verify=verify))
    assert result["ok"]
    assert [phase for phase, _ in uploads] == ["proxy", "capture"]


def test_pair_sequence_stops_on_upload_failure():
    pair = _pair()
    uploads = []

    async def state_provider():
        return _ha_state()

    async def uploader(phase, image):
        uploads.append(phase)
        raise ota.OtaError("device closed connection")

    async def verify(phase, _state):
        return True

    result = asyncio.run(ota.run_pair_update(
        pair=pair, pair_checks=[], rollback=None, rollback_checks=[],
        state_provider=state_provider, uploader=uploader,
        verify=verify, allow_no_rollback=True))
    assert not result["ok"]
    assert result["failed_phase"] == "proxy"
    assert uploads == ["proxy"]  # capture never attempted


def test_pair_sequence_stops_on_preflight():
    pair = _pair()

    async def state_provider():
        return _ha_state(ceremony_state="advertising")

    async def uploader(phase, image):  # pragma: no cover
        raise AssertionError("must not upload")

    async def verify(phase, _state):  # pragma: no cover
        return True

    result = asyncio.run(ota.run_pair_update(
        pair=pair, pair_checks=[], rollback=_pair("old9999"),
        rollback_checks=[], state_provider=state_provider,
        uploader=uploader, verify=verify))
    assert not result["ok"]
    assert "ceremony_idle" in result["error"]


async def _fake_device(reader, writer, *, password=None,
                       compression=True):
    """Minimal ESPHome OTA v2 server: extended features, optional
    SHA256 password auth, chunk acks, MD5 check."""
    magic = await reader.readexactly(5)
    assert magic == bytes([0x6C, 0x26, 0xF7, 0x5C, 0x45])
    writer.write(bytes([0x00, 2]))
    features = (await reader.readexactly(1))[0]
    assert features & 0x04  # extended protocol advertised
    writer.write(bytes([0x48, 0x01 if compression else 0x00]))
    if password:
        nonce = "a" * 64
        writer.write(bytes([0x02]) + nonce.encode())
        cnonce = (await reader.readexactly(64)).decode()
        result = (await reader.readexactly(64)).decode()
        expect = hashlib.sha256(
            (password + nonce + cnonce).encode()).hexdigest()
        assert result == expect
        writer.write(bytes([0x41]))
    else:
        writer.write(bytes([0x41]))
    ota_type = (await reader.readexactly(1))[0]
    assert ota_type == 0
    size = int.from_bytes(await reader.readexactly(4), "big")
    writer.write(bytes([0x42]))
    md5 = (await reader.readexactly(32)).decode()
    writer.write(bytes([0x43]))
    received = bytearray()
    while len(received) < size:
        chunk = await reader.readexactly(
            min(8192, size - len(received)))
        received += chunk
        writer.write(bytes([0x47]))
        await writer.drain()
    assert hashlib.md5(bytes(received)).hexdigest() == md5
    writer.write(bytes([0x44, 0x45]))
    await writer.drain()
    writer.close()
    return bytes(received)


def test_upload_plaintext_compressed():
    image = _image("proxy", 200_000)

    async def run():
        received = {}

        async def handler(reader, writer):
            received["data"] = await _fake_device(reader, writer)

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            summary = await ota.upload_image(
                "127.0.0.1", image, port=port)
        return summary, received["data"]

    summary, data = asyncio.run(run())
    assert summary["compressed"] is True
    assert summary["encrypted"] is False
    assert gzip.decompress(data) == image


def test_upload_password_auth():
    image = _image("capture", 50_000)

    async def run():
        async def handler(reader, writer):
            await _fake_device(reader, writer, password="hunter2",
                               compression=False)

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            return await ota.upload_image(
                "127.0.0.1", image, password="hunter2", port=port)

    summary = asyncio.run(run())
    assert summary["bytes"] == len(image)


def test_upload_refuses_plaintext_when_key_configured():
    async def run():
        async def handler(reader, writer):
            await reader.readexactly(5)
            writer.write(bytes([0x00, 2]))
            await reader.readexactly(1)
            writer.write(bytes([0x48, 0x01]))  # no encryption offered
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            try:
                await ota.upload_image(
                    "127.0.0.1", b"x" * 1000,
                    noise_psk="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
                    port=port)
            except ota.OtaError as err:
                return str(err)
        raise AssertionError("plaintext upload was not refused")

    assert "refusing plaintext" in asyncio.run(run())


def test_noise_prologue_binds_transcript():
    prologue = ota.noise_prologue(
        bytes([0x6C, 0x26, 0xF7, 0x5C, 0x45]), bytes([0x00, 2]),
        0x0F, bytes([0x48, 0x05]))
    assert prologue == (
        b"NoiseOTAInit" + bytes([0x6C, 0x26, 0xF7, 0x5C, 0x45])
        + bytes([0x00, 2, 0x0F, 0x48, 0x05]))


import tempfile  # noqa: E402
import unittest  # noqa: E402



def _release(build="new1234", rollback_build="old9999",
             tamper=False, broken_rollback=False):
    """Fake GitHub release JSON + asset bytes for a pair."""
    pair = _pair(build)
    blobs = {"manifest.json": json.dumps(pair.manifest).encode()}
    for role, data in pair.images.items():
        blobs[pair.manifest["images"][role]["file"]] = data
    if tamper:
        name = pair.manifest["images"]["proxy"]["file"]
        blobs[name] = blobs[name][:-1] + b"X"
    if rollback_build:
        rollback = _pair(rollback_build)
        blobs["rollback-manifest.json"] = json.dumps(
            rollback.manifest).encode()
        if not broken_rollback:
            for role, data in rollback.images.items():
                blobs[rollback.manifest["images"][role]["file"]] = data
    release = {
        "tag_name": f"station-{build}",
        "assets": [
            {"name": name, "size": len(data),
             "url": f"https://api.github.com/assets/{name}",
             "browser_download_url":
                 f"https://github.com/x/y/releases/download/{name}"}
            for name, data in blobs.items()
        ],
    }
    return release, blobs


def _fetch(directory, release, blobs, repo="owner/repo", tag=None):
    async def fetch_json(url):
        assert url.startswith("https://api.github.com/repos/")
        return release

    async def fetch_asset(asset, cap):
        data = blobs[asset["name"]]
        assert len(data) <= cap
        return data

    return asyncio.run(ota.fetch_release_pair(
        repo=repo, tag=tag, directory=directory,
        fetch_json=fetch_json, fetch_asset=fetch_asset))


def test_github_repo_and_url_validation():
    assert ota.parse_github_repo(" owner/repo ") == "owner/repo"
    for bad in ("", "repo", "a/b/c", "../x", "a/../b", "a b/c"):
        try:
            ota.parse_github_repo(bad)
        except ota.OtaError:
            pass
        else:
            raise AssertionError(f"accepted bad repo {bad!r}")
    assert ota.github_release_api_url("o/r", None).endswith(
        "/releases/latest")
    assert ota.github_release_api_url("o/r", "v1.2").endswith(
        "/releases/tags/v1.2")


def test_fetch_release_stages_pair_and_rollback(tmp_path):
    release, blobs = _release()
    result = _fetch(tmp_path, release, blobs)
    assert result["build_id"] == "new1234"
    assert result["rollback_build_id"] == "old9999"
    assert result["tag"] == "station-new1234"
    checks = []
    pair = ota.load_pair(tmp_path, "staged", checks)
    assert pair is not None and pair.build_id == "new1234"
    checks = []
    rollback = ota.load_pair(tmp_path / "rollback", "rollback",
                             checks)
    assert rollback is not None and rollback.build_id == "old9999"
    source = json.loads((tmp_path / "source.json").read_text())
    assert source["repo"] == "owner/repo"
    assert not (tmp_path / ".incoming").exists()


def test_fetch_release_without_rollback(tmp_path):
    release, blobs = _release(rollback_build=None)
    result = _fetch(tmp_path, release, blobs)
    assert result["rollback_build_id"] is None
    assert not (tmp_path / "rollback").exists()


def test_fetch_release_tamper_stages_nothing(tmp_path):
    # Stage a known-good pair first; a tampered pull must not
    # destroy it.
    release, blobs = _release()
    _fetch(tmp_path, release, blobs)
    bad_release, bad_blobs = _release(build="bad5678", tamper=True)
    try:
        _fetch(tmp_path, bad_release, bad_blobs)
    except ota.OtaError as err:
        assert "staged_proxy_sha256" in str(err)
    else:
        raise AssertionError("tampered release staged")
    checks = []
    pair = ota.load_pair(tmp_path, "staged", checks)
    assert pair is not None and pair.build_id == "new1234"


def test_fetch_release_broken_rollback_fails_pull(tmp_path):
    release, blobs = _release(broken_rollback=True)
    try:
        _fetch(tmp_path, release, blobs)
    except ota.OtaError as err:
        assert "rollback" in str(err)
    else:
        raise AssertionError("broken rollback release staged")
    assert not (tmp_path / "manifest.json").exists()


def test_fetch_release_missing_manifest_asset(tmp_path):
    release, blobs = _release()
    release["assets"] = [a for a in release["assets"]
                         if a["name"] != "manifest.json"]
    try:
        _fetch(tmp_path, release, blobs)
    except ota.OtaError as err:
        assert "manifest.json" in str(err)
    else:
        raise AssertionError("release without manifest staged")

class TestOta(unittest.TestCase):
    """unittest wrapper so `unittest discover tests` runs these."""

    def _run(self, fn):
        if fn.__code__.co_argcount:
            with tempfile.TemporaryDirectory() as directory:
                fn(Path(directory))
        else:
            fn()

    def test_all(self):
        for name, fn in sorted(globals().items()):
            if name.startswith("test_") and callable(fn):
                with self.subTest(name=name):
                    self._run(fn)


if __name__ == "__main__":
    unittest.main()
