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

from .const import DOMAIN, WS_ENROLLMENTS, WS_LOCATIONS, WS_START, WS_STATUS, WS_STOP
from .core import validate_start_request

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
