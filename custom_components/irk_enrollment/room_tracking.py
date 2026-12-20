"""Room triangulation shadow mode: ingestion, HMM belief, wizard store.

Pete's Dec 15, 2026 decisions govern this module: room connections
and proxy spots (one room, or the intersection of two, with optional
precise x/y/z) are built in the panel wizard; all HA areas are
supported with a wizard-selected subset as HMM states; sensors,
events and services are the automation building blocks. Everything
here is shadow/experimental: Bermuda stays authoritative and no
physical-state automation is created or driven by this code.

Ingestion: Bermuda per-proxy ``distance_to_*`` entities for tracked
(IRK-enrolled, consented) devices only. Entities disabled by the
user (``disabled_by: user``) are never re-enabled; entities this
integration enables are recorded in a persisted rollback list.
Untracked devices are untouched.

Single stack, no triple lag: log-domain debounce
(``distance_debounce``) -> spot-mixture Bayes observation
log-likelihoods (``room_classifier``) -> graph HMM belief + credible
set + confirmed-room event layer (``room_hmm``). The tick classifies
every 5 s including empty observations: with proxies known online,
silence is absent evidence favouring outside; with heartbeat stale,
the absent term is gated off and belief only diffuses toward
unknown. It never freezes at a stale confident room.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Callable

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store

from .calibration import (
    calibration_counts,
    calibration_spot_counts,
    empty_store,
    export_json,
    fit_classifier,
    import_json,
    new_session,
    newest_session_at,
    session_summaries,
    validate_store,
)
from .const import (
    BUS_EVENT,
    COLLECTOR_SAVE_EVERY_TICKS,
    COLLECTOR_STORAGE_KEY,
    COLLECTOR_STORAGE_VERSION,
    CALIBRATION_SAMPLE_SECONDS,
    CALIBRATION_STORAGE_KEY,
    CALIBRATION_STORAGE_VERSION,
    GROUND_TRUTH_STORAGE_KEY,
    GROUND_TRUTH_STORAGE_VERSION,
    GUIDED_STORAGE_KEY,
    GUIDED_STORAGE_VERSION,
    HOUSE_MAP_STORAGE_KEY,
    HOUSE_MAP_STORAGE_VERSION,
    LOCATING_STORAGE_KEY,
    LOCATING_STORAGE_VERSION,
    PARAMS_VERSION,
    PROXY_ONLINE_SECONDS,
    ROOM_STATE_STORAGE_KEY,
    ROOM_STATE_STORAGE_VERSION,
    ROOM_TICK_SECONDS,
    SELF_CALIBRATION_STORAGE_KEY,
    SELF_CALIBRATION_STORAGE_VERSION,
)
from .collector import SnapshotCollector
from .distance_debounce import DebounceBank, apply_offline_retention
from .guided import (
    empty_store as guided_empty_store,
    new_calibration_run,
    new_transition_run,
    readiness_summary,
    score_transition_run,
    validate_calibration_request,
    validate_store as validate_guided_store,
    validate_thresholds,
    validate_transition_request,
)
from .geometry_priors import compute_geometry_priors, public_geometry_payload
from .house_map import HouseMapError, diff_house_maps, parse_house_map
from .locating_config import (
    adjacency_value,
    client_corrected_distance_ft,
    client_raw_distance_ft,
    config_to_house_map,
    effective_client_transform,
    confirmed_edges,
    device_ref,
    effective_proxy_offset_db,
    effective_proxy_vertical_attenuation_db,
    empty_config,
    floor_corrected_distance_ft,
    house_map_to_config,
    merge_config_into_map,
    proxy_adjustment_for,
    proxy_location_for,
    proxy_ref,
    set_adjacency_edge,
    unknown_pairs,
    validate_locating_config,
)
from .ground_truth import (
    add_label as _gt_add_label,
)
from .ground_truth import (
    apply_suggestions as _gt_apply_suggestions,
)
from .ground_truth import (
    compare_labels as _gt_compare_labels,
)
from .ground_truth import (
    dwell_intervals as _gt_dwell_intervals,
)
from .ground_truth import (
    empty_store as _gt_empty_store,
)
from .ground_truth import (
    fit_profiles as _gt_fit_profiles,
)
from .ground_truth import (
    parse_label_text as _gt_parse_label_text,
)
from .ground_truth import (
    validate_store as _gt_validate_store,
)
from .observation_log import ObservationLog
from .room_classifier import (
    OUTSIDE,
    RoomClassifier,
    broad_log_likelihood,
    cap_belief,
    evidence_gate_reason,
    observation_from_distances,
    outside_log_likelihood,
    proxy_location_adjustments,
)
from .room_hmm import RoomHMM
from .self_calibration import (
    add_sample as _self_add_sample,
)
from .self_calibration import (
    effective_pseudo_windows,
    gate_reasons as _self_gate_reasons,
)
from .self_calibration import (
    empty_store as self_empty_store,
)
from .self_calibration import (
    public_payload as self_public_payload,
)
from .self_calibration import (
    run_batch as _self_run_batch,
)
from .self_calibration import (
    validate_settings as _self_validate_settings,
)
from .self_calibration import (
    validate_store as _self_validate_store,
)

if TYPE_CHECKING:
    from . import EnrollmentManager

_LOGGER = logging.getLogger(__name__)

_PROXY_MAC_RE = re.compile(r"_([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})_range$")
_FEET_PER_METER = 3.28084
_STALE_CALIBRATION_DAYS = 90


def proxy_id_from_unique_id(unique_id: str) -> str | None:
    """Scanner address embedded in a Bermuda distance_to unique id."""
    match = _PROXY_MAC_RE.search(unique_id or "")
    return match.group(1).lower() if match else None


def proxy_name_from_entity_id(entity_id: str) -> str:
    suffix = entity_id.split("_distance_to_", 1)[-1]
    suffix = re.sub(r"_\d+$", "", suffix)
    return suffix.replace("_", " ").title()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class RoomTracker:
    """Debounce + spot Bayes + HMM + calibration + wizard config."""

    def __init__(self, hass: HomeAssistant, manager: "EnrollmentManager") -> None:
        self.hass = hass
        self.manager = manager
        self.store = Store(
            hass, CALIBRATION_STORAGE_VERSION, CALIBRATION_STORAGE_KEY
        )
        self.locating_store = Store(
            hass, LOCATING_STORAGE_VERSION, LOCATING_STORAGE_KEY
        )
        self.map_store = Store(
            hass, HOUSE_MAP_STORAGE_VERSION, HOUSE_MAP_STORAGE_KEY
        )
        self.state_store = Store(
            hass, ROOM_STATE_STORAGE_VERSION, ROOM_STATE_STORAGE_KEY
        )
        self.guided_store = Store(
            hass, GUIDED_STORAGE_VERSION, GUIDED_STORAGE_KEY
        )
        self.self_store = Store(
            hass,
            SELF_CALIBRATION_STORAGE_VERSION,
            SELF_CALIBRATION_STORAGE_KEY,
        )
        self.gt_store = Store(
            hass, GROUND_TRUTH_STORAGE_VERSION, GROUND_TRUTH_STORAGE_KEY
        )
        self.ground_truth: dict = _gt_empty_store()
        self.self_calibration: dict = self_empty_store()
        self._self_dwell: dict[str, tuple[str | None, float]] = {}
        self._self_last_transition: dict[str, float] = {}
        self._self_last_sample: dict[str, float] = {}
        self.guided: dict = guided_empty_store()
        self._last_completed_capture: dict | None = None
        self.calibration: dict = empty_store()
        self.locating: dict = empty_config()
        self.house_map: dict | None = None
        self.observation_log = ObservationLog()
        self.collector_store = Store(
            hass, COLLECTOR_STORAGE_VERSION, COLLECTOR_STORAGE_KEY
        )
        self.collector = SnapshotCollector()
        self._collector_ticks = 0
        self._banks: dict[str, DebounceBank] = {}
        # Per-device client transform cache, refreshed each tick;
        # _feed applies it before the debouncer's 90 ft censor so
        # weak-transmitter distances are corrected, not discarded.
        self._client_transforms: dict[str, dict | None] = {}
        # Last fresh debounced reading per (device, proxy), kept so
        # a proxy going offline does not erase its recent evidence
        # (see apply_offline_retention).
        self._retained_readings: dict[
            str, dict[str, tuple[float, float]]
        ] = {}
        self._classifiers: dict[str, RoomClassifier] = {}
        self._hmms: dict[str, RoomHMM] = {}
        self._hmm_signatures: dict[str, tuple] = {}
        self._shadow: dict[str, dict] = {}
        self._entity_map: dict[str, tuple[str, str]] = {}
        self._device_proxies: dict[str, set[str]] = {}
        self._proxy_names: dict[str, str] = {}
        self._proxy_heartbeat: dict[str, float] = {}  # tracked -> mono
        self._ble_last_advertisement: dict[str, float] = {}
        self._ble_devices: dict[str, dict[str, float]] = {}
        self._ble_callback_unsub = None
        self._raw: dict[str, dict[str, tuple[float, float]]] = {}
        self._last_seen_epoch: dict[str, float] = {}
        self._last_known_room: dict[str, dict] = {}
        self._last_tick_mono: dict[str, float] = {}
        self._last_observation_mono: dict[str, float] = {}
        self._subscribed: set[str] = set()
        self._unsubs: list = []
        self._tick_unsub = None
        self._rediscover_counter = 0
        self._capture: dict | None = None
        self.last_capture_error: str | None = None
        self.enabled_entities: list[str] = []  # rollback record
        self._user_disabled_entities: set[str] = set()
        self._known_device_keys: set[str] = set()
        self._geometry_cache_key: str | None = None
        self._geometry_cache: dict | None = None
        self._listeners: list[Callable] = []
        self._device_listeners: list[Callable] = []

    # -- lifecycle -----------------------------------------------------

    async def async_load(self) -> None:
        data = await self.store.async_load()
        if data:
            try:
                self.calibration = validate_store(data)
            except ValueError:
                _LOGGER.warning("Stored calibration data invalid; starting empty")
                self.calibration = empty_store()
        locating = await self.locating_store.async_load()
        if locating:
            try:
                self.locating = validate_locating_config(locating)
            except ValueError:
                _LOGGER.warning("Stored locating config invalid; starting empty")
                self.locating = empty_config()
        house_map = await self.map_store.async_load()
        if house_map:
            try:
                parse_house_map(house_map)
                self.house_map = house_map
            except (ValueError, HouseMapError):
                _LOGGER.warning("Stored house map invalid; ignoring")
                self.house_map = None
        guided = await self.guided_store.async_load()
        if guided:
            try:
                self.guided = validate_guided_store(guided)
            except ValueError:
                _LOGGER.warning("Stored guided wizard data invalid; starting empty")
                self.guided = guided_empty_store()
            interrupted = False
            for run in self.guided["runs"]:
                if run["status"] == "active":
                    # A restart cannot prove a capture/dwell continued.
                    # Preserve the run paused at the same item; Pete
                    # resumes explicitly and redoes the timed phase.
                    run["paused_from"] = run["phase"]
                    run["status"] = "paused"
                    run["phase"] = "paused"
                    run["error"] = "Paused by Home Assistant restart; resume to continue."
                    if run.get("phase_deadline_epoch"):
                        run["phase_remaining_seconds"] = max(
                            0.0, run["phase_deadline_epoch"] - time.time()
                        )
                    run["phase_deadline_epoch"] = None
                    interrupted = True
            if interrupted:
                await self.guided_store.async_save(self.guided)
        self_data = await self.self_store.async_load()
        if self_data:
            try:
                self.self_calibration = _self_validate_store(self_data)
            except ValueError:
                _LOGGER.warning(
                    "Stored self-calibration data invalid; starting empty"
                )
                self.self_calibration = self_empty_store()
        gt_data = await self.gt_store.async_load()
        if gt_data:
            try:
                self.ground_truth = _gt_validate_store(gt_data)
            except ValueError:
                _LOGGER.warning(
                    "Stored ground-truth labels invalid; starting empty"
                )
                self.ground_truth = _gt_empty_store()
        collector_data = await self.collector_store.async_load()
        if collector_data:
            try:
                self.collector = SnapshotCollector.from_store(collector_data)
                self.collector.prune(now=time.time())
            except Exception:
                _LOGGER.warning("Stored collector snapshots invalid; empty")
                self.collector = SnapshotCollector()
        state = await self.state_store.async_load()
        if state and isinstance(state.get("enabled_entities"), list):
            self.enabled_entities = [
                e for e in state["enabled_entities"] if isinstance(e, str)
            ]
        for device in self.manager._private_ble_devices():
            self._refit(device["_entry_id"])

    async def async_start(self) -> None:
        self._rediscover()
        self._start_ble_advertisement_tracking()
        self._tick_unsub = async_track_time_interval(
            self.hass, self._async_tick, timedelta(seconds=ROOM_TICK_SECONDS)
        )

    def _start_ble_advertisement_tracking(self) -> None:
        """Track last advertisement per scanner, all BLE devices.

        Stationary devices (Airthings, Mopeka tank sensor) prove a
        proxy is scanning even when no tracked person-device is in
        range. Passive matcher only; no active-scan requests.
        """
        if self._ble_callback_unsub is not None:
            return
        try:
            from homeassistant.components import bluetooth
        except Exception:  # bluetooth component unavailable
            _LOGGER.debug("Bluetooth component unavailable", exc_info=True)
            return
        try:
            self._ble_callback_unsub = bluetooth.async_register_callback(
                self.hass,
                self._async_ble_advertisement,
                {"connectable": False},
                bluetooth.BluetoothScanningMode.PASSIVE,
            )
        except Exception:
            _LOGGER.exception("BLE advertisement tracking failed to start")
            self._ble_callback_unsub = None

    @callback
    def _async_ble_advertisement(self, service_info, change) -> None:
        source = str(getattr(service_info, "source", "") or "").lower()
        address = str(getattr(service_info, "address", "") or "").lower()
        if not source or not address:
            return
        now_mono = time.monotonic()
        stamp = getattr(service_info, "time", None)
        try:
            stamp = float(stamp) if stamp is not None else now_mono
        except (TypeError, ValueError):
            stamp = now_mono
        # Replay can carry old monotonic stamps; never future-date.
        stamp = min(stamp, now_mono)
        if stamp > self._ble_last_advertisement.get(source, 0.0):
            self._ble_last_advertisement[source] = stamp
        devices = self._ble_devices.setdefault(source, {})
        # Distinct count only: hashed address, memory only.
        address_ref = hashlib.sha256(address.encode()).hexdigest()[:16]
        if stamp > devices.get(address_ref, 0.0):
            devices[address_ref] = stamp
        # Bound memory: drop sightings older than one hour.
        cutoff = now_mono - 3600
        for addr, seen in list(devices.items()):
            if seen < cutoff:
                del devices[addr]

    def _current_scanner_sources(self) -> set[str] | None:
        snapshot = self._scanner_snapshot()
        if snapshot is None:
            return None
        return {row["source"] for row in snapshot}

    def _scanner_snapshot(self) -> list[dict] | None:
        """Connected scanners with last-advertisement evidence.

        Scanner objects are habluetooth internals; read defensively.
        discovered-device timestamps give every advertisement, while
        the public callback only fires on changed advertisements.
        """
        try:
            from homeassistant.components import bluetooth

            scanners = bluetooth.async_current_scanners(self.hass)
        except Exception:
            _LOGGER.debug("Current scanners unavailable", exc_info=True)
            return None
        rows = []
        for scanner in scanners:
            source = str(getattr(scanner, "source", "") or "").lower()
            if not source:
                continue
            timestamps = getattr(
                scanner, "_discovered_device_timestamps", None
            )
            devices = {}
            if isinstance(timestamps, dict):
                for address, stamp in timestamps.items():
                    try:
                        devices[str(address).lower()] = float(stamp)
                    except (TypeError, ValueError):
                        continue
            if not devices:
                try:
                    discovered = scanner.discovered_devices
                except Exception:
                    discovered = []
                now_mono = time.monotonic()
                for device in discovered or []:
                    address = str(
                        getattr(device, "address", "") or ""
                    ).lower()
                    if address:
                        devices[address] = now_mono
            rows.append(
                {
                    "source": source,
                    "devices": devices,
                    "last_stamp": max(devices.values(), default=None),
                }
            )
        return rows

    @staticmethod
    def _scanner_source_matches(source: str, proxy_id: str) -> bool:
        """ESP32 interface MACs differ by small last-octet offsets.

        Bermuda proxy ids can be Wi-Fi/Ethernet MAC while HA scanner
        source is Bluetooth MAC (base+2). Match same first five
        octets within three counts.
        """
        try:
            source_parts = [int(part, 16) for part in source.split(":")]
            proxy_parts = [int(part, 16) for part in proxy_id.split(":")]
        except ValueError:
            return source.lower() == proxy_id.lower()
        return (
            len(source_parts) == len(proxy_parts) == 6
            and source_parts[:5] == proxy_parts[:5]
            and abs(source_parts[5] - proxy_parts[5]) <= 3
        )

    def async_stop(self) -> None:
        if self._ble_callback_unsub is not None:
            self._ble_callback_unsub()
            self._ble_callback_unsub = None
        if self._tick_unsub is not None:
            self._tick_unsub()
            self._tick_unsub = None
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []
        self._subscribed = set()

    async def _async_save_calibration(self) -> None:
        await self.store.async_save(self.calibration)

    async def _async_save_self_calibration(self) -> None:
        self.self_calibration = _self_validate_store(self.self_calibration)
        await self.self_store.async_save(self.self_calibration)

    async def _async_save_locating(self) -> None:
        await self.locating_store.async_save(self.locating)

    async def _async_save_state(self) -> None:
        await self.state_store.async_save(
            {"enabled_entities": list(self.enabled_entities)}
        )

    def _geometry_result(
        self,
        config: dict | None = None,
        house_map: dict | None = None,
        *,
        use_stored_map: bool = True,
    ) -> dict:
        config = config or self._effective_config()[0]
        document = house_map if house_map is not None else (
            self.house_map if use_stored_map else None
        )
        measured_by_area: dict[str, int] = {}
        for device in self.manager._private_ble_devices():
            for room_name, count in calibration_counts(
                self.calibration, device["_entry_id"]
            ).items():
                area_id = self._area_id_by_name(room_name)
                if area_id:
                    measured_by_area[area_id] = (
                        measured_by_area.get(area_id, 0) + count
                    )
        cache_key = None
        if house_map is None and use_stored_map:
            cache_key = json.dumps(
                {
                    "map": document,
                    "selected": config.get("selected_area_ids") or [],
                    "settings": config.get("geometry_priors"),
                    "proxies": self._proxy_names,
                    "measured": measured_by_area,
                },
                sort_keys=True,
                default=str,
            )
            if cache_key == self._geometry_cache_key and self._geometry_cache:
                return self._geometry_cache
        result = compute_geometry_priors(
            document,
            areas=self._areas(),
            selected_area_ids=config.get("selected_area_ids") or [],
            live_proxies={
                pid: self._proxy_names[pid]
                for pid in set(self._canonical_pid_map().values())
            },
            settings=config.get("geometry_priors"),
            measured_windows_by_area=measured_by_area,
        )
        if cache_key is not None:
            self._geometry_cache_key = cache_key
            self._geometry_cache = result
        return result

    def _refit(self, device_key: str) -> None:
        geometry = self._geometry_result()
        pseudo = None
        if self.self_calibration.get("promoted_batch_id"):
            pseudo = effective_pseudo_windows(
                self.self_calibration,
                device_key,
                calibration_counts(self.calibration, device_key),
                time.time(),
            ) or None
        config, _ = self._effective_config()
        label = next(
            (d.get("device_label", "")
             for d in self.manager._private_ble_devices()
             if d.get("_entry_id") == device_key),
            "",
        )
        transform = effective_client_transform(
            config, device_label=label,
            device_ref_value=device_ref(device_key),
        )
        if self._client_transforms.get(device_key) != transform:
            self._banks[device_key] = DebounceBank()
        self._client_transforms[device_key] = transform
        pid_map = self._canonical_pid_map()
        floor_transform = self._floor_distance_transform(
            config, transform)

        def canonical_transform(room_name: str, distances: dict) -> dict:
            # Stored windows may key a gateway by a stale scanner
            # alias; merge to the canonical identity live ticks
            # use, or hearing that gateway live scores as a
            # near-impossible event for every calibrated room.
            return floor_transform(
                room_name,
                self._canonicalize_distances(distances, pid_map),
            )

        self._classifiers[device_key] = fit_classifier(
            self.calibration,
            device_key,
            known_proxies=set(pid_map.values()),
            geometry_priors=geometry.get("models_by_room") or None,
            pseudo_windows=pseudo,
            distance_transform=canonical_transform,
        )

    def _refit_all(self) -> None:
        for device in self.manager._private_ble_devices():
            self._refit(device["_entry_id"])

    def refit(self, device_key: str | None = None) -> list[dict]:
        """Refit classifier(s) from stored windows. Returns summary."""
        devices = self.tracked_devices()
        if device_key is not None:
            devices = [d for d in devices if d["device_key"] == device_key]
            if not devices:
                raise ValueError("tracked device not found")
        summary = []
        for device in devices:
            key = device["device_key"]
            self._refit(key)
            classifier = self._classifiers[key]
            summary.append(
                {
                    "device_ref": device["device_ref"],
                    "person_label": device["person_label"],
                    "device_label": device["device_label"],
                    "rooms": classifier.rooms,
                    "windows": sum(
                        calibration_counts(self.calibration, key).values()
                    ),
                    "model": classifier.model_used(),
                }
            )
        return summary

    # -- listeners (sensor/event platforms) ----------------------------

    def add_listener(self, listener: Callable) -> Callable:
        """Register cb(device_key, shadow, event_or_none) per tick."""
        self._listeners.append(listener)

        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    def add_device_listener(self, listener: Callable) -> Callable:
        """Register cb(device_info) when a new tracked device appears."""
        self._device_listeners.append(listener)

        def _remove() -> None:
            if listener in self._device_listeners:
                self._device_listeners.remove(listener)

        return _remove

    def tracked_devices(self) -> list[dict]:
        return [
            {
                "device_key": device["_entry_id"],
                "device_ref": device_ref(device["_entry_id"]),
                "person_label": device.get("person_label", ""),
                "device_label": device.get("device_label", ""),
                "bermuda_area": device.get("area"),
            }
            for device in self.manager._private_ble_devices()
        ]

    # -- areas / floors --------------------------------------------------

    def _areas(self) -> dict[str, dict]:
        """All HA areas: {area_id: {name, floor_id, floor_name, level}}."""
        floors: dict[str, dict] = {}
        try:
            from homeassistant.helpers import floor_registry as fr

            for floor in fr.async_get(self.hass).floors.values():
                floors[floor.id] = {
                    "name": floor.name,
                    "level": getattr(floor, "level", None),
                }
        except Exception:  # floor registry is optional context
            floors = {}
        areas: dict[str, dict] = {}
        for area in ar.async_get(self.hass).areas.values():
            floor = floors.get(getattr(area, "floor_id", None) or "", {})
            areas[area.id] = {
                "area_id": area.id,
                "name": area.name,
                "floor_id": getattr(area, "floor_id", None),
                "floor_name": floor.get("name"),
                "floor_level": floor.get("level"),
            }
        return areas

    def _area_id_by_name(self, name: str | None) -> str | None:
        if not name:
            return None
        for area_id, info in self._areas().items():
            if info["name"] == name:
                return area_id
        return None

    def _default_selected_area_ids(self) -> list[str]:
        """Areas with calibration or a Bermuda area, before wizard save."""
        areas = self._areas()
        by_name = {info["name"]: area_id for area_id, info in areas.items()}
        selected: list[str] = []
        for device in self.manager._private_ble_devices():
            counts = calibration_counts(self.calibration, device["_entry_id"])
            for room_name in counts:
                area_id = by_name.get(room_name)
                if area_id and area_id not in selected:
                    selected.append(area_id)
            bermuda_area = by_name.get(device.get("area") or "")
            if bermuda_area and bermuda_area not in selected:
                selected.append(bermuda_area)
        return selected

    def _effective_config(self) -> tuple[dict, str]:
        """Stored wizard config, or defaults until the wizard saves."""
        if self.locating.get("updated_at") or self.locating["selected_area_ids"]:
            return self.locating, "wizard"
        config = dict(self.locating)
        config["selected_area_ids"] = self._default_selected_area_ids()
        return config, "default"

    def _known_proxy_refs(self) -> dict[str, str]:
        """{hashed ref: live proxy id} for every known proxy."""
        return {proxy_ref(pid): pid for pid in self._proxy_names}

    def _canonical_pid_map(self) -> dict[str, str]:
        """{any alias proxy id: canonical proxy id}, deterministic.

        Bermuda retains scanner aliases for one physical gateway
        (same name, address differing in the last octet), and
        calibration windows may have heard an alias that live
        ticks no longer hear. The classifier must see one identity
        per physical proxy at fit time and tick time, so the
        choice cannot depend on heartbeat freshness: a saved
        location alias wins, then stable id order.
        """
        saved = {
            loc.get("proxy_id")
            for loc in self.locating.get("proxy_locations", [])
        }
        groups: dict[str, list[str]] = {}
        for pid, name in self._proxy_names.items():
            groups.setdefault(
                " ".join(str(name).split()).casefold(), []
            ).append(pid)
        pid_map: dict[str, str] = {}
        for pids in groups.values():
            chosen = sorted(
                pids,
                key=lambda pid: (proxy_ref(pid) not in saved, pid),
            )[0]
            for pid in pids:
                pid_map[pid] = chosen
        return pid_map

    @staticmethod
    def _canonicalize_distances(
        distances: dict, pid_map: dict[str, str]
    ) -> dict:
        """Rewrite alias keys to canonical; duplicates keep min."""
        merged: dict[str, float] = {}
        for pid, feet in distances.items():
            canonical = pid_map.get(pid, pid)
            if canonical not in merged or feet < merged[canonical]:
                merged[canonical] = feet
        return merged

    def _proxy_location_room_ids(
        self, config: dict, canonical_pid: str
    ) -> list[str] | None:
        """Saved room ids for a canonical proxy, any alias saved."""
        pid_map = self._canonical_pid_map()
        refs = {
            proxy_ref(pid)
            for pid, canonical in pid_map.items()
            if canonical == canonical_pid
        }
        for row in config.get("proxy_locations", []):
            if row.get("proxy_id") in refs and row.get("room_ids"):
                return list(row["room_ids"])
        location = proxy_location_for(config, proxy_ref(canonical_pid))
        return list(location["room_ids"]) if location else None

    def _canonical_proxies(self) -> tuple[dict[str, str], dict[str, str]]:
        """Collapse stale scanner aliases to one physical proxy.

        Bermuda retains distance entities for old scanner addresses,
        so one named gateway can appear under several ids. Canonical
        choice prefers freshest heartbeat, then a saved location,
        then stable id order. Returns ({canonical ref: proxy id},
        {any alias ref: canonical ref}).
        """
        saved = {
            loc.get("proxy_id")
            for loc in self.locating.get("proxy_locations", [])
        }
        groups: dict[str, list[str]] = {}
        for pid, name in self._proxy_names.items():
            groups.setdefault(" ".join(str(name).split()).casefold(), []).append(pid)
        canonical: dict[str, str] = {}
        aliases: dict[str, str] = {}
        for pids in groups.values():
            chosen = sorted(
                pids,
                key=lambda pid: (
                    -self._proxy_heartbeat.get(pid, 0.0),
                    proxy_ref(pid) not in saved,
                    pid,
                ),
            )[0]
            canonical[proxy_ref(chosen)] = chosen
            for pid in pids:
                aliases[proxy_ref(pid)] = proxy_ref(chosen)
        return canonical, aliases

    def _migrated_proxy_locations(self, locations=None) -> list[dict]:
        """Saved locations rewritten from alias refs to canonical."""
        _, aliases = self._canonical_proxies()
        merged: dict[str, dict] = {}
        for loc in locations if locations is not None else self.locating.get(
            "proxy_locations", []
        ):
            ref = aliases.get(loc.get("proxy_id"), loc.get("proxy_id"))
            row = {**loc, "proxy_id": ref}
            current = merged.get(ref)
            score = lambda r: (
                bool(r.get("room_ids")),
                sum(r.get(k) is not None for k in ("x", "y", "z")),
            )
            if current is None or score(row) > score(current):
                merged[ref] = row
        return [merged[k] for k in sorted(merged)]

    def _migrated_proxy_adjustments(self, adjustments=None) -> list[dict]:
        """Saved adjustments rewritten from alias refs to canonical.

        Locations already migrate; adjustments must too, or a
        profile/override saved under a stale scanner alias is
        invisible to the wizard (which lists canonical proxies) and
        dropped on the next save. On collision an explicit override
        wins over a profile-only row.
        """
        _, aliases = self._canonical_proxies()
        merged: dict[str, dict] = {}
        for adj in adjustments if adjustments is not None else self.locating.get(
            "proxy_adjustments", []
        ):
            ref = aliases.get(adj.get("proxy_id"), adj.get("proxy_id"))
            row = {**adj, "proxy_id": ref}
            current = merged.get(ref)
            score = lambda r: (  # noqa: E731
                r.get("rssi_offset_override_db") is not None,
                r.get("vertical_attenuation_override_db") is not None,
                bool(r.get("profile_id")),
            )
            if current is None or score(row) > score(current):
                merged[ref] = row
        return [merged[k] for k in sorted(merged)]

    def _known_proxy_refs_with_saved(self) -> set[str]:
        """Live proxy refs plus refs already saved in the config.

        A proxy whose entities disappeared stays editable in the
        wizard; saving must preserve its saved location/adjustment
        instead of rejecting the whole config as an unknown proxy.
        Brand-new unknown refs are still rejected.
        """
        refs = set(self._known_proxy_refs())
        for key in ("proxy_locations", "proxy_adjustments"):
            for row in self.locating.get(key, []):
                if row.get("proxy_id"):
                    refs.add(row["proxy_id"])
        return refs

    def _proxy_floor_id(
        self, config: dict, proxy_id: str, areas: dict | None = None
    ) -> str | None:
        """Proxy floor from its saved room/intersection, if unambiguous."""
        areas = areas or self._areas()
        location = proxy_location_for(
            {
                **config,
                "proxy_locations": self._migrated_proxy_locations(
                    config.get("proxy_locations")
                ),
            },
            proxy_ref(proxy_id),
        )
        if not location:
            return None
        floors = {
            (areas.get(room_id) or {}).get("floor_id")
            for room_id in location.get("room_ids") or []
        }
        floors.discard(None)
        return floors.pop() if len(floors) == 1 else None

    def _proxy_floors(
        self, config: dict, proxy_ids, areas: dict | None = None
    ) -> dict[str, str | None]:
        areas = areas or self._areas()
        return {
            proxy_id: self._proxy_floor_id(config, proxy_id, areas)
            for proxy_id in proxy_ids
        }

    def _floor_corrected_distances(
        self,
        config: dict,
        distances: dict[str, float],
        room_floor_id: str | None,
        areas: dict | None = None,
        proxy_floors: dict[str, str | None] | None = None,
    ) -> dict[str, float]:
        areas = areas or self._areas()
        if proxy_floors is None:
            proxy_floors = self._proxy_floors(
                config, distances, areas
            )
        exponent = float(
            (config.get("geometry_priors") or {}).get(
                "path_loss_exponent", 3.0
            )
        )
        return {
            proxy_id: floor_corrected_distance_ft(
                feet,
                proxy_floor_id=proxy_floors.get(proxy_id),
                room_floor_id=room_floor_id,
                vertical_attenuation_db=(
                    effective_proxy_vertical_attenuation_db(
                        config, proxy_ref(proxy_id)
                    )
                ),
                path_loss_exponent=exponent,
            )
            for proxy_id, feet in distances.items()
        }

    def _floor_distance_transform(
            self, config: dict, client_transform: dict | None = None):
        areas = self._areas()
        by_name = {info["name"]: info for info in areas.values()}
        proxy_floors = self._proxy_floors(
            config, self._proxy_names, areas
        )

        def transform(room_name: str, distances: dict) -> dict:
            room_floor = (by_name.get(room_name) or {}).get("floor_id")
            floors = {
                proxy_id: proxy_floors.get(
                    proxy_id,
                    self._proxy_floor_id(config, proxy_id, areas),
                )
                for proxy_id in distances
            }
            exponent = float(
                (config.get("geometry_priors") or {}).get(
                    "path_loss_exponent", 3.0))
            # Stored windows are raw Bermuda scale; correct here.
            client_corrected = {
                proxy_id: client_corrected_distance_ft(
                    feet, transform=client_transform,
                    path_loss_exponent=exponent)
                for proxy_id, feet in distances.items()
            }
            return self._floor_corrected_distances(
                config, client_corrected, room_floor, areas,
                proxy_floors=floors,
            )

        return transform

    # -- ingestion -----------------------------------------------------

    def _rediscover(self) -> None:
        """Enable + subscribe per-proxy distance entities, tracked only.

        Tracked = IRK-enrolled (consented) Private BLE devices.
        ``disabled_by: user`` is respected absolutely; entities we
        enable go on the persisted rollback list.
        """
        registry = er.async_get(self.hass)
        new_entities: list[str] = []
        rollback_changed = False
        for device in self.manager._private_ble_devices():
            device_key = device["_entry_id"]
            self._banks.setdefault(device_key, DebounceBank())
            if device_key not in self._classifiers:
                self._refit(device_key)
            if device_key not in self._known_device_keys:
                self._known_device_keys.add(device_key)
                info = {
                    "device_key": device_key,
                    "device_ref": device_ref(device_key),
                    "person_label": device.get("person_label", ""),
                    "device_label": device.get("device_label", ""),
                }
                for listener in list(self._device_listeners):
                    try:
                        listener(info)
                    except Exception:  # platform add must not break tick
                        _LOGGER.exception("device listener failed")
            for entity in device.get("_distance_entities", []):
                entity_id = entity["entity_id"]
                proxy_id = entity["proxy_id"]
                self._entity_map[entity_id] = (device_key, proxy_id)
                self._device_proxies.setdefault(device_key, set()).add(proxy_id)
                if proxy_id not in self._proxy_names:
                    self._proxy_names[proxy_id] = entity["proxy_name"]
                    # Proxy universe grew: detection-rate denominators
                    # must include it for every device.
                    for key in list(self._classifiers):
                        self._refit(key)
                reg = registry.async_get(entity_id)
                if reg is not None and reg.disabled_by is not None:
                    disabled_by = getattr(
                        reg.disabled_by, "value", reg.disabled_by
                    )
                    if str(disabled_by) == "user":
                        if entity_id not in self._user_disabled_entities:
                            self._user_disabled_entities.add(entity_id)
                            _LOGGER.info(
                                "Bermuda distance entity %s disabled by "
                                "user; leaving it disabled",
                                entity_id,
                            )
                    else:
                        registry.async_update_entity(
                            entity_id, disabled_by=None
                        )
                        if entity_id not in self.enabled_entities:
                            self.enabled_entities.append(entity_id)
                            rollback_changed = True
                        _LOGGER.info(
                            "Enabled Bermuda per-proxy distance entity %s "
                            "for room triangulation shadow mode",
                            entity_id,
                        )
                if entity_id not in self._subscribed:
                    new_entities.append(entity_id)
        if rollback_changed:
            self.hass.async_create_task(self._async_save_state())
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
                    self._feed(
                        entity_id, state.state, state.attributes,
                        state.last_updated,
                    )

    async def async_rollback_enabled_entities(self) -> list[str]:
        """Re-disable entities this integration enabled (rollback list)."""
        registry = er.async_get(self.hass)
        rolled_back = []
        for entity_id in list(self.enabled_entities):
            reg = registry.async_get(entity_id)
            if reg is not None and reg.disabled_by is None:
                registry.async_update_entity(
                    entity_id,
                    disabled_by=er.RegistryEntryDisabler.INTEGRATION,
                )
                rolled_back.append(entity_id)
        self.enabled_entities = []
        await self._async_save_state()
        return rolled_back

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
        age = 0.0
        if last_updated is not None:
            age = (
                datetime.now(timezone.utc) - last_updated
            ).total_seconds()
            if age > 300:
                return  # stale seed; not heartbeat, not evidence
            age = max(age, 0.0)
        ts = now_mono - age
        device_key, proxy_id = mapped
        # Heartbeat: this proxy heard a tracked device just now.
        # Absent evidence for other devices is gated on this.
        if ts > self._proxy_heartbeat.get(proxy_id, 0.0):
            self._proxy_heartbeat[proxy_id] = ts
        epoch = time.time() - age
        self._raw.setdefault(device_key, {})[proxy_id] = (epoch, value)
        if epoch > self._last_seen_epoch.get(device_key, 0.0):
            self._last_seen_epoch[device_key] = epoch
        bank = self._banks.setdefault(device_key, DebounceBank())
        # Correct weak-client distances BEFORE the debouncer's
        # 90 ft far-censor: a watch reporting 131 ft in the Master
        # Bedroom is ~10 ft at reference scale, not absent. The
        # raw value stays in self._raw for display/collector.
        transform = self._client_transforms.get(device_key)
        if transform:
            config, _ = self._effective_config()
            exponent = float(
                (config.get("geometry_priors") or {}).get(
                    "path_loss_exponent", 3.0))
            value = client_corrected_distance_ft(
                value, transform=transform,
                path_loss_exponent=exponent)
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

    def _online_proxies(self, now_mono: float) -> set[str]:
        """Proxies known online: fresh heartbeat or fresh entity.

        Absent evidence is allowed only for these. A backgrounded
        tablet (heartbeat stale, entity unavailable/stale) drops out
        and its silence stops counting against every room.
        """
        online = {
            proxy
            for proxy, stamp in self._proxy_heartbeat.items()
            if now_mono - stamp <= PROXY_ONLINE_SECONDS
        }
        for entity_id, (_, proxy_id) in self._entity_map.items():
            if proxy_id in online:
                continue
            state = self.hass.states.get(entity_id)
            if state is None or state.state in ("unavailable", "unknown"):
                continue
            try:
                float(state.state)
            except (TypeError, ValueError):
                continue
            if state.last_updated is None:
                continue
            age = (
                datetime.now(timezone.utc) - state.last_updated
            ).total_seconds()
            if age <= PROXY_ONLINE_SECONDS:
                online.add(proxy_id)
                stamp = now_mono - max(age, 0.0)
                if stamp > self._proxy_heartbeat.get(proxy_id, 0.0):
                    self._proxy_heartbeat[proxy_id] = stamp
        return online

    # -- HMM wiring ------------------------------------------------------

    def _ensure_hmm(self, device_key: str, config: dict) -> RoomHMM | None:
        selected = [
            area_id
            for area_id in config["selected_area_ids"]
            if area_id in self._areas()
        ]
        if not selected:
            self._hmms.pop(device_key, None)
            self._hmm_signatures.pop(device_key, None)
            return None
        selected_set = set(selected)
        edges = [
            pair
            for pair in confirmed_edges(config)
            if pair[0] in selected_set and pair[1] in selected_set
        ]
        unknown = [
            pair
            for pair in unknown_pairs(config)
            if pair[0] in selected_set and pair[1] in selected_set
        ]
        signature = (tuple(selected), tuple(sorted(edges)), tuple(sorted(unknown)))
        existing = self._hmms.get(device_key)
        if existing is not None and self._hmm_signatures.get(device_key) == signature:
            return existing
        initial_belief = None
        initial_confirmed = None
        if existing is not None:
            belief = {
                state: prob
                for state, prob in existing.belief.items()
                if state in selected_set or state == OUTSIDE
            }
            if belief and sum(belief.values()) > 0:
                initial_belief = belief
            if existing.confirmed_room in selected_set or (
                existing.confirmed_room == OUTSIDE
            ):
                initial_confirmed = existing.confirmed_room
        hmm = RoomHMM(
            selected,
            edges,
            adjacency_placeholder=False,
            unknown_pairs=unknown,
            initial_belief=initial_belief,
            initial_confirmed_room=initial_confirmed,
            shadow=True,
        )
        self._hmms[device_key] = hmm
        self._hmm_signatures[device_key] = signature
        return hmm

    def _log_likelihoods(
        self,
        device_key: str,
        selected: list[str],
        distances: dict[str, float],
        active: set[str],
        config: dict,
        ages_s: dict[str, float] | None = None,
    ) -> tuple[dict[str, float], str]:
        """Per-area log-likelihoods + outside, for the HMM."""
        areas = self._areas()
        obs = observation_from_distances(distances)
        proxy_floors = self._proxy_floors(config, distances, areas)
        obs_by_room = {}
        for area_id in selected:
            info = areas.get(area_id) or {}
            if info.get("name"):
                obs_by_room[info["name"]] = observation_from_distances(
                    self._floor_corrected_distances(
                        config, distances, info.get("floor_id"), areas,
                        proxy_floors=proxy_floors,
                    )
                )
        classifier = self._classifiers.get(device_key)
        by_name: dict[str, float] = {}
        model_used = "none"
        if classifier is not None:
            by_name, model_used = classifier.log_likelihoods(
                obs, active, obs_by_room=obs_by_room
            )
        # Symmetric proxy-location log-odds for every room: a
        # proxy heard close by favors its placed room(s) and
        # counts against all others, calibrated or not. Bonus-only
        # left the broad uncalibrated likelihood unpenalized, so
        # a phone 1.5 ft from the office proxy drained belief to
        # the uncalibrated rooms uniformly (Dec 17 2026).
        locations: dict[str, list[str]] = {}
        for proxy_id in distances:
            room_ids = self._proxy_location_room_ids(config, proxy_id)
            if room_ids:
                locations[proxy_id] = room_ids
        adjustments = proxy_location_adjustments(
            distances, locations, [*selected, OUTSIDE], ages_s=ages_s
        )
        loglik: dict[str, float] = {}
        for area_id in selected:
            name = (areas.get(area_id) or {}).get("name")
            if name in by_name:
                loglik[area_id] = by_name[name]
            else:
                loglik[area_id] = broad_log_likelihood(obs, active)
            loglik[area_id] += adjustments.get(area_id, 0.0)
        loglik[OUTSIDE] = outside_log_likelihood(
            obs, active
        ) + adjustments.get(OUTSIDE, 0.0)
        return loglik, model_used

    def _calibration_status(self, device_key: str, selected: list[str]) -> str:
        counts = calibration_counts(self.calibration, device_key)
        if not counts or sum(counts.values()) == 0:
            geometry = self._geometry_result()
            if geometry.get("status") == "ready":
                return "geometry_prior"
            return "not_calibrated"
        areas = self._areas()
        names = [
            (areas.get(area_id) or {}).get("name") for area_id in selected
        ]
        ready = bool(names) and all(
            counts.get(name or "", 0) >= 8 for name in names
        )
        newest = newest_session_at(self.calibration, device_key)
        stale = False
        if newest:
            try:
                parsed = datetime.fromisoformat(newest.replace("Z", "+00:00"))
                stale = (
                    datetime.now(timezone.utc) - parsed
                ).days > _STALE_CALIBRATION_DAYS
            except ValueError:
                stale = False
        if stale:
            return "stale"
        return "ready" if ready else "collecting"

    # -- classification tick ---------------------------------------------

    async def _async_tick(self, _now) -> None:
        self._rediscover_counter += 1
        if self._rediscover_counter % 30 == 0:  # 2 s tick: about once a minute
            self._rediscover()
        now_mono = time.monotonic()
        now_epoch = time.time()
        config, selection_source = self._effective_config()
        areas = self._areas()
        selected = [
            area_id
            for area_id in config["selected_area_ids"]
            if area_id in areas
        ]
        online = self._online_proxies(now_mono)
        for device in self.manager._private_ble_devices():
            device_key = device["_entry_id"]
            bank = self._banks.setdefault(device_key, DebounceBank())
            # Bank holds client-corrected distances (applied at
            # feed, pre-censor); raw scale is the inverse.
            distances = bank.snapshot(now_mono)
            transform = effective_client_transform(
                config,
                device_label=device.get("device_label", ""),
                device_ref_value=device_ref(device_key),
            )
            if self._client_transforms.get(device_key) != transform:
                # Scale changed: old debounced values are in the
                # previous scale. Reset rather than mix scales.
                self._banks[device_key] = DebounceBank()
                bank = self._banks[device_key]
                distances = {}
                self._retained_readings[device_key] = {}
            self._client_transforms[device_key] = transform
            # Offline-proxy retention: a recent reading from a
            # proxy that has gone offline stays in evidence until
            # the proxy returns or 3+ other proxies refute it.
            # Classifier/display use the merged set; collector and
            # self-calibration below keep fresh readings only so
            # retained values never enter calibration data.
            fresh_distances = distances
            distances, retained_store, retained_used = (
                apply_offline_retention(
                    fresh_distances,
                    self._retained_readings.get(device_key, {}),
                    online,
                    now_mono,
                )
            )
            self._retained_readings[device_key] = retained_store
            # One identity per physical proxy: Bermuda scanner
            # aliases must not split calibration (fit under an
            # old alias) from live evidence (new alias).
            pid_map = self._canonical_pid_map()
            distances = self._canonicalize_distances(
                distances, pid_map)
            fresh_distances = self._canonicalize_distances(
                fresh_distances, pid_map)
            retained_used = {
                pid_map.get(pid, pid) for pid in retained_used
            }
            # Recency weighting: age of each debounced reading.
            # Retained offline readings age from their last fresh
            # tick; aliases keep the freshest age.
            ages_s: dict[str, float] = {}
            for pid, age in bank.ages(now_mono).items():
                canonical = pid_map.get(pid, pid)
                if canonical not in ages_s or age < ages_s[canonical]:
                    ages_s[canonical] = age
            for pid, (stamp, _feet) in retained_store.items():
                canonical = pid_map.get(pid, pid)
                if canonical in retained_used:
                    ages_s[canonical] = max(
                        ages_s.get(canonical, 0.0), now_mono - stamp
                    )
            online = {pid_map.get(pid, pid) for pid in online}
            client_offset = float(
                (transform or {}).get("tx_offset_db") or 0.0)
            exponent = float(
                (config.get("geometry_priors") or {}).get(
                    "path_loss_exponent", 3.0))
            raw_distances = {
                proxy_id: client_raw_distance_ft(
                    feet, transform=transform,
                    path_loss_exponent=exponent)
                for proxy_id, feet in distances.items()
            }
            device_proxies = {
                pid_map.get(pid, pid)
                for pid in self._device_proxies.get(device_key, set())
            }
            # Absent evidence only from proxies known online AND
            # with a Bermuda distance entity for this device.
            active = (online & device_proxies) | set(distances)
            dt = now_mono - self._last_tick_mono.get(
                device_key, now_mono - ROOM_TICK_SECONDS
            )
            self._last_tick_mono[device_key] = now_mono
            hmm = self._ensure_hmm(device_key, config)
            event_payload = None
            shadow = self._base_shadow(
                device, device_key, distances, active, online,
                now_mono, now_epoch, config, selected, selection_source,
                raw_distances=raw_distances,
                client_tx_offset_db=client_offset,
            )
            if hmm is not None:
                age = shadow.get("data_age_seconds")
                absent_grace = (
                    not distances and age is not None and age <= 180.0
                )
                if (active or distances) and not absent_grace:
                    loglik, model_used = self._log_likelihoods(
                        device_key, selected, distances, active, config,
                        ages_s=ages_s,
                    )
                    snapshot = hmm.update(
                        dt, log_likelihoods=loglik, timestamp=now_mono
                    )
                else:
                    # Every proxy offline/unknown: diffusion only.
                    # Belief spreads to unknown; it never freezes.
                    model_used = (
                        self._classifiers[device_key].model_used()
                        if device_key in self._classifiers
                        else "none"
                    )
                    snapshot = hmm.predict_only(dt, timestamp=now_mono)
                self._apply_snapshot(
                    shadow, snapshot, device, areas, model_used
                )
                self._apply_last_known(device_key, shadow, now_epoch)
                event_payload = self._publish_events(
                    snapshot, device, device_key, shadow, areas, config
                )
            shadow["retained_offline_proxies"] = sorted(
                self._proxy_names.get(proxy, proxy)
                for proxy in retained_used
            )
            self._shadow[device_key] = shadow
            await self._async_self_calibration_tick(
                device, device_key, shadow, fresh_distances,
                event_payload, config, now_mono, now_epoch,
            )
            # Belief ticks run every 2 s; observation log and
            # collector keep their ~5 s snapshot cadence so their
            # retention windows do not shrink.
            if now_mono - self._last_observation_mono.get(
                device_key, 0.0
            ) >= 5.0:
                self._last_observation_mono[device_key] = now_mono
                self._append_observation(
                    device_key, shadow, fresh_distances,
                    active - retained_used, online, now_mono, now_epoch,
                )
            for listener in list(self._listeners):
                try:
                    listener(device_key, shadow, event_payload)
                except Exception:  # entity update must not break tick
                    _LOGGER.exception("room listener failed")
        await self._async_capture_tick(now_mono)
        await self._async_guided_tick(now_mono, now_epoch)
        self._collector_ticks += 1
        if self._collector_ticks >= COLLECTOR_SAVE_EVERY_TICKS:
            self._collector_ticks = 0
            if self.collector.dirty:
                self.collector.prune(now=now_epoch)
                await self.collector_store.async_save(
                    self.collector.to_store())
                self.collector.dirty = False
        await self._async_self_batch_due(now_epoch)


    # -- self-reinforcing calibration (shadow pseudo-labels) ----------

    async def _async_self_calibration_tick(
        self, device, device_key, shadow, distances, event_payload,
        config, now_mono, now_epoch,
    ) -> None:
        room = shadow.get("confirmed_room")
        previous_room, since = self._self_dwell.get(
            device_key, (None, now_mono)
        )
        if room != previous_room:
            self._self_dwell[device_key] = (room, now_mono)
            since = now_mono
            if previous_room is not None:
                self._self_last_transition[device_key] = now_mono
        if event_payload is not None:
            self._self_last_transition[device_key] = now_mono
        settings = self.self_calibration["settings"]
        if not settings.get("enabled") or not distances or not room:
            return
        if now_mono - self._self_last_sample.get(device_key, 0.0) < settings[
            "sample_interval_seconds"
        ]:
            return
        nearest_id = min(distances.items(), key=lambda kv: kv[1])[0]
        location = {
            "room_ids": self._proxy_location_room_ids(
                config, nearest_id)
        }
        manual_counts = calibration_counts(self.calibration, device_key)
        last_transition = self._self_last_transition.get(device_key)
        reasons = _self_gate_reasons(
            shadow,
            nearest_proxy_room_ids=location.get("room_ids"),
            dwell_seconds=now_mono - since,
            seconds_since_transition=(
                now_mono - last_transition
                if last_transition is not None
                else None
            ),
            manual_samples_in_room=manual_counts.get(room, 0),
            settings=settings,
        )
        if reasons:
            return
        _self_add_sample(
            self.self_calibration,
            {
                "id": uuid.uuid4().hex,
                "device_key": device_key,
                "room": room,
                "ts": now_epoch,
                "distances": {
                    proxy: round(client_raw_distance_ft(
                        feet,
                        transform=self._client_transforms.get(
                            device_key)), 2)
                    for proxy, feet in distances.items()
                },
                "confidence": shadow.get("classifier_confidence") or 0.0,
                "margin": shadow.get("margin") or 0.0,
                "dwell_seconds": round(now_mono - since, 1),
                "source": "pseudo",
            },
        )
        self._self_last_sample[device_key] = now_mono
        await self._async_save_self_calibration()

    async def _async_self_batch_due(self, now_epoch: float) -> None:
        settings = self.self_calibration["settings"]
        if not settings.get("enabled"):
            return
        total = len(self.self_calibration["samples"])
        new = total - int(self.self_calibration.get("samples_at_last_batch") or 0)
        if new < settings["batch_min_new_samples"]:
            return
        last = self.self_calibration.get("last_batch_at")
        if last:
            try:
                parsed = datetime.fromisoformat(last.replace("Z", "+00:00"))
                if (
                    now_epoch - parsed.timestamp()
                    < settings["batch_interval_hours"] * 3600
                ):
                    return
            except ValueError:
                pass
        await self.async_self_batch()

    async def async_self_batch(self) -> dict:
        """Periodic batch analysis for every tracked device."""
        now_epoch = time.time()
        batches = []
        for device in self.manager._private_ble_devices():
            key = device["_entry_id"]
            pid_map = self._canonical_pid_map()
            batch = _self_run_batch(
                self.self_calibration,
                self.calibration,
                key,
                calibration_counts(self.calibration, key),
                now_epoch,
                known_proxies=set(pid_map.values()),
                distance_transform=lambda room, distances: (
                    self._canonicalize_distances(distances, pid_map)
                ),
            )
            batches.append(batch)
            self.self_calibration["batches"] = (
                self.self_calibration["batches"] + [batch]
            )[-50:]
        self.self_calibration["last_batch_at"] = _now_iso()
        self.self_calibration["samples_at_last_batch"] = len(
            self.self_calibration["samples"]
        )
        await self._async_save_self_calibration()
        return self.self_calibration_payload()

    def self_calibration_payload(self) -> dict:
        devices = self.manager._private_ble_devices()
        keys = [d["_entry_id"] for d in devices]
        manual = {
            key: calibration_counts(self.calibration, key) for key in keys
        }
        payload = self_public_payload(
            self.self_calibration, manual, keys, time.time()
        )
        for index, device in enumerate(devices):
            payload["devices"][index]["person_label"] = device.get(
                "person_label", ""
            )
            payload["devices"][index]["device_label"] = device.get(
                "device_label", ""
            )
        return payload

    async def async_self_save_settings(self, settings: dict) -> dict:
        self.self_calibration["settings"] = _self_validate_settings(settings)
        await self._async_save_self_calibration()
        return self.self_calibration_payload()

    async def async_self_promote(self, batch_id: str) -> dict:
        """Pete-approved promotion: pseudo samples join the classifier.

        Still shadow triangulation; manual data remains ground truth
        and pseudo weight stays capped/decayed at every refit.
        """
        batch = next(
            (
                b
                for b in self.self_calibration["batches"]
                if b.get("id") == batch_id
            ),
            None,
        )
        if batch is None:
            raise ValueError("self-calibration batch not found")
        if not batch.get("recommend_promotion"):
            raise ValueError(
                "batch did not pass holdout validation: "
                + ", ".join(batch.get("blocked_reasons") or [])
            )
        batch["status"] = "promoted"
        self.self_calibration["promoted_batch_id"] = batch_id
        self.self_calibration["promoted_at"] = _now_iso()
        await self._async_save_self_calibration()
        self._refit_all()
        return self.self_calibration_payload()

    async def async_self_clear(self) -> dict:
        self.self_calibration["samples"] = []
        self.self_calibration["batches"] = []
        self.self_calibration["promoted_batch_id"] = None
        self.self_calibration["promoted_at"] = None
        self.self_calibration["samples_at_last_batch"] = 0
        await self._async_save_self_calibration()
        self._refit_all()
        return self.self_calibration_payload()

    def _base_shadow(
        self, device, device_key, distances, active, online,
        now_mono, now_epoch, config, selected, selection_source,
        raw_distances=None, client_tx_offset_db: float = 0.0,
    ) -> dict:
        bank = self._banks[device_key]
        areas = self._areas()
        previous = self._shadow.get(device_key) or {}
        distance_floor_id = previous.get("floor_id")
        if not distance_floor_id:
            bermuda_area_id = self._area_id_by_name(device.get("area"))
            distance_floor_id = (
                (areas.get(bermuda_area_id) or {}).get("floor_id")
                if bermuda_area_id else None
            )
        corrected_distances = self._floor_corrected_distances(
            config, distances, distance_floor_id, areas
        )
        nearest_proxy = None
        nearest_ft = None
        if corrected_distances:
            nearest_id, nearest_ft = min(
                corrected_distances.items(), key=lambda kv: kv[1]
            )
            nearest_proxy = self._proxy_names.get(nearest_id, nearest_id)
        last_seen_epoch = self._last_seen_epoch.get(device_key)
        geometry = self._geometry_result(config)
        return {
            "shadow": True,
            "experimental": True,
            "debounced_distances": [
                {
                    "proxy": self._proxy_names.get(proxy, proxy),
                    "distance_ft": round(feet, 2),
                    "raw_distance_ft": round(
                        (raw_distances or distances)[proxy], 2),
                    "client_tx_offset_db": client_tx_offset_db,
                    "proxy_floor_id": self._proxy_floor_id(
                        config, proxy, areas
                    ),
                    "distance_floor_id": distance_floor_id,
                    "vertical_attenuation_db": (
                        effective_proxy_vertical_attenuation_db(
                            config, proxy_ref(proxy)
                        )
                    ),
                }
                for proxy, feet in sorted(
                    corrected_distances.items(), key=lambda kv: kv[1]
                )
            ],
            "calibration_windows": sum(
                calibration_counts(self.calibration, device_key).values()
            ),
            "calibration_counts": calibration_counts(
                self.calibration, device_key
            ),
            "calibration_status": self._calibration_status(
                device_key, selected
            ),
            "proxies_heard": len(distances),
            "proxies_online": len(active),
            "nearest_proxy": nearest_proxy,
            "nearest_proxy_distance_ft": (
                round(nearest_ft, 2) if nearest_ft is not None else None
            ),
            "last_seen": (
                datetime.fromtimestamp(
                    last_seen_epoch, timezone.utc
                ).isoformat()
                if last_seen_epoch
                else None
            ),
            "data_age_seconds": (
                round(now_epoch - last_seen_epoch, 1)
                if last_seen_epoch
                else None
            ),
            "selected_area_ids": list(selected),
            "selection_source": selection_source,
            "adjacency_placeholder": bool(unknown_pairs(config)),
            "device_detection": self._device_detection_rows(
                device_key, distances, active, online, now_mono, config,
                corrected_distances=corrected_distances,
                distance_floor_id=distance_floor_id,
                areas=areas,
            ),
            "geometry_priors": public_geometry_payload(geometry),
            "geometry_only_area_ids": [
                row["area_id"]
                for row in geometry.get("rooms", [])
                if row.get("eligible") and row.get("geometry_only")
                and row.get("area_id")
            ],
            "classifier_room": None,
            "evidence_gate": None,
            "classifier_confidence": 0.0,
            "classifier_runner_up": None,
            "classifier_model": "none",
            "classifier_agrees": None,
            "belief": {},
            "belief_by_room": {},
            "status": "unknown",
            "credible_set": [],
            "credible_rooms": [],
            "best_area_id": None,
            "confirmed_room": None,
            "confirmed_area_id": None,
            "runner_up_area_id": None,
            "margin": None,
            "entropy": None,
            "effective_rooms": None,
            "floor_id": None,
            "floor": None,
            "bermuda_area": device.get("area"),
        }

    def _apply_snapshot(self, shadow, snapshot, device, areas, model_used):
        def name_of(state):
            if state == OUTSIDE:
                return "Outside or unseen"
            return (areas.get(state) or {}).get("name")

        # Evidence gate (Dec 15 defect): uncalibrated, single
        # selected area, or model-none cannot distinguish rooms, so
        # publish unknown with capped/widened belief, no room, no
        # confirmed room, and no events -- never known at ~99%.
        gate = evidence_gate_reason(
            len(shadow.get("selected_area_ids") or []),
            shadow.get("calibration_status"),
            model_used,
            measured_windows=shadow.get("calibration_windows"),
        )
        geometry_only = set(shadow.get("geometry_only_area_ids") or [])
        if gate is None and snapshot.best_room in geometry_only:
            gate = "geometry_only_room"
        shadow["evidence_gate"] = gate
        if gate == "geometry_only_room":
            belief = cap_belief(snapshot.belief, cap=0.65)
        elif gate:
            belief = cap_belief(snapshot.belief)
        else:
            belief = snapshot.belief
        shadow["belief"] = {k: round(v, 4) for k, v in belief.items()}
        shadow["belief_by_room"] = {
            name_of(state): round(prob, 4)
            for state, prob in belief.items()
            if name_of(state)
        }
        if gate:
            ranked = sorted(belief.items(), key=lambda kv: -kv[1])
            if gate == "geometry_only_room":
                shadow["status"] = (
                    "between" if ranked and ranked[0][1] >= 0.35 else "unknown"
                )
                credible = []
                total = 0.0
                for state, prob in ranked:
                    credible.append(state)
                    total += prob
                    if total >= 0.90:
                        break
                shadow["credible_set"] = credible
                shadow["credible_rooms"] = [
                    name_of(state) for state in credible
                ]
            else:
                shadow["status"] = "unknown"
                shadow["credible_set"] = [state for state, _ in ranked]
                shadow["credible_rooms"] = [
                    name_of(state) for state, _ in ranked
                ]
            shadow["margin"] = (
                round(ranked[0][1] - ranked[1][1], 4)
                if len(ranked) > 1
                else 0.0
            )
            shadow["entropy"] = round(
                -sum(p * math.log(p) for p in belief.values() if p > 0), 4
            )
            shadow["effective_rooms"] = round(
                math.exp(shadow["entropy"]), 3
            )
        else:
            shadow["status"] = snapshot.status
            shadow["credible_set"] = list(snapshot.credible_set)
            shadow["credible_rooms"] = [
                name_of(state) for state in snapshot.credible_set
            ]
            shadow["margin"] = round(snapshot.margin, 4)
            shadow["entropy"] = round(snapshot.entropy, 4)
            shadow["effective_rooms"] = round(snapshot.effective_rooms, 3)
        shadow["classifier_model"] = (
            f"hmm_{model_used}"
            if model_used in ("bayes", "knn", "geometry")
            else "none"
        )
        best = snapshot.best_room
        published = (
            best
            if (not gate or gate == "geometry_only_room")
            and shadow["status"] in ("known", "between")
            and best != OUTSIDE
            else None
        )
        shadow["best_area_id"] = (
            best
            if best != OUTSIDE
            and (not gate or gate == "geometry_only_room")
            else None
        )
        shadow["classifier_room"] = name_of(published) if published else None
        shadow["classifier_confidence"] = round(
            max(belief.values()) if belief else 0.0, 4
        )
        runner = snapshot.runner_up_room
        shadow["classifier_runner_up"] = (
            name_of(runner) if runner and runner != OUTSIDE else None
        )
        shadow["runner_up_area_id"] = (
            runner if runner and runner != OUTSIDE else None
        )
        confirmed = (
            None
            if gate or snapshot.confirmed_room in geometry_only
            else snapshot.confirmed_room
        )
        shadow["confirmed_area_id"] = (
            confirmed if confirmed and confirmed != OUTSIDE else None
        )
        shadow["confirmed_room"] = (
            name_of(confirmed) if confirmed and confirmed != OUTSIDE else None
        )
        shadow["classifier_agrees"] = (
            shadow["classifier_room"] == device.get("area")
            if shadow["classifier_room"] and device.get("area")
            else None
        )
        floor_area = published or shadow["confirmed_area_id"]
        shadow["floor_id"] = (
            (areas.get(floor_area) or {}).get("floor_id")
            if floor_area
            else None
        )
        shadow["floor"] = (
            (areas.get(floor_area) or {}).get("floor_name")
            if floor_area
            else None
        )

    def _apply_last_known(self, device_key, shadow, now_epoch):
        """Persist last room evidence; unknown only after long stale.

        A watch heard 4 ft from Office Proxy 50 s ago is in the
        Office with decaying confidence, not Unknown. Current
        evidence (confirmed > classifier > Bermuda nearest area
        with a close proxy) refreshes the record; it never expires.
        Confidence decays to a low floor; freshness labels: fresh
        under 30 min, stale 30-60 min, low-confidence after 60 min.
        Unknown only when never seen or fresh evidence contradicts.
        """
        room = shadow.get("confirmed_room") or shadow.get("classifier_room")
        source = "confirmed" if shadow.get("confirmed_room") else "classifier"
        conf = shadow.get("classifier_confidence") or 0.0
        if source == "confirmed" and room:
            # The confirmed room is a historical event-layer state;
            # it persists until another room confirms. It is only
            # current evidence while belief still supports it.
            # Otherwise (watch confirmed Kitchen, belief Kitchen
            # 0.0001, best Upstairs/Office) refreshing the record
            # every tick pinned last-known age at 0 and assigned
            # the best room's confidence to the stale room.
            belief = shadow.get("belief") or {}
            confirmed_id = shadow.get("confirmed_area_id")
            confirmed_belief = belief.get(confirmed_id)
            if confirmed_belief is not None:
                conf = confirmed_belief
                if confirmed_belief < 0.10:
                    # Contradicted confirmed room must not refresh
                    # last-known or shadow a live classifier room.
                    room = shadow.get("classifier_room")
                    source = "classifier"
                    if room:
                        conf = shadow.get("classifier_confidence") or 0.0
        if not room and shadow.get("bermuda_area"):
            nearest = shadow.get("nearest_proxy_distance_ft")
            if nearest is not None and nearest <= 20.0:
                room, source, conf = shadow["bermuda_area"], "bermuda", 0.8
        age = shadow.get("data_age_seconds")
        if room and (age is None or age <= 180.0):
            self._last_known_room[device_key] = {
                "room": room, "source": source,
                "confidence": float(conf or 0.8), "at": now_epoch,
                "nearest_proxy": shadow.get("nearest_proxy"),
                "nearest_proxy_distance_ft": shadow.get(
                    "nearest_proxy_distance_ft"),
            }
        rec = self._last_known_room.get(device_key)
        shadow["last_known_room"] = None
        shadow["display_room"] = room
        shadow["display_room_source"] = source if room else None
        if rec:
            rec_age = max(0.0, now_epoch - rec["at"])
            decayed = max(0.05, rec["confidence"] * math.exp(-rec_age / 1800.0))
            shadow["last_known_room"] = rec["room"]
            shadow["last_known_source"] = rec["source"]
            shadow["last_known_age_seconds"] = round(rec_age, 1)
            shadow["last_known_confidence"] = round(decayed, 4)
            shadow["last_known_freshness"] = (
                "fresh" if rec_age < 1800.0
                else "stale" if rec_age < 3600.0
                else "low-confidence")
            if not room:
                shadow["display_room"] = rec["room"]
                shadow["display_room_source"] = "last_known"
                if shadow.get("status") == "unknown":
                    shadow["status"] = shadow["last_known_freshness"]


    def _publish_events(
        self, snapshot, device, device_key, shadow, areas, config
    ) -> dict | None:
        """One shadow event per confirmed move: entity + bus mirror."""
        if not snapshot.events or shadow.get("evidence_gate"):
            return None
        if any(
            event.get("to_room")
            in set(shadow.get("geometry_only_area_ids") or [])
            for event in snapshot.events
        ):
            return None
        # HMM emits exited/entered/transition together; publish the
        # single mutually-exclusive kind automations should consume.
        chosen = None
        for event in snapshot.events:
            if event["event"] == "transition":
                chosen = event
        if chosen is None:
            chosen = snapshot.events[0]
        from_state = chosen.get("from_room")
        to_state = chosen.get("to_room")
        if from_state is None:
            kind = "entered"
            reason = "initial"
        elif to_state == OUTSIDE:
            kind = "exited"
            reason = "classifier"
        else:
            kind = "transition"
            reason = "classifier"

        def name_of(state):
            if not state or state == OUTSIDE:
                return None
            return (areas.get(state) or {}).get("name")

        def floor_of(state):
            if not state or state == OUTSIDE:
                return None
            return (areas.get(state) or {}).get("floor_name")

        payload = {
            "event_kind": kind,
            "transition_id": uuid.uuid4().hex,
            "device_ref": device_ref(device_key),
            "person_label": device.get("person_label", ""),
            "device_label": device.get("device_label", ""),
            "from_room": name_of(from_state),
            "to_room": name_of(to_state),
            "from_area_id": from_state if from_state != OUTSIDE else None,
            "to_area_id": to_state if to_state != OUTSIDE else None,
            "from_floor": floor_of(from_state),
            "to_floor": floor_of(to_state),
            # Percent for automations; probability kept alongside so
            # the unit is never ambiguous.
            "confidence": int(round(chosen.get("confidence", 0.0) * 100)),
            "confidence_probability": round(
                float(chosen.get("confidence", 0.0)), 4
            ),
            "runner_up_room": name_of(chosen.get("runner_up_room")),
            "runner_up_confidence": int(
                round(chosen.get("runner_up_probability", 0.0) * 100)
            ),
            "model": shadow.get("classifier_model"),
            "reason": reason,
            "adjacent": adjacency_value(config, from_state, to_state)
            if from_state and to_state
            else None,
            "dwell_seconds": (
                int(chosen["dwell_seconds"])
                if chosen.get("dwell_seconds") is not None
                else None
            ),
            "proxies_heard": shadow.get("proxies_heard", 0),
            "nearest_proxy": shadow.get("nearest_proxy"),
            "data_age_seconds": (
                int(shadow["data_age_seconds"])
                if shadow.get("data_age_seconds") is not None
                else None
            ),
            "bermuda_area": device.get("area"),
            "agrees_with_bermuda": (
                name_of(to_state) == device.get("area")
                if name_of(to_state) and device.get("area")
                else None
            ),
            "credible_set": shadow.get("credible_rooms", []),
            "credible_area_ids": shadow.get("credible_set", []),
            "status": snapshot.status,
            "occurred_at": _now_iso(),
            "shadow": True,
            "experimental": True,
        }
        self.hass.bus.async_fire(BUS_EVENT, payload)
        return payload

    def _device_detection_rows(
        self, device_key, distances, active, online, now_mono, config,
        corrected_distances=None, distance_floor_id=None, areas=None,
    ) -> list[dict]:
        """Per-device detection by proxy. No proxy health fields.

        heard = this proxy heard this device, distance available.
        not_heard = proxy active/online, device not heard.
        no_recent_sighting = no recent detection evidence.
        Proxy online/heartbeat belongs in proxy_health_payload.
        """
        bank = self._banks.get(device_key)
        rows = []
        for proxy_id, name in sorted(
            self._proxy_names.items(), key=lambda kv: kv[1]
        ):
            debouncer = bank.get(proxy_id) if bank else None
            diagnostics = (
                debouncer.diagnostics(now_mono) if debouncer else {}
            )
            if proxy_id in distances:
                state = "heard"
            elif proxy_id in active or proxy_id in online:
                state = "absent"
            else:
                state = "offline"
            rows.append(
                {
                    "proxy": name,
                    "proxy_id": proxy_ref(proxy_id),
                    "detection": (
                        "heard" if state == "heard"
                        else "not_heard" if state == "absent"
                        else "no_recent_sighting"
                    ),
                    "distance_available": state == "heard",
                    "raw_ft": diagnostics.get("raw_ft"),
                    "debounced_ft": diagnostics.get("debounced_ft"),
                    "floor_corrected_ft": (
                        round(corrected_distances[proxy_id], 2)
                        if corrected_distances
                        and proxy_id in corrected_distances
                        else diagnostics.get("debounced_ft")
                    ),
                    "proxy_floor_id": self._proxy_floor_id(
                        config, proxy_id, areas
                    ),
                    "distance_floor_id": distance_floor_id,
                    "vertical_attenuation_db": (
                        effective_proxy_vertical_attenuation_db(
                            config, proxy_ref(proxy_id)
                        )
                    ),
                    "confidence": diagnostics.get("confidence"),
                    "last_detected_age_s": diagnostics.get(
                        "last_accepted_age_s"
                    ),
                }
            )
        # Collapse stale duplicate scanner records by name,
        # preferring a heard row with a distance.
        rank = {"heard": 3, "not_heard": 2, "no_recent_sighting": 1}
        by_name: dict[str, dict] = {}
        for row in rows:
            current = by_name.get(row["proxy"])
            if current is None or rank[row["detection"]] > rank[current["detection"]]:
                by_name[row["proxy"]] = row
        return sorted(by_name.values(), key=lambda r: r["proxy"])

    def _append_observation(
        self, device_key, shadow, distances, active, online,
        now_mono, now_epoch,
    ) -> None:
        bank = self._banks[device_key]
        proxies = {}
        for proxy_id in self._proxy_names:
            debouncer = bank.get(proxy_id)
            raw = self._raw.get(device_key, {}).get(proxy_id)
            heartbeat = self._proxy_heartbeat.get(proxy_id)
            if proxy_id in distances:
                state = "heard"
            elif proxy_id in active:
                state = "absent"
            else:
                state = "offline"
            proxies[proxy_ref(proxy_id)] = {
                # Raw is the last value ever fed; only a fresh
                # heard proxy may carry it into the observation
                # log / collector. Otherwise a stale (or retained
                # offline) reading re-enters calibration-adjacent
                # data through the collector's raw fallback.
                "raw_ft": (
                    round(raw[1], 2)
                    if raw and proxy_id in distances
                    else None
                ),
                "debounced_ft": (
                    round(distances[proxy_id], 2)
                    if proxy_id in distances
                    else None
                ),
                "heartbeat_age_s": (
                    round(now_mono - heartbeat, 1)
                    if heartbeat is not None
                    else None
                ),
                "state": state,
            }
            _ = debouncer
        try:
            self.observation_log.record(
                ts=now_epoch,
                device_ref=device_ref(device_key),
                proxies=proxies,
                belief=shadow.get("belief") or None,
                status=shadow.get("status"),
                params_version=PARAMS_VERSION,
                credible_set=shadow.get("credible_set"),
                confirmed_area_id=shadow.get("confirmed_area_id"),
                bermuda_area=shadow.get("bermuda_area"),
            )
        except ValueError:
            _LOGGER.exception("observation log append failed")
        try:
            self.collector.add(
                ts=now_epoch,
                device_ref=device_ref(device_key),
                proxies=proxies,
                area=shadow.get("bermuda_area"),
                room=shadow.get("confirmed_area_id")
                or shadow.get("top_room"),
                confidence=shadow.get("classifier_confidence"),
            )
        except Exception:
            _LOGGER.exception("collector snapshot failed")

    def shadow_for(self, device_key: str) -> dict:
        return dict(self._shadow.get(device_key, {}))

    def get_room_state(self, device_key: str | None = None) -> dict:
        devices = []
        for device in self.tracked_devices():
            if device_key and device["device_key"] != device_key:
                continue
            row = {
                "device_ref": device["device_ref"],
                "person_label": device["person_label"],
                "device_label": device["device_label"],
                "bermuda_area": device["bermuda_area"],
            }
            row.update(self.shadow_for(device["device_key"]))
            devices.append(row)
        if device_key and not devices:
            raise ValueError("tracked device not found")
        return {"devices": devices, "shadow": True, "experimental": True}

    def export_observations(
        self, device_key: str | None = None, fmt: str = "json"
    ) -> dict:
        ref = device_ref(device_key) if device_key else None
        if fmt == "jsonl":
            text = self.observation_log.export_jsonl(ref)
        else:
            text = self.observation_log.export_json(ref)
        return {
            "format": fmt,
            "observations": text,
            "summary": self.observation_log.summary(ref),
            "redacted": True,
        }


    # -- ground-truth labels (Pete Dec 16 2026) ----------------------

    def ground_truth_payload(self) -> dict:
        labels = self.ground_truth.get("labels", [])
        return {
            "labels": labels[-100:],
            "label_count": len(labels),
            "intervals": _gt_dwell_intervals(
                labels, now=time.time())[-50:],
            "settings": self.ground_truth.get("settings", {}),
        }

    async def async_ground_truth_label(self, data: dict) -> dict:
        """Record one label immediately (chat/panel/service).

        Accepts {text} ("I'm in the kitchen with phone and watch")
        parsed against live HA areas, or explicit {room, devices}.
        Unknown room in text raises; caller asks Pete, never guesses.
        """
        areas = self._areas()
        room = data.get("room")
        devices = data.get("devices")
        if data.get("text"):
            parsed = _gt_parse_label_text(
                str(data["text"]),
                rooms={aid: info["name"] for aid, info in areas.items()},
            )
            room = parsed["room"] if room is None else room
            devices = devices or parsed["devices"]
        if room is not None and room not in areas:
            raise ValueError(f"unknown area id: {room}")
        label = {
            "ts": data.get("ts") or time.time(),
            "person": data.get("person") or "Peter",
            "room": room,
            "devices": devices or ["phone"],
            "source": data.get("source") or "chat",
            "note": data.get("note") or data.get("text"),
        }
        self.ground_truth = _gt_add_label(self.ground_truth, label)
        await self.gt_store.async_save(self.ground_truth)
        return self.ground_truth_payload()

    def ground_truth_report(self) -> dict:
        """Join labels to observation log; fit review-only suggestions."""
        areas = self._areas()
        config, _ = self._effective_config()
        device_refs: dict[str, str] = {}
        for device in self.tracked_devices():
            label = str(device.get("device_label") or "").lower()
            if "watch" in label:
                device_refs.setdefault("watch", device["device_ref"])
            elif "tablet" in label:
                device_refs.setdefault("tablet", device["device_ref"])
            else:
                device_refs.setdefault("phone", device["device_ref"])
        proxy_rooms: dict[str, str | None] = {}
        proxy_floors: dict[str, str | None] = {}
        for ref, pid in self._known_proxy_refs().items():
            location = proxy_location_for(config, ref) or {}
            room_ids = location.get("room_ids") or []
            proxy_rooms[ref] = room_ids[0] if room_ids else None
            proxy_floors[ref] = self._proxy_floor_id(config, pid, areas)
        comparison = _gt_compare_labels(
            self.ground_truth.get("labels", []),
            self.collector.rows() or self.observation_log.records(),
            device_refs=device_refs,
            proxy_rooms=proxy_rooms,
            room_floors={aid: info.get("floor_id")
                         for aid, info in areas.items()},
            proxy_floors=proxy_floors,
            settings=self.ground_truth.get("settings"),
            now=time.time(),
        )
        current = {
            ref: {
                "rssi_offset_db": effective_proxy_offset_db(config, ref),
                "vertical_attenuation_db":
                    effective_proxy_vertical_attenuation_db(config, ref),
            }
            for ref in self._known_proxy_refs()
        }
        suggestions = _gt_fit_profiles(
            comparison,
            current_offsets=current,
            settings=self.ground_truth.get("settings"),
        )
        names = {proxy_ref(pid): name
                 for pid, name in self._proxy_names.items()}
        for suggestion in suggestions:
            suggestion["proxy_name"] = names.get(suggestion["proxy_id"])
        return {
            "matched_samples": comparison["matched_samples"],
            "classifier_accuracy": comparison["classifier_accuracy"],
            "bermuda_accuracy": comparison["bermuda_accuracy"],
            "per_room": comparison["per_room"],
            "per_proxy": comparison["per_proxy"],
            "suggestions": suggestions,
            "review_only": True,
        }

    async def async_ground_truth_apply(
        self, suggestions: list, *, approved: bool = False
    ) -> dict:
        """Apply reviewed suggestions through the locating save path."""
        config, _ = self._effective_config()
        updated = _gt_apply_suggestions(
            config, suggestions, approved=approved)
        return await self.async_save_locating_config(updated)

    def collector_payload(self) -> dict:
        return {"collector": self.collector.stats(),
                "rssi_estimated": True}

    def export_collector(self, fmt: str = "jsonl") -> dict:
        if fmt == "json":
            text = __import__("json").dumps(
                self.collector.rows(), sort_keys=True)
        else:
            text = self.collector.export_jsonl()
        return {"format": fmt, "snapshots": text,
                "stats": self.collector.stats(), "redacted": True}

    def proxy_health_payload(self) -> dict:
        """Proxy connection and advertisement health, all BLE devices.

        Separate signals, plainly labeled:
        - connected: scanner currently registered with HA Bluetooth
        - last BLE advertisement: any device, stationary included
        - last tracked device: consented person-device only
        A proxy hearing Airthings/Mopeka but no tracked device is
        connected and scanning, never "stale".
        """
        now_mono = time.monotonic()
        config, _ = self._effective_config()
        scanner_snapshot = self._scanner_snapshot()
        window_s = 300
        groups: dict[str, list[str]] = {}
        for proxy_id, name in self._proxy_names.items():
            groups.setdefault(" ".join(str(name).split()).casefold(), []).append(proxy_id)
        proxies = []
        for proxy_ids in groups.values():
            name = self._proxy_names[proxy_ids[0]]
            # Counts/location from freshest tracked alias; connection
            # and BLE sightings aggregate across alias scanner ids.
            canonical = max(
                proxy_ids,
                key=lambda pid: self._proxy_heartbeat.get(pid, 0.0),
            )
            # Debounce counts come from one alias only (summing
            # aliases could double-count one reading), but pick the
            # alias that actually has debouncers: the freshest
            # heartbeat alias may have none. Tracked-heard counts
            # each device once if any alias currently hears it.
            debouncers_by_pid = {
                pid: [
                    debouncer
                    for bank in self._banks.values()
                    if (debouncer := bank.get(pid)) is not None
                ]
                for pid in proxy_ids
            }
            counts_pid = max(
                proxy_ids,
                key=lambda pid: (
                    bool(debouncers_by_pid[pid]),
                    max(
                        (
                            d.last_accepted_ts or 0.0
                            for d in debouncers_by_pid[pid]
                        ),
                        default=0.0,
                    ),
                    self._proxy_heartbeat.get(pid, 0.0),
                ),
            )
            count_debouncers = debouncers_by_pid[counts_pid]
            # No debouncer = no tracked readings ever reached the
            # debouncer for this proxy; that is unknown, not 0/0/0.
            accepted = (
                sum(d.accepted for d in count_debouncers)
                if count_debouncers else None
            )
            rejected = (
                sum(d.rejected for d in count_debouncers)
                if count_debouncers else None
            )
            censored = (
                sum(d.censored_far for d in count_debouncers)
                if count_debouncers else None
            )
            tracked_heard = sum(
                1
                for bank in self._banks.values()
                if any(
                    (debouncer := bank.get(pid)) is not None
                    and debouncer.value(now_mono) is not None
                    for pid in proxy_ids
                )
            )
            tracked_stamp = max(
                (self._proxy_heartbeat.get(pid, 0.0) for pid in proxy_ids),
                default=0.0,
            ) or None
            matching_scanners = [
                row for row in (scanner_snapshot or [])
                if any(
                    self._scanner_source_matches(row["source"], pid)
                    for pid in proxy_ids
                )
            ]
            ble_stamp = max(
                [self._ble_last_advertisement.get(pid.lower(), 0.0)
                 for pid in proxy_ids]
                + [row["last_stamp"] or 0.0 for row in matching_scanners]
                + [
                    stamp
                    for source, stamp in self._ble_last_advertisement.items()
                    if any(
                        self._scanner_source_matches(source, pid)
                        for pid in proxy_ids
                    )
                ],
                default=0.0,
            ) or None
            ble_devices: set[str] = set()
            for source, devices in self._ble_devices.items():
                if not any(
                    self._scanner_source_matches(source, pid)
                    for pid in proxy_ids
                ):
                    continue
                for address, seen in devices.items():
                    if now_mono - seen <= window_s:
                        ble_devices.add(address)
            for row in matching_scanners:
                for address, seen in row["devices"].items():
                    if now_mono - seen <= window_s:
                        ble_devices.add(
                            hashlib.sha256(address.encode()).hexdigest()[:16]
                        )
            if scanner_snapshot is None:
                connected = None
            else:
                connected = bool(matching_scanners)
            ble_age = (
                round(now_mono - ble_stamp, 1) if ble_stamp else None
            )
            tracked_age = (
                round(now_mono - tracked_stamp, 1) if tracked_stamp else None
            )
            # Compatibility "online" never upgrades unknown
            # connection to a confident verdict: recent BLE only
            # proves scanning when connection state is unavailable,
            # and no recent BLE with unknown connection stays
            # unknown (None), not offline.
            if connected is not None:
                online = connected
                online_basis = "scanner_connection"
            elif ble_age is not None and ble_age <= window_s:
                online = True
                online_basis = "recent_ble_advertisement"
            else:
                online = None
                online_basis = "unknown"
            # Devices-heard is only a real count when an observation
            # channel exists for this proxy: a matching registered
            # scanner, a recorded advertisement, or the passive BLE
            # callback running. Otherwise unknown, not zero.
            ble_known = bool(
                matching_scanners
                or ble_stamp is not None
                or self._ble_callback_unsub is not None
            )
            ble_devices_heard = len(ble_devices) if ble_known else None
            location = next(
                (
                    loc for pid in proxy_ids
                    if (loc := proxy_location_for(config, proxy_ref(pid)))
                ),
                None,
            )
            proxies.append(
                {
                    "proxy_id": proxy_ref(canonical),
                    "proxy": name,
                    "connected": connected,
                    "online": online,
                    "online_basis": online_basis,
                    "heartbeat_state": (
                        "connected" if connected
                        else "not_connected" if connected is False
                        else "unknown"
                    ),
                    "last_ble_advertisement_age_s": ble_age,
                    "last_tracked_device_age_s": tracked_age,
                    # Compatibility alias: tracked-device age only.
                    "heartbeat_age_s": tracked_age,
                    "ble_devices_heard": ble_devices_heard,
                    "ble_devices_window_s": window_s,
                    "tracked_devices_heard": tracked_heard,
                    "heard_by_devices": tracked_heard,
                    "devices_heard": ble_devices_heard,
                    "scanner_registered": connected,
                    "accepted": accepted,
                    "rejected": rejected,
                    "censored_far": censored,
                    "location": location,
                    "sighting_state": (
                        "hearing_ble_devices" if ble_devices
                        else "no_recent_ble_advertisement" if ble_known
                        else "unknown"
                    ),
                }
            )
        deduped = sorted(proxies, key=lambda r: r["proxy"])
        def _bermuda_count(entity_id: str) -> int | None:
            state = self.hass.states.get(entity_id)
            try:
                return int(float(state.state)) if state else None
            except (TypeError, ValueError):
                return None

        return {
            "proxies": deduped,
            "bermuda": {
                "active_proxies": _bermuda_count(
                    "sensor.bermuda_global_active_proxy_count"
                ),
                "total_proxies": _bermuda_count(
                    "sensor.bermuda_global_total_proxy_count"
                ),
                "visible_devices": _bermuda_count(
                    "sensor.bermuda_global_visible_device_count"
                ),
                "total_devices": _bermuda_count(
                    "sensor.bermuda_global_total_device_count"
                ),
            },
            "enabled_entities": len(self.enabled_entities),
            "user_disabled_entities": len(self._user_disabled_entities),
            "shadow": True,
        }

    # -- wizard locating config -------------------------------------------

    def locating_payload(self) -> dict:
        config, selection_source = self._effective_config()
        areas = self._areas()
        selected = set(config["selected_area_ids"])
        calibration_by_area: dict[str, int] = {}
        for device in self.manager._private_ble_devices():
            for room_name, count in calibration_counts(
                self.calibration, device["_entry_id"]
            ).items():
                area_id = self._area_id_by_name(room_name)
                if area_id:
                    calibration_by_area[area_id] = (
                        calibration_by_area.get(area_id, 0) + count
                    )
        health = {
            row["proxy_id"]: row
            for row in self.proxy_health_payload()["proxies"]
        }
        canonical, _aliases = self._canonical_proxies()
        bermuda_offsets = self._bermuda_offsets()
        migrated_locations = self._migrated_proxy_locations()
        migrated_adjustments = self._migrated_proxy_adjustments()
        effective_config = {
            **self.locating,
            "proxy_locations": migrated_locations,
            "proxy_adjustments": migrated_adjustments,
        }
        location_by_ref = {
            loc["proxy_id"]: loc for loc in migrated_locations
        }
        return {
            "config": effective_config,
            "effective_selected_area_ids": list(config["selected_area_ids"]),
            "selection_source": selection_source,
            "areas": [
                {
                    **info,
                    "selected": area_id in selected,
                    "calibration_windows": calibration_by_area.get(area_id, 0),
                }
                for area_id, info in sorted(
                    areas.items(), key=lambda kv: kv[1]["name"].lower()
                )
            ],
            "proxies": [
                {
                    "proxy_id": ref,
                    "proxy": self._proxy_names[pid],
                    "online": health.get(ref, {}).get("online"),
                    "heartbeat_age_s": health.get(ref, {}).get(
                        "heartbeat_age_s"
                    ),
                    "location": location_by_ref.get(ref),
                    "adjustment": proxy_adjustment_for(
                        effective_config, ref
                    ),
                    "effective_offset_db": effective_proxy_offset_db(
                        effective_config, ref
                    ),
                    "effective_vertical_attenuation_db": (
                        effective_proxy_vertical_attenuation_db(
                            effective_config, ref
                        )
                    ),
                    "floor_id": self._proxy_floor_id(
                        effective_config, pid, areas
                    ),
                    "bermuda_offset_db": next(
                        (
                            bermuda_offsets[alias]
                            for alias in self._proxy_alias_pids(ref)
                            if alias in bermuda_offsets
                        ),
                        None,
                    ),
                }
                for ref, pid in sorted(
                    canonical.items(),
                    key=lambda kv: self._proxy_names[kv[1]],
                )
            ],
            "unknown_pairs": [
                {"a": a, "b": b} for a, b in unknown_pairs(config)
            ],
            "adjacency_placeholder": bool(unknown_pairs(config)),
            "has_house_map": self.house_map is not None,
            "geometry_priors": public_geometry_payload(
                self._geometry_result(config)
            ),
            "shadow": True,
        }

    def _proxy_alias_pids(self, canonical_ref: str) -> list[str]:
        """Every scanner id for one physical proxy.

        Canonical id can be the Wi-Fi MAC while Bermuda keys
        rssi_offsets by BLE scanner MAC, so offsets must be read
        and written across all aliases of the named gateway.
        """
        _canonical, aliases = self._canonical_proxies()
        pids = [
            pid
            for ref, pid in self._known_proxy_refs().items()
            if aliases.get(ref) == canonical_ref
        ]
        # ESP32 interface MACs are consecutive: Wi-Fi base, +1, and
        # BLE scanner at +2, which is Bermuda's rssi_offsets key.
        expanded = list(pids)
        for pid in pids:
            parts = pid.split(":")
            if len(parts) != 6:
                continue
            try:
                base = int("".join(parts), 16)
            except ValueError:
                continue
            for delta in (1, 2):
                value = base + delta
                mac = ":".join(
                    f"{(value >> shift) & 0xFF:02x}"
                    for shift in (40, 32, 24, 16, 8, 0)
                )
                if mac not in expanded:
                    expanded.append(mac)
        return expanded

    def _bermuda_offsets(self) -> dict[str, float]:
        """Current Bermuda per-scanner RSSI offsets by scanner MAC."""
        for entry in self.hass.config_entries.async_entries("bermuda"):
            offsets = entry.options.get("rssi_offsets") or {}
            return {
                str(mac).lower(): float(value)
                for mac, value in offsets.items()
                if isinstance(value, (int, float))
            }
        return {}

    def _apply_bermuda_offsets(self, config: dict) -> None:
        """Write effective profile/override offsets to Bermuda.

        Only proxies with a horizontal profile/override are managed;
        a vertical-only row must not overwrite an unmanaged Bermuda
        offset with 0. Every other scanner's offset (attic included)
        is left exactly as-is. Bermuda reloads itself on options
        update.
        """
        canonical, _aliases = self._canonical_proxies()
        managed: dict[str, float] = {}
        for row in config.get("proxy_adjustments", []):
            if row["proxy_id"] not in canonical:
                continue
            if (
                not row.get("profile_id")
                and row.get("rssi_offset_override_db") is None
            ):
                continue
            offset = effective_proxy_offset_db(config, row["proxy_id"])
            for pid in self._proxy_alias_pids(row["proxy_id"]):
                managed[pid] = offset
        if not managed:
            return
        for entry in self.hass.config_entries.async_entries("bermuda"):
            options = dict(entry.options)
            offsets = dict(options.get("rssi_offsets") or {})
            changed = False
            for mac, offset in managed.items():
                if offsets.get(mac) != offset:
                    offsets[mac] = offset
                    changed = True
            if changed:
                options["rssi_offsets"] = offsets
                self.hass.config_entries.async_update_entry(
                    entry, options=options
                )
                _LOGGER.info(
                    "Applied proxy RSSI offsets to Bermuda: %s",
                    {mac: managed[mac] for mac in managed},
                )
            return

    async def async_save_locating_config(self, data: dict) -> dict:
        config = validate_locating_config(
            data,
            known_area_ids=set(self._areas()),
            known_proxy_ids=self._known_proxy_refs_with_saved(),
        )
        config["proxy_locations"] = self._migrated_proxy_locations(
            config["proxy_locations"]
        )
        config["proxy_adjustments"] = self._migrated_proxy_adjustments(
            config["proxy_adjustments"]
        )
        config["updated_at"] = _now_iso()
        self.locating = config
        await self._async_save_locating()
        self._apply_bermuda_offsets(config)
        if self.house_map is not None:
            try:
                merged = merge_config_into_map(
                    self.house_map,
                    config,
                    areas=self._areas(),
                    proxies={
                        ref: {"name": self._proxy_names[pid]}
                        for ref, pid in self._canonical_proxies()[0].items()
                    },
                )
                self.house_map = merged
                await self.map_store.async_save(merged)
            except ValueError:
                _LOGGER.warning(
                    "Wizard config could not merge into stored house map"
                )
        self._hmm_signatures.clear()
        self._refit_all()
        return self.locating_payload()

    async def async_set_adjacency(
        self, a: str, b: str, *, adjacent: bool, edge_type: str = "unknown"
    ) -> dict:
        areas = self._areas()
        for endpoint in (a, b):
            if endpoint not in areas:
                raise ValueError(f"unknown area id: {endpoint}")
        config, _ = self._effective_config()
        updated = set_adjacency_edge(
            config, a, b, adjacent=adjacent, edge_type=edge_type
        )
        return await self.async_save_locating_config(updated)

    def get_adjacency(self) -> dict:
        config, selection_source = self._effective_config()
        return {
            "selected_area_ids": list(config["selected_area_ids"]),
            "selection_source": selection_source,
            "edges": [
                {
                    "a": edge["a"],
                    "b": edge["b"],
                    "type": edge["type"],
                    "confirmed": edge["confirmed"],
                    "adjacent": True if edge["confirmed"] else None,
                }
                for edge in config["adjacency"]
            ],
            "unknown_pairs": [
                {"a": a, "b": b} for a, b in unknown_pairs(config)
            ],
            "adjacency_placeholder": bool(unknown_pairs(config)),
        }

    # -- house map import/export -------------------------------------------

    def export_map(self) -> dict:
        if self.house_map is not None:
            document = self.house_map
            source = "stored"
        else:
            config, _ = self._effective_config()
            document = config_to_house_map(
                config,
                areas=self._areas(),
                proxies={
                    ref: {"name": self._proxy_names[pid]}
                    for ref, pid in self._known_proxy_refs().items()
                },
                updated_at=_now_iso(),
            )
            source = "wizard"
        return {
            "map": document,
            "map_json": json.dumps(document, indent=2, sort_keys=True),
            "source": source,
        }

    async def async_import_map(self, text: str, *, dry_run: bool = True) -> dict:
        if not isinstance(text, str) or len(text) > 5_000_000:
            raise ValueError("map import must be JSON text under 5 MB")
        try:
            parsed = parse_house_map(text)
        except HouseMapError as err:
            raise ValueError(
                "invalid house map: " + "; ".join(err.errors[:8])
            ) from None
        config, report = house_map_to_config(
            parsed,
            areas=self._areas(),
            proxies={
                ref: {"name": self._proxy_names[pid]}
                for ref, pid in self._known_proxy_refs().items()
            },
        )
        current = self.house_map
        if current is None:
            try:
                current = self.export_map()["map"]
            except ValueError:
                current = None
        # Preserve operator geometry settings across a map import;
        # the map carries geometry, not local prior assumptions.
        config["geometry_priors"] = self.locating.get("geometry_priors")
        # Adjustment profiles are local calibration, not map data.
        config["proxy_adjustment_profiles"] = self.locating.get(
            "proxy_adjustment_profiles", []
        )
        config["proxy_adjustments"] = self.locating.get(
            "proxy_adjustments", []
        )
        config = validate_locating_config(config)
        diff = diff_house_maps(current, parsed)
        geometry = self._geometry_result(
            config, parsed.to_dict(), use_stored_map=False
        )
        result = {
            "dry_run": dry_run,
            "applied": False,
            "diff": diff,
            "report": report,
            "config": config,
            "geometry_priors": public_geometry_payload(geometry),
            "warnings": list(parsed.warnings) + list(geometry.get("warnings") or []),
        }
        if dry_run:
            return result
        if not config["selected_area_ids"]:
            raise ValueError(
                "map rooms match no HA areas; set ha_area_id in the map"
            )
        self.house_map = parsed.to_dict()
        await self.map_store.async_save(self.house_map)
        config["updated_at"] = _now_iso()
        self.locating = validate_locating_config(
            config,
            known_area_ids=set(self._areas()),
            known_proxy_ids=self._known_proxy_refs_with_saved(),
        )
        self.locating["updated_at"] = config["updated_at"]
        await self._async_save_locating()
        self._hmm_signatures.clear()
        self._refit_all()
        result["geometry_priors"] = public_geometry_payload(
            self._geometry_result(self.locating)
        )
        result["applied"] = True
        result["config"] = self.locating
        return result

    # -- calibration capture ------------------------------------------------

    async def async_start_capture(
        self, device_index: int, room: str, spot: str, duration: int
    ) -> None:
        devices = self.manager._private_ble_devices()
        if device_index >= len(devices):
            raise ValueError("device_index out of range")
        await self.async_start_capture_for(
            devices[device_index]["_entry_id"], room, spot, duration,
            device_index=device_index,
        )

    async def async_start_capture_for(
        self,
        device_key: str,
        room: str,
        spot: str,
        duration: int,
        device_index: int | None = None,
        metadata: dict | None = None,
        device_keys: list[str] | None = None,
        device_indexes: list[int] | None = None,
    ) -> None:
        if self._capture is not None:
            raise ValueError("a calibration capture is already running")
        if metadata is None and self._active_guided_run() is not None:
            raise ValueError(
                "a guided wizard run is active; pause or abandon it before manual calibration"
            )
        keys = list(dict.fromkeys(device_keys or [device_key]))
        known = {d["device_key"] for d in self.tracked_devices()}
        if not keys or any(key not in known for key in keys):
            raise ValueError("tracked device not found")
        # Room may arrive as an area_id (service) or a name (panel);
        # sessions store the area name, the classifier's room key.
        areas = self._areas()
        room_label = (areas.get(room) or {}).get("name") or room
        now_mono = time.monotonic()
        self._capture = {
            "device_key": keys[0],
            "device_keys": keys,
            "device_index": device_index,
            "device_indexes": device_indexes or ([device_index] if device_index is not None else []),
            "room": room_label,
            "spot": spot,
            "duration": duration,
            "started_mono": now_mono,
            "started_at": _now_iso(),
            "next_sample_mono": now_mono,
            "windows": [],
            "windows_by_device": {key: [] for key in keys},
            "metadata": dict(metadata or {}),
        }
        self.last_capture_error = None
        await self._async_capture_tick(now_mono)

    def cancel_capture(self) -> None:
        self._capture = None

    async def async_stop_capture(self, *, finish: bool = False) -> bool:
        """Stop capture: discard partial, or finish-save if asked.

        Finishing early requires at least 3 windows; it is never
        implicit, so a stray stop cannot save a half dwell as truth.
        """
        capture = self._capture
        if capture is None:
            return False
        self._capture = None
        if not finish:
            return False
        window_counts = [
            len(rows) for rows in (capture.get("windows_by_device") or {}).values()
        ] or [len(capture["windows"])]
        if min(window_counts) < 3:
            raise ValueError(
                "capture has fewer than 3 windows; not saved"
            )
        await self._async_save_capture(capture)
        return True

    async def _async_save_capture(self, capture: dict) -> dict | None:
        # All-absent windows are kept: they are detection-rate
        # denominator data, not failed samples. One simultaneous
        # capture saves one session per selected device.
        by_device = capture.get("windows_by_device") or {
            capture["device_key"]: capture["windows"]
        }
        if not by_device or any(not windows for windows in by_device.values()):
            self.last_capture_error = "Capture recorded no windows."
            return None
        sessions = []
        for device_key, windows in by_device.items():
            session = new_session(
                device_key,
                capture["room"],
                capture["spot"],
                windows,
                capture["started_at"],
                metadata=capture.get("metadata") or None,
            )
            sessions.append(session)
            self.calibration["sessions"].append(session)
        self.calibration = validate_store(self.calibration)
        await self._async_save_calibration()
        for device_key in by_device:
            self._refit(device_key)
        heard_by_device = {
            key: sum(1 for w in windows if w["distances"])
            for key, windows in by_device.items()
        }
        windows = next(iter(by_device.values()))
        heard = heard_by_device[capture["device_key"]]
        _LOGGER.info(
            "Calibration sessions saved: %s / %s, %d device(s), %d windows",
            capture["room"], capture["spot"], len(sessions), len(windows),
        )
        self._last_completed_capture = {
            "session_id": sessions[0]["id"],
            "session_ids": [session["id"] for session in sessions],
            "device_key": capture["device_key"],
            "device_keys": list(by_device),
            "room": capture["room"],
            "spot": capture["spot"],
            "windows": len(windows),
            "heard_windows": heard,
            "heard_windows_by_device": heard_by_device,
            "proxies_heard": len({
                proxy
                for rows in by_device.values()
                for window in rows
                for proxy in window["distances"]
            }),
            "metadata": dict(capture.get("metadata") or {}),
            "finished_at": _now_iso(),
        }
        return sessions[0]

    async def _async_capture_tick(self, now_mono: float) -> None:
        capture = self._capture
        if capture is None:
            return
        if now_mono >= capture["next_sample_mono"]:
            ts = time.time()
            for device_key in capture.get("device_keys") or [capture["device_key"]]:
                bank = self._banks.setdefault(device_key, DebounceBank())
                # Store raw Bermuda scale; refit re-applies the
                # current client transform to fingerprints.
                transform = self._client_transforms.get(device_key)
                window = {
                    "ts": ts,
                    "distances": {
                        proxy: round(client_raw_distance_ft(
                            feet, transform=transform), 2)
                        for proxy, feet in self._canonicalize_distances(
                            bank.snapshot(now_mono),
                            self._canonical_pid_map(),
                        ).items()
                    },
                }
                capture.setdefault("windows_by_device", {}).setdefault(
                    device_key, []
                ).append(window)
                if device_key == capture["device_key"]:
                    capture["windows"].append(window)
            capture["next_sample_mono"] = now_mono + CALIBRATION_SAMPLE_SECONDS
        if now_mono - capture["started_mono"] >= capture["duration"]:
            self._capture = None
            await self._async_save_capture(capture)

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
        areas = self._areas()
        capture = self._capture
        active = None
        if capture is not None:
            elapsed = time.monotonic() - capture["started_mono"]
            active = {
                "device_index": capture["device_index"],
                "device_indexes": list(capture.get("device_indexes") or []),
                "device_count": len(
                    capture.get("device_keys") or [capture["device_key"]]
                ),
                "room": capture["room"],
                "spot": capture["spot"],
                "duration_seconds": capture["duration"],
                "seconds_remaining": max(
                    0, round(capture["duration"] - elapsed)
                ),
                "windows_collected": len(capture["windows"]),
            }
        return {
            "rooms": sorted(info["name"] for info in areas.values()),
            "areas": [
                {
                    "area_id": area_id,
                    "name": info["name"],
                    "floor_id": info["floor_id"],
                    "floor_name": info["floor_name"],
                }
                for area_id, info in sorted(
                    areas.items(), key=lambda kv: kv[1]["name"].lower()
                )
            ],
            "devices": [
                {
                    "index": index,
                    "person_label": device.get("person_label", ""),
                    "device_label": device.get("device_label", ""),
                    "bermuda_area": device.get("area"),
                    "calibration_counts": calibration_counts(
                        self.calibration, device["_entry_id"]
                    ),
                    "calibration_spot_counts": calibration_spot_counts(
                        self.calibration, device["_entry_id"]
                    ),
                    "calibration_status": self._shadow.get(
                        device["_entry_id"], {}
                    ).get("calibration_status"),
                }
                for index, device in enumerate(devices)
            ],
            "sessions": session_summaries(self.calibration, device_keys),
            "self_calibration": self.self_calibration_payload(),
            "active_capture": active,
            "last_capture_error": self.last_capture_error,
            "shadow_mode": True,
        }

    # -- guided calibration / transition wizard ---------------------------

    async def _async_save_guided(self) -> None:
        self.guided = validate_guided_store(self.guided)
        await self.guided_store.async_save(self.guided)

    def _active_guided_run(self) -> dict | None:
        for run in reversed(self.guided.get("runs", [])):
            if run.get("status") in ("active", "paused"):
                return run
        return None

    def _guided_event(self, run: dict, kind: str, detail: str = "") -> None:
        item = self._guided_current_item(run)
        run["events"].append({
            "ts": time.time(),
            "kind": kind,
            "item_id": item.get("id") if item else None,
            "detail": detail,
        })
        run["updated_at"] = _now_iso()

    def _guided_current_item(self, run: dict) -> dict | None:
        items = run.get("items") or []
        index = run.get("current_index", 0)
        return items[index] if 0 <= index < len(items) else None

    def _sanitize_guided_run(self, run: dict) -> dict:
        devices = self.manager._private_ble_devices()
        keys = [d["_entry_id"] for d in devices]
        clean = {
            key: value for key, value in run.items()
            if key not in ("device_key", "devices")
        }
        clean = json.loads(json.dumps(clean))
        clean["device_index"] = (
            keys.index(run["device_key"]) if run["device_key"] in keys else None
        )
        run_devices = run.get("devices") or [{
            "device_key": run["device_key"],
            "person_label": run.get("person_label", ""),
            "device_label": run.get("device_label", ""),
        }]
        clean["devices"] = [{
            "index": keys.index(row["device_key"]) if row["device_key"] in keys else None,
            "person_label": row.get("person_label", ""),
            "device_label": row.get("device_label", ""),
        } for row in run_devices]
        clean["device_indexes"] = [
            row["index"] for row in clean["devices"] if row["index"] is not None
        ]
        deadline = run.get("phase_deadline_epoch")
        clean["seconds_remaining"] = (
            max(0, round(deadline - time.time())) if deadline else None
        )
        items = clean.get("items") or []
        clean["progress"] = {
            "total": len(items),
            "done": sum(1 for item in items if item.get("status") == "done"),
            "skipped": sum(1 for item in items if item.get("status") == "skipped"),
            "current": run.get("current_index", 0) + 1 if items else 0,
        }
        clean["current_item"] = self._guided_current_item(clean)
        if run.get("type") == "transition":
            config, _ = self._effective_config()
            clean["score"] = score_transition_run(
                clean,
                confirmed_edges(config),
                self.guided.get("thresholds"),
            )
        return clean

    def guided_payload(self) -> dict:
        config, selection_source = self._effective_config()
        areas = self._areas()
        area_names = {area_id: info["name"] for area_id, info in areas.items()}
        selected = [
            area_id for area_id in config["selected_area_ids"] if area_id in areas
        ]
        edges = confirmed_edges(config)
        devices = []
        readiness = []
        for index, device in enumerate(self.manager._private_ble_devices()):
            shadow = self._shadow.get(device["_entry_id"], {})
            devices.append({
                "index": index,
                "person_label": device.get("person_label", ""),
                "device_label": device.get("device_label", ""),
                "bermuda_area": device.get("area"),
                "last_seen": shadow.get("last_seen"),
                "data_age_seconds": shadow.get("data_age_seconds"),
                "proxies_heard": shadow.get("proxies_heard", 0),
                "calibration_counts": calibration_counts(
                    self.calibration, device["_entry_id"]
                ),
            })
            readiness.append({
                "device_index": index,
                **readiness_summary(
                    sessions=[
                        s for s in self.calibration.get("sessions", [])
                        if s.get("device_key") == device["_entry_id"]
                    ],
                    runs=[
                        r for r in self.guided.get("runs", [])
                        if device["_entry_id"] in (
                            [row.get("device_key") for row in r.get("devices") or []]
                            or [r.get("device_key")]
                        )
                    ],
                    selected_area_ids=selected,
                    area_names=area_names,
                    confirmed_edges=edges,
                    thresholds=self.guided.get("thresholds"),
                ),
            })
        proxy_health = self.proxy_health_payload()["proxies"]
        active = self._active_guided_run()
        recent = [
            self._sanitize_guided_run(run)
            for run in reversed(self.guided.get("runs", [])[-10:])
        ]
        return {
            "devices": devices,
            "areas": [
                {**areas[area_id], "selected": True}
                for area_id in selected
            ],
            "all_areas": [
                {**info, "selected": area_id in selected}
                for area_id, info in sorted(
                    areas.items(), key=lambda kv: kv[1]["name"].lower()
                )
            ],
            "selected_area_ids": selected,
            "selection_source": selection_source,
            "confirmed_edges": [
                {
                    "a": a, "b": b,
                    "a_room": area_names.get(a, a),
                    "b_room": area_names.get(b, b),
                }
                for a, b in edges
            ],
            "unknown_pairs": [
                {
                    "a": a, "b": b,
                    "a_room": area_names.get(a, a),
                    "b_room": area_names.get(b, b),
                }
                for a, b in unknown_pairs(config)
            ],
            "proxy_health": proxy_health,
            "prechecks": {
                "selected_areas": len(selected),
                "confirmed_edges": len(edges),
                "unknown_pairs": len(unknown_pairs(config)),
                "proxies_online": sum(1 for row in proxy_health if row.get("online")),
                "proxies_total": len(proxy_health),
                "manual_capture_running": self._capture is not None,
                "device_heard": [
                    bool(device["proxies_heard"]) for device in devices
                ],
            },
            "active_run": self._sanitize_guided_run(active) if active else None,
            "recent_runs": recent,
            "readiness_by_device": readiness,
            "thresholds": self.guided.get("thresholds"),
            "self_calibration": self.self_calibration_payload(),
            "shadow_mode": True,
            "bermuda_authoritative": True,
        }

    async def async_start_guided(self, data: dict) -> dict:
        if self._capture is not None:
            raise ValueError("a calibration capture is already running")
        if self._active_guided_run() is not None:
            raise ValueError("a guided wizard run is already active or paused")
        devices = self.manager._private_ble_devices()
        indexes_in = data.get("device_indexes")
        if indexes_in is None:
            indexes_in = [data.get("device_index", 0)]
        if not isinstance(indexes_in, list) or not indexes_in:
            raise ValueError("choose at least one device")
        indexes = []
        for index in indexes_in:
            if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(devices):
                raise ValueError("device_index out of range")
            if index not in indexes:
                indexes.append(index)
        if data.get("run_type") == "transition" and len(indexes) > 1:
            raise ValueError("transition calibration uses one device")
        selected_devices = [{
            "device_key": devices[index]["_entry_id"],
            "person_label": devices[index].get("person_label", ""),
            "device_label": devices[index].get("device_label", ""),
        } for index in indexes]
        device = selected_devices[0]
        config, _ = self._effective_config()
        areas = self._areas()
        selected = [
            area_id for area_id in config["selected_area_ids"] if area_id in areas
        ]
        area_names = {area_id: info["name"] for area_id, info in areas.items()}
        run_type = data.get("run_type")
        if run_type == "calibration":
            run_config = validate_calibration_request(data, selected)
            run = new_calibration_run(selected_devices, run_config, area_names)
        elif run_type == "transition":
            run_config = validate_transition_request(data, selected)
            run = new_transition_run(
                device, run_config, confirmed_edges(config), area_names
            )
            if run["phase"] == "start_dwell":
                run["phase_deadline_epoch"] = (
                    time.time() + run_config["dwell_seconds"]
                )
        else:
            raise ValueError("run_type must be calibration or transition")
        warnings = []
        for row in selected_devices:
            shadow = self._shadow.get(row["device_key"], {})
            if not shadow.get("proxies_heard"):
                label = " / ".join(filter(None, [row["person_label"], row["device_label"]])) or "Device"
                warnings.append(f"{label} is not currently heard by any proxy.")
        health = self.proxy_health_payload()["proxies"]
        offline = [row["proxy"] for row in health if not row.get("online")]
        if offline:
            warnings.append(
                f"{len(offline)} proxy record(s) offline or stale: "
                + ", ".join(sorted(set(offline))[:6])
            )
        if unknown_pairs(config):
            warnings.append(
                f"{len(unknown_pairs(config))} selected room pair(s) have "
                "unknown connections; only confirmed edges are used."
            )
        run["config"]["warnings"] = warnings
        self._guided_event(run, "run_started", run_type)
        self.guided["runs"].append(run)
        self.guided["runs"] = self.guided["runs"][-100:]
        await self._async_save_guided()
        return self.guided_payload()

    def _guided_advance(self, run: dict) -> None:
        items = run["items"]
        next_index = None
        for index in range(run["current_index"] + 1, len(items)):
            if items[index]["status"] in ("pending", "error"):
                next_index = index
                break
        run["phase_deadline_epoch"] = None
        run["phase_remaining_seconds"] = None
        run["error"] = None
        if next_index is None:
            run["status"] = "completed"
            run["phase"] = "complete"
            if run["type"] == "transition":
                config, _ = self._effective_config()
                run["score"] = score_transition_run(
                    run, confirmed_edges(config), self.guided.get("thresholds")
                )
            self._guided_event(run, "run_completed")
            return
        run["current_index"] = next_index
        item = items[next_index]
        item["status"] = "current"
        item["error"] = None
        if run["type"] == "calibration":
            run["phase"] = "move"
        elif item["kind"] == "relocate":
            run["phase"] = "relocate"
        else:
            run["phase"] = "start_dwell"
            run["phase_deadline_epoch"] = (
                time.time() + run["config"]["dwell_seconds"]
            )
        self._guided_event(run, "item_started")

    async def async_guided_action(self, data: dict) -> dict:
        action = data.get("action")
        run = self._active_guided_run()
        if run is None:
            raise ValueError("no guided wizard run is active or paused")
        if data.get("run_id") and data["run_id"] != run["id"]:
            raise ValueError("guided run id does not match the active run")
        item = self._guided_current_item(run)
        if item is None:
            raise ValueError("guided run has no current item")
        now = time.time()

        if action == "pause":
            if run["status"] != "active":
                raise ValueError("guided run is not active")
            if self._capture is not None:
                metadata = self._capture.get("metadata") or {}
                if metadata.get("guided_run_id") == run["id"]:
                    self.cancel_capture()
            if run.get("phase_deadline_epoch"):
                run["phase_remaining_seconds"] = max(
                    0.0, run["phase_deadline_epoch"] - now
                )
            run["paused_from"] = run["phase"]
            run["phase"] = "paused"
            run["status"] = "paused"
            run["phase_deadline_epoch"] = None
            self._guided_event(run, "paused")
        elif action == "resume":
            if run["status"] != "paused":
                raise ValueError("guided run is not paused")
            if self._capture is not None:
                raise ValueError("a calibration capture is already running")
            phase = run.get("paused_from") or (
                "move" if run["type"] == "calibration" else "start_dwell"
            )
            # Timed capture cannot resume mid-dwell honestly.
            if phase == "capture":
                phase = "move"
            run["phase"] = phase
            run["status"] = "active"
            run["error"] = None
            remaining = run.get("phase_remaining_seconds")
            if phase in ("settle", "start_dwell", "target_dwell"):
                if remaining is None:
                    remaining = (
                        run["config"].get("settle_seconds", 10)
                        if phase == "settle"
                        else run["config"].get("dwell_seconds", 30)
                    )
                run["phase_deadline_epoch"] = now + float(remaining)
            run["phase_remaining_seconds"] = None
            run["paused_from"] = None
            self._guided_event(run, "resumed")
        elif action == "abandon":
            if self._capture is not None:
                metadata = self._capture.get("metadata") or {}
                if metadata.get("guided_run_id") == run["id"]:
                    self.cancel_capture()
            run["status"] = "abandoned"
            run["phase"] = "abandoned"
            run["phase_deadline_epoch"] = None
            self._guided_event(run, "run_abandoned")
        elif run["status"] != "active":
            raise ValueError("guided run is paused; resume it first")
        elif action == "arrived" and run["type"] == "calibration":
            if run["phase"] != "move":
                raise ValueError("calibration wizard is not waiting for arrival")
            run["phase"] = "settle"
            run["phase_deadline_epoch"] = now + run["config"]["settle_seconds"]
            self._guided_event(run, "arrived_at_spot")
        elif action == "threshold" and run["type"] == "transition":
            if run["phase"] != "walk" or item.get("threshold_at") is not None:
                raise ValueError("transition wizard is not waiting for a threshold crossing")
            item["threshold_at"] = now
            self._guided_event(run, "threshold_crossed")
        elif action == "arrived" and run["type"] == "transition":
            if run["phase"] == "relocate":
                item["status"] = "done"
                item["finished_at"] = _now_iso()
                self._guided_event(run, "relocate_arrived")
                self._guided_advance(run)
            elif run["phase"] == "walk":
                item["arrival_at"] = now
                run["phase"] = "target_dwell"
                run["phase_deadline_epoch"] = now + run["config"]["dwell_seconds"]
                self._guided_event(run, "arrived_target")
            else:
                raise ValueError("transition wizard is not waiting for arrival")
        elif action == "continue":
            if run["phase"] != "result":
                raise ValueError("guided wizard has no result to continue from")
            self._guided_advance(run)
        elif action == "skip" and run["phase"] == "result":
            # The current item is already recorded; skipping from the
            # result screen means move on without rewriting it.
            self._guided_advance(run)
        elif action == "skip":
            if self._capture is not None:
                metadata = self._capture.get("metadata") or {}
                if metadata.get("guided_run_id") == run["id"]:
                    self.cancel_capture()
            item["status"] = "skipped"
            item["finished_at"] = _now_iso()
            run["last_result"] = {
                "ok": True, "skipped": True,
                "room": item.get("room"), "spot": item.get("spot"),
                "windows": 0,
            }
            self._guided_event(run, "item_skipped")
            self._guided_advance(run)
        elif action == "redo":
            if self._capture is not None:
                metadata = self._capture.get("metadata") or {}
                if metadata.get("guided_run_id") == run["id"]:
                    self.cancel_capture()
            for session_id in item.get("session_ids") or (
                [item["session_id"]] if item.get("session_id") else []
            ):
                try:
                    await self.async_delete_session(session_id)
                except ValueError:
                    pass
            run["samples"] = [
                sample for sample in run["samples"]
                if sample.get("item_id") != item["id"]
            ]
            item.update({
                "status": "current",
                "session_id": None,
                "session_ids": [],
                "devices_result": [],
                "windows": 0,
                "heard_windows": 0,
                "proxies_heard": 0,
                "threshold_at": None,
                "arrival_at": None,
                "latency_seconds": None,
                "arrival_latency_seconds": None,
                "error": None,
            })
            run["phase_deadline_epoch"] = None
            run["last_result"] = None
            run["error"] = None
            if run["type"] == "calibration":
                run["phase"] = "move"
            elif item["kind"] == "relocate":
                run["phase"] = "relocate"
            else:
                run["phase"] = "start_dwell"
                run["phase_deadline_epoch"] = now + run["config"]["dwell_seconds"]
            self._guided_event(run, "item_redo")
        else:
            raise ValueError(f"guided action not valid now: {action}")
        run["updated_at"] = _now_iso()
        await self._async_save_guided()
        return self.guided_payload()

    async def async_save_guided_thresholds(self, data: dict) -> dict:
        self.guided["thresholds"] = validate_thresholds(data)
        await self._async_save_guided()
        return self.guided_payload()

    def export_guided(self, run_id: str | None = None) -> dict:
        runs = self.guided.get("runs", [])
        run = None
        if run_id:
            run = next((r for r in runs if r["id"] == run_id), None)
        elif runs:
            run = runs[-1]
        if run is None:
            raise ValueError("no guided wizard run to export")
        clean = self._sanitize_guided_run(run)
        payload = {
            "schema": 1,
            "exported_at": _now_iso(),
            "run": clean,
            "thresholds": self.guided.get("thresholds"),
            "shadow_mode": True,
            "bermuda_authoritative": True,
        }
        return {
            "guided_json": json.dumps(payload, indent=2, sort_keys=True),
            "run_id": run["id"],
        }

    async def _async_guided_tick(self, now_mono: float, now_epoch: float) -> None:
        run = self._active_guided_run()
        if run is None or run.get("status") != "active":
            return
        item = self._guided_current_item(run)
        if item is None:
            return
        changed = False
        if run["type"] == "transition" and run["phase"] in (
            "start_dwell", "walk", "target_dwell"
        ):
            shadow = self._shadow.get(run["device_key"], {})
            truth = None
            if run["phase"] == "start_dwell":
                truth = item.get("from_area_id")
            elif run["phase"] == "target_dwell":
                truth = item.get("to_area_id")
            run["samples"].append({
                "ts": now_epoch,
                "phase": run["phase"],
                "item_id": item["id"],
                "truth_area_id": truth,
                "confirmed_area_id": shadow.get("confirmed_area_id"),
                "belief": dict(shadow.get("belief") or {}),
                "credible_area_ids": list(shadow.get("credible_set") or []),
                "status": shadow.get("status") or "unknown",
                "proxies_heard": shadow.get("proxies_heard", 0),
                "nearest_proxy": shadow.get("nearest_proxy"),
            })
            run["samples"] = run["samples"][-10000:]
            changed = True

        deadline = run.get("phase_deadline_epoch")
        if run["type"] == "calibration" and run["phase"] == "settle":
            if deadline is not None and now_epoch >= deadline:
                metadata = {
                    "guided_run_id": run["id"],
                    "guided_item_id": item["id"],
                    "area_id": item["area_id"],
                    "carry": run["config"]["carry"],
                    "door": run["config"]["door"],
                    "pass_label": run["config"]["pass_label"],
                }
                try:
                    devices = self.manager._private_ble_devices()
                    keys = [d["_entry_id"] for d in devices]
                    run_keys = [
                        row["device_key"] for row in run.get("devices") or []
                    ] or [run["device_key"]]
                    await self.async_start_capture_for(
                        run["device_key"],
                        item["area_id"],
                        item["spot"],
                        run["config"]["duration_seconds"],
                        device_index=(
                            keys.index(run["device_key"])
                            if run["device_key"] in keys else None
                        ),
                        metadata=metadata,
                        device_keys=run_keys,
                        device_indexes=[
                            keys.index(key) for key in run_keys if key in keys
                        ],
                    )
                    run["phase"] = "capture"
                    run["phase_deadline_epoch"] = (
                        now_epoch + run["config"]["duration_seconds"]
                    )
                    self._guided_event(run, "capture_started")
                except ValueError as err:
                    run["phase"] = "result"
                    run["phase_deadline_epoch"] = None
                    run["error"] = str(err)
                    item["error"] = str(err)
                    run["last_result"] = {
                        "item_id": item["id"], "ok": False, "error": str(err)
                    }
                    self._guided_event(run, "capture_blocked", str(err))
                changed = True
        elif run["type"] == "calibration" and run["phase"] == "capture":
            if self._capture is None:
                completed = self._last_completed_capture or {}
                metadata = completed.get("metadata") or {}
                if (
                    metadata.get("guided_run_id") == run["id"]
                    and metadata.get("guided_item_id") == item["id"]
                ):
                    item["status"] = "done"
                    item["session_id"] = completed.get("session_id")
                    item["session_ids"] = completed.get("session_ids") or (
                        [item["session_id"]] if item["session_id"] else []
                    )
                    item["windows"] = completed.get("windows", 0)
                    item["heard_windows"] = completed.get("heard_windows", 0)
                    # Per-device heard counts, labels/index only: device
                    # keys never leave the backend (panel contract).
                    heard_by_key = (
                        completed.get("heard_windows_by_device") or {}
                    )
                    devices_now = self.manager._private_ble_devices()
                    keys_now = [d["_entry_id"] for d in devices_now]
                    item["devices_result"] = [{
                        "index": (
                            keys_now.index(row["device_key"])
                            if row["device_key"] in keys_now else None
                        ),
                        "person_label": row.get("person_label", ""),
                        "device_label": row.get("device_label", ""),
                        "heard_windows": heard_by_key.get(
                            row["device_key"], 0
                        ),
                        "windows": item["windows"],
                    } for row in (run.get("devices") or [{
                        "device_key": run["device_key"],
                        "person_label": run.get("person_label", ""),
                        "device_label": run.get("device_label", ""),
                    }])]
                    item["proxies_heard"] = completed.get("proxies_heard", 0)
                    item["finished_at"] = _now_iso()
                    run["last_result"] = {
                        "item_id": item["id"],
                        "ok": True,
                        "devices_result": item["devices_result"],
                        "windows": item["windows"],
                        "heard_windows": item["heard_windows"],
                        "proxies_heard": item["proxies_heard"],
                        "all_absent_windows": item["windows"] - item["heard_windows"],
                    }
                    self._guided_event(run, "capture_completed")
                else:
                    run["error"] = (
                        self.last_capture_error
                        or "Capture stopped before completion; redo or skip this spot."
                    )
                    item["error"] = run["error"]
                    run["last_result"] = {
                        "item_id": item["id"], "ok": False,
                        "error": run["error"],
                    }
                    self._guided_event(run, "capture_incomplete", run["error"])
                run["phase"] = "result"
                run["phase_deadline_epoch"] = None
                changed = True
        elif run["type"] == "transition" and deadline is not None and now_epoch >= deadline:
            if run["phase"] == "start_dwell":
                item["started_at"] = item.get("started_at") or _now_iso()
                run["phase"] = "walk"
                run["phase_deadline_epoch"] = None
                self._guided_event(run, "walk_started")
                changed = True
            elif run["phase"] == "target_dwell":
                item["status"] = "done"
                item["finished_at"] = _now_iso()
                config, _ = self._effective_config()
                run["score"] = score_transition_run(
                    run, confirmed_edges(config), self.guided.get("thresholds")
                )
                scored_item = next(
                    (
                        row for row in run["items"] if row["id"] == item["id"]
                    ),
                    item,
                )
                run["last_result"] = {
                    "item_id": item["id"],
                    "ok": True,
                    "latency_seconds": scored_item.get("latency_seconds"),
                    "arrival_latency_seconds": scored_item.get(
                        "arrival_latency_seconds"
                    ),
                }
                run["phase"] = "result"
                run["phase_deadline_epoch"] = None
                self._guided_event(run, "leg_completed")
                changed = True
        if changed:
            run["updated_at"] = _now_iso()
            await self._async_save_guided()
