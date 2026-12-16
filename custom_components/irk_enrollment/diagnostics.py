"""Diagnostics for IRK Enrollment, redacted by construction."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .core import redact


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict:
    manager = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    return redact(
        {
            "entry_data": dict(entry.data),
            "entry_options": dict(entry.options),
            "pending_ceremony": manager.pending is not None if manager else None,
            "last_outcome": manager.last_outcome if manager else None,
            "record_count": len(manager.records) if manager else 0,
            "records": manager.records if manager else [],
        }
    )
