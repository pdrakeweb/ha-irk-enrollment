"""Diagnostics for IRK Enrollment, redacted by construction."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN, PARAMS_VERSION
from .core import redact


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict:
    manager = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    tracker = manager.room_tracker if manager else None
    return redact(
        {
            "entry_data": dict(entry.data),
            "entry_options": dict(entry.options),
            "pending_ceremony": manager.pending is not None if manager else None,
            "last_outcome": manager.last_outcome if manager else None,
            "record_count": len(manager.records) if manager else 0,
            "records": manager.records if manager else [],
            # Room triangulation shadow summary: counts and config
            # shape only. No MACs, entry ids, or room history.
            "room_triangulation": {
                "params_version": PARAMS_VERSION,
                "shadow": True,
                "tracked_devices": len(tracker.tracked_devices())
                if tracker
                else 0,
                "calibration_sessions": len(
                    tracker.calibration.get("sessions", [])
                )
                if tracker
                else 0,
                "selected_area_ids": tracker.locating.get(
                    "selected_area_ids", []
                )
                if tracker
                else [],
                "adjacency_edges": len(tracker.locating.get("adjacency", []))
                if tracker
                else 0,
                "confirmed_edges": sum(
                    1
                    for e in tracker.locating.get("adjacency", [])
                    if e.get("confirmed")
                )
                if tracker
                else 0,
                "proxy_locations": len(
                    tracker.locating.get("proxy_locations", [])
                )
                if tracker
                else 0,
                "has_house_map": tracker.house_map is not None
                if tracker
                else False,
                "enabled_entities_rollback_count": len(
                    tracker.enabled_entities
                )
                if tracker
                else 0,
                "observation_records": len(tracker.observation_log)
                if tracker
                else 0,
            },
        }
    )
