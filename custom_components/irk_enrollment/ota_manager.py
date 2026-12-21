"""Stage 2 OTA manager: HA-side glue around ota.py.

Collects the protocol-1 HA-state document from the station's
diagnostic entities, discovers the station host and API key from its
ESPHome config entry (key stays in this process; never logged,
stored, or sent to the panel), runs the shared preflight gates, and
drives the slot-aware pair sequence with live verification between
phases. One update at a time; a ceremony cannot start while an
update runs, and an update cannot start while a ceremony is pending
(preflight ceremony_idle gate).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import ota
from .const import (
    CONF_OTA_EXPECTED_BSSIDS,
    CONF_OTA_GITHUB_REPO,
    CONF_OTA_GITHUB_TOKEN,
    CONF_OTA_HOST,
    CONF_OTA_PAIR_DIR,
)
from .core import derive_ceremony_state

_LOGGER = logging.getLogger(__name__)

_VERIFY_TIMEOUT_SECONDS = 240
_VERIFY_POLL_SECONDS = 3


def _option(entry, key, default):
    return entry.options.get(key, entry.data.get(key, default))


class OtaManager:
    """Runtime OTA state for one config entry."""

    def __init__(self, hass: HomeAssistant, manager: Any) -> None:
        self.hass = hass
        self.manager = manager
        self._task: asyncio.Task | None = None
        self.state: dict[str, Any] = {
            "running": False,
            "phase": None,
            "progress_percent": None,
            "last_result": None,
            "last_preflight": None,
            "last_fetch": None,
        }
        self._fetching = False

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def async_stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    # -- station discovery -------------------------------------------

    def _sibling_state(self, domain: str, suffix: str) -> str | None:
        entity_id = self.manager._station_sibling(domain, suffix)
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unavailable", "unknown"):
            return None
        return state.state

    def _sibling_number(self, suffix: str) -> float | None:
        raw = self._sibling_state("sensor", suffix)
        try:
            return float(raw) if raw is not None else None
        except ValueError:
            return None

    def station_connection(self) -> tuple[str, str | None]:
        """(host, noise_psk) for the station, from its ESPHome entry.

        Matched through the device registry: the advertising switch's
        device carries the ESPHome config entry that owns it. The key
        is returned only to the uploader call site.
        """
        configured_host = _option(self.manager.entry, CONF_OTA_HOST, None)
        registry = er.async_get(self.hass)
        switch_entry = registry.async_get(self.manager.advertising_switch)
        device_id = getattr(switch_entry, "device_id", None)
        entries = []
        if device_id:
            device = dr.async_get(self.hass).async_get(device_id)
            if device is not None and device.config_entry_id:
                # HA 2026.12: single config entry per device;
                # DeviceEntry.config_entries is deprecated.
                entry = self.hass.config_entries.async_get_entry(
                    device.config_entry_id)
                if entry is not None and entry.domain == "esphome":
                    entries.append(entry)
        if not entries:
            entries = [
                entry for entry in
                self.hass.config_entries.async_entries("esphome")
                if entry.data.get("noise_psk")
            ]
            if len(entries) != 1:
                raise ValueError(
                    "could not match the capture station to exactly "
                    "one ESPHome config entry; set the OTA host option "
                    "and check the station device")
        entry = entries[0]
        host = configured_host or entry.data.get("host")
        if not host:
            raise ValueError("station host is not known")
        return str(host), entry.data.get("noise_psk")

    def pair_dir(self) -> Path:
        configured = _option(self.manager.entry, CONF_OTA_PAIR_DIR, None)
        if configured:
            return Path(str(configured))
        return Path(self.hass.config.path("irk_ota"))

    def expected_bssids(self) -> list[str]:
        raw = _option(self.manager.entry, CONF_OTA_EXPECTED_BSSIDS, [])
        if isinstance(raw, str):
            return [part.strip() for part in raw.split(",")
                    if part.strip()]
        return [str(part) for part in raw or []]

    # -- HA state document --------------------------------------------

    def collect_ha_state(self) -> dict:
        manager = self.manager
        advertising = manager._advertising_state()
        ceremony = derive_ceremony_state(
            pending=manager.pending is not None,
            waiting_for_station=manager.waiting_for_station,
            advertising=advertising,
        )
        health = manager.room_tracker.proxy_health_payload()
        proxies = health.get("proxies") or []
        total = len(proxies)
        active = sum(1 for row in proxies if row.get("connected"))
        capture_window = self._sibling_state(
            "binary_sensor", "_capture_window_active")
        boot_count = self._sibling_number("_boot_count")
        return {
            "protocol": 1,
            "checked_utc": datetime.now(timezone.utc).isoformat(),
            "ha_reachable": True,
            "ha_restart_in_progress": bool(
                getattr(self.hass, "is_stopping", False)),
            "ceremony_state": ceremony,
            "firmware_mode": manager._firmware_mode(),
            "firmware_build": self._sibling_state(
                "sensor", "_firmware_build"),
            "running_partition": self._sibling_state(
                "sensor", "_running_partition"),
            "other_partition": self._sibling_state(
                "sensor", "_other_partition"),
            "ota_target_role": self._sibling_state(
                "sensor", "_ota_target_role"),
            "advertising": advertising,
            "capture_window_active": (
                capture_window == "on"
                if capture_window is not None else None),
            "bermuda_active": active,
            "bermuda_total": total,
            "wifi_bssid": self._sibling_state("sensor", "_wi_fi_bssid")
            or self._sibling_state("sensor", "_wifi_bssid"),
            "wifi_signal_dbm": self._sibling_number("_wi_fi_signal")
            or self._sibling_number("_wifi_signal"),
            "heap_free": self._sibling_number("_heap_free"),
            "heap_min_free": self._sibling_number("_heap_min_free"),
            "heap_largest_block": self._sibling_number(
                "_heap_largest_block"),
            "boot_count": int(boot_count) if boot_count else None,
            "reset_reason": self._sibling_state(
                "sensor", "_reset_reason"),
        }

    # -- staged pairs ---------------------------------------------------

    def _load_pairs(self):
        directory = self.pair_dir()
        pair_checks: list[dict] = []
        pair = ota.load_pair(directory, "staged", pair_checks)
        rollback_checks: list[dict] = []
        rollback = None
        for candidate in (directory / "rollback",
                          directory / "rollback-pair"):
            if (candidate / "manifest.json").is_file():
                rollback = ota.load_pair(
                    candidate, "rollback", rollback_checks)
                break
        return pair, pair_checks, rollback, rollback_checks

    async def _async_load_pairs(self):
        return await self.hass.async_add_executor_job(self._load_pairs)

    @staticmethod
    def _pair_summary(pair, checks) -> dict:
        if pair is None:
            return {"staged": False,
                    "failed": [c["check"] for c in checks
                               if not c["ok"]]}
        return {
            "staged": True,
            "build_id": pair.build_id,
            "git_head": pair.manifest.get("git_head"),
            "images": {
                role: {"size": len(data),
                       "sha256": ota.sha256_hex(data)}
                for role, data in pair.images.items()
            },
        }

    async def async_status(self) -> dict:
        pair, pair_checks, rollback, rollback_checks = \
            await self._async_load_pairs()
        return {
            "running": self.running,
            "phase": self.state["phase"],
            "progress_percent": self.state["progress_percent"],
            "pair_dir": str(self.pair_dir()),
            "staged": self._pair_summary(pair, pair_checks),
            "rollback": self._pair_summary(rollback, rollback_checks),
            "station": self.collect_ha_state(),
            "github_repo": _option(
                self.manager.entry, CONF_OTA_GITHUB_REPO, None),
            "last_fetch": self.state["last_fetch"],
            "last_preflight": self.state["last_preflight"],
            "last_result": self.state["last_result"],
        }

    # -- GitHub release pull -------------------------------------------
    # Downloads and stages only; install stays the explicit
    # preflight + ota_start path. The optional token (private repo)
    # is used for the API/asset requests and never logged or sent
    # to the panel.

    async def async_fetch_release(
        self, *, repo: str | None = None, tag: str | None = None,
    ) -> dict:
        if self.running:
            raise ValueError(
                "a firmware update is running; fetch after it "
                "finishes")
        if self._fetching:
            raise ValueError("a release fetch is already running")
        repo = repo or _option(
            self.manager.entry, CONF_OTA_GITHUB_REPO, None)
        if not repo:
            raise ValueError(
                "no GitHub repository configured; set the OTA "
                "GitHub repo option (owner/repo) or pass repo")
        token = _option(
            self.manager.entry, CONF_OTA_GITHUB_TOKEN, None)
        session = async_get_clientsession(self.hass)
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"

        async def fetch_json(url: str):
            async with session.get(
                    url, headers=headers,
                    timeout=30) as response:
                if response.status == 404:
                    raise ota.OtaError(
                        "GitHub release not found (repository or "
                        "tag does not exist, or the repository is "
                        "private and no token is configured)")
                if response.status in (401, 403):
                    raise ota.OtaError(
                        f"GitHub refused the release request "
                        f"(HTTP {response.status}: token invalid or "
                        "rate limited)")
                if response.status != 200:
                    raise ota.OtaError(
                        f"GitHub release request failed "
                        f"(HTTP {response.status})")
                return await response.json()

        async def fetch_asset(asset: dict, cap: int) -> bytes:
            # The API asset URL honors the token for private repos;
            # the browser URL is the public CDN link.
            if token and asset.get("url"):
                url = str(asset["url"])
                asset_headers = {
                    **headers, "Accept": "application/octet-stream"}
            else:
                url = str(asset.get("browser_download_url") or "")
                asset_headers = {}
            if not url.startswith("https://"):
                raise ota.OtaError(
                    f"release asset {asset.get('name')!r} has no "
                    "HTTPS download URL")
            async with session.get(
                    url, headers=asset_headers,
                    timeout=120) as response:
                if response.status != 200:
                    raise ota.OtaError(
                        f"downloading {asset.get('name')} failed "
                        f"(HTTP {response.status})")
                data = bytearray()
                async for chunk in response.content.iter_chunked(
                        65536):
                    data += chunk
                    if len(data) > cap:
                        raise ota.OtaError(
                            f"release asset {asset.get('name')} "
                            f"exceeds {cap} bytes")
                return bytes(data)

        async def stage(*args):
            return await self.hass.async_add_executor_job(
                ota.stage_release_pair, *args)

        self._fetching = True
        try:
            result = await ota.fetch_release_pair(
                repo=str(repo), tag=tag or None,
                directory=self.pair_dir(),
                fetch_json=fetch_json, fetch_asset=fetch_asset,
                stage=stage,
            )
        except ota.OtaError as err:
            raise ValueError(str(err)) from None
        finally:
            self._fetching = False
        self.state["last_fetch"] = result
        _LOGGER.info(
            "Station OTA: staged pair %s from %s release %s",
            result.get("build_id"), result.get("repo"),
            result.get("tag"))
        return result

    async def async_preflight(
        self,
        *,
        allow_degraded_bermuda: bool = False,
        allow_no_rollback: bool = False,
    ) -> dict:
        pair, pair_checks, rollback, rollback_checks = \
            await self._async_load_pairs()
        reachable = None
        try:
            host, _psk = self.station_connection()
            _reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, ota.OTA_PORT), 5)
            writer.close()
            reachable = True
        except Exception:  # noqa: BLE001 - reported as a check
            reachable = False
        result = ota.preflight(
            phase="proxy",
            ha_state=self.collect_ha_state(),
            pair=pair, pair_checks=pair_checks,
            rollback=rollback, rollback_checks=rollback_checks,
            expected_bssids=self.expected_bssids(),
            allow_degraded_bermuda=allow_degraded_bermuda,
            allow_no_rollback=allow_no_rollback,
            station_reachable=reachable,
        )
        self.state["last_preflight"] = result
        return result

    # -- update run -----------------------------------------------------

    async def async_start(
        self,
        *,
        allow_degraded_bermuda: bool = False,
        allow_no_rollback: bool = False,
        allow_plaintext: bool = False,
    ) -> dict:
        if self.running:
            raise ValueError("a firmware update is already running")
        if self.manager.pending is not None:
            raise ValueError(
                "an enrollment ceremony is pending; finish or stop "
                "it before updating firmware")
        pair, pair_checks, rollback, rollback_checks = \
            await self._async_load_pairs()
        if pair is None:
            failed = [c["check"] for c in pair_checks if not c["ok"]]
            raise ValueError(
                "no valid staged pair in "
                f"{self.pair_dir()}: {', '.join(failed)}")
        host, noise_psk = self.station_connection()
        self.state.update(
            {"running": True, "phase": None,
             "progress_percent": None, "last_result": None})
        self._task = self.hass.async_create_task(
            self._async_run(
                pair=pair, pair_checks=pair_checks,
                rollback=rollback, rollback_checks=rollback_checks,
                host=host, noise_psk=noise_psk,
                allow_degraded_bermuda=allow_degraded_bermuda,
                allow_no_rollback=allow_no_rollback,
                allow_plaintext=allow_plaintext,
            ))
        return {"started": True, "build_id": pair.build_id}

    async def _async_run(self, **kwargs) -> None:
        pair = kwargs["pair"]
        pre_partition = self.collect_ha_state().get(
            "running_partition")

        async def state_provider() -> dict:
            return self.collect_ha_state()

        async def uploader(phase: str, image: bytes) -> dict:
            self.state["phase"] = phase
            self.state["progress_percent"] = 0

            def progress(done: int, total: int) -> None:
                self.state["progress_percent"] = round(
                    100 * done / total) if total else None

            return await ota.upload_image(
                kwargs["host"], image,
                noise_psk=kwargs["noise_psk"],
                allow_plaintext=kwargs["allow_plaintext"],
                progress=progress)

        async def verify(phase: str, _pre_state: dict) -> bool:
            deadline = asyncio.get_event_loop().time() \
                + _VERIFY_TIMEOUT_SECONDS
            while asyncio.get_event_loop().time() < deadline:
                await asyncio.sleep(_VERIFY_POLL_SECONDS)
                state = self.collect_ha_state()
                if state["firmware_mode"] != "proxy":
                    continue
                if state["firmware_build"] != pair.build_id:
                    continue
                if state["advertising"] is not False:
                    continue
                if state["ceremony_state"] != "idle":
                    continue
                if phase == "proxy" and pre_partition and \
                        state["running_partition"] == pre_partition:
                    # New proxy must land in the former capture slot.
                    continue
                if phase == "capture" and \
                        not kwargs["allow_degraded_bermuda"] and \
                        state["bermuda_active"] != \
                        state["bermuda_total"]:
                    continue
                return True
            return False

        def progress(event: dict) -> None:
            _LOGGER.info("Station OTA: %s", event.get("event"))

        try:
            result = await ota.run_pair_update(
                pair=pair, pair_checks=kwargs["pair_checks"],
                rollback=kwargs["rollback"],
                rollback_checks=kwargs["rollback_checks"],
                state_provider=state_provider, uploader=uploader,
                verify=verify,
                expected_bssids=self.expected_bssids(),
                allow_degraded_bermuda=kwargs[
                    "allow_degraded_bermuda"],
                allow_no_rollback=kwargs["allow_no_rollback"],
                progress=progress)
        except Exception as err:  # noqa: BLE001
            result = {"ok": False, "build_id": pair.build_id,
                      "error": f"update crashed: {err}"}
            _LOGGER.exception("Station OTA update crashed")
        self.state.update(
            {"running": False, "phase": None,
             "progress_percent": None, "last_result": result})
        if result.get("ok"):
            self.manager._notify(
                "IRK Enrollment",
                f"Capture station firmware updated to build "
                f"{pair.build_id} (proxy and capture pair verified).")
        else:
            self.manager._notify(
                "IRK Enrollment",
                "Capture station firmware update did not complete: "
                f"{result.get('error')}")
