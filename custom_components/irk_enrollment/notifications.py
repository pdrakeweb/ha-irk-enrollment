"""Room-by-room notifications: pure rule logic + HA manager.

Default OFF: every rule is created ``enabled: False`` unless the user
explicitly enables it, and the seeded example rule is disabled with
no notify targets (unarmed). Nothing in this module sends unless an
enabled rule matches a confirmed room transition (bus event) or a
confirmed-room dwell (60 s tick over ``room_tracker.get_room_state``).

Rule schema (cleaned shape returned by :func:`validate_rules`)::

    {"id": str,                     # generated when missing/empty
     "name": str,
     "enabled": bool,               # default False
     "person_label": str,           # "" = any person
     "device_label": str,           # "" = any device
     "room": str,                   # HA area name, e.g. "Kitchen"
     "trigger": "enter"|"exit"|"dwell",
     "dwell_minutes": int,          # 1..1440, default 30
     "quiet_start": "HH:MM"|"",     # "" = no quiet hours (pair)
     "quiet_end": "HH:MM"|"",       # may wrap midnight
     "notify_targets": [str],       # HA notify service names,
                                    # e.g. "mobile_app_pixel"
     "cooldown_minutes": int}       # 0..1440, default 60

Integration API for the parent (websocket / init / panel):

- ``mgr = NotificationManager(hass, manager_ref_getter)`` where
  ``manager_ref_getter()`` returns the ``EnrollmentManager`` (or
  ``None`` before setup); the manager reads
  ``manager.room_tracker.get_room_state()`` for dwell checks. A
  room tracker returned directly is also accepted.
- ``await mgr.async_load()`` once at setup. First run (nothing
  stored) seeds :func:`example_rules`; a stored empty list stays
  empty (deleting every rule does not resurrect the example).
- ``await mgr.async_start()`` registers the ``BUS_EVENT`` bus
  listener and the 60 s dwell tick; ``mgr.async_stop()`` (sync,
  like ``RoomTracker.async_stop``) unregisters both. Both are
  idempotent.
- ``mgr.payload()`` -> ``{"rules": [...], "notify_services": [...]}``
  where ``notify_services`` is the sorted list of service names in
  the HA ``notify`` domain, excluding ``send_message`` (the
  entity-based service, which needs an entity target rather than
  title/message). ``persistent_notification`` is a separate domain,
  so it never appears here.
- ``await mgr.async_save(rules)`` validates (``ValueError`` on bad
  input), persists to the HA Store, and returns ``mgr.payload()``.
- Pure helpers: :func:`validate_rules`, :func:`match_transition`,
  :func:`dwell_due`, :func:`in_quiet_hours`, :func:`example_rules`.

Semantics worth knowing:

- Quiet hours are local wall-clock, start inclusive, end exclusive,
  and may wrap midnight (``22:00``-``07:00``). Enter/exit events
  inside quiet hours are dropped, not delayed. A dwell that comes
  due inside quiet hours is suppressed for that continuous stay
  (no stale morning alert); a dwell blocked only by cooldown fires
  once the cooldown expires if the device is still in the room.
- Cooldown is per rule + device (``device_ref`` when present, else
  person/device labels), so one person entering does not suppress
  another person's alert under an any-person rule.
- Dwell fires once per continuous confirmed stay in the room;
  leaving and re-entering starts a new stay. Dwell start and
  last-fired times are in-memory only: after a restart, dwell
  timing restarts from the first tick observation (a dwell alert
  can be delayed by a restart, never made spurious), and cooldowns
  reset.
- A rule with no ``notify_targets`` never sends and does not
  consume its cooldown.
"""

from __future__ import annotations

import copy
import logging
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping, Optional

try:  # package import inside HA; plain import in offline tests
    from .const import BUS_EVENT
except Exception:  # pragma: no cover - offline fallback
    try:
        from const import BUS_EVENT  # type: ignore[no-redef]
    except Exception:
        BUS_EVENT = "irk_enrollment_event"  # type: ignore[no-redef]

try:
    from homeassistant.core import callback
except Exception:  # pragma: no cover - no HA in offline tests

    def callback(func):  # type: ignore[no-redef]
        return func


try:
    from homeassistant.helpers.storage import Store
except Exception:  # pragma: no cover - no HA in offline tests
    Store = None  # type: ignore[assignment]

try:
    from homeassistant.helpers.event import async_track_time_interval
except Exception:  # pragma: no cover - no HA in offline tests
    async_track_time_interval = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)

NOTIFICATIONS_STORAGE_KEY = "irk_enrollment.notifications"
NOTIFICATIONS_STORAGE_VERSION = 1
MAX_RULES = 50
MAX_NOTIFY_TARGETS = 10
TRIGGERS = ("enter", "exit", "dwell")
DEFAULT_DWELL_MINUTES = 30
DEFAULT_COOLDOWN_MINUTES = 60
DWELL_TICK_SECONDS = 60

_TARGET_RE = re.compile(r"^[a-z0-9_]+$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")
_TIME_RE = re.compile(r"^(\d{1,2}):([0-5]\d)$")
_MAX_TEXT = 120
# Entity-based notify service; takes an entity target, not the
# title/message shape this module sends.
_EXCLUDED_NOTIFY_SERVICES = frozenset({"send_message"})

__all__ = [
    "BUS_EVENT",
    "DWELL_TICK_SECONDS",
    "MAX_RULES",
    "NOTIFICATIONS_STORAGE_KEY",
    "NOTIFICATIONS_STORAGE_VERSION",
    "TRIGGERS",
    "NotificationManager",
    "build_message",
    "dwell_due",
    "example_rules",
    "in_quiet_hours",
    "match_dwell",
    "match_transition",
    "parse_hhmm",
    "validate_rule",
    "validate_rules",
]


# -- pure validation ---------------------------------------------------


def parse_hhmm(value: Any) -> Optional[int]:
    """Minutes since midnight for ``HH:MM``; ``None`` for empty.

    Raises ``ValueError`` for anything that is not a valid 24-hour
    ``H:MM``/``HH:MM`` time (``None`` and ``""`` mean unset).
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"quiet time must be HH:MM, got {value!r}")
    text = value.strip()
    if not text:
        return None
    match = _TIME_RE.match(text)
    if not match or int(match.group(1)) > 23:
        raise ValueError(f"quiet time must be HH:MM, got {value!r}")
    return int(match.group(1)) * 60 + int(match.group(2))


def _format_hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _clean_text(value: Any, field: str, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    text = value.strip()
    if required and not text:
        raise ValueError(f"{field} is required")
    if len(text) > _MAX_TEXT:
        raise ValueError(f"{field} is too long (max {_MAX_TEXT} characters)")
    return text


def _clean_minutes(value: Any, field: str, low: int, high: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer {low}-{high}")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        value = int(value.strip())
    if not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{field} must be an integer {low}-{high}")
    return value


def validate_rule(rule: Any) -> dict:
    """Clean one rule dict; ``ValueError`` on any invalid field.

    Unknown keys are dropped. Missing fields take the defaults in
    the module docstring (notably ``enabled: False``).
    """
    if not isinstance(rule, Mapping):
        raise ValueError("each notification rule must be an object")

    rule_id = rule.get("id")
    if rule_id is None or (isinstance(rule_id, str) and not rule_id.strip()):
        rule_id = uuid.uuid4().hex[:12]
    elif not isinstance(rule_id, str) or not _ID_RE.match(rule_id.strip()):
        raise ValueError(f"invalid rule id: {rule_id!r}")
    else:
        rule_id = rule_id.strip()
    if len(rule_id) > 64:
        raise ValueError("rule id is too long (max 64 characters)")

    enabled = rule.get("enabled", False)
    if isinstance(enabled, int) and not isinstance(enabled, bool):
        if enabled not in (0, 1):
            raise ValueError("enabled must be a boolean")
        enabled = bool(enabled)
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")

    trigger = rule.get("trigger", "enter")
    if trigger not in TRIGGERS:
        raise ValueError(
            f"trigger must be one of {', '.join(TRIGGERS)}, got {trigger!r}"
        )

    room = _clean_text(rule.get("room"), "room", required=True)
    name = _clean_text(rule.get("name"), "name") or f"{room} {trigger}"

    quiet_start = parse_hhmm(rule.get("quiet_start"))
    quiet_end = parse_hhmm(rule.get("quiet_end"))
    if (quiet_start is None) != (quiet_end is None):
        raise ValueError("quiet_start and quiet_end must be set together")
    if quiet_start is not None and quiet_start == quiet_end:
        raise ValueError("quiet_start and quiet_end must differ")

    targets_raw = rule.get("notify_targets") or []
    if isinstance(targets_raw, str) or not isinstance(
        targets_raw, (list, tuple)
    ):
        raise ValueError("notify_targets must be a list of service names")
    targets: list[str] = []
    for target in targets_raw:
        if not isinstance(target, str) or not _TARGET_RE.match(
            target.strip()
        ):
            raise ValueError(
                "notify target must be a notify service name like "
                f"'mobile_app_pixel', got {target!r}"
            )
        cleaned = target.strip()
        if cleaned not in targets:
            targets.append(cleaned)
    if len(targets) > MAX_NOTIFY_TARGETS:
        raise ValueError(
            f"at most {MAX_NOTIFY_TARGETS} notify targets per rule"
        )

    return {
        "id": rule_id,
        "name": name,
        "enabled": enabled,
        "person_label": _clean_text(rule.get("person_label"), "person_label"),
        "device_label": _clean_text(rule.get("device_label"), "device_label"),
        "room": room,
        "trigger": trigger,
        "dwell_minutes": _clean_minutes(
            rule.get("dwell_minutes", DEFAULT_DWELL_MINUTES),
            "dwell_minutes",
            1,
            1440,
        ),
        "quiet_start": (
            _format_hhmm(quiet_start) if quiet_start is not None else ""
        ),
        "quiet_end": _format_hhmm(quiet_end) if quiet_end is not None else "",
        "notify_targets": targets,
        "cooldown_minutes": _clean_minutes(
            rule.get("cooldown_minutes", DEFAULT_COOLDOWN_MINUTES),
            "cooldown_minutes",
            0,
            1440,
        ),
    }


def validate_rules(rules: Any) -> list[dict]:
    """Clean a rule list; ``ValueError`` on invalid input.

    At most :data:`MAX_RULES` rules; rule ids must be unique.
    """
    if isinstance(rules, (str, Mapping)) or not isinstance(
        rules, (list, tuple)
    ):
        raise ValueError("rules must be a list")
    if len(rules) > MAX_RULES:
        raise ValueError(f"at most {MAX_RULES} notification rules")
    cleaned = [validate_rule(rule) for rule in rules]
    seen: set[str] = set()
    for rule in cleaned:
        if rule["id"] in seen:
            raise ValueError(f"duplicate rule id: {rule['id']}")
        seen.add(rule["id"])
    return cleaned


def example_rules() -> list[dict]:
    """One disabled, target-less example rule (unarmed)."""
    return validate_rules(
        [
            {
                "id": "example_kitchen_enter",
                "name": "Example: entered Kitchen",
                "enabled": False,
                "person_label": "",
                "device_label": "",
                "room": "Kitchen",
                "trigger": "enter",
                "dwell_minutes": DEFAULT_DWELL_MINUTES,
                "quiet_start": "22:00",
                "quiet_end": "07:00",
                "notify_targets": [],
                "cooldown_minutes": DEFAULT_COOLDOWN_MINUTES,
            }
        ]
    )


# -- pure matching -----------------------------------------------------


def in_quiet_hours(now: datetime, quiet_start: Any, quiet_end: Any) -> bool:
    """True when local ``now`` is inside the quiet window.

    Start inclusive, end exclusive; windows may wrap midnight.
    Unset or equal start/end means no quiet hours. Invalid times
    raise ``ValueError`` (validated rules never carry them).
    """
    start = parse_hhmm(quiet_start)
    end = parse_hhmm(quiet_end)
    if start is None or end is None or start == end:
        return False
    minute = now.hour * 60 + now.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def _labels_match(rule: Mapping, person_label: Any, device_label: Any) -> bool:
    wanted_person = str(rule.get("person_label") or "").strip()
    wanted_device = str(rule.get("device_label") or "").strip()
    if wanted_person and wanted_person != str(person_label or "").strip():
        return False
    if wanted_device and wanted_device != str(device_label or "").strip():
        return False
    return True


def _cooldown_ok(rule: Mapping, now: datetime, last_fired: Any) -> bool:
    cooldown = rule.get("cooldown_minutes", DEFAULT_COOLDOWN_MINUTES)
    if not cooldown or last_fired is None:
        return True
    try:
        elapsed = now.timestamp() - float(last_fired)
    except (TypeError, ValueError):
        return True
    return elapsed >= float(cooldown) * 60


def _common_ok(
    rule: Mapping,
    person_label: Any,
    device_label: Any,
    now: datetime,
    last_fired: Any,
) -> bool:
    return bool(
        rule.get("enabled")
        and _labels_match(rule, person_label, device_label)
        and not in_quiet_hours(
            now, rule.get("quiet_start"), rule.get("quiet_end")
        )
        and _cooldown_ok(rule, now, last_fired)
    )


def match_transition(
    rule: Mapping,
    event: Mapping,
    now: datetime,
    last_fired: Optional[float] = None,
) -> bool:
    """True when a confirmed transition fires an enter/exit rule.

    ``event`` carries ``person_label``, ``device_label``,
    ``from_room`` and ``to_room`` (area names, ``None`` for
    outside/unseen) as published on ``BUS_EVENT``. ``now`` is a
    local datetime (quiet hours are wall-clock); ``last_fired`` is
    the epoch of this rule+device's last notification, or ``None``.
    Dwell rules never match a transition; see :func:`dwell_due`.
    """
    trigger = rule.get("trigger")
    room = str(rule.get("room") or "").strip()
    if trigger == "enter":
        moved = event.get("to_room") == room and event.get("from_room") != room
    elif trigger == "exit":
        moved = (
            event.get("from_room") == room and event.get("to_room") != room
        )
    else:
        return False
    if not moved:
        return False
    return _common_ok(
        rule,
        event.get("person_label"),
        event.get("device_label"),
        now,
        last_fired,
    )


def dwell_due(
    rule: Mapping,
    dwell_start_epoch: Optional[float],
    now: datetime,
    last_fired: Optional[float] = None,
    *,
    person_label: str = "",
    device_label: str = "",
    current_room: Optional[str] = None,
) -> bool:
    """True when a dwell rule is due for one continuous stay.

    ``dwell_start_epoch`` is when the device's confirmed room
    became the rule's room. ``current_room``, when given, must
    still equal the rule's room.
    """
    if rule.get("trigger") != "dwell" or dwell_start_epoch is None:
        return False
    room = str(rule.get("room") or "").strip()
    if current_room is not None and current_room != room:
        return False
    dwell_minutes = rule.get("dwell_minutes", DEFAULT_DWELL_MINUTES)
    if now.timestamp() - float(dwell_start_epoch) < float(dwell_minutes) * 60:
        return False
    return _common_ok(rule, person_label, device_label, now, last_fired)


match_dwell = dwell_due


def build_message(
    rule: Mapping,
    *,
    person_label: str = "",
    device_label: str = "",
    from_room: Optional[str] = None,
    to_room: Optional[str] = None,
) -> tuple[str, str]:
    """(title, message) for a firing rule. Title is the rule name."""
    room = str(rule.get("room") or "").strip()
    who = str(person_label or "").strip() or str(device_label or "").strip()
    who = who or "Someone"
    trigger = rule.get("trigger")
    if trigger == "exit":
        message = f"{who} left {room}"
        if to_room and to_room != room:
            message += f" for {to_room}"
        message += "."
    elif trigger == "dwell":
        minutes = rule.get("dwell_minutes", DEFAULT_DWELL_MINUTES)
        message = f"{who} has been in {room} for {minutes} minutes."
    else:
        message = f"{who} entered {room}."
    title = str(rule.get("name") or "").strip() or message
    return title, message


# -- HA manager --------------------------------------------------------


class _MemoryStore:
    """Store stand-in when HA is absent (offline tests only).

    In HA the real ``Store`` import always succeeds, so this never
    backs production persistence.
    """

    def __init__(self, hass: Any) -> None:
        self._hass = hass

    async def async_load(self) -> Any:
        data = getattr(self._hass, "_store_data", None)
        return data.get(NOTIFICATIONS_STORAGE_KEY) if isinstance(
            data, dict
        ) else None

    async def async_save(self, data: Any) -> None:
        store_data = getattr(self._hass, "_store_data", None)
        if isinstance(store_data, dict):
            store_data[NOTIFICATIONS_STORAGE_KEY] = data


class NotificationManager:
    """Persisted rules + bus listener + dwell tick + notify sends."""

    def __init__(
        self,
        hass: Any,
        manager_ref_getter: Callable[[], Any],
        *,
        store: Any = None,
        now_fn: Optional[Callable[[], datetime]] = None,
        track_interval_fn: Optional[Callable] = None,
    ) -> None:
        self.hass = hass
        self._manager_ref_getter = manager_ref_getter
        if store is not None:
            self.store = store
        elif Store is not None:
            self.store = Store(
                hass,
                NOTIFICATIONS_STORAGE_VERSION,
                NOTIFICATIONS_STORAGE_KEY,
            )
        else:  # pragma: no cover - offline only
            self.store = _MemoryStore(hass)
        self._now_fn = now_fn or (lambda: datetime.now().astimezone())
        self._track_interval_fn = track_interval_fn or async_track_time_interval
        self.rules: list[dict] = []
        self._last_fired: dict[str, float] = {}
        # identity -> {"room", "since", "handled": {rule_id}}
        self._dwell: dict[str, dict] = {}
        self._unsubs: list[Callable[[], None]] = []
        self._started = False

    # -- persistence / payload ----------------------------------------

    async def async_load(self) -> None:
        data = await self.store.async_load()
        if data is None:
            self.rules = example_rules()
            return
        raw = data.get("rules") if isinstance(data, Mapping) else data
        try:
            self.rules = validate_rules(raw)
        except ValueError:
            _LOGGER.warning(
                "Stored notification rules invalid; seeding disabled example"
            )
            self.rules = example_rules()

    def payload(self) -> dict:
        return {
            "rules": copy.deepcopy(self.rules),
            "notify_services": self._notify_services(),
        }

    def _notify_services(self) -> list[str]:
        services = getattr(self.hass, "services", None)
        async_services = getattr(services, "async_services", None)
        if async_services is None:
            return []
        try:
            domains = async_services() or {}
        except Exception:  # discovery must not break the panel payload
            _LOGGER.exception("notify service discovery failed")
            return []
        notify = domains.get("notify") or {}
        names = notify.keys() if isinstance(notify, Mapping) else notify
        return sorted(
            name
            for name in names
            if isinstance(name, str)
            and _TARGET_RE.match(name)
            and name not in _EXCLUDED_NOTIFY_SERVICES
        )

    async def async_save(self, rules: Any) -> dict:
        """Validate, persist, and return :meth:`payload`."""
        cleaned = validate_rules(rules)
        self.rules = cleaned
        live_ids = {rule["id"] for rule in cleaned}
        self._last_fired = {
            key: stamp
            for key, stamp in self._last_fired.items()
            if key.split("|", 1)[0] in live_ids
        }
        for episode in self._dwell.values():
            episode["handled"] &= live_ids
        await self.store.async_save(
            {"version": NOTIFICATIONS_STORAGE_VERSION, "rules": cleaned}
        )
        return self.payload()

    # -- lifecycle ------------------------------------------------------

    async def async_start(self) -> None:
        if self._started:
            return
        self._started = True
        self._unsubs.append(
            self.hass.bus.async_listen(BUS_EVENT, self._handle_bus_event)
        )
        if self._track_interval_fn is not None:
            self._unsubs.append(
                self._track_interval_fn(
                    self.hass,
                    self._async_dwell_tick,
                    timedelta(seconds=DWELL_TICK_SECONDS),
                )
            )
        # Seed dwell episodes now so timing starts at startup, not
        # at the first tick a minute later.
        self._refresh_dwell_episodes(self._now_fn())

    def async_stop(self) -> None:
        for unsub in self._unsubs:
            try:
                unsub()
            except Exception:  # one bad unsub must not strand the rest
                _LOGGER.exception("notification unsubscribe failed")
        self._unsubs = []
        self._started = False

    # -- transition events ----------------------------------------------

    @callback
    def _handle_bus_event(self, event: Any) -> None:
        data = getattr(event, "data", event)
        if isinstance(data, Mapping):
            self.hass.async_create_task(self.async_handle_event(dict(data)))

    async def async_handle_event(self, event: Mapping) -> list[str]:
        """Fire enter/exit rules matching one transition event.

        Returns the ids of rules that sent at least one
        notification.
        """
        now = self._now_fn()
        fired: list[str] = []
        for rule in list(self.rules):
            key = self._fired_key(rule, event)
            if not match_transition(
                rule, event, now, self._last_fired.get(key)
            ):
                continue
            title, message = build_message(
                rule,
                person_label=event.get("person_label") or "",
                device_label=event.get("device_label") or "",
                from_room=event.get("from_room"),
                to_room=event.get("to_room"),
            )
            if await self._async_send(rule, title, message):
                self._last_fired[key] = now.timestamp()
                fired.append(rule["id"])
        return fired

    # -- dwell tick -------------------------------------------------------

    def _room_tracker(self) -> Any:
        getter = self._manager_ref_getter
        manager = getter() if callable(getter) else getter
        if manager is None:
            return None
        tracker = getattr(manager, "room_tracker", None)
        if tracker is not None:
            return tracker
        if hasattr(manager, "get_room_state"):
            return manager
        return None

    def _refresh_dwell_episodes(self, now: datetime) -> list[dict]:
        """Sync dwell episodes with confirmed rooms; return devices."""
        tracker = self._room_tracker()
        if tracker is None:
            return []
        try:
            state = tracker.get_room_state() or {}
        except Exception:  # a tracker hiccup must not kill the tick
            _LOGGER.exception("get_room_state failed in dwell tick")
            return []
        devices = [
            row for row in state.get("devices", []) if isinstance(row, Mapping)
        ]
        seen: set[str] = set()
        for row in devices:
            identity = self._identity(row)
            seen.add(identity)
            room = row.get("confirmed_room")
            episode = self._dwell.get(identity)
            if not room:
                self._dwell.pop(identity, None)
            elif episode is None or episode["room"] != room:
                self._dwell[identity] = {
                    "room": room,
                    "since": now.timestamp(),
                    "handled": set(),
                }
        for identity in list(self._dwell):
            if identity not in seen:
                del self._dwell[identity]
        return devices

    async def _async_dwell_tick(self, now: Optional[datetime] = None) -> None:
        # HA's interval helper passes UTC; quiet hours are local.
        local_now = (
            now.astimezone() if now is not None and now.tzinfo else now
        ) or self._now_fn()
        await self.async_dwell_tick(local_now)

    async def async_dwell_tick(
        self, now: Optional[datetime] = None
    ) -> list[str]:
        """One dwell evaluation. Returns ids of rules that sent."""
        local_now = now or self._now_fn()
        devices = self._refresh_dwell_episodes(local_now)
        fired: list[str] = []
        for row in devices:
            identity = self._identity(row)
            episode = self._dwell.get(identity)
            if episode is None:
                continue
            for rule in list(self.rules):
                if rule["trigger"] != "dwell" or rule["id"] in episode[
                    "handled"
                ]:
                    continue
                if not rule["enabled"] or episode["room"] != rule["room"]:
                    continue
                if not _labels_match(
                    rule, row.get("person_label"), row.get("device_label")
                ):
                    continue
                elapsed = local_now.timestamp() - episode["since"]
                if elapsed < rule["dwell_minutes"] * 60:
                    continue
                if in_quiet_hours(
                    local_now, rule["quiet_start"], rule["quiet_end"]
                ):
                    # Due during quiet hours: suppress this stay
                    # rather than sending a stale alert later.
                    episode["handled"].add(rule["id"])
                    continue
                key = self._fired_key(rule, row)
                if not dwell_due(
                    rule,
                    episode["since"],
                    local_now,
                    self._last_fired.get(key),
                    person_label=row.get("person_label") or "",
                    device_label=row.get("device_label") or "",
                    current_room=episode["room"],
                ):
                    continue  # cooldown still running; retry next tick
                title, message = build_message(
                    rule,
                    person_label=row.get("person_label") or "",
                    device_label=row.get("device_label") or "",
                    to_room=episode["room"],
                )
                if await self._async_send(rule, title, message):
                    self._last_fired[key] = local_now.timestamp()
                    episode["handled"].add(rule["id"])
                    fired.append(rule["id"])
        return fired

    # -- sending ----------------------------------------------------------

    @staticmethod
    def _identity(row: Mapping) -> str:
        ref = str(row.get("device_ref") or "").strip()
        if ref:
            return ref
        return (
            f"{row.get('person_label') or ''}|{row.get('device_label') or ''}"
        )

    def _fired_key(self, rule: Mapping, row: Mapping) -> str:
        return f"{rule['id']}|{self._identity(row)}"

    async def _async_send(self, rule: Mapping, title: str, message: str) -> bool:
        """Send to every target; True if at least one call succeeded."""
        sent = False
        for target in rule.get("notify_targets") or []:
            try:
                await self.hass.services.async_call(
                    "notify",
                    target,
                    {"title": title, "message": message},
                    blocking=False,
                )
                sent = True
            except Exception:  # unknown/failed service must not break tick
                _LOGGER.warning(
                    "notify.%s failed for rule %s", target, rule.get("id")
                )
        return sent
