"""Admin-only websocket commands for the IRK Enrollment panel.

Payloads contain labels, dates, outcomes and states only. No IRK, no
device address, no key material is ever sent to the browser.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import (
    DOMAIN,
    WS_CALIBRATION,
    WS_CALIBRATION_CANCEL,
    WS_CALIBRATION_DELETE,
    WS_CALIBRATION_EXPORT,
    WS_CALIBRATION_IMPORT,
    WS_CALIBRATION_START,
    WS_ENROLLMENTS,
    WS_LOCATIONS,
    WS_START,
    WS_STATUS,
    WS_STOP,
)
from .core import validate_calibration_start, validate_start_request

_LOGGER = logging.getLogger(__name__)

_REGISTERED_KEY = f"{DOMAIN}_websocket_registered"


def _manager(hass: HomeAssistant):
    managers = hass.data.get(DOMAIN, {})
    if not managers:
        return None
    return next(iter(managers.values()))


@callback
def async_register_websocket(hass: HomeAssistant) -> None:
    """Register panel websocket commands once per HA run."""
    if hass.data.get(_REGISTERED_KEY):
        return
    websocket_api.async_register_command(hass, ws_status)
    websocket_api.async_register_command(hass, ws_start_ceremony)
    websocket_api.async_register_command(hass, ws_stop_ceremony)
    websocket_api.async_register_command(hass, ws_enrollments)
    websocket_api.async_register_command(hass, ws_locations)
    websocket_api.async_register_command(hass, ws_calibration)
    websocket_api.async_register_command(hass, ws_calibration_start)
    websocket_api.async_register_command(hass, ws_calibration_cancel)
    websocket_api.async_register_command(hass, ws_calibration_delete)
    websocket_api.async_register_command(hass, ws_calibration_export)
    websocket_api.async_register_command(hass, ws_calibration_import)
    hass.data[_REGISTERED_KEY] = True


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_STATUS})
@websocket_api.async_response
async def ws_status(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_set_up", "IRK Enrollment is not set up")
        return
    await manager.async_refresh_verification()
    connection.send_result(msg["id"], manager.status_payload())


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_START,
        vol.Required("person_label"): str,
        vol.Required("device_label"): str,
        vol.Required("profile"): str,
        vol.Required("consent_confirmed"): bool,
    }
)
@websocket_api.async_response
async def ws_start_ceremony(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_set_up", "IRK Enrollment is not set up")
        return
    try:
        person, device, profile = validate_start_request(msg)
        await manager.async_start_ceremony(person, device, profile)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], manager.status_payload())


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_STOP})
@websocket_api.async_response
async def ws_stop_ceremony(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_set_up", "IRK Enrollment is not set up")
        return
    await manager.async_stop_ceremony()
    connection.send_result(msg["id"], manager.status_payload())


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_ENROLLMENTS})
@websocket_api.async_response
async def ws_enrollments(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_set_up", "IRK Enrollment is not set up")
        return
    await manager.async_refresh_verification()
    connection.send_result(msg["id"], {"enrollments": manager.enrollment_rows()})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_LOCATIONS})
@websocket_api.async_response
async def ws_locations(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_set_up", "IRK Enrollment is not set up")
        return
    await manager.async_refresh_verification()
    connection.send_result(msg["id"], manager.locations_payload())


def _manager_or_error(hass, connection, msg):
    manager = _manager(hass)
    if manager is None:
        connection.send_error(
            msg["id"], "not_set_up", "IRK Enrollment is not set up"
        )
    return manager


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_CALIBRATION})
@websocket_api.async_response
async def ws_calibration(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(msg["id"], manager.calibration_payload())


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_CALIBRATION_START,
        vol.Required("device_index"): int,
        vol.Required("room"): str,
        vol.Required("spot"): str,
        vol.Optional("duration_seconds", default=60): int,
    }
)
@websocket_api.async_response
async def ws_calibration_start(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        index, room, spot, duration = validate_calibration_start(msg)
        await manager.room_tracker.async_start_capture(
            index, room, spot, duration
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], manager.calibration_payload())


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_CALIBRATION_CANCEL})
@websocket_api.async_response
async def ws_calibration_cancel(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        manager.room_tracker.cancel_capture()
        connection.send_result(msg["id"], manager.calibration_payload())


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_CALIBRATION_DELETE,
        vol.Required("session_id"): str,
    }
)
@websocket_api.async_response
async def ws_calibration_delete(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        await manager.room_tracker.async_delete_session(msg["session_id"])
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], manager.calibration_payload())


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_CALIBRATION_EXPORT})
@websocket_api.async_response
async def ws_calibration_export(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(
            msg["id"],
            {"calibration_json": manager.room_tracker.export_calibration()},
        )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_CALIBRATION_IMPORT,
        vol.Required("calibration_json"): str,
    }
)
@websocket_api.async_response
async def ws_calibration_import(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        await manager.room_tracker.async_import_calibration(
            msg["calibration_json"]
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], manager.calibration_payload())
