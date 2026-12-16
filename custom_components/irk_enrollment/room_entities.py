"""Shared entity base for room-triangulation shadow sensors/events.

One HA device per tracked (IRK-enrolled) device, owned by this
integration, model "Room classifier (shadow)". Unique ids are
``irk_room_<hash>_<key>`` where the hash is of the Private BLE entry
id: stable across restarts/renames, and no entry id, MAC or key
material appears in the registry. There is deliberately no device
tracker: room is a sensor, home/away stays with Private BLE and
Bermuda (a 5 s classifier tracker would fight person presence).

Entities are push-only: the room tracker tick calls listeners, and
each entity writes state only when its (quantized) value or
attributes actually change, so recorder load stays bounded.
``unknown`` means no defensible room; ``unavailable`` is reserved
for the platform not running (HA standard on unload).
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def device_info_for(device: dict) -> DeviceInfo:
    name = " ".join(
        part
        for part in (device.get("person_label"), device.get("device_label"))
        if part
    ).strip() or "IRK device"
    return DeviceInfo(
        identifiers={(DOMAIN, f"room:{device['device_ref']}")},
        name=name,
        manufacturer="IRK Enrollment",
        model="Room classifier (shadow)",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url="homeassistant://irk-enrollment",
    )


class RoomEntity(Entity):
    """Base: identity, device association, tracker subscription."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        tracker,
        device: dict,
        key: str,
        *,
        category: EntityCategory | None = None,
        enabled_default: bool = True,
    ) -> None:
        self._tracker = tracker
        self._device_key = device["device_key"]
        self._device_ref = device["device_ref"]
        self._key = key
        self._attr_unique_id = f"irk_room_{device['device_ref']}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = device_info_for(device)
        self._attr_entity_category = category
        self._attr_entity_registry_enabled_default = enabled_default
        self._remove_listener: Callable | None = None
        self._last_written: Any = object()  # sentinel: never written

    async def async_added_to_hass(self) -> None:
        self._remove_listener = self._tracker.add_listener(self._handle)
        shadow = self._tracker.shadow_for(self._device_key)
        if shadow:
            self._apply(shadow, None, force=True)

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None

    def _handle(self, device_key: str, shadow: dict, event) -> None:
        if device_key != self._device_key:
            return
        self._apply(shadow, event)

    def _apply(self, shadow: dict, event, *, force: bool = False) -> None:
        raise NotImplementedError

    def _write_if_changed(self, marker: Any, *, force: bool = False) -> None:
        if force or marker != self._last_written:
            self._last_written = marker
            if self.hass is not None:
                self.async_write_ha_state()


def platform_setup(hass, entry, async_add_entities, build_entities) -> None:
    """Add entities for tracked devices now and as new ones enroll.

    ``build_entities(tracker, device)`` returns the entity list for
    one tracked device. With no tracked devices this adds nothing
    and waits; enrollment later adds entities via the tracker
    device listener, no restart needed.
    """
    manager = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if manager is None:
        return
    tracker = manager.room_tracker
    seen: set[str] = set()

    def _add(device: dict) -> None:
        if device["device_ref"] in seen:
            return
        seen.add(device["device_ref"])
        async_add_entities(build_entities(tracker, device))

    for device in tracker.tracked_devices():
        _add(device)
    entry.async_on_unload(tracker.add_device_listener(_add))
