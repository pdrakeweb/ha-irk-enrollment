"""Calibration confirmation mode (Pete, Dec 16 2026).

Actionable HA notifications: "Are you in room X?" with actions
Center / Corner / Edge / NA / No.

- Default OFF, no notify targets: nothing sends until Pete enables
  it in the panel and picks targets (phone/watch/tablet).
- Trigger: a tracked device for the configured person holds a
  stable room fix (confirmed/classifier/Bermuda) with confidence
  in the useful band for the dwell time, outside quiet hours,
  respecting cooldown and a daily cap.
- Center/Corner/Edge records a ground-truth label (room + spot).
- No records a negative (room was wrong) for later fitting.
- NA and no-answer (timeout) are discarded: no label, no negative.
"""

from __future__ import annotations

import copy
import logging
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping, Optional

try:
    from .notifications import in_quiet_hours, parse_hhmm
except Exception:  # pragma: no cover
    from notifications import in_quiet_hours, parse_hhmm  # type: ignore

try:
    from homeassistant.core import callback
except Exception:  # pragma: no cover
    def callback(func):  # type: ignore[no-redef]
        return func

try:
    from homeassistant.helpers.storage import Store
except Exception:  # pragma: no cover
    Store = None  # type: ignore[assignment]

try:
    from homeassistant.helpers.event import async_track_time_interval
except Exception:  # pragma: no cover
    async_track_time_interval = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = "irk_enrollment.calibration_confirmation"
STORAGE_VERSION = 1
ACTION_EVENT = "mobile_app_notification_action"
ACTIONS = ("center", "corner", "edge", "na", "no")
ACTION_TITLES = {"center": "Center", "corner": "Corner",
                 "edge": "Edge", "na": "NA", "no": "No"}
TICK_SECONDS = 30
_TARGET_RE = re.compile(r"^[a-z0-9_]+$")

DEFAULT_SETTINGS = {
    "enabled": False,
    "person_label": "Peter",
    "notify_targets": [],
    "min_confidence": 0.35,
    "max_confidence": 0.95,
    "dwell_seconds": 120,
    "cooldown_minutes": 60,
    "room_cooldown_minutes": 60,
    "max_per_day": 6,
    "timeout_minutes": 10,
    "quiet_start": "22:00",
    "quiet_end": "07:00",
}

__all__ = ["ACTIONS", "ACTION_EVENT", "DEFAULT_SETTINGS",
           "ConfirmationManager", "build_payload", "candidate_room",
           "parse_action", "validate_settings"]


def validate_settings(raw: Any) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ValueError("settings must be an object")
    out = dict(DEFAULT_SETTINGS)
    out["notify_targets"] = []
    if "enabled" in raw:
        if not isinstance(raw["enabled"], bool):
            raise ValueError("enabled must be a boolean")
        out["enabled"] = raw["enabled"]
    if raw.get("person_label") is not None:
        out["person_label"] = str(raw["person_label"]).strip()[:120]
    targets = raw.get("notify_targets") or []
    if isinstance(targets, str) or not isinstance(targets, (list, tuple)):
        raise ValueError("notify_targets must be a list")
    for target in targets:
        if not isinstance(target, str) or not _TARGET_RE.match(target.strip()):
            raise ValueError(f"invalid notify target {target!r}")
        if target.strip() not in out["notify_targets"]:
            out["notify_targets"].append(target.strip())
    if len(out["notify_targets"]) > 10:
        raise ValueError("at most 10 notify targets")
    for key, low, high in (("min_confidence", 0.0, 1.0),
                           ("max_confidence", 0.0, 1.0)):
        if raw.get(key) is not None:
            value = float(raw[key])
            if not low <= value <= high:
                raise ValueError(f"{key} must be {low}-{high}")
            out[key] = value
    if out["min_confidence"] > out["max_confidence"]:
        raise ValueError("min_confidence must be <= max_confidence")
    for key, low, high in (("dwell_seconds", 0, 3600),
                           ("cooldown_minutes", 0, 1440),
                           ("room_cooldown_minutes", 60, 1440),
                           ("max_per_day", 0, 100),
                           ("timeout_minutes", 1, 1440)):
        if raw.get(key) is not None:
            value = int(raw[key])
            if not low <= value <= high:
                raise ValueError(f"{key} must be {low}-{high}")
            out[key] = value
    for key in ("quiet_start", "quiet_end"):
        if raw.get(key) is not None:
            minutes = parse_hhmm(raw[key])
            out[key] = (f"{minutes // 60:02d}:{minutes % 60:02d}"
                        if minutes is not None else "")
    if bool(out["quiet_start"]) != bool(out["quiet_end"]):
        raise ValueError("quiet_start and quiet_end must be set together")
    return out


def candidate_room(row: Mapping) -> tuple[Optional[str], float, str]:
    """(room name, confidence, source) from one room-state row."""
    room = row.get("confirmed_room") or row.get("classifier_room")
    conf = float(row.get("classifier_confidence") or 0.0)
    if room:
        return room, conf or 0.8, ("confirmed" if row.get("confirmed_room")
                                   else "classifier")
    if row.get("bermuda_area"):
        return row["bermuda_area"], 0.8, "bermuda"
    return None, 0.0, "none"


def build_payload(prompt_id: str, room: str) -> dict:
    """HA actionable-notification payload (mobile_app shape)."""
    return {
        "title": "Calibration",
        "message": f"Are you in {room}?",
        "data": {
            "tag": f"irk-calibration-{prompt_id}",
            "actions": [
                {"action": f"IRK_CAL_{prompt_id}_{action}",
                 "title": ACTION_TITLES[action]}
                for action in ACTIONS
            ],
        },
    }


def parse_action(action: Any) -> Optional[tuple[str, str]]:
    """(prompt_id, action) from an action id, else None."""
    if not isinstance(action, str):
        return None
    match = re.fullmatch(r"IRK_CAL_([A-Za-z0-9]+)_(center|corner|edge|na|no)",
                         action)
    return (match.group(1), match.group(2)) if match else None


class ConfirmationManager:
    def __init__(self, hass: Any, manager_ref_getter: Callable[[], Any],
                 *, store: Any = None,
                 now_fn: Optional[Callable[[], datetime]] = None,
                 track_interval_fn: Optional[Callable] = None) -> None:
        self.hass = hass
        self._getter = manager_ref_getter
        self.store = store or (Store(hass, STORAGE_VERSION, STORAGE_KEY)
                               if Store is not None else None)
        self._now_fn = now_fn or (lambda: datetime.now().astimezone())
        self._track = track_interval_fn or async_track_time_interval
        self.settings = validate_settings(None)
        self.negatives: list[dict] = []
        self.stats = {"sent": 0, "confirmed": 0, "negative": 0,
                      "discarded": 0, "timeout": 0}
        self._pending: dict[str, dict] = {}
        self._stable: dict[str, dict] = {}
        self._last_sent: Optional[float] = None
        self._room_last_sent: dict[str, float] = {}
        self._sent_day: Optional[str] = None
        self._sent_today = 0
        self._unsubs: list[Callable[[], None]] = []
        self._started = False

    async def async_load(self) -> None:
        data = await self.store.async_load() if self.store else None
        if isinstance(data, Mapping):
            try:
                self.settings = validate_settings(data.get("settings"))
            except ValueError:
                _LOGGER.warning("Stored confirmation settings invalid; "
                                "defaulting off")
                self.settings = validate_settings(None)
            self.negatives = list(data.get("negatives") or [])[-500:]
            if isinstance(data.get("room_last_sent"), Mapping):
                self._room_last_sent = {
                    str(k): float(v) for k, v in
                    data["room_last_sent"].items()
                    if isinstance(v, (int, float))}
            if isinstance(data.get("stats"), Mapping):
                self.stats.update({k: int(v) for k, v in
                                   data["stats"].items() if k in self.stats})

    async def _async_persist(self) -> None:
        if self.store:
            await self.store.async_save({
                "version": STORAGE_VERSION, "settings": self.settings,
                "negatives": self.negatives[-500:], "stats": self.stats,
                "room_last_sent": self._room_last_sent})

    def payload(self) -> dict:
        return {"settings": copy.deepcopy(self.settings),
                "pending": len(self._pending),
                "negatives": len(self.negatives),
                "stats": dict(self.stats), "default_off": True}

    async def async_save(self, settings: Any) -> dict:
        self.settings = validate_settings(settings)
        await self._async_persist()
        return self.payload()

    async def async_start(self) -> None:
        if self._started:
            return
        self._started = True
        self._unsubs.append(
            self.hass.bus.async_listen(ACTION_EVENT, self._handle_action))
        if self._track is not None:
            self._unsubs.append(self._track(
                self.hass, self._async_tick,
                timedelta(seconds=TICK_SECONDS)))

    def async_stop(self) -> None:
        for unsub in self._unsubs:
            try:
                unsub()
            except Exception:
                _LOGGER.exception("confirmation unsubscribe failed")
        self._unsubs = []
        self._started = False

    def _tracker(self) -> Any:
        manager = self._getter() if callable(self._getter) else self._getter
        return getattr(manager, "room_tracker", None) if manager else None

    @callback
    def _handle_action(self, event: Any) -> None:
        data = getattr(event, "data", event)
        if isinstance(data, Mapping):
            self.hass.async_create_task(
                self.async_handle_action(data.get("action")))

    async def _async_tick(self, now: Optional[datetime] = None) -> None:
        local = (now.astimezone() if now is not None and now.tzinfo
                 else now) or self._now_fn()
        await self.async_tick(local)

    async def async_tick(self, now: Optional[datetime] = None) -> Optional[str]:
        """One evaluation; returns prompt_id sent, else None."""
        now = now or self._now_fn()
        self._expire(now)
        s = self.settings
        if not s["enabled"] or not s["notify_targets"] or self._pending:
            return None
        if in_quiet_hours(now, s["quiet_start"], s["quiet_end"]):
            return None
        day = now.date().isoformat()
        if self._sent_day != day:
            self._sent_day, self._sent_today = day, 0
        if self._sent_today >= s["max_per_day"]:
            return None
        if (self._last_sent is not None and
                now.timestamp() - self._last_sent < s["cooldown_minutes"] * 60):
            return None
        tracker = self._tracker()
        if tracker is None:
            return None
        try:
            devices = (tracker.get_room_state() or {}).get("devices", [])
        except Exception:
            _LOGGER.exception("get_room_state failed in confirmation tick")
            return None
        for row in devices:
            if (s["person_label"] and
                    str(row.get("person_label") or "") != s["person_label"]):
                continue
            room, conf, source = candidate_room(row)
            age = row.get("data_age_seconds")
            if (not room or age is not None and age > 60
                    or not s["min_confidence"] <= conf <= s["max_confidence"]):
                self._stable.pop(self._identity(row), None)
                continue
            identity = self._identity(row)
            stable = self._stable.get(identity)
            if stable is None or stable["room"] != room:
                self._stable[identity] = {"room": room,
                                          "since": now.timestamp()}
                continue
            if now.timestamp() - stable["since"] < s["dwell_seconds"]:
                continue
            room_last = self._room_last_sent.get(room)
            if (room_last is not None and now.timestamp() - room_last
                    < max(60, s["room_cooldown_minutes"]) * 60):
                continue  # same place at most once per hour
            return await self._async_prompt(row, room, conf, source, now)
        return None

    @staticmethod
    def _identity(row: Mapping) -> str:
        return str(row.get("device_ref") or
                   f"{row.get('person_label')}|{row.get('device_label')}")

    async def _async_prompt(self, row, room, conf, source, now) -> Optional[str]:
        prompt_id = uuid.uuid4().hex[:12]
        payload = build_payload(prompt_id, room)
        sent = False
        for target in self.settings["notify_targets"]:
            try:
                await self.hass.services.async_call(
                    "notify", target, payload, blocking=False)
                sent = True
            except Exception:
                _LOGGER.warning("notify.%s failed for calibration prompt",
                                target)
        if not sent:
            return None
        self._pending[prompt_id] = {
            "room": room, "confidence": conf, "source": source,
            "person": row.get("person_label") or self.settings["person_label"],
            "device_label": row.get("device_label"),
            "sent_ts": now.timestamp(),
            "expires_ts": now.timestamp()
            + self.settings["timeout_minutes"] * 60,
        }
        self._last_sent = now.timestamp()
        self._room_last_sent[room] = now.timestamp()
        self._sent_today += 1
        self.stats["sent"] += 1
        await self._async_persist()
        return prompt_id

    def _expire(self, now: datetime) -> None:
        expired = [pid for pid, p in self._pending.items()
                   if now.timestamp() >= p["expires_ts"]]
        for pid in expired:
            del self._pending[pid]  # no answer: discarded
            self.stats["timeout"] += 1
            self.stats["discarded"] += 1

    async def async_handle_action(self, action: Any,
                                  now: Optional[datetime] = None) -> Optional[str]:
        """Apply one action tap. Returns outcome or None if not ours."""
        parsed = parse_action(action)
        if parsed is None:
            return None
        prompt_id, choice = parsed
        prompt = self._pending.pop(prompt_id, None)
        if prompt is None:
            return "unknown_prompt"
        now = now or self._now_fn()
        if choice == "na":
            self.stats["discarded"] += 1
            await self._async_persist()
            return "discarded"
        if choice == "no":
            self.negatives.append({
                "ts": now.timestamp(), "room": prompt["room"],
                "person": prompt["person"],
                "confidence": prompt["confidence"],
                "source": prompt["source"]})
            self.stats["negative"] += 1
            await self._async_persist()
            return "negative"
        tracker = self._tracker()
        if tracker is not None:
            areas = tracker._areas()  # name -> area_id resolution
            area_id = next((aid for aid, info in areas.items()
                            if info.get("name") == prompt["room"]), None)
            devices = ["phone", "watch"]
            await tracker.async_ground_truth_label({
                "room": area_id, "devices": devices,
                "person": prompt["person"], "source": "confirmation",
                "ts": prompt["sent_ts"],
                "note": f"spot:{choice} conf:{prompt['confidence']:.2f} "
                        f"src:{prompt['source']}"})
        self.stats["confirmed"] += 1
        await self._async_persist()
        return f"confirmed:{choice}"
