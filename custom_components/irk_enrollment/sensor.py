"""Room-triangulation shadow sensors, per tracked device.

Room/confidence/floor/status/confirmed-room are primary; signal
diagnostics (nearest proxy, proxies heard, last seen, runner-up,
calibration status, data age) are diagnostic category, the last
three disabled by default. All carry ``shadow: true`` attributes:
experimental output, Bermuda remains authoritative, and no
physical-state automation should consume these until Pete promotes
the classifier after calibration + walk test.

Published-room semantics: ``room`` is the HMM belief argmax when
status is known/between (guard automations with confidence +
status + sustain); ``confirmed_room`` is the event-layer room
(entry >= 0.75 held, minimum dwell) and is the stable signal.
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfLength, UnitOfTime

from .room_entities import RoomEntity, platform_setup

_DIAGNOSTIC = EntityCategory.DIAGNOSTIC


def _parse_ts(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


# key, device_class, unit, category, enabled_default, value fn,
# attrs fn, write tolerance (numeric values only)
_SENSORS = [
    (
        "room", None, None, None, True,
        lambda s: s.get("classifier_room"),
        lambda s: {
            "area_id": s.get("best_area_id") if s.get("classifier_room") else None,
            "floor_id": s.get("floor_id"),
            "model": s.get("classifier_model"),
            "source": "classifier",
            "status": s.get("status"),
            "credible_rooms": s.get("credible_rooms"),
            "confirmed_room": s.get("confirmed_room"),
            "runner_up_room": s.get("classifier_runner_up"),
            "bermuda_area": s.get("bermuda_area"),
            "agrees_with_bermuda": s.get("classifier_agrees"),
            "shadow": True,
            "experimental": True,
        },
        None,
    ),
    (
        "confirmed_room", None, None, None, True,
        lambda s: s.get("confirmed_room"),
        lambda s: {
            "area_id": s.get("confirmed_area_id"),
            "status": s.get("status"),
            "shadow": True,
            "experimental": True,
        },
        None,
    ),
    (
        "room_confidence", None, PERCENTAGE, None, True,
        lambda s: int(round(float(s.get("classifier_confidence") or 0) * 100)),
        lambda s: {
            "runner_up_room": s.get("classifier_runner_up"),
            "status": s.get("status"),
            "shadow": True,
            "experimental": True,
        },
        2,  # write on >= 2 point change (or attribute change)
    ),
    (
        "floor", None, None, None, True,
        lambda s: s.get("floor"),
        lambda s: {"floor_id": s.get("floor_id"), "shadow": True},
        None,
    ),
    (
        "room_status", None, None, None, True,
        lambda s: s.get("status"),
        lambda s: {
            "credible_rooms": s.get("credible_rooms"),
            "effective_rooms": s.get("effective_rooms"),
            "entropy": s.get("entropy"),
            "shadow": True,
            "experimental": True,
        },
        None,
    ),
    (
        "nearest_proxy", None, None, _DIAGNOSTIC, True,
        lambda s: s.get("nearest_proxy"),
        lambda s: {
            "debounced_distance_ft": s.get("nearest_proxy_distance_ft"),
            "shadow": True,
        },
        None,
    ),
    (
        "nearest_proxy_distance", SensorDeviceClass.DISTANCE,
        UnitOfLength.FEET, _DIAGNOSTIC, True,
        lambda s: s.get("nearest_proxy_distance_ft"),
        lambda s: {"nearest_proxy": s.get("nearest_proxy"), "shadow": True},
        0.5,
    ),
    (
        "proxies_heard", None, None, _DIAGNOSTIC, True,
        lambda s: s.get("proxies_heard"),
        lambda s: {"proxies_online": s.get("proxies_online"), "shadow": True},
        None,
    ),
    (
        "last_seen", SensorDeviceClass.TIMESTAMP, None, _DIAGNOSTIC, True,
        lambda s: _parse_ts(s.get("last_seen")),
        lambda s: {"proxies_heard": s.get("proxies_heard"), "shadow": True},
        30,  # seconds of advance before rewriting
    ),
    (
        "runner_up_room", None, None, _DIAGNOSTIC, False,
        lambda s: s.get("classifier_runner_up"),
        lambda s: {"area_id": s.get("runner_up_area_id"), "shadow": True},
        None,
    ),
    (
        "calibration_status", SensorDeviceClass.ENUM, None, _DIAGNOSTIC,
        False,
        lambda s: s.get("calibration_status"),
        lambda s: {
            "calibration_windows": s.get("calibration_windows"),
            "shadow": True,
        },
        None,
    ),
    (
        "data_age", SensorDeviceClass.DURATION, UnitOfTime.SECONDS,
        _DIAGNOSTIC, False,
        lambda s: (
            int(s["data_age_seconds"])
            if s.get("data_age_seconds") is not None
            else None
        ),
        lambda s: {"shadow": True},
        5,
    ),
]


class RoomSensor(RoomEntity, SensorEntity):
    def __init__(self, tracker, device, spec) -> None:
        (
            key,
            device_class,
            unit,
            category,
            enabled_default,
            self._value_fn,
            self._attrs_fn,
            self._tolerance,
        ) = spec
        super().__init__(
            tracker, device, key,
            category=category, enabled_default=enabled_default,
        )
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = unit
        if key == "calibration_status":
            self._attr_options = [
                "not_calibrated",
                "collecting",
                "ready",
                "stale",
            ]
        if key == "room_confidence":
            self._attr_suggested_display_precision = 0
        self._attr_native_value = None
        self._attr_extra_state_attributes = {"shadow": True}

    def _apply(self, shadow, event, *, force=False) -> None:
        value = self._value_fn(shadow)
        attrs = self._attrs_fn(shadow)
        marker = (value, tuple(sorted(attrs.items(), key=lambda kv: kv[0])))
        if not force and self._tolerance is not None:
            last = self._last_written
            if isinstance(last, tuple) and last[1] == marker[1]:
                old, new = last[0], value
                if old is None or new is None:
                    changed = old is not new
                elif isinstance(old, datetime) and isinstance(new, datetime):
                    changed = abs((new - old).total_seconds()) >= self._tolerance
                elif isinstance(old, (int, float)) and isinstance(
                    new, (int, float)
                ):
                    changed = abs(new - old) >= self._tolerance
                else:
                    changed = old != new
                if not changed:
                    return
        self._attr_native_value = value
        self._attr_extra_state_attributes = attrs
        self._write_if_changed(marker, force=force)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    def build(tracker, device):
        return [RoomSensor(tracker, device, spec) for spec in _SENSORS]

    platform_setup(hass, entry, async_add_entities, build)
