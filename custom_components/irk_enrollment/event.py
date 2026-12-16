"""Room-transition shadow event entity, per tracked device.

One event entity, three mutually exclusive event types --
``entered`` (unknown -> room, incl. initial acquisition),
``exited`` (room -> outside/unseen), ``transition`` (room -> room)
-- fired only on confirmed-room change from the HMM event layer
(entry >= 0.75 held 15 s, minimum dwell 45 s), never on raw belief
crossings. The identical payload mirrors on the
``irk_enrollment_event`` bus event; trigger on one route, not both,
or dedupe on ``transition_id``. Payloads carry ``shadow: true`` /
``experimental: true`` and confidence as percent plus
``confidence_probability`` (0..1), so the unit is never ambiguous.
"""

from __future__ import annotations

from homeassistant.components.event import EventEntity

from .room_entities import RoomEntity, platform_setup


class RoomTransitionEvent(RoomEntity, EventEntity):
    _attr_event_types = ["entered", "exited", "transition"]

    def __init__(self, tracker, device) -> None:
        super().__init__(tracker, device, "room_transition")

    def _apply(self, shadow, event, *, force=False) -> None:
        if not event:
            return
        # EventEntity records the payload as state attributes.
        self._trigger_event(event["event_kind"], dict(event))
        self.async_write_ha_state()


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    def build(tracker, device):
        return [RoomTransitionEvent(tracker, device)]

    platform_setup(hass, entry, async_add_entities, build)
