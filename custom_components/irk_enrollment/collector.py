"""Persistent 5-second snapshot collector for retroactive calibration.

Pure Python, standard library only, no Home Assistant imports.

Pete, Dec 16 2026: HA should collect data at a cadence that lets
ground-truth labels calibrate retroactively. The observation log
already ticks every 5 s but was an in-memory ring (~2.8 h, lost on
restart). This collector keeps compact snapshot rows per tracked
device -- timestamp, per-proxy distance + estimated RSSI, Bermuda
area, classifier room/confidence -- with age + count pruning, and
serializes to/from the HA .storage dict and JSONL export.

Row shape (compact, JSON-serializable)::

    [ts, device_ref, area, room, confidence,
     [[proxy_ref, distance_ft, rssi_est_dbm, state], ...]]

Per-proxy RSSI is not exposed by Bermuda entities (only
nearest_rssi), so rssi_est_dbm is inverted from debounced distance
via Bermuda's log-distance model (ref_power -45 dBm, attenuation
3.0) and labeled estimated wherever surfaced. Distance remains the
fitting input; RSSI is for human comparison.
"""

from __future__ import annotations

import json
import math
import threading
from typing import Any, Iterable, Mapping, Optional

__all__ = [
    "SnapshotCollector",
    "estimate_rssi_dbm",
    "DEFAULT_RETENTION_S",
    "DEFAULT_MAX_ROWS_PER_DEVICE",
    "SNAPSHOT_INTERVAL_S",
]

SNAPSHOT_INTERVAL_S = 5.0
DEFAULT_RETENTION_S = 72 * 3600.0
# 5 s cadence x 72 h. Age pruning usually binds first.
DEFAULT_MAX_ROWS_PER_DEVICE = int(DEFAULT_RETENTION_S / SNAPSHOT_INTERVAL_S)
REF_POWER_DBM = -45.0
ATTENUATION = 3.0
_FEET_PER_METER = 3.28084
_STATES = ("heard", "absent", "offline")


def estimate_rssi_dbm(distance_ft: Optional[float]) -> Optional[float]:
    """Invert Bermuda log-distance: d_m = 10^((ref-rssi)/(10*n))."""
    if distance_ft is None or distance_ft <= 0:
        return None
    distance_m = distance_ft / _FEET_PER_METER
    return round(REF_POWER_DBM - 10 * ATTENUATION * math.log10(distance_m), 1)


class SnapshotCollector:
    """Bounded per-device snapshot rows with retention pruning."""

    def __init__(
        self,
        *,
        retention_s: float = DEFAULT_RETENTION_S,
        max_rows_per_device: int = DEFAULT_MAX_ROWS_PER_DEVICE,
    ) -> None:
        if retention_s <= 0 or max_rows_per_device <= 0:
            raise ValueError("retention/capacity must be positive")
        self.retention_s = float(retention_s)
        self.max_rows_per_device = int(max_rows_per_device)
        self._rows: dict[str, list[list]] = {}
        self._lock = threading.Lock()
        self.dirty = False

    def add(
        self,
        *,
        ts: float,
        device_ref: str,
        proxies: Mapping[str, Mapping],
        area: Optional[str] = None,
        room: Optional[str] = None,
        confidence: Optional[float] = None,
    ) -> list:
        """Append one 5 s snapshot; prune aged/overflow rows."""
        proxy_rows = []
        for pid, sighting in sorted(proxies.items()):
            distance = sighting.get("debounced_ft")
            if distance is None:
                distance = sighting.get("raw_ft")
            state = sighting.get("state") or (
                "heard" if distance is not None else "absent")
            if state not in _STATES:
                state = "absent"
            rssi = sighting.get("rssi_dbm")
            if rssi is None:
                rssi = estimate_rssi_dbm(
                    float(distance) if distance is not None else None)
            proxy_rows.append([
                pid,
                round(float(distance), 2) if distance is not None else None,
                round(float(rssi), 1) if rssi is not None else None,
                state,
            ])
        row = [
            float(ts), device_ref, area, room,
            round(float(confidence), 4) if confidence is not None else None,
            proxy_rows,
        ]
        with self._lock:
            rows = self._rows.setdefault(device_ref, [])
            rows.append(row)
            self._prune_locked(device_ref, now=float(ts))
            self.dirty = True
        return row

    def _prune_locked(self, device_ref: str, *, now: float) -> int:
        rows = self._rows.get(device_ref) or []
        cutoff = now - self.retention_s
        kept = [row for row in rows if row[0] >= cutoff]
        if len(kept) > self.max_rows_per_device:
            kept = kept[-self.max_rows_per_device:]
        removed = len(rows) - len(kept)
        self._rows[device_ref] = kept
        return removed

    def prune(self, *, now: float) -> int:
        with self._lock:
            return sum(
                self._prune_locked(ref, now=now) for ref in list(self._rows))

    def rows(
        self,
        device_ref: Optional[str] = None,
        *,
        since: Optional[float] = None,
        until: Optional[float] = None,
    ) -> list[dict]:
        """Expanded dict rows in timestamp order (export/report shape)."""
        with self._lock:
            source = (
                list(self._rows.get(device_ref, [])) if device_ref
                else [row for rows in self._rows.values() for row in rows]
            )
        out = []
        for ts, ref, area, room, confidence, proxies in sorted(
                source, key=lambda row: row[0]):
            if since is not None and ts < since:
                continue
            if until is not None and ts > until:
                continue
            out.append({
                "ts": ts,
                "device_ref": ref,
                "bermuda_area": area,
                "top_room": room,
                "confidence": confidence,
                "proxies": {
                    pid: {
                        "debounced_ft": distance,
                        "rssi_dbm": rssi,
                        "rssi_estimated": True,
                        "state": state,
                    }
                    for pid, distance, rssi, state in proxies
                },
            })
        return out

    def stats(self) -> dict:
        with self._lock:
            per_device = {
                ref: {
                    "rows": len(rows),
                    "first_ts": rows[0][0] if rows else None,
                    "last_ts": rows[-1][0] if rows else None,
                }
                for ref, rows in self._rows.items()
            }
        return {
            "interval_s": SNAPSHOT_INTERVAL_S,
            "retention_s": self.retention_s,
            "max_rows_per_device": self.max_rows_per_device,
            "total_rows": sum(v["rows"] for v in per_device.values()),
            "devices": per_device,
        }

    def to_store(self) -> dict:
        with self._lock:
            return {
                "version": 1,
                "retention_s": self.retention_s,
                "rows": {ref: list(rows)
                         for ref, rows in self._rows.items()},
            }

    @classmethod
    def from_store(cls, data: Any, **kwargs) -> "SnapshotCollector":
        collector = cls(**kwargs)
        if isinstance(data, Mapping):
            for ref, rows in (data.get("rows") or {}).items():
                if isinstance(rows, list):
                    collector._rows[str(ref)] = [
                        row for row in rows
                        if isinstance(row, list) and len(row) == 6
                    ]
        collector.dirty = False
        return collector

    def export_jsonl(self, device_ref: Optional[str] = None) -> str:
        return "".join(
            json.dumps(row, sort_keys=True) + "\n"
            for row in self.rows(device_ref)
        )
