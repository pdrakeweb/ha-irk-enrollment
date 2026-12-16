"""Calibration session storage + model fitting. Pure Python, no HA.

A calibration session is one labeled dwell: Pete stands/sits at a known
room + spot for 60 s while the integration records a window of
debounced per-proxy distances every few seconds. Sessions are stored
versioned (HA ``.storage`` via the manager) and exportable as JSON.
Raw windows are kept, not just fitted parameters, so the classifier
can be refit when the algorithm changes without recalibrating.

Stored shape (schema 1)::

    {"schema": 1, "sessions": [
        {"id": str, "device_key": str, "room": str, "spot": str,
         "started_at": iso, "finished_at": iso,
         "windows": [{"ts": epoch, "distances": {proxy_id: feet}}]}]}

``device_key`` is the Private BLE config entry id: stable across
restarts, not key material, and never sent to the panel (the panel
addresses devices by index into the locations list).
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

try:  # package import inside HA; plain import in offline tests
    from .room_classifier import (
        Observation,
        RoomClassifier,
        RoomModel,
        fit_room,
        observation_from_distances,
    )
except ImportError:  # pragma: no cover
    from room_classifier import (  # type: ignore[no-redef]
        Observation,
        RoomClassifier,
        RoomModel,
        fit_room,
        observation_from_distances,
    )

SCHEMA_VERSION = 1
MAX_LABEL = 80
MAX_SESSIONS = 500
MAX_WINDOWS_PER_SESSION = 240
_METADATA_FIELDS = {
    "guided_run_id", "guided_item_id", "area_id", "carry", "door",
    "pass_label",
}


def _label(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is required")
    text = value.strip()
    if len(text) > MAX_LABEL:
        raise ValueError(f"{field} is too long")
    return text


def empty_store() -> dict:
    return {"schema": SCHEMA_VERSION, "sessions": []}


def validate_store(data: object) -> dict:
    """Validate/normalize a calibration store (load or import path).

    Raises ValueError on anything malformed; never echoes values.
    Unknown fields are dropped so imports cannot smuggle extra data
    into storage or the panel.
    """
    if not isinstance(data, dict):
        raise ValueError("calibration data must be a mapping")
    if data.get("schema") != SCHEMA_VERSION:
        raise ValueError("unsupported calibration schema")
    sessions_in = data.get("sessions")
    if not isinstance(sessions_in, list):
        raise ValueError("calibration sessions must be a list")
    if len(sessions_in) > MAX_SESSIONS:
        raise ValueError("too many calibration sessions")
    sessions = []
    for raw in sessions_in:
        if not isinstance(raw, dict):
            raise ValueError("calibration session must be a mapping")
        windows_in = raw.get("windows")
        if not isinstance(windows_in, list) or not windows_in:
            raise ValueError("calibration session has no windows")
        if len(windows_in) > MAX_WINDOWS_PER_SESSION:
            raise ValueError("calibration session has too many windows")
        windows = []
        for window in windows_in:
            if not isinstance(window, dict):
                raise ValueError("calibration window must be a mapping")
            distances_in = window.get("distances")
            if not isinstance(distances_in, dict):
                raise ValueError("calibration window distances missing")
            distances = {}
            for proxy, feet in distances_in.items():
                if not isinstance(proxy, str) or not proxy:
                    raise ValueError("calibration proxy id invalid")
                if not isinstance(feet, (int, float)) or isinstance(feet, bool):
                    raise ValueError("calibration distance invalid")
                if not 0 < float(feet) <= 1000:
                    raise ValueError("calibration distance out of range")
                distances[proxy] = round(float(feet), 2)
            ts = window.get("ts")
            windows.append(
                {
                    "ts": float(ts) if isinstance(ts, (int, float)) else 0.0,
                    "distances": distances,
                }
            )
        metadata = {}
        raw_metadata = raw.get("metadata")
        if isinstance(raw_metadata, dict):
            for field in _METADATA_FIELDS:
                value = raw_metadata.get(field)
                if isinstance(value, str) and value.strip():
                    metadata[field] = _label(value, field)
        session = {
                "id": str(raw.get("id") or uuid.uuid4().hex),
                "device_key": _label(raw.get("device_key"), "device_key"),
                "room": _label(raw.get("room"), "room"),
                "spot": _label(raw.get("spot"), "spot"),
                "started_at": str(raw.get("started_at") or ""),
                "finished_at": str(raw.get("finished_at") or ""),
                "windows": windows,
            }
        if metadata:
            session["metadata"] = metadata
        sessions.append(session)
    return {"schema": SCHEMA_VERSION, "sessions": sessions}


def new_session(
    device_key: str,
    room: str,
    spot: str,
    windows: list[dict],
    started_at: str,
    finished_at: str | None = None,
    metadata: dict | None = None,
) -> dict:
    session = {
        "id": uuid.uuid4().hex,
        "device_key": _label(device_key, "device_key"),
        "room": _label(room, "room"),
        "spot": _label(spot, "spot"),
        "started_at": started_at,
        "finished_at": finished_at
        or datetime.now(timezone.utc).isoformat(),
        "windows": windows,
    }
    if metadata:
        session["metadata"] = metadata
    # Round-trip through the validator so stored data is always clean.
    return validate_store({"schema": SCHEMA_VERSION, "sessions": [session]})[
        "sessions"
    ][0]


def export_json(store: dict) -> str:
    return json.dumps(validate_store(store), indent=1, sort_keys=True)


def import_json(text: object) -> dict:
    if not isinstance(text, str) or len(text) > 2_000_000:
        raise ValueError("calibration import must be JSON text under 2 MB")
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        raise ValueError("calibration import is not valid JSON") from None
    return validate_store(data)


def sessions_for(store: dict, device_key: str) -> list[dict]:
    return [s for s in store.get("sessions", []) if s["device_key"] == device_key]


def session_summaries(store: dict, device_keys: list[str]) -> list[dict]:
    """Panel-safe summaries: device index, room, spot, counts, dates.

    Device keys (entry ids) are replaced by the index into
    ``device_keys`` so no internal id reaches the browser.
    """
    out = []
    for session in store.get("sessions", []):
        if session["device_key"] not in device_keys:
            continue
        out.append(
            {
                "id": session["id"],
                "device_index": device_keys.index(session["device_key"]),
                "room": session["room"],
                "spot": session["spot"],
                "started_at": session["started_at"],
                "finished_at": session["finished_at"],
                "windows": len(session["windows"]),
                # Count only: proxy addresses stay server-side.
                "metadata": dict(session.get("metadata") or {}),
                "proxy_count": len(
                    {
                        proxy
                        for w in session["windows"]
                        for proxy in w["distances"]
                    }
                ),
            }
        )
    out.sort(key=lambda s: s["started_at"], reverse=True)
    return out


def fit_classifier(
    store: dict,
    device_key: str,
    known_proxies: list[str] | set[str] | None = None,
) -> RoomClassifier:
    """Refit a classifier for one device from stored raw windows.

    All-absent windows (no proxy heard the device) are kept: they
    are the denominator that makes detection rates honest, and an
    all-absent fingerprint is real evidence for the kNN fallback.
    The proxy universe is every known proxy (``known_proxies``, e.g.
    all Bermuda scanners seen for tracked devices) union every proxy
    heard in calibration, so a proxy never heard during calibration
    still contributes "heard now" evidence instead of vanishing
    from the model. Windows are grouped by spot for the spot-mixture
    observation model.
    """
    by_room: dict[str, list[Observation]] = {}
    by_spot: dict[str, dict[str, list[Observation]]] = {}
    fingerprints: list[tuple[str, Observation]] = []
    proxies: set[str] = set(known_proxies or ())
    for session in sessions_for(store, device_key):
        room = session["room"]
        spot = session.get("spot") or "spot"
        for window in session["windows"]:
            obs = observation_from_distances(window["distances"])
            proxies.update(obs)
            by_room.setdefault(room, []).append(obs)
            by_spot.setdefault(room, {}).setdefault(spot, []).append(obs)
            fingerprints.append((room, obs))
    models: list[RoomModel] = [
        fit_room(
            room,
            windows,
            sorted(proxies),
            spot_windows=by_spot.get(room),
        )
        for room, windows in sorted(by_room.items())
    ]
    return RoomClassifier(models=models, fingerprints=fingerprints)


def calibration_spot_counts(
    store: dict, device_key: str
) -> dict[str, dict[str, int]]:
    """Windows per room per spot, for panel coverage bars."""
    counts: dict[str, dict[str, int]] = {}
    for session in sessions_for(store, device_key):
        room_counts = counts.setdefault(session["room"], {})
        spot = session.get("spot") or "spot"
        room_counts[spot] = room_counts.get(spot, 0) + len(
            session["windows"]
        )
    return counts


def newest_session_at(store: dict, device_key: str) -> str | None:
    """ISO timestamp of the newest calibration session, if any."""
    stamps = [
        s.get("finished_at") or s.get("started_at") or ""
        for s in sessions_for(store, device_key)
    ]
    stamps = [s for s in stamps if s]
    return max(stamps) if stamps else None


def calibration_counts(store: dict, device_key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for session in sessions_for(store, device_key):
        counts[session["room"]] = counts.get(session["room"], 0) + len(
            session["windows"]
        )
    return counts
