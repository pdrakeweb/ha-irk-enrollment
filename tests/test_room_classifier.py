"""Tests for the room classifier on debounced per-proxy distances.

Phase 2 (Pete, Dec 15, 2026): input is Bermuda per-proxy distances
after debouncing, as log10(feet) features. Synthetic fingerprints plus
the Dec 15 couch calibration point: Pete on the living-room couch,
phone on the couch arm, about 12 ft from the tablet (between living
room and kitchen), 20 ft from the kitchen S10, 25 ft from the basement
USB adapter (one floor between), 35 ft from the attic proxy (one floor
between). Bermuda read Kitchen that day; the classifier must read
Living Room.
"""

import importlib.util
import random
import sys
from pathlib import Path

# Load by path: importing the package would pull in Home Assistant
# dependencies, and these modules are deliberately HA-free.
_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _BASE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_rc = _load("room_classifier")
RoomClassifier = _rc.RoomClassifier
bayes_posteriors = _rc.bayes_posteriors
fit_room = _rc.fit_room
knn_posteriors = _rc.knn_posteriors
observation_from_distances = _rc.observation_from_distances

PROXIES = ["tablet", "kitchen_s10", "kitchen_gw", "basement", "attic"]

# Per-room mean debounced distance per proxy (ft); None = not heard.
ROOM_MEANS_FT = {
    "Living Room": {
        "tablet": 12, "kitchen_s10": 20, "kitchen_gw": 22,
        "basement": 25, "attic": 35,
    },
    "Kitchen": {
        "tablet": 14, "kitchen_s10": 8, "kitchen_gw": 10,
        "basement": 28, "attic": 45,
    },
    "Basement": {
        "tablet": 45, "kitchen_s10": 48, "kitchen_gw": 50,
        "basement": 8, "attic": None,
    },
    "Upstairs": {
        "tablet": 38, "kitchen_s10": 42, "kitchen_gw": 44,
        "basement": None, "attic": 10,
    },
}

# Dec 15 couch fixture, Pete's stated distances (ft).
COUCH_FT = {
    "tablet": 12, "kitchen_s10": 20, "kitchen_gw": 22,
    "basement": 25, "attic": 35,
}
COUCH = observation_from_distances(COUCH_FT)


def make_windows(room, count=20, seed=7, sigma_log=0.12):
    rng = random.Random(hash((room, seed)) & 0xFFFF)
    windows = []
    for _ in range(count):
        distances = {}
        for proxy, mean_ft in ROOM_MEANS_FT[room].items():
            if mean_ft is None:
                if rng.random() < 0.1:  # occasionally barely heard, far
                    distances[proxy] = 90 * 10 ** rng.gauss(0, sigma_log)
                continue
            distances[proxy] = mean_ft * 10 ** rng.gauss(0, sigma_log)
        windows.append(observation_from_distances(distances))
    return windows


def make_classifier(**kwargs):
    models = [
        fit_room(room, make_windows(room), PROXIES) for room in ROOM_MEANS_FT
    ]
    fingerprints = [
        (room, w) for room in ROOM_MEANS_FT for w in make_windows(room, count=6)
    ]
    return RoomClassifier(models=models, fingerprints=fingerprints, **kwargs)


def test_couch_fixture_is_living_room_not_kitchen():
    models = [fit_room(r, make_windows(r), PROXIES) for r in ROOM_MEANS_FT]
    post = bayes_posteriors(models, COUCH)
    assert max(post, key=post.get) == "Living Room"
    assert post["Living Room"] > post["Kitchen"]


def test_couch_without_tablet_still_living_room():
    # Tablet dropped out (backgrounded): excluded from scoring, the
    # remaining proxies must still separate couch from kitchen. This
    # is the Dec 15 failure mode, where nearest-proxy said Kitchen.
    models = [fit_room(r, make_windows(r), PROXIES) for r in ROOM_MEANS_FT]
    obs = {p: v for p, v in COUCH.items() if p != "tablet"}
    post = bayes_posteriors(
        models, obs, active_proxies=set(PROXIES) - {"tablet"}
    )
    assert max(post, key=post.get) == "Living Room"


def test_each_room_classifies_to_itself():
    clf = make_classifier(smoothing_alpha=1.0, switch_dwell_windows=1)
    for room, means in ROOM_MEANS_FT.items():
        obs = observation_from_distances(
            {p: m for p, m in means.items() if m is not None}
        )
        clf._current_room = None
        clf._smoothed = {}
        result = clf.update(obs)
        assert result.room == room, (room, result.posteriors)
        assert result.model_used == "bayes"
        assert result.confidence > 0.5


def test_missing_proxy_is_evidence():
    # Basement adapter close + attic silent => Basement, even though
    # the tablet hears the device far in both Basement and Upstairs.
    models = [fit_room(r, make_windows(r), PROXIES) for r in ROOM_MEANS_FT]
    obs = observation_from_distances(
        {"tablet": 45, "basement": 8, "kitchen_s10": 48}
    )
    post = bayes_posteriors(models, obs)
    assert max(post, key=post.get) == "Basement"


def test_hysteresis_prevents_flapping():
    clf = make_classifier()
    kitchen = observation_from_distances(
        {p: m for p, m in ROOM_MEANS_FT["Kitchen"].items() if m}
    )
    living = observation_from_distances(
        {p: m for p, m in ROOM_MEANS_FT["Living Room"].items() if m}
    )
    for _ in range(5):
        assert clf.update(living).room == "Living Room"
    # One kitchen-ish window must not flip the room.
    assert clf.update(kitchen).room == "Living Room"
    # Sustained kitchen evidence eventually switches.
    result = None
    for _ in range(10):
        result = clf.update(kitchen)
    assert result.room == "Kitchen"


def test_knn_fallback_when_calibration_sparse():
    fingerprints = [
        (room, w) for room in ROOM_MEANS_FT for w in make_windows(room, count=3)
    ]
    post = knn_posteriors(fingerprints, COUCH)
    assert max(post, key=post.get) == "Living Room"

    sparse_models = [
        fit_room(r, make_windows(r, count=3), PROXIES) for r in ROOM_MEANS_FT
    ]
    clf = RoomClassifier(models=sparse_models, fingerprints=fingerprints)
    assert clf.update(COUCH).model_used == "knn"


def test_no_calibration_no_guess():
    clf = RoomClassifier()
    result = clf.update(COUCH)
    assert result.room is None
    assert result.confidence == 0.0


def test_distance_feature_bounds():
    assert _rc.distance_feature(10) == 1.0
    assert _rc.distance_feature(0.01) == 0.0  # clamped at 1 ft
    assert _rc.distance_feature(10000) == _rc.distance_feature(150)


def test_evidence_gate_dec15_master_bedroom_fixture():
    # Dec 15 2026, 11:10 PM: phone in master bedroom, tablet ~44 ft,
    # attic ~69 ft, kitchen ~82 ft, basement/barn absent. Selected
    # areas defaulted to [living_room], model none, no calibration,
    # and belief Living Room 1.0 vs outside 0.0 published known 99%.
    # The gate must force unknown-grade output: capped confidence,
    # widened credible set.
    assert _rc.evidence_gate_reason(1, "not_calibrated", "none")
    assert _rc.evidence_gate_reason(1, "collecting", "bayes") == (
        "single_selected_area"
    )
    assert _rc.evidence_gate_reason(4, "not_calibrated", "bayes") == (
        "not_calibrated"
    )
    assert _rc.evidence_gate_reason(4, "collecting", "none") == "model_none"
    assert _rc.evidence_gate_reason(4, "collecting", "bayes") is None
    capped = _rc.cap_belief({"living_room": 1.0, "outside_or_unseen": 0.0})
    assert max(capped.values()) <= 0.5 + 1e-9
    assert abs(sum(capped.values()) - 1.0) < 1e-9
    assert len(capped) == 2  # credible set widened to every state


def test_saturday_seed_plus_tonight_master_bedroom():
    # Saturday Dec 12 seed windows (iBeacon, tablet-mostly) plus
    # tonight's master bedside spot. Kitchen has only 5 seed windows;
    # that must not force kNN, and tonight's fixture must read
    # Master Bedroom, not Sunroom/Living Room.
    def wins(spec, count):
        return [
            observation_from_distances(
                {p: d * (1 + 0.03 * ((i % 3) - 1)) for p, d in spec.items()}
            )
            for i in range(count)
        ]

    proxies = ["tablet", "attic", "kitchen_gw"]
    spots = {
        "Kitchen": [("center pocket seed", {"tablet": 52}, 5)],
        "Sunroom": [("center front seed", {"tablet": 38}, 11)],
        "Living Room": [("center seed", {"tablet": 19, "attic": 73}, 13)],
        "Master Bedroom": [
            ("center seed", {"tablet": 18}, 10),
            ("bedside", {"tablet": 46, "attic": 70}, 12),
        ],
    }
    models = []
    fingerprints = []
    for room, room_spots in spots.items():
        spot_windows = {}
        all_windows = []
        for spot, spec, count in room_spots:
            spot_windows[spot] = wins(spec, count)
            all_windows += spot_windows[spot]
            fingerprints += [(room, w) for w in spot_windows[spot]]
        models.append(
            fit_room(room, all_windows, proxies, spot_windows=spot_windows)
        )
    clf = RoomClassifier(models=models, fingerprints=fingerprints)
    assert clf.model_used() == "bayes"
    fixture = observation_from_distances(
        {"tablet": 44, "attic": 69, "kitchen_gw": 82}
    )
    result = clf.update(fixture, active_proxies=set(proxies))
    assert result.room == "Master Bedroom", result.posteriors
    assert result.confidence < 0.99


def test_obs_by_room_floor_correction_changes_candidate_scoring():
    # Same raw tablet distance, but the upstairs candidate sees the
    # cross-floor corrected observation. Calibration fingerprints are
    # already in corrected space, so upstairs must win only when the
    # per-room observation is supplied.
    def wins(distances, count=12):
        return [observation_from_distances(distances) for _ in range(count)]

    models = [
        fit_room("Living Room", wins({"tablet": 4, "attic": 40}), PROXIES),
        fit_room("Upstairs", wins({"tablet": 10, "attic": 8}), PROXIES),
    ]
    raw = observation_from_distances({"tablet": 4, "attic": 8})
    corrected = observation_from_distances({"tablet": 10, "attic": 8})
    post = bayes_posteriors(
        models, raw, obs_by_room={"Upstairs": corrected}
    )
    assert max(post, key=post.get) == "Upstairs"
