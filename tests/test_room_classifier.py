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
