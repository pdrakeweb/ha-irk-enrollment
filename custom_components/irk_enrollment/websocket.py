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
    WS_FIND_DEVICES,
    WS_GUIDED,
    WS_GUIDED_ACTION,
    WS_GUIDED_EXPORT,
    WS_GUIDED_START,
    WS_GROUND_TRUTH,
    WS_GROUND_TRUTH_APPLY,
    WS_GROUND_TRUTH_LABEL,
    WS_CONFIRMATION,
    WS_CONFIRMATION_SAVE,
    WS_GROUND_TRUTH_REPORT,
    WS_GUIDED_THRESHOLDS,
    WS_LOCATING,
    WS_LOCATING_SAVE,
    WS_LOCATIONS,
    WS_MAP_EXPORT,
    WS_MAP_IMPORT,
    WS_NOTIFICATIONS,
    WS_NOTIFICATIONS_SAVE,
    WS_OTA_FETCH_RELEASE,
    WS_OTA_PREFLIGHT,
    WS_OTA_START,
    WS_OTA_STATUS,
    WS_PROXY_HEALTH,
    WS_ROOM_STATE,
    WS_SELF_CALIBRATION,
    WS_SELF_CALIBRATION_BATCH,
    WS_SELF_CALIBRATION_CLEAR,
    WS_SELF_CALIBRATION_PROMOTE,
    WS_SELF_CALIBRATION_SAVE,
    WS_START,
    WS_STATUS,
    WS_RETRY_VALIDATION,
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
    websocket_api.async_register_command(hass, ws_retry_validation)
    websocket_api.async_register_command(hass, ws_enrollments)
    websocket_api.async_register_command(hass, ws_locations)
    websocket_api.async_register_command(hass, ws_calibration)
    websocket_api.async_register_command(hass, ws_calibration_start)
    websocket_api.async_register_command(hass, ws_calibration_cancel)
    websocket_api.async_register_command(hass, ws_calibration_delete)
    websocket_api.async_register_command(hass, ws_calibration_export)
    websocket_api.async_register_command(hass, ws_calibration_import)
    websocket_api.async_register_command(hass, ws_locating)
    websocket_api.async_register_command(hass, ws_locating_save)
    websocket_api.async_register_command(hass, ws_map_export)
    websocket_api.async_register_command(hass, ws_map_import)
    websocket_api.async_register_command(hass, ws_room_state)
    websocket_api.async_register_command(hass, ws_proxy_health)
    websocket_api.async_register_command(hass, ws_find_devices)
    websocket_api.async_register_command(hass, ws_notifications)
    websocket_api.async_register_command(hass, ws_notifications_save)
    websocket_api.async_register_command(hass, ws_guided)
    websocket_api.async_register_command(hass, ws_guided_start)
    websocket_api.async_register_command(hass, ws_guided_action)
    websocket_api.async_register_command(hass, ws_guided_thresholds)
    websocket_api.async_register_command(hass, ws_guided_export)
    websocket_api.async_register_command(hass, ws_self_calibration)
    websocket_api.async_register_command(hass, ws_self_calibration_save)
    websocket_api.async_register_command(hass, ws_self_calibration_batch)
    websocket_api.async_register_command(hass, ws_self_calibration_promote)
    websocket_api.async_register_command(hass, ws_self_calibration_clear)
    websocket_api.async_register_command(hass, ws_ground_truth)
    websocket_api.async_register_command(hass, ws_ground_truth_label)
    websocket_api.async_register_command(hass, ws_ground_truth_report)
    websocket_api.async_register_command(hass, ws_ground_truth_apply)
    websocket_api.async_register_command(hass, ws_confirmation)
    websocket_api.async_register_command(hass, ws_confirmation_save)
    websocket_api.async_register_command(hass, ws_ota_status)
    websocket_api.async_register_command(hass, ws_ota_preflight)
    websocket_api.async_register_command(hass, ws_ota_start)
    websocket_api.async_register_command(hass, ws_ota_fetch_release)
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
@websocket_api.websocket_command({vol.Required("type"): WS_RETRY_VALIDATION})
@websocket_api.async_response
async def ws_retry_validation(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    manager = _manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_set_up", "IRK Enrollment is not set up")
        return
    try:
        await manager.async_retry_validation()
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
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


# -- Room triangulation wizard / shadow payloads -------------------------
# Contract for the panel (all admin-only, no MAC/IRK/entry id):
#   irk_enrollment/locating        -> locating_payload (see tracker)
#   irk_enrollment/locating_save   {config: {...}} -> locating_payload
#   irk_enrollment/map_export      -> {map, map_json, source}
#   irk_enrollment/map_import      {map_json, dry_run} -> diff/report
#   irk_enrollment/room_state      -> {devices: [shadow rows]}
#   irk_enrollment/proxy_health    -> {proxies: [health rows]}


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_LOCATING})
@websocket_api.async_response
async def ws_locating(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(
            msg["id"], manager.room_tracker.locating_payload()
        )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_LOCATING_SAVE,
        vol.Required("config"): dict,
    }
)
@websocket_api.async_response
async def ws_locating_save(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        payload = await manager.room_tracker.async_save_locating_config(
            msg["config"]
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], payload)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_MAP_EXPORT})
@websocket_api.async_response
async def ws_map_export(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        connection.send_result(msg["id"], manager.room_tracker.export_map())
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_MAP_IMPORT,
        vol.Required("map_json"): str,
        vol.Optional("dry_run", default=True): bool,
    }
)
@websocket_api.async_response
async def ws_map_import(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        result = await manager.room_tracker.async_import_map(
            msg["map_json"], dry_run=bool(msg.get("dry_run", True))
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_ROOM_STATE})
@websocket_api.async_response
async def ws_room_state(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(
            msg["id"], manager.room_tracker.get_room_state()
        )


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_PROXY_HEALTH})
@websocket_api.async_response
async def ws_proxy_health(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(
            msg["id"], manager.room_tracker.proxy_health_payload()
        )


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_FIND_DEVICES})
@websocket_api.async_response
async def ws_find_devices(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        await manager.async_refresh_verification()
        connection.send_result(msg["id"], manager.find_devices_payload())


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_NOTIFICATIONS})
@websocket_api.async_response
async def ws_notifications(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        payload = manager.notifications.payload()
        payload["default_off"] = True
        connection.send_result(msg["id"], payload)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_NOTIFICATIONS_SAVE,
        vol.Required("rules"): list,
    }
)
@websocket_api.async_response
async def ws_notifications_save(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        payload = await manager.notifications.async_save(msg["rules"])
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    payload["default_off"] = True
    connection.send_result(msg["id"], payload)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_GUIDED})
@websocket_api.async_response
async def ws_guided(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(msg["id"], manager.room_tracker.guided_payload())


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_GUIDED_START,
        vol.Required("run_type"): str,
        vol.Optional("device_index", default=0): int,
        vol.Optional("device_indexes"): list,
        vol.Optional("area_ids"): list,
        vol.Optional("spots"): list,
        vol.Optional("duration_seconds"): int,
        vol.Optional("settle_seconds"): int,
        vol.Optional("start_area_id"): str,
        vol.Optional("dwell_seconds"): int,
        vol.Optional("carry"): str,
        vol.Optional("door"): str,
        vol.Optional("pass_label"): str,
        vol.Optional("repeat_reverse"): bool,
    }
)
@websocket_api.async_response
async def ws_guided_start(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        payload = await manager.room_tracker.async_start_guided(msg)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], payload)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_GUIDED_ACTION,
        vol.Required("action"): str,
        vol.Optional("run_id"): str,
    }
)
@websocket_api.async_response
async def ws_guided_action(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        payload = await manager.room_tracker.async_guided_action(msg)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], payload)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_GUIDED_THRESHOLDS,
        vol.Required("thresholds"): dict,
    }
)
@websocket_api.async_response
async def ws_guided_thresholds(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        payload = await manager.room_tracker.async_save_guided_thresholds(
            msg["thresholds"]
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], payload)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_GUIDED_EXPORT,
        vol.Optional("run_id"): str,
    }
)
@websocket_api.async_response
async def ws_guided_export(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        connection.send_result(
            msg["id"], manager.room_tracker.export_guided(msg.get("run_id"))
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))


# -- Self-reinforcing calibration (shadow pseudo-labels) -----------------


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_SELF_CALIBRATION})
@websocket_api.async_response
async def ws_self_calibration(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(
            msg["id"], manager.room_tracker.self_calibration_payload()
        )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_SELF_CALIBRATION_SAVE,
        vol.Required("settings"): dict,
    }
)
@websocket_api.async_response
async def ws_self_calibration_save(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        result = await manager.room_tracker.async_self_save_settings(
            msg["settings"]
        )
        connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): WS_SELF_CALIBRATION_BATCH}
)
@websocket_api.async_response
async def ws_self_calibration_batch(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(
            msg["id"], await manager.room_tracker.async_self_batch()
        )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_SELF_CALIBRATION_PROMOTE,
        vol.Required("batch_id"): str,
    }
)
@websocket_api.async_response
async def ws_self_calibration_promote(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        result = await manager.room_tracker.async_self_promote(msg["batch_id"])
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): WS_SELF_CALIBRATION_CLEAR}
)
@websocket_api.async_response
async def ws_self_calibration_clear(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(
            msg["id"], await manager.room_tracker.async_self_clear()
        )


# -- Ground-truth labels (Pete Dec 16 2026) ------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_GROUND_TRUTH})
@websocket_api.async_response
async def ws_ground_truth(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(
            msg["id"], manager.room_tracker.ground_truth_payload())


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_GROUND_TRUTH_LABEL,
        vol.Optional("text"): str,
        vol.Optional("room"): object,
        vol.Optional("devices"): [str],
        vol.Optional("person"): str,
        vol.Optional("source"): str,
        vol.Optional("ts"): object,
        vol.Optional("note"): str,
    }
)
@websocket_api.async_response
async def ws_ground_truth_label(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        result = await manager.room_tracker.async_ground_truth_label(msg)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_GROUND_TRUTH_REPORT})
@websocket_api.async_response
async def ws_ground_truth_report(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(
            msg["id"], manager.room_tracker.ground_truth_report())


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_GROUND_TRUTH_APPLY,
        vol.Required("suggestions"): [dict],
        vol.Required("approved"): bool,
    }
)
@websocket_api.async_response
async def ws_ground_truth_apply(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        result = await manager.room_tracker.async_ground_truth_apply(
            msg["suggestions"], approved=msg["approved"])
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_CONFIRMATION})
@websocket_api.async_response
async def ws_confirmation(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        payload = manager.confirmation.payload()
        payload["notify_services"] = manager.notifications.payload()[
            "notify_services"]
        connection.send_result(msg["id"], payload)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): WS_CONFIRMATION_SAVE,
     vol.Required("settings"): dict})
@websocket_api.async_response
async def ws_confirmation_save(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        payload = await manager.confirmation.async_save(msg["settings"])
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    payload["notify_services"] = manager.notifications.payload()[
        "notify_services"]
    connection.send_result(msg["id"], payload)


# -- Stage 2 slot-aware station OTA (admin only) -------------------------
# Status/preflight payloads carry build ids, hashes, sizes and check
# results only. The station API key never reaches the browser.


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_OTA_STATUS})
@websocket_api.async_response
async def ws_ota_status(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(msg["id"], await manager.ota.async_status())


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_OTA_PREFLIGHT,
        vol.Optional("allow_degraded_bermuda", default=False): bool,
        vol.Optional("allow_no_rollback", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_ota_preflight(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is not None:
        connection.send_result(
            msg["id"],
            await manager.ota.async_preflight(
                allow_degraded_bermuda=bool(
                    msg.get("allow_degraded_bermuda")),
                allow_no_rollback=bool(msg.get("allow_no_rollback")),
            ),
        )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_OTA_START,
        vol.Optional("allow_degraded_bermuda", default=False): bool,
        vol.Optional("allow_no_rollback", default=False): bool,
        vol.Optional("allow_plaintext", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_ota_start(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        result = await manager.ota.async_start(
            allow_degraded_bermuda=bool(
                msg.get("allow_degraded_bermuda")),
            allow_no_rollback=bool(msg.get("allow_no_rollback")),
            allow_plaintext=bool(msg.get("allow_plaintext")),
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_OTA_FETCH_RELEASE,
        vol.Optional("repo"): str,
        vol.Optional("tag"): str,
    }
)
@websocket_api.async_response
async def ws_ota_fetch_release(hass, connection, msg) -> None:
    manager = _manager_or_error(hass, connection, msg)
    if manager is None:
        return
    try:
        result = await manager.ota.async_fetch_release(
            repo=msg.get("repo") or None,
            tag=msg.get("tag") or None,
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_request", str(err))
        return
    connection.send_result(msg["id"], result)
