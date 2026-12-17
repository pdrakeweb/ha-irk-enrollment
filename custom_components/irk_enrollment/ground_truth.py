"""Ground-truth room labels for calibration (Pete, Dec 16 2026).

Pure Python, standard library only, no Home Assistant imports.

Workflow: Pete says "I'm in the upstairs/library with my phone and
watch" in chat (or taps it in the panel). The label is recorded
immediately with its timestamp. Dwell end is inferred from the next
label for the same person, or an explicit "left/outside" label.
Later, labels are joined retrospectively against the observation
log (per-proxy Bermuda distances / RSSI, classifier belief, Bermuda
area) and per-proxy horizontal RSSI offset + vertical (cross-floor)
attenuation suggestions are fitted. Suggestions are review-only:
nothing is applied to the locating config until an explicit apply
with ``approved=True``.

Label shape (JSON-serializable)::

    {"id": str, "ts": epoch, "person": str, "room": area_id|None,
     "devices": ["phone", "watch"], "source": "chat"|"panel"|"service",
     "note": str|None, "end_ts": epoch|None}

``room: None`` is an explicit end-of-dwell marker (left / outside /
no longer in that room), not a missing value.
"""

from __future__ import annotations

import copy
import math
import re
import statistics
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Optional

__all__ = [
    "parse_label_text",
    "validate_label",
    "empty_store",
    "validate_store",
    "add_label",
    "dwell_intervals",
    "compare_labels",
    "fit_profiles",
    "apply_suggestions",
    "DEFAULT_SETTINGS",
]

DEFAULT_SETTINGS = {
    # Trim label edges: Pete may message after arriving / before leaving.
    "settle_s": 30.0,
    "tail_trim_s": 15.0,
    # A dwell shorter than this after trimming contributes no samples.
    "min_dwell_s": 60.0,
    # Bermuda log-distance attenuation exponent (global default 3.0).
    "attenuation": 3.0,
    # Target median reported distance to a proxy in the same room.
    "same_room_target_ft": 12.0,
    # Cross-floor sightings should not report closer than one floor.
    "cross_floor_min_ft": 10.0,
    # Minimum joined samples before a suggestion is emitted.
    "min_samples": 20,
    # Clamp fitted deltas so one bad label cannot swing a proxy.
    "max_delta_db": 15.0,
}

_DEVICE_ALIASES = {
    "phone": ("phone", "pixel", "iphone", "mobile"),
    "watch": ("watch", "galaxy watch", "apple watch"),
    "tablet": ("tablet", "ipad"),
}
_END_PHRASES = (
    "left", "leaving", "outside", "out of", "no longer", "done",
    "away", "gone",
)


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
            raise ValueError(f"ts is not epoch or ISO 8601: {ts!r}") from None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        value = parsed.timestamp()
    else:
        raise ValueError(f"ts must be epoch/ISO/datetime, got {ts!r}")
    if not math.isfinite(value):
        raise ValueError("ts must be finite")
    return value


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")


def parse_label_text(
    text: str,
    *,
    rooms: Mapping[str, str] | None = None,
    default_devices: Iterable[str] = ("phone",),
) -> dict:
    """Parse "I'm in X room with my phone and watch" style text.

    ``rooms`` maps area_id -> display name; matching is longest-name
    first, case-insensitive, punctuation-insensitive, and also tries
    the area_id with underscores as spaces. Returns
    {room, devices, is_end, matched_room_text}. Raises ValueError
    when no room matches and the text is not an end marker -- the
    caller should ask Pete which room, never guess.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("label text is empty")
    lowered = " " + re.sub(r"[^a-z0-9/ ]+", " ", text.lower()) + " "
    lowered = re.sub(r"\s+", " ", lowered)

    devices: list[str] = []
    for device, aliases in _DEVICE_ALIASES.items():
        if any(f" {alias} " in lowered or f" {alias}s " in lowered
               for alias in aliases):
            devices.append(device)
    if not devices:
        devices = list(default_devices)

    room: Optional[str] = None
    matched: Optional[str] = None
    if rooms:
        candidates: list[tuple[int, str, str]] = []
        for area_id, name in rooms.items():
            for variant in {name.lower(), area_id.replace("_", " ")}:
                variant_norm = re.sub(r"[^a-z0-9/ ]+", " ", variant)
                variant_norm = re.sub(r"\s+", " ", variant_norm).strip()
                if variant_norm and f" {variant_norm} " in lowered:
                    candidates.append((len(variant_norm), area_id, variant_norm))
        if candidates:
            candidates.sort(reverse=True)
            room = candidates[0][1]
            matched = candidates[0][2]

    is_end = room is None and any(
        f" {phrase} " in lowered for phrase in _END_PHRASES
    )
    if room is None and not is_end:
        raise ValueError(
            f"no known room in label text: {text!r}; ask which room"
        )
    return {
        "room": room,
        "devices": devices,
        "is_end": is_end,
        "matched_room_text": matched,
    }


def validate_label(raw: Mapping) -> dict:
    if not isinstance(raw, Mapping):
        raise ValueError("label must be an object")
    person = raw.get("person") or "Peter"
    if not isinstance(person, str) or not person.strip():
        raise ValueError("label.person is required")
    room = raw.get("room")
    if room is not None and (not isinstance(room, str) or not room.strip()):
        raise ValueError("label.room must be an area id or null (end marker)")
    devices = raw.get("devices") or ["phone"]
    if not isinstance(devices, (list, tuple)) or not devices:
        raise ValueError("label.devices must be a non-empty list")
    devices = [str(d).strip().lower() for d in devices if str(d).strip()]
    if not devices:
        raise ValueError("label.devices must be a non-empty list")
    end_ts = raw.get("end_ts")
    return {
        "id": str(raw.get("id") or uuid.uuid4().hex[:16]),
        "ts": _coerce_ts(raw["ts"]) if "ts" in raw else _coerce_ts(
            datetime.now(timezone.utc)),
        "person": person.strip(),
        "room": room.strip() if isinstance(room, str) else None,
        "devices": devices,
        "source": str(raw.get("source") or "chat"),
        "note": raw.get("note"),
        "end_ts": _coerce_ts(end_ts) if end_ts is not None else None,
    }


def empty_store() -> dict:
    return {"version": 1, "labels": [], "settings": dict(DEFAULT_SETTINGS)}


def validate_store(raw: Any) -> dict:
    if raw is None:
        return empty_store()
    if not isinstance(raw, Mapping):
        raise ValueError("ground-truth store must be an object")
    labels = [validate_label(item) for item in raw.get("labels") or []]
    labels.sort(key=lambda item: item["ts"])
    settings = dict(DEFAULT_SETTINGS)
    for key, value in (raw.get("settings") or {}).items():
        if key in settings and isinstance(value, (int, float)) \
                and not isinstance(value, bool) and math.isfinite(value):
            settings[key] = float(value)
    return {"version": 1, "labels": labels, "settings": settings}


def add_label(store: Mapping, raw: Mapping) -> dict:
    """Return a new store with the label appended (sorted by ts)."""
    validated = validate_store(store)
    validated["labels"].append(validate_label(raw))
    validated["labels"].sort(key=lambda item: item["ts"])
    return validated


def dwell_intervals(
    labels: Iterable[Mapping],
    *,
    now: Any = None,
    max_dwell_s: float = 12 * 3600.0,
) -> list[dict]:
    """Infer dwell [start, end) per label from the next same-person label.

    Explicit end_ts wins; an end-marker label (room None) closes the
    previous dwell and starts none. The final open dwell ends at
    ``now`` (or start + max_dwell_s when now is unknown), flagged
    ``open: true``. Dwells are capped at max_dwell_s so a forgotten
    label cannot claim half a day.
    """
    ordered = sorted((validate_label(item) for item in labels),
                     key=lambda item: item["ts"])
    intervals: list[dict] = []
    for index, label in enumerate(ordered):
        if label["room"] is None:
            continue
        start = label["ts"]
        end = label["end_ts"]
        is_open = False
        if end is None:
            for later in ordered[index + 1:]:
                if later["person"] == label["person"]:
                    end = later["ts"]
                    break
        if end is None:
            is_open = True
            end = _coerce_ts(now) if now is not None else start + max_dwell_s
        end = min(end, start + max_dwell_s)
        if end <= start:
            continue
        intervals.append({
            "label_id": label["id"],
            "person": label["person"],
            "room": label["room"],
            "devices": list(label["devices"]),
            "start_ts": start,
            "end_ts": end,
            "duration_s": end - start,
            "open": is_open,
        })
    return intervals


def _median(values: list[float]) -> Optional[float]:
    return statistics.median(values) if values else None


def compare_labels(
    labels: Iterable[Mapping],
    observations: Iterable[Mapping],
    *,
    device_refs: Mapping[str, str],
    proxy_rooms: Mapping[str, Optional[str]] | None = None,
    room_floors: Mapping[str, Optional[str]] | None = None,
    proxy_floors: Mapping[str, Optional[str]] | None = None,
    settings: Mapping | None = None,
    now: Any = None,
) -> dict:
    """Join labels to observation-log records and summarize.

    ``device_refs`` maps label device names ("phone") to observation
    device_ref hashes. Observation records are the observation_log
    shape: {ts, device_ref, proxies: {pid: {raw_ft, debounced_ft,
    state, rssi_dbm?}}, top_room, bermuda_area?}.
    """
    cfg = dict(DEFAULT_SETTINGS)
    if settings:
        cfg.update({k: float(v) for k, v in settings.items() if k in cfg})
    intervals = dwell_intervals(labels, now=now)
    obs = sorted(observations, key=lambda r: r["ts"])

    per_room: dict[str, dict] = {}
    per_proxy: dict[str, dict] = {}
    per_device: dict[str, dict] = {}
    matched = 0
    classifier_hits = classifier_total = 0
    bermuda_hits = bermuda_total = 0

    for interval in intervals:
        start = interval["start_ts"] + cfg["settle_s"]
        end = interval["end_ts"] - cfg["tail_trim_s"]
        if end - start < cfg["min_dwell_s"]:
            continue
        refs = {device_refs[d] for d in interval["devices"]
                if d in device_refs}
        room_stats = per_room.setdefault(interval["room"], {
            "dwells": 0, "samples": 0, "classifier_hits": 0,
            "classifier_total": 0, "bermuda_hits": 0, "bermuda_total": 0,
        })
        room_stats["dwells"] += 1
        for record in obs:
            if not (start <= record["ts"] < end):
                continue
            if refs and record.get("device_ref") not in refs:
                continue
            matched += 1
            room_stats["samples"] += 1
            top = record.get("top_room")
            if top:
                classifier_total += 1
                room_stats["classifier_total"] += 1
                if top == interval["room"]:
                    classifier_hits += 1
                    room_stats["classifier_hits"] += 1
            bermuda = record.get("bermuda_area")
            if bermuda:
                bermuda_total += 1
                room_stats["bermuda_total"] += 1
                if bermuda == interval["room"]:
                    bermuda_hits += 1
                    room_stats["bermuda_hits"] += 1
            for pid, sighting in (record.get("proxies") or {}).items():
                stats = per_proxy.setdefault(pid, {
                    "same_room_ft": [], "same_floor_ft": [],
                    "cross_floor_ft": [], "other_room_ft": [],
                    "heard": 0, "absent": 0, "offline": 0,
                    "same_room_rssi": [], "cross_floor_rssi": [],
                })
                state = sighting.get("state") or "absent"
                if state in ("heard", "absent", "offline"):
                    stats[state] += 1
                distance = sighting.get("debounced_ft")
                if distance is None:
                    distance = sighting.get("raw_ft")
                if state != "heard" or distance is None or distance <= 0:
                    continue
                proxy_room = (proxy_rooms or {}).get(pid)
                room_floor = (room_floors or {}).get(interval["room"])
                proxy_floor = (proxy_floors or {}).get(pid)
                if proxy_room == interval["room"]:
                    stats["same_room_ft"].append(float(distance))
                    dev = per_device.setdefault(
                        str(record.get("device_ref") or ""), {
                            "same_room_ft": []})
                    dev["same_room_ft"].append(float(distance))
                    if sighting.get("rssi_dbm") is not None:
                        stats["same_room_rssi"].append(
                            float(sighting["rssi_dbm"]))
                else:
                    stats["other_room_ft"].append(float(distance))
                if room_floor and proxy_floor:
                    if room_floor == proxy_floor:
                        stats["same_floor_ft"].append(float(distance))
                    else:
                        stats["cross_floor_ft"].append(float(distance))
                        if sighting.get("rssi_dbm") is not None:
                            stats["cross_floor_rssi"].append(
                                float(sighting["rssi_dbm"]))

    proxy_summary: dict[str, dict] = {}
    for pid, stats in per_proxy.items():
        total = stats["heard"] + stats["absent"] + stats["offline"]
        proxy_summary[pid] = {
            "heard_rate": stats["heard"] / total if total else None,
            "samples": total,
            "same_room_median_ft": _median(stats["same_room_ft"]),
            "same_room_samples": len(stats["same_room_ft"]),
            "same_floor_median_ft": _median(stats["same_floor_ft"]),
            "cross_floor_median_ft": _median(stats["cross_floor_ft"]),
            "cross_floor_samples": len(stats["cross_floor_ft"]),
            "other_room_median_ft": _median(stats["other_room_ft"]),
            "same_room_median_rssi_dbm": _median(stats["same_room_rssi"]),
            "cross_floor_median_rssi_dbm": _median(
                stats["cross_floor_rssi"]),
        }
    for stats in per_room.values():
        stats["classifier_accuracy"] = (
            stats["classifier_hits"] / stats["classifier_total"]
            if stats["classifier_total"] else None)
        stats["bermuda_accuracy"] = (
            stats["bermuda_hits"] / stats["bermuda_total"]
            if stats["bermuda_total"] else None)
    return {
        "intervals": intervals,
        "matched_samples": matched,
        "classifier_accuracy": (
            classifier_hits / classifier_total if classifier_total else None),
        "bermuda_accuracy": (
            bermuda_hits / bermuda_total if bermuda_total else None),
        "per_room": per_room,
        "per_proxy": proxy_summary,
        "per_device": {
            ref: {
                "same_room_median_ft": _median(s["same_room_ft"]),
                "same_room_samples": len(s["same_room_ft"]),
            }
            for ref, s in per_device.items() if ref
        },
        "settings": cfg,
    }


def fit_profiles(
    comparison: Mapping,
    *,
    current_offsets: Mapping[str, Mapping] | None = None,
    settings: Mapping | None = None,
) -> list[dict]:
    """Suggest per-proxy horizontal offset + vertical attenuation.

    Horizontal: shift the RSSI offset so the same-room median
    reported distance moves to ``same_room_target_ft``.
    delta_db = 10*n*log10(median/target); positive offset = closer.
    Vertical: cross-floor sightings reporting closer than one floor
    height get attenuation 10*n*log10(min_ft/median), clamped >= 0
    (Pete's tablet case: 4 ft reported, 10 ft true vertical, n=3
    -> +11.9 dB). Review-only; see apply_suggestions.
    """
    cfg = dict(DEFAULT_SETTINGS)
    if settings:
        cfg.update({k: float(v) for k, v in settings.items() if k in cfg})
    n = cfg["attenuation"]
    suggestions: list[dict] = []
    for pid, stats in sorted((comparison.get("per_proxy") or {}).items()):
        current = (current_offsets or {}).get(pid) or {}
        current_h = float(current.get("rssi_offset_db") or 0.0)
        current_v = float(current.get("vertical_attenuation_db") or 0.0)
        suggestion: dict[str, Any] = {
            "proxy_id": pid,
            "current_rssi_offset_db": current_h,
            "current_vertical_attenuation_db": current_v,
            "suggested_rssi_offset_db": None,
            "suggested_vertical_attenuation_db": None,
            "same_room_median_ft": stats.get("same_room_median_ft"),
            "same_room_samples": stats.get("same_room_samples", 0),
            "cross_floor_median_ft": stats.get("cross_floor_median_ft"),
            "cross_floor_samples": stats.get("cross_floor_samples", 0),
            "confidence": "low",
        }
        confidences = []
        median_same = stats.get("same_room_median_ft")
        if median_same and stats.get("same_room_samples", 0) \
                >= cfg["min_samples"]:
            delta = 10 * n * math.log10(
                median_same / cfg["same_room_target_ft"])
            delta = max(-cfg["max_delta_db"],
                        min(cfg["max_delta_db"], delta))
            suggestion["suggested_rssi_offset_db"] = round(
                current_h + delta, 1)
            suggestion["horizontal_delta_db"] = round(delta, 1)
            confidences.append(stats["same_room_samples"])
        median_cross = stats.get("cross_floor_median_ft")
        if median_cross and stats.get("cross_floor_samples", 0) \
                >= cfg["min_samples"]:
            needed = 10 * n * math.log10(
                cfg["cross_floor_min_ft"] / median_cross)
            needed = max(0.0, min(cfg["max_delta_db"], needed))
            suggestion["suggested_vertical_attenuation_db"] = round(
                max(current_v, needed), 1)
            suggestion["vertical_delta_db"] = round(
                suggestion["suggested_vertical_attenuation_db"] - current_v, 1)
            confidences.append(stats["cross_floor_samples"])
        if confidences:
            weakest = min(confidences)
            suggestion["confidence"] = (
                "high" if weakest >= 200 else
                "medium" if weakest >= 60 else "low")
            suggestions.append(suggestion)
    return suggestions


def apply_suggestions(
    locating_config: Mapping,
    suggestions: Iterable[Mapping],
    *,
    approved: bool = False,
) -> dict:
    """Merge approved suggestions into locating config adjustments.

    Refuses without approved=True: fitting is automatic, applying
    is Pete's call (review table first). Returns a new config dict;
    caller validates/saves through the normal locating save path,
    which writes horizontal offsets through to Bermuda.
    """
    if not approved:
        raise ValueError(
            "ground-truth suggestions are review-only; "
            "pass approved=True after Pete reviews the table")
    config = copy.deepcopy(dict(locating_config))
    adjustments = {
        row["proxy_id"]: dict(row)
        for row in config.get("proxy_adjustments") or []
    }
    for suggestion in suggestions:
        pid = suggestion["proxy_id"]
        row = adjustments.setdefault(pid, {
            "proxy_id": pid,
            "profile_id": None,
            "rssi_offset_override_db": None,
            "vertical_attenuation_override_db": None,
        })
        if suggestion.get("suggested_rssi_offset_db") is not None:
            row["rssi_offset_override_db"] = float(
                suggestion["suggested_rssi_offset_db"])
        if suggestion.get("suggested_vertical_attenuation_db") is not None:
            row["vertical_attenuation_override_db"] = float(
                suggestion["suggested_vertical_attenuation_db"])
    config["proxy_adjustments"] = sorted(
        adjustments.values(), key=lambda row: row["proxy_id"])
    return config


def fit_client_profiles(
    comparison: Mapping,
    *,
    current_offsets: Mapping[str, float] | None = None,
    settings: Mapping | None = None,
) -> list[dict]:
    """Suggest per-client TX offsets from same-room medians.

    A client transmitting weaker than Bermuda's reference reports
    same-room distances too large; tx_offset = 10*n*log10(
    median/target), positive shrinks corrected distance. Confounded
    with proxy offsets: fit one side at a time, review-only.
    """
    cfg = dict(DEFAULT_SETTINGS)
    if settings:
        cfg.update({k: float(v) for k, v in settings.items() if k in cfg})
    n = cfg["attenuation"]
    suggestions = []
    for ref, stats in sorted((comparison.get("per_device") or {}).items()):
        median = stats.get("same_room_median_ft")
        samples = stats.get("same_room_samples", 0)
        if not median or samples < cfg["min_samples"]:
            continue
        current = float((current_offsets or {}).get(ref) or 0.0)
        delta = 10 * n * math.log10(median / cfg["same_room_target_ft"])
        delta = max(-cfg["max_delta_db"], min(cfg["max_delta_db"], delta))
        suggestions.append({
            "device_ref": ref,
            "current_tx_offset_db": current,
            "suggested_tx_offset_db": round(current + delta, 1),
            "delta_db": round(delta, 1),
            "same_room_median_ft": median,
            "same_room_samples": samples,
            "confidence": (
                "high" if samples >= 200 else
                "medium" if samples >= 60 else "low"),
        })
    return suggestions


def fit_client_formula(
    pairs: Iterable[tuple[float, float]],
    *,
    attenuation: float = 3.0,
) -> dict:
    """Fit constant-dB vs power-law from paired same-place medians.

    ``pairs`` are (client_reported_ft, reference_reported_ft) for a
    client beside a reference device. Constant TX-power difference
    is a constant ratio (Bermuda distance is exponential in RSSI);
    a power law ``reference = scale * client ** exponent`` only
    wins when the ratio truly changes with range. Recommendation
    requires the power law to cut log-RMSE by 20% with exponent
    outside 0.9-1.1, so noise does not invent nonlinearity.
    """
    pts = [(float(c), float(r)) for c, r in pairs if c > 0 and r > 0]
    if len(pts) < 3:
        raise ValueError("need at least 3 paired medians to fit")
    ratios = sorted(c / r for c, r in pts)
    median_ratio = ratios[len(ratios) // 2] if len(ratios) % 2 else (
        ratios[len(ratios) // 2 - 1] + ratios[len(ratios) // 2]) / 2
    xs = [math.log(c) for c, _ in pts]
    ys = [math.log(r) for _, r in pts]
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    denom = sum((x - mx) ** 2 for x in xs)
    exponent = (
        sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom
        if denom else 1.0)
    scale = math.exp(my - exponent * mx)

    def rmse_log(predict) -> float:
        return math.sqrt(sum(
            (math.log(predict(c)) - math.log(r)) ** 2
            for c, r in pts) / len(pts))

    const_rmse = rmse_log(lambda c: c / median_ratio)
    power_rmse = rmse_log(lambda c: scale * c ** exponent)
    use_power = (
        power_rmse < 0.8 * const_rmse
        and not 0.9 <= exponent <= 1.1)
    return {
        "pairs": len(pts),
        "median_ratio": round(median_ratio, 3),
        "tx_offset_db": round(
            10 * attenuation * math.log10(median_ratio), 1),
        "constant_rmse_log": round(const_rmse, 3),
        "power_scale": round(scale, 6),
        "power_exponent": round(exponent, 3),
        "power_rmse_log": round(power_rmse, 3),
        "recommended_formula": "power_law" if use_power else "constant_db",
    }


def apply_client_suggestions(
    locating_config: Mapping,
    suggestions: Iterable[Mapping],
    *,
    approved: bool = False,
) -> dict:
    """Merge approved client TX suggestions as device overrides."""
    if not approved:
        raise ValueError(
            "client suggestions are review-only; "
            "pass approved=True after Pete reviews the table")
    config = copy.deepcopy(dict(locating_config))
    adjustments = {
        row["device_ref"]: dict(row)
        for row in config.get("client_adjustments") or []
    }
    for suggestion in suggestions:
        ref = suggestion["device_ref"]
        row = adjustments.setdefault(ref, {
            "device_ref": ref,
            "profile_id": None,
            "tx_offset_override_db": None,
        })
        row["tx_offset_override_db"] = float(
            suggestion["suggested_tx_offset_db"])
    config["client_adjustments"] = sorted(
        adjustments.values(), key=lambda row: row["device_ref"])
    return config
