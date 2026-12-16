"""Bounded raw-observation log for room triangulation replay.

Pure Python, standard library only, no Home Assistant imports.

One record per classifier tick per device, kept in a per-device ring
buffer (default 2000 records) so a walk test or a couch regression can be
replayed through a changed debounce/HMM parameter set instead of argued
about from memory (AFK plan step 4).

Record shape (all JSON-serializable)::

    {
      "ts": 1765840000.0,                  # epoch seconds
      "device_ref": "<hashed, caller-supplied>",
      "proxies": {
        "<proxy id/name>": {
          "raw_ft": 15.2,                  # or null
          "debounced_ft": 12.4,            # or null
          "heartbeat_age_s": 3.0,          # or null
          "state": "heard"                 # heard | absent | offline
        }
      },
      "belief": [{"room": "living_room", "probability": 0.82}, ...],
      "top_room": "living_room",           # or null
      "status": "known",                   # known|between|unknown|outside|...
      "params_version": "hmm-1"
    }

Redaction guarantee: exports (and in fact the stored records) never carry
a MAC, IRK, or config-entry id. Sensitive keys are stripped recursively
at append time -- any key whose name contains a ``mac``, ``irk``, or
``entry_id`` token, plus scanner/device id keys that hold MACs in HA --
string values that are exactly a MAC address are replaced, MAC-shaped
proxy keys and device refs are hashed, and the caller supplies
``device_ref`` already hashed. There is no code path that puts key
material into this log: it records distances and beliefs, not identity.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator, Mapping, Optional

__all__ = [
    "ObservationLog",
    "PROXY_STATES",
    "DEFAULT_CAPACITY_PER_DEVICE",
    "redact",
]

DEFAULT_CAPACITY_PER_DEVICE = 2000
PROXY_STATES = ("heard", "absent", "offline")

_MAC_RE = re.compile(
    r"^(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}$"
    r"|^[0-9a-fA-F]{12}$"
)
_SENSITIVE_EXACT = {
    "mac", "mac_address", "address", "irk", "identity_resolving_key",
    "entry_id", "config_entry_id", "private_ble_entry_id",
    "ha_scanner_id", "scanner_id", "scanner_source", "source_mac",
    "device_address", "ble_address", "bluetooth_address",
}
_SENSITIVE_TOKENS = {"mac", "irk"}


def _is_sensitive_key(key: Any) -> bool:
    if not isinstance(key, str):
        return False
    lowered = key.lower()
    if lowered in _SENSITIVE_EXACT or lowered.endswith("entry_id"):
        return True
    tokens = set(re.split(r"[^a-z0-9]+", lowered))
    return bool(tokens & _SENSITIVE_TOKENS)


def _hash_ref(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def redact(value: Any) -> Any:
    """Deep-copy ``value`` with MAC/IRK/entry-id material removed.

    Dict keys that name sensitive material are dropped at any depth;
    string values that are exactly a MAC address become ``"[redacted]"``.
    Everything else is preserved, so distances/beliefs/params survive.
    """
    if isinstance(value, Mapping):
        return {
            k: redact(v) for k, v in value.items()
            if not _is_sensitive_key(k)
        }
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str) and _MAC_RE.match(value.strip()):
        return "[redacted]"
    return copy.deepcopy(value)


def _coerce_ts(ts: Any) -> float:
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts.timestamp()
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        value = float(ts)
    elif isinstance(ts, str):
        try:
            parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(f"ts is not epoch seconds or ISO 8601: "
                             f"{ts!r}") from None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        value = parsed.timestamp()
    else:
        raise ValueError(f"ts must be epoch seconds, ISO 8601, or "
                         f"datetime, got {ts!r}")
    if not math.isfinite(value):
        raise ValueError(f"ts must be finite, got {ts!r}")
    return value


def _optional_nonnegative(value: Any, label: str) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or value < 0:
        raise ValueError(f"{label} must be a number >= 0 or null, "
                         f"got {value!r}")
    return float(value)


def _normalize_proxies(proxies: Any) -> dict:
    """Accept {proxy: {...}} or [{proxy_id/id/name: ..., ...}]."""
    if proxies is None:
        return {}
    items: list = []
    if isinstance(proxies, Mapping):
        items = list(proxies.items())
    elif isinstance(proxies, Iterable) and not isinstance(proxies, str):
        for entry in proxies:
            if not isinstance(entry, Mapping):
                raise ValueError(f"proxy entry must be an object, got "
                                 f"{entry!r}")
            pid = entry.get("proxy_id") or entry.get("id") \
                or entry.get("name") or entry.get("proxy")
            if pid is None:
                raise ValueError(f"proxy entry has no proxy_id/id/name: "
                                 f"{entry!r}")
            items.append((pid, entry))
    else:
        raise ValueError(f"proxies must be an object or array, got "
                         f"{type(proxies).__name__}")

    out: dict[str, dict] = {}
    for pid, entry in items:
        if not isinstance(pid, str) or not pid:
            raise ValueError(f"proxy id must be a non-empty string, got "
                             f"{pid!r}")
        if _MAC_RE.match(pid.strip()):
            # A scanner MAC is identity, not a label: hash it so the log
            # stays joinable per proxy without exporting the address.
            pid = "proxy_" + _hash_ref(pid.strip().lower())
        if not isinstance(entry, Mapping):
            raise ValueError(f"proxy {pid!r}: observation must be an "
                             f"object, got {entry!r}")
        raw_ft = _optional_nonnegative(entry.get("raw_ft"),
                                       f"proxy {pid!r}.raw_ft")
        debounced_ft = _optional_nonnegative(
            entry.get("debounced_ft"), f"proxy {pid!r}.debounced_ft")
        heartbeat = _optional_nonnegative(
            entry.get("heartbeat_age_s"), f"proxy {pid!r}.heartbeat_age_s")
        state = entry.get("state")
        if state is None:
            state = "heard" if (raw_ft is not None
                                or debounced_ft is not None) else "absent"
        if state not in PROXY_STATES:
            raise ValueError(f"proxy {pid!r}.state must be one of "
                             f"{PROXY_STATES}, got {state!r}")
        out[pid] = {
            "raw_ft": raw_ft,
            "debounced_ft": debounced_ft,
            "heartbeat_age_s": heartbeat,
            "state": state,
        }
    return out


def _normalize_belief(belief: Any, top_rooms: Any) -> list:
    """Accept {room: prob}, [{room, probability/confidence}], or a plain
    ranked room list. Returns [{room, probability}] sorted descending
    (probability None when the caller only supplied a ranking)."""
    source = belief if belief is not None else top_rooms
    if source is None:
        return []
    entries: list[dict] = []
    if isinstance(source, Mapping):
        for room, prob in source.items():
            entries.append({"room": room, "probability": prob})
    elif isinstance(source, Iterable) and not isinstance(source, str):
        for entry in source:
            if isinstance(entry, str):
                entries.append({"room": entry, "probability": None})
            elif isinstance(entry, Mapping):
                room = entry.get("room") or entry.get("room_id") \
                    or entry.get("area_id") or entry.get("name")
                prob = entry.get("probability", entry.get("confidence",
                                                           entry.get("prob")))
                entries.append({"room": room, "probability": prob})
            elif isinstance(entry, (list, tuple)) and len(entry) == 2:
                entries.append({"room": entry[0], "probability": entry[1]})
            else:
                raise ValueError(f"belief entry not understood: {entry!r}")
    else:
        raise ValueError(f"belief must be an object or array, got "
                         f"{type(source).__name__}")

    cleaned = []
    for entry in entries:
        room, prob = entry["room"], entry["probability"]
        if not isinstance(room, str) or not room:
            raise ValueError(f"belief room must be a non-empty string, "
                             f"got {room!r}")
        if prob is not None:
            if isinstance(prob, bool) \
                    or not isinstance(prob, (int, float)) \
                    or not math.isfinite(prob) or not 0.0 <= prob <= 1.0:
                raise ValueError(
                    f"belief probability for {room!r} must be 0..1, got "
                    f"{prob!r} (percentages must be divided by 100 by the "
                    f"caller)")
            prob = float(prob)
        cleaned.append({"room": room, "probability": prob})
    cleaned.sort(key=lambda e: -(e["probability"] or 0.0))
    return cleaned


class ObservationLog:
    """Per-device ring buffer of observation records, replayable in
    timestamp order, with redacted JSON/JSONL export."""

    def __init__(self, capacity_per_device: int =
                 DEFAULT_CAPACITY_PER_DEVICE, *,
                 stale_after_s: float = 60.0):
        if isinstance(capacity_per_device, bool) \
                or not isinstance(capacity_per_device, int) \
                or capacity_per_device <= 0:
            raise ValueError("capacity_per_device must be a positive "
                             f"integer, got {capacity_per_device!r}")
        if stale_after_s <= 0:
            raise ValueError("stale_after_s must be > 0")
        self.capacity_per_device = capacity_per_device
        self.stale_after_s = float(stale_after_s)
        self._by_device: dict[str, deque] = {}
        self._seq = 0
        self._lock = threading.Lock()

    # -- append -----------------------------------------------------------
    def append(self, record: Mapping) -> dict:
        """Normalize, redact, and store one record. Returns a copy of
        what was stored. Raises ValueError on a malformed record; a
        rejected record stores nothing."""
        if not isinstance(record, Mapping):
            raise ValueError(f"record must be an object, got "
                             f"{type(record).__name__}")
        if "ts" not in record:
            raise ValueError("record is missing required field 'ts'")
        if "device_ref" not in record:
            raise ValueError("record is missing required field "
                             "'device_ref' (hashed by the caller)")
        device_ref = record["device_ref"]
        if not isinstance(device_ref, str) or not device_ref:
            raise ValueError(f"device_ref must be a non-empty hashed "
                             f"string, got {device_ref!r}")
        if _MAC_RE.match(device_ref.strip()):
            device_ref = _hash_ref(device_ref.strip().lower())

        belief = _normalize_belief(record.get("belief"),
                                   record.get("top_rooms"))
        status = record.get("status")
        if status is not None and (not isinstance(status, str)
                                   or not status):
            raise ValueError(f"status must be a non-empty string or null, "
                             f"got {status!r}")
        params_version = record.get("params_version")
        if params_version is not None and not isinstance(
                params_version, (str, int, float)):
            raise ValueError(f"params_version must be a string/number or "
                             f"null, got {params_version!r}")

        stored: dict[str, Any] = {
            "ts": _coerce_ts(record["ts"]),
            "device_ref": device_ref,
            "proxies": _normalize_proxies(record.get("proxies")),
            "belief": belief,
            "top_room": belief[0]["room"] if belief else None,
            "status": status,
            "params_version": params_version,
        }
        # Preserve extra caller fields (e.g. bermuda_area, credible set)
        # after redaction; core fields above always win.
        for key, value in record.items():
            if key not in stored and key != "top_rooms" \
                    and not _is_sensitive_key(key):
                stored[key] = redact(value)
        try:
            json.dumps(stored)
        except (TypeError, ValueError) as err:
            raise ValueError(f"record is not JSON-serializable: {err}") \
                from err

        with self._lock:
            self._seq += 1
            buffer = self._by_device.setdefault(
                device_ref, deque(maxlen=self.capacity_per_device))
            buffer.append((self._seq, stored))
        return copy.deepcopy(stored)

    def record(self, *, ts: Any, device_ref: str, proxies: Any = None,
               belief: Any = None, top_rooms: Any = None,
               status: Optional[str] = None,
               params_version: Any = None, **extra: Any) -> dict:
        """Keyword convenience wrapper around :meth:`append`."""
        return self.append({
            "ts": ts, "device_ref": device_ref, "proxies": proxies,
            "belief": belief, "top_rooms": top_rooms, "status": status,
            "params_version": params_version, **extra,
        })

    # Alias: add() reads naturally at call sites that think in logs.
    add = append

    # -- access -----------------------------------------------------------
    def __len__(self) -> int:
        with self._lock:
            return sum(len(b) for b in self._by_device.values())

    def device_refs(self) -> list:
        with self._lock:
            return sorted(self._by_device)

    def count(self, device_ref: Optional[str] = None) -> int:
        with self._lock:
            if device_ref is None:
                return sum(len(b) for b in self._by_device.values())
            return len(self._by_device.get(device_ref, ()))

    def clear(self, device_ref: Optional[str] = None) -> None:
        with self._lock:
            if device_ref is None:
                self._by_device.clear()
            else:
                self._by_device.pop(device_ref, None)

    def replay(self, device_ref: Optional[str] = None, *,
               since: Any = None, until: Any = None) -> Iterator[dict]:
        """Yield stored records (copies) in timestamp order.

        Ties break by insertion order. ``since``/``until`` are inclusive
        epoch/ISO bounds. This is the replay feed for re-running a
        debounce/HMM parameter set over recorded ticks.
        """
        since_ts = _coerce_ts(since) if since is not None else None
        until_ts = _coerce_ts(until) if until is not None else None
        with self._lock:
            if device_ref is None:
                entries = [entry for buffer in self._by_device.values()
                           for entry in buffer]
            else:
                entries = list(self._by_device.get(device_ref, ()))
        entries.sort(key=lambda e: (e[1]["ts"], e[0]))
        for _seq, record in entries:
            if since_ts is not None and record["ts"] < since_ts:
                continue
            if until_ts is not None and record["ts"] > until_ts:
                continue
            yield copy.deepcopy(record)

    def records(self, device_ref: Optional[str] = None, **kwargs) -> list:
        return list(self.replay(device_ref, **kwargs))

    # -- export / import ----------------------------------------------------
    def to_dict(self, device_ref: Optional[str] = None) -> dict:
        return {
            "version": 1,
            "capacity_per_device": self.capacity_per_device,
            "records": self.records(device_ref),
        }

    def export_json(self, device_ref: Optional[str] = None,
                    **kwargs: Any) -> str:
        """Redacted JSON export (redaction happened at append time)."""
        return json.dumps(self.to_dict(device_ref), **kwargs)

    def export_jsonl(self, device_ref: Optional[str] = None) -> str:
        """One JSON record per line, timestamp order, redacted."""
        return "".join(
            json.dumps(record, sort_keys=True) + "\n"
            for record in self.replay(device_ref)
        )

    @classmethod
    def from_records(cls, records: Iterable[Mapping], **kwargs) -> \
            "ObservationLog":
        log = cls(**kwargs)
        for record in records:
            log.append(record)
        return log

    @classmethod
    def from_json(cls, text: str, **kwargs) -> "ObservationLog":
        data = json.loads(text)
        records = data.get("records") if isinstance(data, Mapping) else data
        if not isinstance(records, list):
            raise ValueError("JSON export must be an object with a "
                             "'records' array (or a bare array)")
        kwargs.setdefault(
            "capacity_per_device",
            data.get("capacity_per_device",
                     DEFAULT_CAPACITY_PER_DEVICE)
            if isinstance(data, Mapping) else DEFAULT_CAPACITY_PER_DEVICE)
        return cls.from_records(records, **kwargs)

    @classmethod
    def from_jsonl(cls, text: str, **kwargs) -> "ObservationLog":
        records = [json.loads(line) for line in text.splitlines()
                   if line.strip()]
        return cls.from_records(records, **kwargs)

    # -- diagnostics --------------------------------------------------------
    def summary(self, device_ref: Optional[str] = None) -> dict:
        """Diagnostics over stored records.

        ``heard_rate`` = heard / all proxy observations.
        ``stale_rate`` = observations whose heartbeat age exceeds
        ``stale_after_s`` / observations carrying a heartbeat age (a
        missing heartbeat is unknown, not fresh). ``offline_rate`` is
        reported alongside so the two are never conflated.
        """
        records = self.records(device_ref)
        status_counts: dict[str, int] = {}
        params_counts: dict[str, int] = {}
        proxies: dict[str, dict] = {}
        for record in records:
            status = record.get("status") or "null"
            status_counts[status] = status_counts.get(status, 0) + 1
            params = str(record.get("params_version"))
            params_counts[params] = params_counts.get(params, 0) + 1
            for pid, obs in (record.get("proxies") or {}).items():
                stats = proxies.setdefault(pid, {
                    "observations": 0, "heard": 0, "absent": 0,
                    "offline": 0, "stale": 0, "heartbeat_observations": 0,
                    "_heartbeat_sum": 0.0, "max_heartbeat_age_s": None,
                })
                stats["observations"] += 1
                stats[obs["state"]] += 1
                heartbeat = obs.get("heartbeat_age_s")
                if heartbeat is not None:
                    stats["heartbeat_observations"] += 1
                    stats["_heartbeat_sum"] += heartbeat
                    if heartbeat > self.stale_after_s:
                        stats["stale"] += 1
                    current_max = stats["max_heartbeat_age_s"]
                    stats["max_heartbeat_age_s"] = (
                        heartbeat if current_max is None
                        else max(current_max, heartbeat))

        total_obs = sum(s["observations"] for s in proxies.values())
        total_heard = sum(s["heard"] for s in proxies.values())
        total_offline = sum(s["offline"] for s in proxies.values())
        total_stale = sum(s["stale"] for s in proxies.values())
        total_heartbeat = sum(s["heartbeat_observations"]
                              for s in proxies.values())
        for stats in proxies.values():
            obs_n = stats["observations"]
            hb_n = stats["heartbeat_observations"]
            stats["heard_rate"] = stats["heard"] / obs_n if obs_n else None
            stats["offline_rate"] = (stats["offline"] / obs_n
                                     if obs_n else None)
            stats["stale_rate"] = stats["stale"] / hb_n if hb_n else None
            stats["mean_heartbeat_age_s"] = (
                stats.pop("_heartbeat_sum") / hb_n if hb_n else None)
            if not hb_n:
                stats.pop("_heartbeat_sum", None)

        first_ts = records[0]["ts"] if records else None
        last_ts = records[-1]["ts"] if records else None
        return {
            "records": len(records),
            "devices": len({r["device_ref"] for r in records}),
            "capacity_per_device": self.capacity_per_device,
            "stale_after_s": self.stale_after_s,
            "first_ts": first_ts,
            "last_ts": last_ts,
            "duration_s": (last_ts - first_ts
                           if first_ts is not None else None),
            "status_counts": status_counts,
            "params_versions": params_counts,
            "proxy_observations": total_obs,
            "heard_rate": total_heard / total_obs if total_obs else None,
            "offline_rate": (total_offline / total_obs
                             if total_obs else None),
            "stale_rate": (total_stale / total_heartbeat
                           if total_heartbeat else None),
            "proxies": proxies,
        }
