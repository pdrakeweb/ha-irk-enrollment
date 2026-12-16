"""Self-reinforcing calibration: gates, caps/decay, holdout batch."""

import sys
import time
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1] / "custom_components" / "irk_enrollment"),
)

from calibration import fit_classifier, new_session  # noqa: E402
from self_calibration import (  # noqa: E402
    DEFAULT_SETTINGS,
    add_sample,
    effective_pseudo_windows,
    empty_store,
    gate_reasons,
    public_payload,
    run_batch,
    validate_store,
)

NOW = 1_800_000_000.0


def _shadow(**over):
    shadow = {
        "evidence_gate": None,
        "status": "known",
        "classifier_room": "Office",
        "confirmed_room": "Office",
        "confirmed_area_id": "office",
        "classifier_agrees": True,
        "classifier_confidence": 0.97,
        "margin": 0.9,
        "proxies_heard": 3,
        "data_age_seconds": 2.0,
    }
    shadow.update(over)
    return shadow


def _gate(shadow=None, **over):
    args = {
        "nearest_proxy_room_ids": ["office"],
        "dwell_seconds": 300,
        "seconds_since_transition": None,
        "manual_samples_in_room": 24,
        "settings": dict(DEFAULT_SETTINGS),
    }
    args.update(over)
    return gate_reasons(shadow or _shadow(), **args)


def test_gates_pass_only_with_independent_agreement():
    assert _gate() == []
    assert "bermuda_disagrees" in _gate(_shadow(classifier_agrees=False))
    assert "nearest_proxy_room_mismatch" in _gate(
        nearest_proxy_room_ids=["kitchen"]
    )
    assert "dwell_too_short" in _gate(dwell_seconds=30)
    assert "recent_transition" in _gate(seconds_since_transition=10)
    assert "no_manual_seed" in _gate(manual_samples_in_room=0)
    assert "confidence_low" in _gate(_shadow(classifier_confidence=0.7))
    assert "margin_low" in _gate(_shadow(margin=0.1))
    assert "stale_data" in _gate(_shadow(data_age_seconds=60))
    assert "status_not_known" in _gate(_shadow(status="between"))


def _sample(room="Office", ts=NOW, feet=5.0):
    return {
        "id": f"s{ts}-{room}",
        "device_key": "dev1",
        "room": room,
        "ts": ts,
        "distances": {"p1": feet, "p2": 40.0},
        "confidence": 0.97,
        "margin": 0.9,
        "dwell_seconds": 300,
        "source": "pseudo",
    }


def test_caps_decay_and_no_seed_room():
    store = empty_store()
    for i in range(100):
        add_sample(store, _sample(ts=NOW - i))
    add_sample(store, _sample(room="Kitchen", ts=NOW))
    effective = effective_pseudo_windows(
        store, "dev1", {"Office": 24, "Kitchen": 0}, NOW
    )
    # Cap: min(60, 0.5 * 24 manual) = 12 effective weight.
    assert abs(sum(w for _, w in effective["Office"]) - 12.0) < 0.01
    assert "Kitchen" not in effective  # no manual seed, no pseudo
    old = empty_store()
    add_sample(old, _sample(ts=NOW - 30 * 86400))
    decayed = effective_pseudo_windows(old, "dev1", {"Office": 24}, NOW)
    assert abs(sum(w for _, w in decayed["Office"]) - 0.5) < 0.01


def _manual_store():
    sessions = []
    for room, near, far in (("Office", 5.0, 40.0), ("Kitchen", 40.0, 5.0)):
        windows = [
            {
                "ts": NOW - 10000 + i,
                "distances": {
                    "p1": near * (1 + (i % 3) * 0.05),
                    "p2": far * (1 + (i % 2) * 0.05),
                },
            }
            for i in range(30)
        ]
        sessions.append(
            new_session("dev1", room, "center", windows, "2026-12-16T00:00:00+00:00")
        )
    return {"schema": 1, "sessions": sessions}


def test_batch_holdout_recommends_clean_pseudo():
    store = empty_store()
    for i in range(40):
        add_sample(store, _sample(ts=NOW - i * 60, feet=5.0 + (i % 3) * 0.2))
    batch = run_batch(
        store, _manual_store(), "dev1",
        {"Office": 30, "Kitchen": 30}, NOW, known_proxies={"p1", "p2"},
    )
    assert batch["baseline"]["n"] == 12  # every 5th of 60 manual
    assert batch["candidate"]["accuracy"] == 1.0
    assert batch["drift"]["outlier_pct"] == 0.0
    assert batch["recommend_promotion"] is True
    assert batch["proposed_rooms"]["Office"]["effective_weight"] <= 15.0


def test_batch_blocks_outlier_pseudo():
    store = empty_store()
    for i in range(40):
        bad = _sample(ts=NOW - i * 60, feet=120.0)
        bad["distances"] = {"p1": 120.0, "p2": 2.0}  # kitchen-like
        add_sample(store, bad)
    batch = run_batch(
        store, _manual_store(), "dev1",
        {"Office": 30, "Kitchen": 30}, NOW, known_proxies={"p1", "p2"},
    )
    assert batch["recommend_promotion"] is False
    assert batch["blocked_reasons"]


def test_promoted_pseudo_spot_weight_capped_not_measured():
    effective = {"Office": [({"p1": 5.0, "p2": 40.0}, 12.0)]}
    classifier = fit_classifier(
        _manual_store(), "dev1", known_proxies={"p1", "p2"},
        pseudo_windows=effective,
    )
    office = next(m for m in classifier.models if m.room == "Office")
    assert office.measured_samples == 30
    pseudo_spot = next(
        s for s in office.spots if s.spot == "self-calibrated (shadow)"
    )
    assert abs(pseudo_spot.weight - 12.0 / 42.0) < 0.001


def test_store_roundtrip_and_public_payload_no_keys():
    store = empty_store()
    add_sample(store, _sample())
    restored = validate_store(store)
    assert restored["samples"][0]["source"] == "pseudo"
    payload = public_payload(
        restored, {"dev1": {"Office": 24}}, ["dev1"], NOW
    )
    assert "dev1" not in str(payload)
    assert payload["devices"][0]["pseudo_total"] == 1
    assert payload["shadow_mode"] is True
