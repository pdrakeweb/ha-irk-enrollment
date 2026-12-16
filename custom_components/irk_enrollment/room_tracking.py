"""Room classifier shadow mode: Bermuda-complement ingestion + capture.

Phase 2 (Pete, Dec 15, 2026): build ours as an extension that
complements Bermuda, using per-proxy debounced distances. Bermuda
stays authoritative for presence/area; this runs in shadow mode and
only feeds the Device Locations tab. No automations consume it.

Ingestion source, chosen over the alternatives:
- ``bermuda.dump_devices`` service: returns every tracked device and
  scanner address (~880 KB observed Dec 15) on each poll, with an
  undocumented structure. Too heavy and too broad for a 5-10 s loop.
- Bermuda coordinator internals: private API, breaks on Bermuda
  updates, and would couple this integration to Bermuda's object model.
- Enabling Bermuda's per-proxy ``distance_to_*`` entities for tracked
  (IRK-enrolled) devices only: public entity interface, state-change
  push, scoped to exactly the devices Pete enrolled. Pete authorized
  enabling these for tracked devices. Untracked devices are untouched.

Distances go through ``distance_debounce`` per (device, proxy), then
the log-distance classifier in ``room_classifier``. Calibration
sessions (``calibration.py``) are captured from the debounced stream
and stored versioned in HA ``.storage``.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from datetime import timedelta

from .calibration import (
    calibration_counts,
    empty_store,
    export_json,
    fit_classifier,
    import_json,
    new_session,
    session_summaries,
    validate_store,
)
from .const import (
    CALIBRATION_SAMPLE_SECONDS,
    CALIBRATION_STORAGE_KEY,
    CALIBRATION_STORAGE_VERSION,
    ROOM_TICK_SECONDS,
)
from .distance_debounce import DebounceBank
from .room_classifier import RoomClassifier, observation_from_distances

if TYPE_CHECKING:
    from . import EnrollmentManager

_LOGGER = logging.getLogger(__name__)

_PROXY_MAC_RE = re.compile(r"_([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})_range$")
_FEET_PER_METER = 3.28084


def proxy_id_from_unique_id(unique_id: str) -> str | None:
    """Scanner address embedded in a Bermuda distance_to unique id."""
    match = _PROXY_MAC_RE.search(unique_id or "")
    return match.group(1).lower() if match else None


def proxy_name_from_entity_id(entity_id: str) -> str:
    suffix = entity_id.split("_distance_to_", 1)[-1]
    suffix = re.sub(r"_\d+$", "", suffix)
    return suffix.replace("_", " ").title()


class RoomTracker:
    """Debounce + classify + calibration capture for tracked devices."""

    def __init__(self, hass: HomeAssistant, manager: "EnrollmentManager") -> None:
        self.hass = hass
        self.manager = manager
        self.store = Store(
            hass, CALIBRATION_STORAGE_VERSION, CALIBRATION_STORAGE_KEY
        )
        self.calibration: dict = empty_store()
        self._banks: dict[str, DebounceBank] = {}
        self._classifiers: dict[str, RoomClassifier] = {}
        self._shadow: dict[str, dict] = {}
        self._entity_map: dict[str, tuple[str, str]] = {}  # entity -> (device, proxy)
        self._proxy_names: dict[str, str] = {}
        self._subscribed: set[str] = set()
        self._unsubs: list = []
        self._tick_unsub = None
        self._rediscover_counter = 0
        self._capture: dict | None = None
        self.last_capture_error: str | None = None
        self.enabled_entities: list[str] = []

    # -- lifecycle -----------------------------------------------------

    async def async_load(self) -> None:
        data = await self.store.async_load()
        if data:
            try:
                self.calibration = validate_store(data)
            except ValueError:
                _LOGGER.warning(
                    "Stored calibration data invalid; starting empty"
                )
                self.calibration = empty_store()
        for device in self.manager._private_ble_devices():
            self._refit(device["_entry_id"])

    async def async_start(self) -> None:
        self._rediscover()
        self._tick_unsub = async_track_time_interval(
            self.hass, self._async_tick, timedelta(seconds=ROOM_TICK_SECONDS)
        )

    def async_stop(self) -> None:
        if self._tick_unsub is not None:
            self._tick_unsub()
            self._tick_unsub = None
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []
        self._subscribed = set()

    async def _async_save_calibration(self) -> None:
        await self.store.async_save(self.calibration)

    def _refit(self, device_key: str) -> None:
        old = self._classifiers.get(device_key)
        classifier = fit_classifier(self.calibration, device_key)
        if old is not None and old.current_room is not None:
            classifier._current_room = old.current_room
        self._classifiers[device_key] = classifier

    # -- ingestion -----------------------------------------------------

    def _rediscover(self) -> None:
        """Enable + subscribe per-proxy distance entities, tracked only."""
        registry = er.async_get(self.hass)
        new_entities: list[str] = []
        for device in self.manager._private_ble_devices():
            device_key = device["_entry_id"]
            self._banks.setdefault(device_key, DebounceBank())
            if device_key not in self._classifiers:
                self._refit(device_key)
            for entity in device.get("_distance_entities", []):
                entity_id = entity["entity_id"]
                self._entity_map[entity_id] = (device_key, entity["proxy_id"])
                self._proxy_names[entity["proxy_id"]] = entity["proxy_name"]
                reg = registry.async_get(entity_id)
                if reg is not None and reg.disabled_by is not None:
                    # Pete authorized enabling per-proxy distance
                    # entities for tracked devices (Dec 15, 2026).
                    registry.async_update_entity(entity_id, disabled_by=None)
                    self.enabled_entities.append(entity_id)
                    _LOGGER.info(
                        "Enabled Bermuda per-proxy distance entity %s "
                        "for room classifier shadow mode",
                        entity_id,
                    )
                if entity_id not in self._subscribed:
                    new_entities.append(entity_id)
        if new_entities:
            self._subscribed.update(new_entities)
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, new_entities, self._async_state_changed
                )
            )
            for entity_id in new_entities:
                state = self.hass.states.get(entity_id)
                if state is not None:
                    self._feed(entity_id, state.state, state.attributes,
                               state.last_updated)

    def _feed(self, entity_id: str, raw_state, attributes, last_updated) -> None:
        mapped = self._entity_map.get(entity_id)
        if mapped is None:
            return
        try:
            value = float(raw_state)
        except (TypeError, ValueError):
            return
        unit = (attributes or {}).get("unit_of_measurement")
        if unit in ("m", "meters", "metres"):
            value *= _FEET_PER_METER
        now_mono = time.monotonic()
        ts = now_mono
        if last_updated is not None:
            age = (
                datetime.now(timezone.utc) - last_updated
            ).total_seconds()
            if age > 60:
                return  # stale seed; debouncer would mark it absent
            ts = now_mono - max(age, 0.0)
        device_key, proxy_id = mapped
        bank = self._banks.setdefault(device_key, DebounceBank())
        bank.add(proxy_id, ts, value)

    @callback
    def _async_state_changed(self, event: Event) -> None:
        new_state = event.data.get("new_state")
        if new_state is None:
            return
        self._feed(
            event.data.get("entity_id"),
            new_state.state,
            new_state.attributes,
            new_state.last_updated,
        )

    # -- classification tick + capture sampling ------------------------

    async def _async_tick(self, _now) -> None:
        self._rediscover_counter += 1
        if self._rediscover_counter % 12 == 0:  # about once a minute
            self._rediscover()
        now_mono = time.monotonic()
        devices = self.manager._private_ble_devices()
        for device in devices:
            device_key = device["_entry_id"]
            bank = self._banks.setdefault(device_key, DebounceBank())
            distances = bank.snapshot(now_mono)
            classifier = self._classifiers.get(device_key)
            shadow: dict = {
                "debounced_distances": [
                    {
                        "proxy": self._proxy_names.get(proxy, proxy),
                        "distance_ft": feet,
                    }
                    for proxy, feet in distances.items()
                ],
                "calibration_windows": sum(
                    calibration_counts(self.calibration, device_key).values()
                ),
            }
            if classifier is not None and distances:
                result = classifier.update(
                    observation_from_distances(distances),
                    active_proxies=set(distances),
                )
                ranked = sorted(
                    result.posteriors.items(), key=lambda kv: -kv[1]
                )
                shadow.update(
                    {
                        "classifier_room": result.room,
                        "classifier_confidence": result.confidence,
                        "classifier_runner_up": (
                            ranked[1][0]
                            if len(ranked) > 1 and ranked[0][0] == result.room
                            else ranked[0][0]
                            if ranked and ranked[0][0] != result.room
                            else None
                        ),
                        "classifier_model": result.model_used,
                        "classifier_agrees": (
                            result.room == device.get("area")
                            if result.room and device.get("area")
                            else None
                        ),
                    }
                )
            self._shadow[device_key] = shadow
        await self._async_capture_tick(now_mono)

    def shadow_for(self, device_key: str) -> dict:
        return dict(self._shadow.get(device_key, {}))

    # -- calibration capture -------------------------------------------

    async def async_start_capture(
        self, device_index: int, room: str, spot: str, duration: int
    ) -> None:
        if self._capture is not None:
            raise ValueError("a calibration capture is already running")
        devices = self.manager._private_ble_devices()
        if device_index >= len(devices):
            raise ValueError("device_index out of range")
        now_mono = time.monotonic()
        self._capture = {
            "device_key": devices[device_index]["_entry_id"],
            "device_index": device_index,
            "room": room,
            "spot": spot,
            "duration": duration,
            "started_mono": now_mono,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "next_sample_mono": now_mono,
            "windows": [],
        }
        self.last_capture_error = None
        await self._async_capture_tick(now_mono)

    def cancel_capture(self) -> None:
        self._capture = None

    async def _async_capture_tick(self, now_mono: float) -> None:
        capture = self._capture
        if capture is None:
            return
        if now_mono >= capture["next_sample_mono"]:
            bank = self._banks.setdefault(capture["device_key"], DebounceBank())
            capture["windows"].append(
                {
                    "ts": time.time(),
                    "distances": {
                        proxy: round(feet, 2)
                        for proxy, feet in bank.snapshot(now_mono).items()
                    },
                }
            )
            capture["next_sample_mono"] = (
                now_mono + CALIBRATION_SAMPLE_SECONDS
            )
        if now_mono - capture["started_mono"] >= capture["duration"]:
            self._capture = None
            windows = [w for w in capture["windows"] if w["distances"]]
            if not windows:
                self.last_capture_error = (
                    "Capture recorded no proxy distances. Check the "
                    "device is home and Bermuda sees it, then retry."
                )
                _LOGGER.warning("Calibration capture had no distances")
                return
            session = new_session(
                capture["device_key"],
                capture["room"],
                capture["spot"],
                windows,
                capture["started_at"],
            )
            self.calibration["sessions"].append(session)
            self.calibration = validate_store(self.calibration)
            await self._async_save_calibration()
            self._refit(capture["device_key"])
            _LOGGER.info(
                "Calibration session saved: %s / %s, %d windows",
                capture["room"],
                capture["spot"],
                len(windows),
            )

    async def async_delete_session(self, session_id: str) -> None:
        before = len(self.calibration["sessions"])
        self.calibration["sessions"] = [
            s for s in self.calibration["sessions"] if s["id"] != session_id
        ]
        if len(self.calibration["sessions"]) == before:
            raise ValueError("calibration session not found")
        await self._async_save_calibration()
        for device in self.manager._private_ble_devices():
            self._refit(device["_entry_id"])

    def export_calibration(self) -> str:
        return export_json(self.calibration)

    async def async_import_calibration(self, text: str) -> None:
        self.calibration = import_json(text)
        await self._async_save_calibration()
        for device in self.manager._private_ble_devices():
            self._refit(device["_entry_id"])

    def calibration_payload(self) -> dict:
        devices = self.manager._private_ble_devices()
        device_keys = [d["_entry_id"] for d in devices]
        areas = sorted(
            area.name for area in ar.async_get(self.hass).areas.values()
        )
        capture = self._capture
        active = None
        if capture is not None:
            elapsed = time.monotonic() - capture["started_mono"]
            active = {
                "device_index": capture["device_index"],
                "room": capture["room"],
                "spot": capture["spot"],
                "duration_seconds": capture["duration"],
                "seconds_remaining": max(
                    0, round(capture["duration"] - elapsed)
                ),
                "windows_collected": len(capture["windows"]),
            }
        return {
            "rooms": areas,
            "devices": [
                {
                    "index": index,
                    "person_label": device.get("person_label", ""),
                    "device_label": device.get("device_label", ""),
                    "bermuda_area": device.get("area"),
                    "calibration_counts": calibration_counts(
                        self.calibration, device["_entry_id"]
                    ),
                }
                for index, device in enumerate(devices)
            ],
            "sessions": session_summaries(self.calibration, device_keys),
            "active_capture": active,
            "last_capture_error": self.last_capture_error,
            "shadow_mode": True,
        }
