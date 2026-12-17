"""Self-reinforcing (pseudo-label) calibration. Pure Python, no HA.

Shadow only. When the room classifier, Bermuda, the nearest proxy's
room, and a stable dwell all agree at high confidence, the current
per-proxy distances are recorded as a *pseudo-labeled* signal sample
in a store kept strictly separate from manual calibration sessions.
Pseudo samples never enter the live classifier on their own: a
periodic batch refit validates them against held-out manual samples
(accuracy / log-loss / confusion, drift, outliers) and produces a
proposal. Only Pete's explicit promotion applies pseudo samples, and
even then their effective weight is capped relative to manual data
and decays with age, so the loop cannot confirm its own errors into
dominance. Manual calibration always remains the ground truth.
"""

from __future__ import annotations

import math
import statistics
import uuid
from datetime import datetime, timezone

try:
    from .calibration import fit_classifier, sessions_for
    from .room_classifier import observation_from_distances
except ImportError:  # pragma: no cover - offline tests
    from calibration import fit_classifier, sessions_for  # type: ignore[no-redef]
    from room_classifier import observation_from_distances  # type: ignore[no-redef]

SCHEMA_VERSION = 1
MAX_SAMPLES = 4000
MAX_BATCHES = 50

DEFAULT_SETTINGS = {
    "enabled": True,
    "min_confidence": 0.90,
    "min_margin": 0.50,
    "min_dwell_seconds": 120,
    "min_manual_samples": 8,
    "min_proxies_heard": 2,
    "max_data_age_seconds": 15,
    "sample_interval_seconds": 60,
    "max_samples_per_room": 200,
    "half_life_days": 30.0,
    # Pseudo effective weight per room never exceeds this fraction
    # of the room's manual sample count (and never this absolute cap).
    "max_weight_fraction_of_manual": 0.5,
    "max_effective_weight": 60.0,
    "batch_interval_hours": 24.0,
    "batch_min_new_samples": 20,
}


def empty_store() -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "settings": dict(DEFAULT_SETTINGS),
        "samples": [],
        "batches": [],
        "promoted_batch_id": None,
        "promoted_at": None,
        "last_batch_at": None,
        "samples_at_last_batch": 0,
    }


def validate_settings(raw: object) -> dict:
    settings = dict(DEFAULT_SETTINGS)
    if isinstance(raw, dict):
        for key, default in DEFAULT_SETTINGS.items():
            value = raw.get(key, default)
            if isinstance(default, bool):
                settings[key] = bool(value)
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                settings[key] = type(default)(value)
    # Clamp to sane ranges; gates must stay strict.
    settings["min_confidence"] = min(0.999, max(0.5, settings["min_confidence"]))
    settings["min_margin"] = min(0.99, max(0.0, settings["min_margin"]))
    settings["min_dwell_seconds"] = min(3600, max(0, settings["min_dwell_seconds"]))
    settings["min_manual_samples"] = min(200, max(1, settings["min_manual_samples"]))
    settings["min_proxies_heard"] = min(10, max(1, settings["min_proxies_heard"]))
    settings["max_data_age_seconds"] = min(300, max(1, settings["max_data_age_seconds"]))
    settings["sample_interval_seconds"] = min(3600, max(5, settings["sample_interval_seconds"]))
    settings["max_samples_per_room"] = min(2000, max(1, settings["max_samples_per_room"]))
    settings["half_life_days"] = min(365.0, max(1.0, settings["half_life_days"]))
    settings["max_weight_fraction_of_manual"] = min(
        1.0, max(0.0, settings["max_weight_fraction_of_manual"])
    )
    settings["max_effective_weight"] = min(500.0, max(0.0, settings["max_effective_weight"]))
    settings["batch_interval_hours"] = min(24 * 30.0, max(1.0, settings["batch_interval_hours"]))
    settings["batch_min_new_samples"] = min(10000, max(1, settings["batch_min_new_samples"]))
    return settings


def validate_store(data: object) -> dict:
    if not isinstance(data, dict) or data.get("schema") != SCHEMA_VERSION:
        raise ValueError("unsupported self-calibration schema")
    samples_in = data.get("samples")
    if not isinstance(samples_in, list) or len(samples_in) > MAX_SAMPLES:
        raise ValueError("self-calibration samples invalid")
    samples = []
    for raw in samples_in:
        if not isinstance(raw, dict):
            raise ValueError("self-calibration sample invalid")
        distances_in = raw.get("distances")
        if not isinstance(distances_in, dict) or not distances_in:
            raise ValueError("self-calibration sample distances missing")
        distances = {}
        for proxy, feet in distances_in.items():
            if not isinstance(proxy, str) or not proxy:
                raise ValueError("self-calibration proxy invalid")
            if not isinstance(feet, (int, float)) or isinstance(feet, bool):
                raise ValueError("self-calibration distance invalid")
            if not 0 < float(feet) <= 1000:
                raise ValueError("self-calibration distance out of range")
            distances[proxy] = round(float(feet), 2)
        room = raw.get("room")
        device_key = raw.get("device_key")
        if not isinstance(room, str) or not room.strip():
            raise ValueError("self-calibration room invalid")
        if not isinstance(device_key, str) or not device_key.strip():
            raise ValueError("self-calibration device invalid")
        samples.append(
            {
                "id": str(raw.get("id") or uuid.uuid4().hex),
                "device_key": device_key,
                "room": room.strip()[:80],
                "ts": float(raw.get("ts") or 0.0),
                "distances": distances,
                "confidence": float(raw.get("confidence") or 0.0),
                "margin": float(raw.get("margin") or 0.0),
                "dwell_seconds": float(raw.get("dwell_seconds") or 0.0),
                "source": "pseudo",
            }
        )
    batches = data.get("batches")
    if not isinstance(batches, list):
        batches = []
    store = empty_store()
    store["settings"] = validate_settings(data.get("settings"))
    store["samples"] = samples
    store["batches"] = [b for b in batches if isinstance(b, dict)][-MAX_BATCHES:]
    store["promoted_batch_id"] = data.get("promoted_batch_id") or None
    store["promoted_at"] = data.get("promoted_at") or None
    store["last_batch_at"] = data.get("last_batch_at") or None
    try:
        store["samples_at_last_batch"] = int(data.get("samples_at_last_batch") or 0)
    except (TypeError, ValueError):
        store["samples_at_last_batch"] = 0
    return store


def gate_reasons(
    shadow: dict,
    *,
    nearest_proxy_room_ids: list[str] | None,
    dwell_seconds: float,
    seconds_since_transition: float | None,
    manual_samples_in_room: int,
    settings: dict,
) -> list[str]:
    """Why this tick must NOT become a pseudo sample ([] = record).

    Every gate is independent evidence, not the classifier grading
    itself: Bermuda agreement, nearest-proxy room, stable dwell with
    no recent transition, freshness, and a manual seed in the room.
    """
    reasons: list[str] = []
    if not settings.get("enabled", True):
        reasons.append("disabled")
    if shadow.get("evidence_gate"):
        reasons.append("evidence_gate")
    if shadow.get("status") != "known":
        reasons.append("status_not_known")
    room = shadow.get("classifier_room")
    if not room:
        reasons.append("no_classifier_room")
    if shadow.get("confirmed_room") != room or not room:
        reasons.append("not_confirmed")
    if shadow.get("classifier_agrees") is not True:
        reasons.append("bermuda_disagrees")
    if float(shadow.get("classifier_confidence") or 0.0) < settings["min_confidence"]:
        reasons.append("confidence_low")
    if float(shadow.get("margin") or 0.0) < settings["min_margin"]:
        reasons.append("margin_low")
    if int(shadow.get("proxies_heard") or 0) < settings["min_proxies_heard"]:
        reasons.append("too_few_proxies")
    age = shadow.get("data_age_seconds")
    if age is None or float(age) > settings["max_data_age_seconds"]:
        reasons.append("stale_data")
    if dwell_seconds < settings["min_dwell_seconds"]:
        reasons.append("dwell_too_short")
    if (
        seconds_since_transition is not None
        and seconds_since_transition < settings["min_dwell_seconds"]
    ):
        reasons.append("recent_transition")
    if manual_samples_in_room < settings["min_manual_samples"]:
        reasons.append("no_manual_seed")
    area_id = shadow.get("confirmed_area_id") or shadow.get("best_area_id")
    if not nearest_proxy_room_ids or area_id not in nearest_proxy_room_ids:
        reasons.append("nearest_proxy_room_mismatch")
    return reasons


def add_sample(store: dict, sample: dict) -> bool:
    """Append with per device+room cap (oldest dropped)."""
    settings = store["settings"]
    same = [
        s
        for s in store["samples"]
        if s["device_key"] == sample["device_key"] and s["room"] == sample["room"]
    ]
    if len(same) >= settings["max_samples_per_room"]:
        oldest = min(same, key=lambda s: s["ts"])
        store["samples"].remove(oldest)
    if len(store["samples"]) >= MAX_SAMPLES:
        store["samples"].pop(0)
    store["samples"].append(sample)
    return True


def sample_weight(sample: dict, now_epoch: float, settings: dict) -> float:
    age_days = max(0.0, (now_epoch - float(sample["ts"])) / 86400.0)
    return 0.5 ** (age_days / settings["half_life_days"])


def effective_pseudo_windows(
    store: dict,
    device_key: str,
    manual_counts: dict[str, int],
    now_epoch: float,
) -> dict[str, list[tuple[dict, float]]]:
    """Decayed, capped pseudo windows per room for classifier fit.

    Returns {room: [(distances, weight)]} scaled so total weight per
    room <= min(max_effective_weight,
    max_weight_fraction_of_manual * manual_samples). Rooms without a
    manual seed contribute nothing.
    """
    settings = store["settings"]
    by_room: dict[str, list[tuple[dict, float]]] = {}
    for sample in store["samples"]:
        if sample["device_key"] != device_key:
            continue
        by_room.setdefault(sample["room"], []).append(
            (sample["distances"], sample_weight(sample, now_epoch, settings))
        )
    out: dict[str, list[tuple[dict, float]]] = {}
    for room, rows in by_room.items():
        manual = manual_counts.get(room, 0)
        cap = min(
            settings["max_effective_weight"],
            settings["max_weight_fraction_of_manual"] * manual,
        )
        total = sum(w for _, w in rows)
        if cap <= 0 or total <= 0:
            continue
        scale = min(1.0, cap / total)
        out[room] = [(d, w * scale) for d, w in rows]
    return out


def counts_by_room(store: dict, device_key: str | None = None) -> dict[str, int]:
    counts: dict[str, int] = {}
    for sample in store["samples"]:
        if device_key is not None and sample["device_key"] != device_key:
            continue
        counts[sample["room"]] = counts.get(sample["room"], 0) + 1
    return counts


def _holdout_split(manual_store: dict, device_key: str):
    """Deterministic holdout: every 5th manual window per room.

    Returns (train_store, holdout [(room, distances)]). Holdout is
    manual only, so pseudo data can never grade itself.
    """
    train_sessions = []
    holdout: list[tuple[str, dict]] = []
    per_room_index: dict[str, int] = {}
    for session in sessions_for(manual_store, device_key):
        room = session["room"]
        kept = []
        for window in session["windows"]:
            index = per_room_index.get(room, 0)
            per_room_index[room] = index + 1
            if index % 5 == 4:
                holdout.append((room, window["distances"]))
            else:
                kept.append(window)
        if kept:
            train_sessions.append({**session, "windows": kept})
    other = [
        s for s in manual_store.get("sessions", [])
        if s["device_key"] != device_key
    ]
    return {"schema": 1, "sessions": other + train_sessions}, holdout


def _score(classifier, holdout: list[tuple[str, dict]]) -> dict:
    if not holdout:
        return {"n": 0, "accuracy": None, "log_loss": None, "confusion": {}}
    correct = 0
    log_loss = 0.0
    confusion: dict[str, dict[str, int]] = {}
    for room, distances in holdout:
        result = classifier.update(observation_from_distances(distances))
        predicted = result.room or "unknown"
        confusion.setdefault(room, {})[predicted] = (
            confusion.setdefault(room, {}).get(predicted, 0) + 1
        )
        if predicted == room:
            correct += 1
        log_loss -= math.log(max(result.posteriors.get(room, 0.0), 1e-9))
    return {
        "n": len(holdout),
        "accuracy": round(correct / len(holdout), 4),
        "log_loss": round(log_loss / len(holdout), 4),
        "confusion": confusion,
    }


def _drift_and_outliers(
    manual_store: dict, device_key: str, pseudo: list[dict]
) -> dict:
    """Per-room median log-distance drift + outlier fraction.

    Outlier: pseudo window whose distances sit >0.5 dex (about 3x)
    from the manual median on a majority of shared proxies.
    """
    manual_by_room: dict[str, dict[str, list[float]]] = {}
    for session in sessions_for(manual_store, device_key):
        room = manual_by_room.setdefault(session["room"], {})
        for window in session["windows"]:
            for proxy, feet in window["distances"].items():
                room.setdefault(proxy, []).append(math.log10(max(feet, 1.0)))
    medians = {
        room: {p: statistics.median(v) for p, v in proxies.items()}
        for room, proxies in manual_by_room.items()
    }
    rooms: dict[str, dict] = {}
    total = 0
    outliers = 0
    for sample in pseudo:
        room = sample["room"]
        row = rooms.setdefault(
            room, {"samples": 0, "outliers": 0, "drift_dex": None, "_drift": []}
        )
        row["samples"] += 1
        total += 1
        shared = [
            (proxy, math.log10(max(feet, 1.0)))
            for proxy, feet in sample["distances"].items()
            if proxy in medians.get(room, {})
        ]
        if shared:
            diffs = [abs(v - medians[room][p]) for p, v in shared]
            row["_drift"].append(statistics.median(diffs))
            if sum(1 for d in diffs if d > 0.5) > len(diffs) / 2:
                row["outliers"] += 1
                outliers += 1
    for row in rooms.values():
        drift = row.pop("_drift")
        row["drift_dex"] = round(statistics.median(drift), 3) if drift else None
        row["outlier_pct"] = (
            round(100.0 * row["outliers"] / row["samples"], 1)
            if row["samples"]
            else 0.0
        )
    return {
        "rooms": rooms,
        "samples": total,
        "outliers": outliers,
        "outlier_pct": round(100.0 * outliers / total, 1) if total else 0.0,
    }


def run_batch(
    store: dict,
    manual_store: dict,
    device_key: str,
    manual_counts: dict[str, int],
    now_epoch: float,
    known_proxies: list[str] | set[str] | None = None,
    distance_transform=None,
) -> dict:
    """Periodic batch analysis for one device; returns a proposal.

    Compares manual-only vs manual+pseudo (capped/decayed) on held-out
    manual windows. Recommendation requires: enough holdout, log-loss
    and accuracy not worse, outlier share under 20%.
    """
    pseudo = [s for s in store["samples"] if s["device_key"] == device_key]
    train_store, holdout = _holdout_split(manual_store, device_key)
    if distance_transform is not None:
        holdout = [
            (room, distance_transform(room, distances))
            for room, distances in holdout
        ]
    baseline = fit_classifier(
        train_store, device_key, known_proxies=known_proxies,
        distance_transform=distance_transform)
    effective = effective_pseudo_windows(store, device_key, manual_counts, now_epoch)
    candidate = fit_classifier(
        train_store,
        device_key,
        known_proxies=known_proxies,
        pseudo_windows=effective,
        distance_transform=distance_transform,
    )
    base_score = _score(baseline, holdout)
    cand_score = _score(candidate, holdout)
    drift = _drift_and_outliers(manual_store, device_key, pseudo)
    reasons: list[str] = []
    if not pseudo:
        reasons.append("no_pseudo_samples")
    if base_score["n"] < 10:
        reasons.append("holdout_too_small")
    if drift["outlier_pct"] >= 20.0:
        reasons.append("outlier_share_high")
    if base_score["log_loss"] is not None and cand_score["log_loss"] is not None:
        if cand_score["log_loss"] > base_score["log_loss"] + 0.02:
            reasons.append("holdout_log_loss_worse")
        if (cand_score["accuracy"] or 0) < (base_score["accuracy"] or 0):
            reasons.append("holdout_accuracy_worse")
    proposed = {
        room: {
            "pseudo_samples": len(rows),
            "effective_weight": round(sum(w for _, w in rows), 2),
            "manual_samples": manual_counts.get(room, 0),
        }
        for room, rows in sorted(effective.items())
    }
    batch = {
        "id": uuid.uuid4().hex,
        "device_key": device_key,
        "created_at": datetime.fromtimestamp(now_epoch, timezone.utc).isoformat(),
        "pseudo_samples": len(pseudo),
        "baseline": base_score,
        "candidate": cand_score,
        "drift": drift,
        "proposed_rooms": proposed,
        "recommend_promotion": not reasons,
        "blocked_reasons": reasons,
        "status": "proposed",
    }
    return batch


def public_payload(
    store: dict,
    manual_counts_by_device: dict[str, dict[str, int]],
    device_keys: list[str],
    now_epoch: float,
) -> dict:
    """Panel-safe summary: no device keys, no proxy ids."""
    devices = []
    for index, key in enumerate(device_keys):
        manual = manual_counts_by_device.get(key, {})
        pseudo_counts = counts_by_room(store, key)
        effective = effective_pseudo_windows(store, key, manual, now_epoch)
        rooms = sorted(set(manual) | set(pseudo_counts))
        devices.append(
            {
                "device_index": index,
                "rooms": [
                    {
                        "room": room,
                        "manual_samples": manual.get(room, 0),
                        "pseudo_samples": pseudo_counts.get(room, 0),
                        "effective_weight": round(
                            sum(w for _, w in effective.get(room, [])), 2
                        ),
                    }
                    for room in rooms
                ],
                "manual_total": sum(manual.values()),
                "pseudo_total": sum(pseudo_counts.values()),
            }
        )
    batches = []
    for batch in store["batches"][-10:]:
        clean = {k: v for k, v in batch.items() if k != "device_key"}
        clean["device_index"] = (
            device_keys.index(batch["device_key"])
            if batch.get("device_key") in device_keys
            else None
        )
        batches.append(clean)
    return {
        "settings": dict(store["settings"]),
        "devices": devices,
        "batches": list(reversed(batches)),
        "last_batch_at": store.get("last_batch_at"),
        "promoted_batch_id": store.get("promoted_batch_id"),
        "promoted_at": store.get("promoted_at"),
        "shadow_mode": True,
    }
