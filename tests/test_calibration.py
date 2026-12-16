"""Tests for calibration storage, export/import, and model fitting."""

import importlib.util
import sys
from pathlib import Path

_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _BASE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_load("room_classifier")
_cal = _load("calibration")


def _windows(distances, count=12, start=1000.0):
    return [
        {"ts": start + i * 5.0, "distances": dict(distances)}
        for i in range(count)
    ]


def _store():
    store = _cal.empty_store()
    store["sessions"].append(
        _cal.new_session(
            "entry-1", "Living Room", "couch arm",
            _windows({"tablet": 12, "kitchen": 20, "attic": 35}),
            "2026-12-15T22:00:00+00:00",
        )
    )
    store["sessions"].append(
        _cal.new_session(
            "entry-1", "Kitchen", "counter",
            _windows({"tablet": 14, "kitchen": 8, "attic": 45}),
            "2026-12-15T22:05:00+00:00",
        )
    )
    return store


def test_storage_round_trip_and_export_import():
    store = _store()
    text = _cal.export_json(store)
    restored = _cal.import_json(text)
    assert restored == _cal.validate_store(store)
    assert len(restored["sessions"]) == 2
    assert restored["sessions"][0]["windows"][0]["distances"]["tablet"] == 12


def test_import_rejects_garbage_and_smuggled_fields():
    for bad in ("not json", "[]", '{"schema": 99, "sessions": []}',
                '{"schema": 1, "sessions": [{"room": "X"}]}'):
        try:
            _cal.import_json(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted bad import: {bad}")
    store = _store()
    store["sessions"][0]["irk"] = "00112233445566778899aabbccddeeff"
    cleaned = _cal.validate_store(store)
    assert "irk" not in cleaned["sessions"][0]


def test_fit_classifier_from_sessions_couch():
    store = _store()
    clf = _cal.fit_classifier(store, "entry-1")
    from room_classifier import observation_from_distances

    result = clf.update(
        observation_from_distances({"tablet": 12, "kitchen": 20, "attic": 35})
    )
    assert result.room == "Living Room"
    result = clf.update(
        observation_from_distances({"tablet": 14, "kitchen": 8, "attic": 45})
    )
    # Hysteresis may hold Living Room for a few windows; sustained
    # kitchen evidence must win.
    for _ in range(10):
        result = clf.update(
            observation_from_distances(
                {"tablet": 14, "kitchen": 8, "attic": 45}
            )
        )
    assert result.room == "Kitchen"
    assert _cal.calibration_counts(store, "entry-1") == {
        "Living Room": 12,
        "Kitchen": 12,
    }


def test_summaries_hide_device_key():
    store = _store()
    summaries = _cal.session_summaries(store, ["entry-1"])
    assert len(summaries) == 2
    assert all(s["device_index"] == 0 for s in summaries)
    assert "entry-1" not in str(summaries)
    assert summaries[0]["windows"] == 12
    assert summaries[0]["proxy_count"] == 3


def test_no_sessions_no_model():
    clf = _cal.fit_classifier(_cal.empty_store(), "entry-1")
    from room_classifier import observation_from_distances

    result = clf.update(observation_from_distances({"tablet": 12}))
    assert result.room is None


def test_fit_classifier_distance_transform_uses_room():
    store = _cal.empty_store()
    store["sessions"].append(
        _cal.new_session(
            "entry-1", "Upstairs", "library",
            _windows({"tablet": 4, "attic": 8}),
            "2026-12-16T20:00:00+00:00",
        )
    )
    store["sessions"].append(
        _cal.new_session(
            "entry-1", "Living Room", "couch",
            _windows({"tablet": 4, "attic": 40}),
            "2026-12-16T20:05:00+00:00",
        )
    )

    def transform(room, distances):
        out = dict(distances)
        if room == "Upstairs":
            out["tablet"] = 10
        return out

    clf = _cal.fit_classifier(
        store, "entry-1", distance_transform=transform
    )
    upstairs = next(m for m in clf.models if m.room == "Upstairs")
    assert abs(upstairs.proxies["tablet"].mean - 1.0) < 1e-9
