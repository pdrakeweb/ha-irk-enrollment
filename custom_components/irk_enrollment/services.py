"""Services (actions) for IRK Enrollment.

Ceremony services keep their original names/behaviour. Room
triangulation services are admin-only: they change locating config
or expose room state/history of named people, which is sensitive
even inside one HA instance. Read-only services are response-only.
No service here drives physical state; calibration, config and
exports only (shadow contract).
"""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service import async_register_admin_service

from .const import (
    DOMAIN,
    SERVICE_DELETE_CALIBRATION_SESSION,
    SERVICE_EXPORT_MAP,
    SERVICE_EXPORT_OBSERVATIONS,
    SERVICE_GET_ADJACENCY,
    SERVICE_GET_ROOM_STATE,
    SERVICE_GROUND_TRUTH_LABEL,
    SERVICE_GROUND_TRUTH_REPORT,
    SERVICE_OTA_FETCH_RELEASE,
    SERVICE_OTA_PREFLIGHT,
    SERVICE_OTA_UPDATE,
    SERVICE_IMPORT_MAP,
    SERVICE_REFIT_CLASSIFIER,
    SERVICE_SET_ADJACENCY,
    SERVICE_START_CALIBRATION,
    SERVICE_START_CEREMONY,
    SERVICE_STOP_CALIBRATION,
    SERVICE_STOP_CEREMONY,
)
from .core import validate_start_request

_LOGGER = logging.getLogger(__name__)

_DEVICE_FIELDS = {
    vol.Optional("device_id"): cv.string,
    vol.Optional("device_ref"): cv.string,
}


def _manager(hass: HomeAssistant):
    managers = hass.data.get(DOMAIN, {})
    if not managers:
        raise ServiceValidationError("IRK Enrollment is not set up")
    return next(iter(managers.values()))


def _resolve_device_key(hass: HomeAssistant, call: ServiceCall) -> str | None:
    """device_id (classifier device) or device_ref -> tracked key."""
    manager = _manager(hass)
    ref = call.data.get("device_ref")
    device_id = call.data.get("device_id")
    if device_id and not ref:
        device = dr.async_get(hass).async_get(device_id)
        if device is None:
            raise ServiceValidationError("device not found")
        for domain, identifier in device.identifiers:
            if domain == DOMAIN and str(identifier).startswith("room:"):
                ref = str(identifier).split(":", 1)[1]
                break
        if not ref:
            raise ServiceValidationError(
                "device is not an IRK Enrollment room classifier device"
            )
    if not ref:
        return None
    for tracked in manager.room_tracker.tracked_devices():
        if tracked["device_ref"] == ref:
            return tracked["device_key"]
    raise ServiceValidationError("tracked device not found")


def _require_device_key(hass: HomeAssistant, call: ServiceCall) -> str:
    key = _resolve_device_key(hass, call)
    if key is None:
        raise ServiceValidationError(
            "device_id (room classifier device) is required"
        )
    return key


async def async_setup_services(hass: HomeAssistant) -> None:
    """Register all services once; safe to call from setup + entry."""
    if hass.services.has_service(DOMAIN, SERVICE_GET_ROOM_STATE):
        return

    async def _start_ceremony(call: ServiceCall) -> None:
        person, device, profile = validate_start_request(dict(call.data))
        await _manager(hass).async_start_ceremony(person, device, profile)

    async def _stop_ceremony(call: ServiceCall) -> None:
        await _manager(hass).async_stop_ceremony()

    hass.services.async_register(
        DOMAIN,
        SERVICE_START_CEREMONY,
        _start_ceremony,
        schema=vol.Schema(
            {
                vol.Required("person_label"): cv.string,
                vol.Required("device_label"): cv.string,
                vol.Required("profile"): vol.In(
                    ["Heart Sensor", "Keyboard"]
                ),
                vol.Required("consent_confirmed"): cv.boolean,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN, SERVICE_STOP_CEREMONY, _stop_ceremony
    )

    def admin(name, handler, schema=None, supports_response=None):
        kwargs = {}
        if schema is not None:
            kwargs["schema"] = schema
        if supports_response is not None:
            kwargs["supports_response"] = supports_response
        async_register_admin_service(hass, DOMAIN, name, handler, **kwargs)

    async def _start_calibration(call: ServiceCall) -> dict:
        tracker = _manager(hass).room_tracker
        try:
            await tracker.async_start_capture_for(
                _require_device_key(hass, call),
                call.data["room"],
                call.data["spot"],
                int(call.data.get("duration_seconds", 60)),
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from None
        return {"started": True, "room": call.data["room"]}

    admin(
        SERVICE_START_CALIBRATION,
        _start_calibration,
        schema=vol.Schema(
            {
                **_DEVICE_FIELDS,
                vol.Required("room"): cv.string,
                vol.Required("spot"): cv.string,
                vol.Optional("duration_seconds", default=60): vol.All(
                    vol.Coerce(int), vol.Range(min=10, max=180)
                ),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _stop_calibration(call: ServiceCall) -> dict:
        tracker = _manager(hass).room_tracker
        try:
            saved = await tracker.async_stop_capture(
                finish=bool(call.data.get("finish", False))
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from None
        return {"saved": saved}

    admin(
        SERVICE_STOP_CALIBRATION,
        _stop_calibration,
        schema=vol.Schema(
            {vol.Optional("finish", default=False): cv.boolean}
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _delete_session(call: ServiceCall) -> None:
        tracker = _manager(hass).room_tracker
        try:
            await tracker.async_delete_session(call.data["session_id"])
        except ValueError as err:
            raise ServiceValidationError(str(err)) from None

    admin(
        SERVICE_DELETE_CALIBRATION_SESSION,
        _delete_session,
        schema=vol.Schema({vol.Required("session_id"): cv.string}),
    )

    async def _refit(call: ServiceCall) -> dict:
        tracker = _manager(hass).room_tracker
        key = _resolve_device_key(hass, call)
        if key is None and not call.data.get("all_devices"):
            raise ServiceValidationError(
                "give a device, or all_devices: true to refit every "
                "tracked device"
            )
        try:
            return {"devices": tracker.refit(key)}
        except ValueError as err:
            raise ServiceValidationError(str(err)) from None

    admin(
        SERVICE_REFIT_CLASSIFIER,
        _refit,
        schema=vol.Schema(
            {
                **_DEVICE_FIELDS,
                vol.Optional("all_devices", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _import_map(call: ServiceCall) -> dict:
        tracker = _manager(hass).room_tracker
        try:
            return await tracker.async_import_map(
                call.data["map_json"],
                dry_run=bool(call.data.get("dry_run", True)),
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from None

    admin(
        SERVICE_IMPORT_MAP,
        _import_map,
        schema=vol.Schema(
            {
                vol.Required("map_json"): cv.string,
                vol.Optional("dry_run", default=True): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _export_map(call: ServiceCall) -> dict:
        tracker = _manager(hass).room_tracker
        try:
            return tracker.export_map()
        except ValueError as err:
            raise ServiceValidationError(str(err)) from None

    admin(
        SERVICE_EXPORT_MAP,
        _export_map,
        supports_response=SupportsResponse.ONLY,
    )

    async def _set_adjacency(call: ServiceCall) -> dict:
        tracker = _manager(hass).room_tracker
        try:
            await tracker.async_set_adjacency(
                call.data["area_a"],
                call.data["area_b"],
                adjacent=bool(call.data["adjacent"]),
                edge_type=call.data.get("edge_type", "unknown"),
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from None
        return tracker.get_adjacency()

    admin(
        SERVICE_SET_ADJACENCY,
        _set_adjacency,
        schema=vol.Schema(
            {
                vol.Required("area_a"): cv.string,
                vol.Required("area_b"): cv.string,
                vol.Required("adjacent"): cv.boolean,
                vol.Optional("edge_type", default="unknown"): vol.In(
                    [
                        "door",
                        "open",
                        "stair",
                        "stairs",
                        "hatch",
                        "elevator",
                        "exterior",
                        "virtual",
                        "unknown",
                    ]
                ),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _get_adjacency(call: ServiceCall) -> dict:
        return _manager(hass).room_tracker.get_adjacency()

    admin(
        SERVICE_GET_ADJACENCY,
        _get_adjacency,
        supports_response=SupportsResponse.ONLY,
    )

    async def _get_room_state(call: ServiceCall) -> dict:
        tracker = _manager(hass).room_tracker
        try:
            return tracker.get_room_state(_resolve_device_key(hass, call))
        except ValueError as err:
            raise ServiceValidationError(str(err)) from None

    admin(
        SERVICE_GET_ROOM_STATE,
        _get_room_state,
        schema=vol.Schema(_DEVICE_FIELDS),
        supports_response=SupportsResponse.ONLY,
    )

    async def _export_observations(call: ServiceCall) -> dict:
        tracker = _manager(hass).room_tracker
        return tracker.export_observations(
            _resolve_device_key(hass, call),
            fmt=call.data.get("format", "json"),
        )

    admin(
        SERVICE_EXPORT_OBSERVATIONS,
        _export_observations,
        schema=vol.Schema(
            {
                **_DEVICE_FIELDS,
                vol.Optional("format", default="json"): vol.In(
                    ["json", "jsonl"]
                ),
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )


    async def _ground_truth_label(call: ServiceCall) -> dict:
        tracker = _manager(hass).room_tracker
        try:
            return await tracker.async_ground_truth_label(
                {**call.data, "source": call.data.get("source", "service")})
        except ValueError as err:
            raise ServiceValidationError(str(err)) from None

    admin(
        SERVICE_GROUND_TRUTH_LABEL,
        _ground_truth_label,
        schema=vol.Schema(
            {
                vol.Optional("text"): cv.string,
                vol.Optional("room"): object,
                vol.Optional("devices"): [cv.string],
                vol.Optional("person"): cv.string,
                vol.Optional("source"): cv.string,
                vol.Optional("ts"): object,
                vol.Optional("note"): cv.string,
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )

    async def _ground_truth_report(call: ServiceCall) -> dict:
        return _manager(hass).room_tracker.ground_truth_report()

    admin(
        SERVICE_GROUND_TRUTH_REPORT,
        _ground_truth_report,
        schema=vol.Schema({}),
        supports_response=SupportsResponse.ONLY,
    )
    async def _ota_preflight(call: ServiceCall) -> dict:
        return await _manager(hass).ota.async_preflight(
            allow_degraded_bermuda=bool(
                call.data.get("allow_degraded_bermuda")),
            allow_no_rollback=bool(call.data.get("allow_no_rollback")),
        )

    admin(
        SERVICE_OTA_PREFLIGHT,
        _ota_preflight,
        schema=vol.Schema(
            {
                vol.Optional(
                    "allow_degraded_bermuda", default=False): cv.boolean,
                vol.Optional(
                    "allow_no_rollback", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )

    async def _ota_update(call: ServiceCall) -> dict:
        try:
            return await _manager(hass).ota.async_start(
                allow_degraded_bermuda=bool(
                    call.data.get("allow_degraded_bermuda")),
                allow_no_rollback=bool(
                    call.data.get("allow_no_rollback")),
                allow_plaintext=bool(call.data.get("allow_plaintext")),
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from None

    admin(
        SERVICE_OTA_UPDATE,
        _ota_update,
        schema=vol.Schema(
            {
                vol.Optional(
                    "allow_degraded_bermuda", default=False): cv.boolean,
                vol.Optional(
                    "allow_no_rollback", default=False): cv.boolean,
                vol.Optional(
                    "allow_plaintext", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _ota_fetch_release(call: ServiceCall) -> dict:
        try:
            return await _manager(hass).ota.async_fetch_release(
                repo=call.data.get("repo") or None,
                tag=call.data.get("tag") or None,
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from None

    admin(
        SERVICE_OTA_FETCH_RELEASE,
        _ota_fetch_release,
        schema=vol.Schema(
            {
                vol.Optional("repo"): cv.string,
                vol.Optional("tag"): cv.string,
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )
