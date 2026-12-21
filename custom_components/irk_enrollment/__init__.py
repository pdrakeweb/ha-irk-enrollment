"""IRK Enrollment: consent-based IRK capture ceremony for Bermuda.

Listens for esphome.irk_captured events from an ESP32 capture station,
creates the Private BLE Device entry from the event payload in memory
only, and keeps key material out of logs, notifications, storage and
diagnostics.

Recorder note: a custom integration cannot add recorder exclusions.
This integration disables the key-bearing ESPHome entities in the
entity registry (disabled entities produce no state history) and
purges their recorded history after each capture. The capture event
itself is recorded by the recorder by default and cannot be purged
by entity; see README "Security model" for the residual risk and the
optional configuration.yaml exclusion that removes it.
"""

from __future__ import annotations

import asyncio
import logging
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
)
from homeassistant.helpers.storage import Store

from .const import (
    BERMUDA_DOMAIN,
    CONF_ADVERTISING_SWITCH,
    CONF_ADVERTISING_TIMEOUT_MINUTES,
    CONF_AUTO_CREATE_PRIVATE_BLE,
    CONF_AUTO_DISABLE_KEY_ENTITIES,
    CONF_CAPTURE_TOGGLE_BUTTON,
    CONF_DEVICE_ID,
    CONF_FIRMWARE_MODE_SENSOR,
    CONF_KEY_ENTITIES,
    CONF_PROFILE_SELECT,
    CONF_PURGE_AFTER_CAPTURE,
    DEFAULT_ADVERTISING_SWITCH,
    DEFAULT_KEY_ENTITIES,
    DEFAULT_PROFILE_SELECT,
    DEFAULT_TIMEOUT_MINUTES,
    DOMAIN,
    EVENT_CAPTURED,
    PLATFORMS,
    PRIVATE_BLE_DOMAIN,
    STATION_WAIT_POLL_SECONDS,
    STATION_WAIT_TIMEOUT_SECONDS,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from .core import (
    CaptureError,
    apply_tracking_verification,
    ConsentRecord,
    Watchdog,
    derive_ceremony_state,
    irk_byte_variants,
    private_ble_error_summary,
    enrollment_rows,
    location_rows,
    parse_capture_event,
    station_switch_action,
    status_payload,
    validate_start_request,
)
from .calibration_confirmation import ConfirmationManager
from .notifications import NotificationManager
from .ota_manager import OtaManager
from .panel import async_register_panel, async_remove_panel
from .room_tracking import (
    RoomTracker,
    proxy_id_from_unique_id,
    proxy_name_from_entity_id,
)
from .services import async_setup_services
from .websocket import async_register_websocket

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_LOGGER = logging.getLogger(__name__)


def _option(entry: ConfigEntry, key: str, default):
    return entry.options.get(key, entry.data.get(key, default))


def _as_float(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


class EnrollmentManager:
    """Runtime state for one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.records: list[dict] = []
        self.pending: ConsentRecord | None = None
        # Captured key held in memory only, bounded, so validation
        # can retry without recapture when a stale bond blocks
        # re-pairing. Never persisted or logged.
        self._validation_retry_irk: str | None = None
        self._validation_retry_until = 0.0
        timeout = float(
            _option(
                entry, CONF_ADVERTISING_TIMEOUT_MINUTES, DEFAULT_TIMEOUT_MINUTES
            )
        )
        self.watchdog = Watchdog(timeout_seconds=timeout * 60)
        self._watchdog_cancel = None
        self.last_outcome: str | None = None
        self.room_tracker = RoomTracker(hass, self)
        self.notifications = NotificationManager(hass, lambda: self)
        self.confirmation = ConfirmationManager(hass, lambda: self)
        self.ota = OtaManager(hass, self)
        self.waiting_for_station = False
        self._station_wait_task: asyncio.Task | None = None
        self._wizard_switched_station = False

    @property
    def advertising_switch(self) -> str:
        return _option(
            self.entry, CONF_ADVERTISING_SWITCH, DEFAULT_ADVERTISING_SWITCH
        )

    @property
    def profile_select(self) -> str:
        return _option(self.entry, CONF_PROFILE_SELECT, DEFAULT_PROFILE_SELECT)

    @property
    def key_entities(self) -> list[str]:
        return list(_option(self.entry, CONF_KEY_ENTITIES, DEFAULT_KEY_ENTITIES))

    async def async_load(self) -> None:
        data = await self.store.async_load()
        if data and isinstance(data.get("records"), list):
            self.records = data["records"]
            if self.records:
                self.last_outcome = self.records[-1].get("outcome")
        await self.room_tracker.async_load()
        await self.notifications.async_load()
        await self.confirmation.async_load()

    async def _async_save(self) -> None:
        await self.store.async_save({"records": self.records})

    def disable_key_entities(self) -> list[str]:
        """Disable key-bearing entities so they produce no state history."""
        registry = er.async_get(self.hass)
        disabled = []
        for entity_id in self.key_entities:
            reg_entry = registry.async_get(entity_id)
            if reg_entry is None or reg_entry.disabled:
                continue
            registry.async_update_entity(
                entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION
            )
            disabled.append(entity_id)
        if disabled:
            _LOGGER.info(
                "Disabled %d key-bearing capture entities", len(disabled)
            )
        return disabled

    async def async_purge_key_history(self) -> None:
        """Purge recorded history for key-bearing entities, if recorder runs."""
        if not self.hass.services.has_service("recorder", "purge_entities"):
            return
        await self.hass.services.async_call(
            "recorder",
            "purge_entities",
            {"entity_id": self.key_entities, "keep_days": 0},
            blocking=False,
        )

    def _notify(self, title: str, message: str) -> None:
        self.hass.async_create_task(
            self.hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": title,
                    "message": message,
                    "notification_id": f"{DOMAIN}_{self.entry.entry_id}",
                },
            )
        )

    def _station_sibling(self, domain: str, suffix: str) -> str | None:
        """Sibling entity on the advertising switch's device.

        Dual-mode stations expose Firmware Mode / Toggle Capture
        Window next to the advertising switch; discovering them by
        device keeps existing config entries working with no new
        options to fill in. Falls back to a unique registry-wide
        domain+suffix match when device lookup finds nothing
        (observed live: device lookup returned no match while the
        entities were registered on the same device).
        """
        registry = er.async_get(self.hass)
        switch_entry = registry.async_get(self.advertising_switch)
        device_id = getattr(switch_entry, "device_id", None)

        def _matches(entries):
            return [
                entity_id
                for entry in entries
                for entity_id in [getattr(entry, "entity_id", "")]
                if entity_id.startswith(f"{domain}.")
                and entity_id.endswith(suffix)
            ]

        if device_id:
            entries_for_device = getattr(
                er, "async_entries_for_device", None
            )
            if callable(entries_for_device):
                found = _matches(
                    entries_for_device(
                        registry,
                        device_id,
                        include_disabled_entities=True,
                    )
                )
                if found:
                    return found[0]
        entries = getattr(registry, "entities", None) or getattr(
            registry, "entries", {}
        )
        values = (
            entries.values() if hasattr(entries, "values") else entries
        )
        # Registry values may be entity_id keys in some containers;
        # resolve those through async_get.
        resolved = []
        for entry in values:
            if isinstance(entry, str):
                got = registry.async_get(entry)
                if got is not None:
                    resolved.append(got)
            else:
                resolved.append(entry)
        found = _matches(resolved)
        if len(found) == 1:
            return found[0]
        if found:
            _LOGGER.warning(
                "Station sibling %s*%s ambiguous: %s",
                domain,
                suffix,
                found,
            )
        return None

    @property
    def firmware_mode_sensor(self) -> str | None:
        configured = _option(self.entry, CONF_FIRMWARE_MODE_SENSOR, None)
        return configured or self._station_sibling("sensor", "_firmware_mode")

    @property
    def capture_toggle_button(self) -> str | None:
        configured = _option(self.entry, CONF_CAPTURE_TOGGLE_BUTTON, None)
        return configured or self._station_sibling(
            "button", "_toggle_capture_window"
        )

    def _firmware_mode(self) -> str | None:
        """proxy / capture / unavailable, or None for single-mode."""
        entity_id = self.firmware_mode_sensor
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is not None and state.state in ("proxy", "capture"):
            return state.state
        return "unavailable"

    def _advertising_state(self) -> bool | None:
        state = self.hass.states.get(self.advertising_switch)
        if state is not None and state.state in (STATE_ON, STATE_OFF):
            return state.state == STATE_ON
        return None

    async def async_start_ceremony(
        self, person_label: str, device_label: str, profile: str
    ) -> None:
        if self.pending is not None:
            raise ValueError("a ceremony is already pending")
        if self.ota.running:
            raise ValueError(
                "a station firmware update is running; wait for it "
                "to finish before starting a ceremony")
        mode = self._firmware_mode()
        action = station_switch_action(
            mode,
            self._advertising_state(),
            toggle_available=bool(self.capture_toggle_button),
        )
        if action == "fail_no_toggle":
            raise ValueError(
                "the capture station is in proxy mode and no Toggle "
                "Capture Window button was found; press the station "
                "button to open the capture window, then start again"
            )
        if mode == "unavailable" and self._advertising_state() is None:
            raise ValueError(
                "the capture station is unavailable; check its power "
                "and Wi-Fi, then start again"
            )
        self.pending = ConsentRecord.start(person_label, device_label, profile)
        self._wizard_switched_station = False
        if action == "ready":
            self.waiting_for_station = False
        else:
            # Background: press Toggle Capture Window from proxy mode,
            # wait for capture attach, set profile, advertising on.
            # Panel status shows waiting_for_station meanwhile.
            self.waiting_for_station = True
            self._station_wait_task = self.hass.async_create_task(
                self._async_ensure_capture_advertising(profile)
            )
        _LOGGER.info("Ceremony started for %s", device_label)

    async def _async_turn_advertising_on(self) -> None:
        await self.hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": self.advertising_switch},
            blocking=False,
        )

    async def _async_ensure_capture_advertising(self, profile: str) -> None:
        """Switch station to capture mode and enable advertising.

        Bounded. Profile select exists only in capture mode on
        dual-mode stations, and changing it may reboot the station
        back to proxy; the loop re-toggles until capture mode,
        profile, and advertising all hold at once.
        """
        deadline = time.monotonic() + STATION_WAIT_TIMEOUT_SECONDS
        pressed_this_episode = False
        profile_attempted = False
        try:
            while time.monotonic() < deadline:
                if self.pending is None:
                    self.waiting_for_station = False
                    return
                mode = self._firmware_mode()
                if mode != "proxy":
                    pressed_this_episode = False
                select = self.hass.states.get(self.profile_select)
                profile_ready = profile_attempted or (
                    select is not None and select.state == profile
                )
                if mode is None and not profile_attempted:
                    # Single-mode station: legacy profile-then-advertise.
                    if select is None or select.state != profile:
                        await self.hass.services.async_call(
                            "select",
                            "select_option",
                            {
                                "entity_id": self.profile_select,
                                "option": profile,
                            },
                            blocking=False,
                        )
                    profile_attempted = True
                    profile_ready = False
                action = station_switch_action(
                    mode,
                    self._advertising_state(),
                    toggle_available=bool(self.capture_toggle_button),
                    profile_ready=profile_ready,
                )
                if action == "ready":
                    self.waiting_for_station = False
                    return
                if action == "fail_no_toggle":
                    break
                if action == "press_toggle" and not pressed_this_episode:
                    pressed_this_episode = True
                    self._wizard_switched_station = True
                    await self.hass.services.async_call(
                        "button",
                        "press",
                        {"entity_id": self.capture_toggle_button},
                        blocking=False,
                    )
                elif action == "set_profile":
                    profile_attempted = True
                    await self.hass.services.async_call(
                        "select",
                        "select_option",
                        {
                            "entity_id": self.profile_select,
                            "option": profile,
                        },
                        blocking=False,
                    )
                elif action in ("turn_advertising_on", "legacy"):
                    await self._async_turn_advertising_on()
                await asyncio.sleep(STATION_WAIT_POLL_SECONDS)
            _LOGGER.warning(
                "Capture station did not reach capture advertising"
            )
            self.waiting_for_station = False
            self._notify(
                "IRK Enrollment",
                "The capture station did not switch to capture mode "
                "and start advertising. Press the station button to "
                "open the capture window, then start the ceremony "
                "again.",
            )
            await self.async_stop_ceremony(outcome="station_unavailable")
        except asyncio.CancelledError:
            self.waiting_for_station = False
            raise

    def _cancel_station_wait(self) -> None:
        if self._station_wait_task is not None:
            self._station_wait_task.cancel()
            self._station_wait_task = None
        self.waiting_for_station = False

    def status_payload(self) -> dict:
        """Panel status. Labels and states only, no key material."""
        switch = self.hass.states.get(self.advertising_switch)
        select = self.hass.states.get(self.profile_select)
        advertising = None
        if switch is not None and switch.state in (STATE_ON, STATE_OFF):
            advertising = switch.state == STATE_ON
        station_available = (
            switch is not None
            and switch.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
        )
        loaded, tracker_home, bermuda_present = self._verify_checks()
        payload = status_payload(
            ceremony_state=derive_ceremony_state(
                pending=self.pending is not None,
                waiting_for_station=self.waiting_for_station,
                advertising=advertising,
            ),
            advertising=advertising,
            profile=select.state if select is not None else None,
            station_available=station_available,
            pending_person=(
                self.pending.person_label if self.pending else None
            ),
            pending_device=(
                self.pending.device_label if self.pending else None
            ),
            last_outcome=self.last_outcome,
            timeout_seconds_remaining=self.watchdog.seconds_remaining(
                time.monotonic()
            ),
            pending_profile=self.pending.profile if self.pending else None,
            last_verification=(
                self.records[-1].get("verification") if self.records else None
            ),
            last_person=(
                self.records[-1].get("person_label") if self.records else None
            ),
            last_device=(
                self.records[-1].get("device_label") if self.records else None
            ),
            last_finished_at=(
                self.records[-1].get("finished_at") if self.records else None
            ),
            private_ble_loaded=loaded,
            tracker_home=tracker_home,
            bermuda_sensors_present=bermuda_present,
            last_verification_evidence=(
                self.records[-1].get("verification_evidence")
                if self.records
                else None
            ),
            last_verification_at=(
                self.records[-1].get("verification_at")
                if self.records
                else None
            ),
            firmware_mode=self._firmware_mode(),
        )
        payload["validation_retry_available"] = bool(
            self._validation_retry_irk
            and time.monotonic() < self._validation_retry_until
        )
        return payload

    def enrollment_rows(self) -> list[dict]:
        return enrollment_rows(self.records)

    def _private_ble_devices(self) -> list[dict]:
        """Join Private BLE entries, Bermuda entities, enrollment labels.

        Server-side only: ids and addresses never leave this method.
        Bermuda creates its sensors on the same registry device as the
        Private BLE entities, classified here by unique-id suffix.
        Enrollment labels match by creation order (records store no key
        or address to match on).
        """
        entries = [
            entry
            for entry in self.hass.config_entries.async_entries(
                PRIVATE_BLE_DOMAIN
            )
        ]
        entries.sort(key=lambda e: str(getattr(e, "created_at", "") or ""))
        enrolled = [
            r
            for r in self.records
            if isinstance(r, dict)
            and str(r.get("outcome", "")).startswith(
                ("enrolled", "private_ble_abort_already_configured")
            )
        ]
        device_reg = dr.async_get(self.hass)
        entity_reg = er.async_get(self.hass)
        devices = []
        for index, entry in enumerate(entries):
            record = enrolled[index] if index < len(enrolled) else {}
            # Bermuda registers its own device entry for the same
            # physical device, linked by a shared identifier rather
            # than a shared device id. Join on identifiers.
            # HA 2026.12: a device belongs to a single config entry.
            # DeviceEntry.config_entries is deprecated and its
            # report_usage frame inspection per access wedged the
            # event loop on this 2-second tick; compare
            # config_entry_id instead. device_reg.devices is
            # iterated directly: mapping access (.values()) is
            # deprecated too.
            all_devices = list(device_reg.devices)
            own_devices = [
                device
                for device in all_devices
                if device.config_entry_id == entry.entry_id
            ]
            identifiers = {
                identifier
                for device in own_devices
                for identifier in device.identifiers
            }
            own_ids = {d.id for d in own_devices}
            device_ids = {
                device.id
                for device in all_devices
                if device.id in own_ids
                or identifiers.intersection(device.identifiers)
            }
            found: dict[str, object] = {}
            bermuda_present = False
            last_updated = None
            distance_entities = []
            for reg in entity_reg.entities.values():
                if reg.device_id not in device_ids:
                    continue
                uid = str(reg.unique_id or "")
                if (
                    reg.platform == BERMUDA_DOMAIN
                    and "_distance_to_" in reg.entity_id
                    and "unfiltered" not in reg.entity_id
                ):
                    proxy_id = proxy_id_from_unique_id(uid)
                    if proxy_id:
                        distance_entities.append(
                            {
                                "entity_id": reg.entity_id,
                                "proxy_id": proxy_id,
                                "proxy_name": proxy_name_from_entity_id(
                                    reg.entity_id
                                ),
                            }
                        )
                state = self.hass.states.get(reg.entity_id)
                if state is None:
                    continue
                if reg.platform == PRIVATE_BLE_DOMAIN and reg.domain == "device_tracker":
                    found["tracker_state"] = state.state
                elif reg.platform == BERMUDA_DOMAIN:
                    if uid.endswith("_floor"):
                        found["floor"] = state.state
                    elif uid.endswith("_range") and "_distance_to_" not in reg.entity_id and "unfiltered" not in reg.entity_id:
                        # Bermuda distance unique id ends _range; the
                        # per-scanner ones embed a scanner address.
                        if uid.count(":") == 0:
                            found["distance"] = _as_float(state.state)
                            found["distance_unit"] = state.attributes.get(
                                "unit_of_measurement"
                            )
                    elif uid.endswith("_scanner"):
                        found["nearest_scanner"] = state.state
                    elif reg.domain == "sensor" and ":" not in uid and "_" not in uid.rsplit("_", 1)[-1]:
                        found["area"] = state.state
                        bermuda_present = True
                    if reg.domain == "sensor":
                        bermuda_present = bermuda_present or "area" in found
                stamp = state.last_updated.isoformat() if state.last_updated else None
                if stamp and (last_updated is None or stamp > last_updated):
                    last_updated = stamp
            devices.append(
                {
                    "person_label": record.get("person_label", ""),
                    "device_label": record.get("device_label")
                    or f"IRK device {index + 1}",
                    "area": found.get("area"),
                    "floor": found.get("floor"),
                    "distance": found.get("distance"),
                    "distance_unit": found.get("distance_unit"),
                    "nearest_scanner": found.get("nearest_scanner"),
                    "tracker_state": found.get("tracker_state"),
                    "bermuda_present": bermuda_present,
                    "verification": record.get("verification"),
                    "verification_evidence": record.get(
                        "verification_evidence"
                    ),
                    "verification_at": record.get("verification_at"),
                    "last_updated": last_updated,
                    "_entry_id": entry.entry_id,
                    "_distance_entities": distance_entities,
                    "_loaded": str(entry.state) in ("loaded", "ConfigEntryState.LOADED"),
                }
            )
        return devices

    async def async_refresh_verification(self) -> None:
        """Auto-verify enrollments from fresh tracking evidence.

        Called on panel polls. Persists only when a record upgrades;
        verified and mismatch results never change.
        """
        if apply_tracking_verification(
            self.records, self._private_ble_devices()
        ):
            await self._async_save()
            _LOGGER.info("Enrollment verified by tracking evidence")

    def locations_payload(self) -> dict:
        devices = self._private_ble_devices()
        for device in devices:
            device.update(self.room_tracker.shadow_for(device["_entry_id"]))
        return {"locations": location_rows(devices)}

    def find_devices_payload(self) -> dict:
        """Find My Devices rows: honest room, staleness, guidance.

        Ring/locate is not invented: ring_supported stays False
        unless a future platform integration provides it.
        """
        rows = []
        for row in self.locations_payload()["locations"]:
            confirmed = row.get("confirmed_room")
            classifier = row.get("classifier_room")
            bermuda = row.get("area")
            age = row.get("data_age_seconds")
            if confirmed:
                guidance = f"Last confirmed in {confirmed}."
            elif classifier:
                guidance = (
                    f"Classifier suggests {classifier}; not confirmed yet."
                )
            elif bermuda:
                guidance = f"Bermuda nearest area: {bermuda}."
            elif row.get("last_known_room"):
                guidance = (
                    f"Last known in {row['last_known_room']} "
                    f"({int(row.get('last_known_age_seconds') or 0)}s ago)."
                )
            else:
                guidance = "Not heard recently. Check near a Bluetooth proxy."
            if isinstance(age, (int, float)) and age > 900:
                guidance += " Reading is stale."
            rows.append(
                {
                    "person_label": row.get("person_label", ""),
                    "device_label": row.get("device_label", ""),
                    "confirmed_room": confirmed,
                    "classifier_room": classifier,
                    "bermuda_area": bermuda,
                    "floor": row.get("floor"),
                    "classifier_confidence": row.get(
                        "classifier_confidence"
                    ),
                    "status": row.get("status"),
                    "nearest_proxy": row.get("nearest_proxy")
                    or row.get("nearest_scanner"),
                    "nearest_proxy_distance_ft": row.get(
                        "nearest_proxy_distance_ft"
                    )
                    or row.get("distance"),
                    "last_seen": row.get("last_seen")
                    or row.get("last_updated"),
                    "data_age_seconds": age,
                    "proxies_heard": row.get("proxies_heard"),
                    "device_detection": row.get("device_detection") or [],
                    "tracker_state": row.get("tracker_state"),
                    "verification": row.get("verification"),
                    "guidance": guidance,
                    "ring_supported": False,
                    # Full detail fields, identical to the Locations
                    # payload, so both tabs render one shared device
                    # detail card from the same data.
                    "area": bermuda,
                    "classifier_runner_up": row.get(
                        "classifier_runner_up"
                    ),
                    "classifier_model": row.get("classifier_model"),
                    "classifier_agrees": row.get("classifier_agrees"),
                    "credible_rooms": row.get("credible_rooms") or [],
                    "credible_set": row.get("credible_set") or [],
                    "belief": row.get("belief") or {},
                    "belief_by_room": row.get("belief_by_room") or {},
                    "debounced_distances": row.get(
                        "debounced_distances"
                    )
                    or [],
                    "calibration_windows": row.get(
                        "calibration_windows"
                    ),
                    "verification_evidence": row.get(
                        "verification_evidence"
                    ),
                    "last_updated": row.get("last_updated"),
                    "proxies_online": row.get("proxies_online"),
                }
            )
        return {"devices": rows, "shadow": True, "experimental": True}

    def calibration_payload(self) -> dict:
        return self.room_tracker.calibration_payload()

    def _verify_checks(self) -> tuple[bool, bool | None, bool]:
        devices = self._private_ble_devices()
        if not devices:
            return False, None, False
        loaded = any(d.pop("_loaded", False) for d in devices)
        tracker_home = any(
            d.get("tracker_state") == "home" for d in devices
        ) or None
        bermuda = any(d.get("bermuda_present") for d in devices)
        return loaded, tracker_home, bermuda

    async def async_stop_ceremony(self, outcome: str = "stopped") -> None:
        self._cancel_station_wait()
        if self._wizard_switched_station and self._firmware_mode() == "capture":
            # Wizard opened the capture window; close it on stop
            # instead of leaving the proxy down until expiry.
            toggle = self.capture_toggle_button
            if toggle:
                await self.hass.services.async_call(
                    "button", "press", {"entity_id": toggle}, blocking=False
                )
        self._wizard_switched_station = False
        await self.hass.services.async_call(
            "switch",
            "turn_off",
            {"entity_id": self.advertising_switch},
            blocking=False,
        )
        if self.pending is not None:
            self.pending.finish(outcome)
            self.records.append(self.pending.as_dict())
            self.pending = None
            await self._async_save()

    @callback
    def async_advertising_changed(self, event: Event) -> None:
        new_state = event.data.get("new_state")
        is_on = new_state is not None and new_state.state == STATE_ON
        self.watchdog.advertising_changed(is_on, time.monotonic())
        if self._watchdog_cancel is not None:
            self._watchdog_cancel()
            self._watchdog_cancel = None
        if is_on and self.watchdog.timeout_seconds > 0:
            self._watchdog_cancel = async_call_later(
                self.hass,
                self.watchdog.timeout_seconds,
                self._async_watchdog_fired,
            )

    async def _async_watchdog_fired(self, _now) -> None:
        if not self.watchdog.expired(time.monotonic()):
            return
        _LOGGER.warning("Advertising timeout reached; turning advertising off")
        await self.async_stop_ceremony(outcome="advertising_timeout")
        self._notify(
            "IRK Enrollment",
            "BLE advertising was left on past the timeout and has been "
            "turned off. Start a new ceremony when ready.",
        )

    async def async_handle_capture(self, event: Event) -> None:
        try:
            capture = parse_capture_event(event.data)
        except CaptureError as err:
            _LOGGER.warning("Ignoring malformed capture event: %s", err)
            return
        configured_device = _option(self.entry, CONF_DEVICE_ID, None)
        if (
            configured_device
            and capture.device_id
            and capture.device_id != configured_device
        ):
            _LOGGER.info("Ignoring capture from a different station")
            return
        _LOGGER.info("Capture received: %s", capture.redacted())

        outcome = "captured"
        if capture.verification == "mismatch":
            outcome = "mismatch_recapture"
            self._notify(
                "IRK Enrollment",
                "The captured key did not verify against the connecting "
                "address. Forget the pairing on the device and capture "
                "again.",
            )
        elif _option(self.entry, CONF_AUTO_CREATE_PRIVATE_BLE, True):
            outcome = await self._async_create_private_ble(capture.irk)
            if outcome.startswith("private_ble_validation_failed"):
                self._validation_retry_irk = capture.irk
                self._validation_retry_until = time.monotonic() + 900
            else:
                self._validation_retry_irk = None

        self._cancel_station_wait()
        if _option(self.entry, CONF_PURGE_AFTER_CAPTURE, True):
            await self.async_purge_key_history()
        await self.hass.services.async_call(
            "switch",
            "turn_off",
            {"entity_id": self.advertising_switch},
            blocking=False,
        )

        if self.pending is not None:
            self.pending.finish(outcome, verification=capture.verification)
            self.records.append(self.pending.as_dict())
            self.pending = None
            await self._async_save()
        self.last_outcome = outcome

    async def async_retry_validation(self) -> str:
        """Retry Private BLE validation from the in-memory capture.

        No recapture needed: use after waking the device, removing
        a stale sensor/bond, or moving near a proxy. Bounded to
        15 minutes after capture; key never leaves memory.
        """
        if (
            not self._validation_retry_irk
            or time.monotonic() >= self._validation_retry_until
        ):
            self._validation_retry_irk = None
            raise ValueError(
                "no captured key is held for validation retry; "
                "capture again"
            )
        outcome = await self._async_create_private_ble(
            self._validation_retry_irk
        )
        if not outcome.startswith("private_ble_validation_failed"):
            self._validation_retry_irk = None
        self.last_outcome = outcome
        if self.records and str(
            self.records[-1].get("outcome", "")
        ).startswith("private_ble_validation_failed"):
            self.records[-1]["outcome"] = outcome
            await self._async_save()
        return outcome

    async def _async_create_private_ble(self, irk: str) -> str:
        """Drive the Private BLE Device config flow with the IRK in memory.

        Private BLE validates by seeing the device broadcast a
        resolvable address in range of a Bluetooth proxy. Watches
        advertise infrequently and may be connected to a pairing
        app, so a not-visible failure is retried for a bounded
        window while the owner wakes the device and moves near a
        proxy. A byte-reversed form is tried once, validation
        gated. Key material stays in memory only.
        """
        variants = irk_byte_variants(irk)
        deadline = time.monotonic() + 120
        attempt = 0
        last_summary = "unknown error"
        notified = False
        while True:
            attempt += 1
            # Original form mostly; reversed form on attempt 4.
            candidate = variants[1] if attempt == 4 and len(variants) > 1 else variants[0]
            result = await self.hass.config_entries.flow.async_init(
                PRIVATE_BLE_DOMAIN,
                context={"source": "user"},
                data={"irk": candidate},
            )
            result_type = str(result.get("type"))
            if result_type in ("create_entry", "FlowResultType.CREATE_ENTRY"):
                bermuda_note = (
                    "Bermuda tracks Private BLE devices automatically; check "
                    "that area/distance sensors appear for the device."
                    if self.hass.config_entries.async_entries(BERMUDA_DOMAIN)
                    else "Install Bermuda and it will track this device "
                    "automatically."
                )
                self._notify(
                    "IRK Enrollment",
                    "Private BLE Device entry created. Forget the pairing on "
                    f"the device. {bermuda_note}",
                )
                return "enrolled"
            if result_type in ("abort", "FlowResultType.ABORT"):
                reason = result.get("reason", "unknown")
                self._notify(
                    "IRK Enrollment",
                    f"Private BLE Device flow stopped: {reason}. If the "
                    "device is already enrolled, no action is needed.",
                )
                return f"private_ble_abort_{reason}"
            summary, retryable = private_ble_error_summary(result.get("errors"))
            last_summary = summary
            flow_id = result.get("flow_id")
            abort = getattr(self.hass.config_entries.flow, "async_abort", None)
            if flow_id and abort is not None:
                try:
                    abort(flow_id)
                except Exception:  # noqa: BLE001 - cleanup only
                    pass
            if not retryable or time.monotonic() >= deadline:
                break
            if not notified:
                notified = True
                self._notify(
                    "IRK Enrollment",
                    "Capture received. Private BLE cannot see the device "
                    f"broadcasting yet ({summary}). Wake the device, remove "
                    "the sensor from any pairing app (for example Gear "
                    "Tracker II), and move near a Bluetooth proxy. "
                    "Retrying for up to 2 minutes.",
                )
            await asyncio.sleep(10)
        self._notify(
            "IRK Enrollment",
            "Private BLE Device could not validate the capture "
            f"({last_summary}). This usually means Home Assistant cannot "
            "see the device broadcasting a resolvable address: wake it, "
            "remove the sensor from Gear Tracker II if used, move near a "
            "Bluetooth proxy (the capture station is not a proxy), then "
            "capture again.",
        )
        return f"private_ble_validation_failed:{last_summary}"


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register services even before/without a loaded entry.

    Handlers raise a validation error until an entry is set up, so
    automations stay editable while the entry is disabled.
    """
    await async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    manager = EnrollmentManager(hass, entry)
    await manager.async_load()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager

    if _option(entry, CONF_AUTO_DISABLE_KEY_ENTITIES, True):
        manager.disable_key_entities()

    entry.async_on_unload(
        hass.bus.async_listen(EVENT_CAPTURED, manager.async_handle_capture)
    )
    entry.async_on_unload(
        async_track_state_change_event(
            hass, [manager.advertising_switch], manager.async_advertising_changed
        )
    )
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    await async_setup_services(hass)
    async_register_websocket(hass)
    await async_register_panel(hass)
    await manager.room_tracker.async_start()
    await manager.notifications.async_start()
    await manager.confirmation.async_start()
    # Shadow sensor/event platforms. With no tracked devices they
    # add nothing and wait for enrollment (device listener).
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(
        entry, PLATFORMS
    )
    manager = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if manager is not None:
        manager.ota.async_stop()
        manager.confirmation.async_stop()
        manager.notifications.async_stop()
        manager.room_tracker.async_stop()
        if manager._watchdog_cancel is not None:
            manager._watchdog_cancel()
        manager._cancel_station_wait()
    if not hass.data.get(DOMAIN):
        # Services stay registered (async_setup owns them); handlers
        # report not-set-up until an entry loads again.
        async_remove_panel(hass)
    return unload_ok


