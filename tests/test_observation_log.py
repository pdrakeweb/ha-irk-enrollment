"""Tests for observation_log: per-device ring bound, redaction guarantee
(no MAC/IRK/entry_id in storage or export), replay order, and summary
diagnostics (proxy heard rate, stale rate)."""

import importlib.util
import json
import sys
from pathlib import Path

_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _BASE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_ol = _load("observation_log")
ObservationLog = _ol.ObservationLog
redact = _ol.redact

MAC = "AA:BB:CC:DD:EE:FF"


def rec(ts, device="devhash1", **overrides):
    record = {
        "ts": ts,
        "device_ref": device,
        "proxies": {
            "tablet": {"raw_ft": 15.0, "debounced_ft": 12.0,
                       "heartbeat_age_s": 3.0, "state": "heard"},
            "attic": {"raw_ft": None, "debounced_ft": None,
                      "heartbeat_age_s": 3.0, "state": "absent"},
        },
        "belief": {"living_room": 0.82, "kitchen": 0.18},
        "status": "known",
        "params_version": "hmm-1",
    }
    record.update(overrides)
    return record


def test_append_normalizes_belief_and_top_room():
    log = ObservationLog()
    stored = log.append(rec(1000.0))
    assert stored["top_room"] == "living_room"
    assert stored["belief"] == [
        {"room": "living_room", "probability": 0.82},
        {"room": "kitchen", "probability": 0.18},
    ]
    assert stored["proxies"]["tablet"]["state"] == "heard"
    assert len(log) == 1


def test_ring_buffer_bounded_per_device():
    log = ObservationLog(capacity_per_device=3)
    for ts in range(5):
        log.append(rec(float(ts), device="dev_a"))
    log.append(rec(100.0, device="dev_b"))
    assert log.count("dev_a") == 3
    assert log.count("dev_b") == 1
    assert [r["ts"] for r in log.replay("dev_a")] == [2.0, 3.0, 4.0]
    assert ObservationLog().capacity_per_device == 2000


def test_replay_yields_ts_order_across_devices():
    log = ObservationLog()
    log.append(rec(30.0, device="dev_a"))
    log.append(rec(10.0, device="dev_b"))
    log.append(rec(20.0, device="dev_a"))
    log.append(rec(20.0, device="dev_b"))  # tie: insertion order
    replayed = [(r["ts"], r["device_ref"]) for r in log.replay()]
    assert replayed == [(10.0, "dev_b"), (20.0, "dev_a"),
                        (20.0, "dev_b"), (30.0, "dev_a")]
    windowed = [r["ts"] for r in log.replay(since=20.0, until=20.0)]
    assert windowed == [20.0, 20.0]


def test_redaction_strips_mac_irk_entry_id_everywhere():
    log = ObservationLog()
    stored = log.append(rec(
        1000.0,
        mac=MAC,
        irk="00112233445566778899aabbccddeeff",
        entry_id="private-ble-entry-123",
        config_entry_id="abc",
        nested={"ha_scanner_id": MAC, "keep": 1,
                "deep": [{"device_mac": MAC, "value": MAC}]},
        bermuda_area="Kitchen",
    ))
    blob = json.dumps(stored) + log.export_json() + log.export_jsonl()
    assert MAC not in blob
    assert "00112233445566778899aabbccddeeff" not in blob
    assert "private-ble-entry-123" not in blob
    assert "entry_id" not in blob
    assert stored["nested"] == {"keep": 1,
                                "deep": [{"value": "[redacted]"}]}
    assert stored["bermuda_area"] == "Kitchen"  # innocent fields survive


def test_mac_shaped_proxy_key_and_device_ref_hashed():
    log = ObservationLog()
    stored = log.append(rec(1000.0, device=MAC, proxies={
        MAC: {"raw_ft": 10.0, "debounced_ft": 10.0,
              "heartbeat_age_s": 1.0, "state": "heard"},
    }))
    assert MAC not in json.dumps(stored)
    assert stored["device_ref"] != MAC
    (proxy_key,) = stored["proxies"].keys()
    assert proxy_key.startswith("proxy_")


def test_redact_helper_directly():
    assert redact({"a": {"irk": "x", "b": 2}, "mac_address": MAC}) == \
        {"a": {"b": 2}}


def test_export_import_round_trip_json_and_jsonl():
    log = ObservationLog(capacity_per_device=10)
    log.append(rec(20.0))
    log.append(rec(10.0))
    from_json = ObservationLog.from_json(log.export_json())
    assert [r["ts"] for r in from_json.replay()] == [10.0, 20.0]
    assert from_json.capacity_per_device == 10
    from_jsonl = ObservationLog.from_jsonl(log.export_jsonl())
    assert from_jsonl.records() == log.records()
    # JSONL is one record per line.
    assert len(log.export_jsonl().strip().splitlines()) == 2


def test_summary_heard_and_stale_rates():
    log = ObservationLog(stale_after_s=60.0)
    log.append(rec(0.0))  # tablet heard hb3, attic absent hb3
    log.append(rec(10.0, proxies={
        "tablet": {"raw_ft": None, "debounced_ft": None,
                   "heartbeat_age_s": 120.0, "state": "offline"},
        "attic": {"raw_ft": 40.0, "debounced_ft": 38.0,
                  "heartbeat_age_s": 5.0, "state": "heard"},
    }, status="unknown"))
    summary = log.summary()
    assert summary["records"] == 2
    assert summary["duration_s"] == 10.0
    assert summary["status_counts"] == {"known": 1, "unknown": 1}
    assert summary["params_versions"] == {"hmm-1": 2}
    # 4 proxy observations, 2 heard, 1 offline, 1 stale of 4 heartbeats.
    assert summary["heard_rate"] == 0.5
    assert summary["offline_rate"] == 0.25
    assert summary["stale_rate"] == 0.25
    tablet = summary["proxies"]["tablet"]
    assert tablet["heard"] == 1 and tablet["offline"] == 1
    assert tablet["heard_rate"] == 0.5
    assert tablet["stale_rate"] == 0.5
    assert tablet["max_heartbeat_age_s"] == 120.0
    json.dumps(summary)


def test_summary_empty_log():
    summary = ObservationLog().summary()
    assert summary["records"] == 0
    assert summary["heard_rate"] is None
    assert summary["stale_rate"] is None
    assert summary["first_ts"] is None


def test_proxy_list_form_and_state_inference():
    log = ObservationLog()
    stored = log.append(rec(0.0, proxies=[
        {"proxy_id": "tablet", "raw_ft": 12.0},
        {"name": "attic"},
    ]))
    assert stored["proxies"]["tablet"]["state"] == "heard"
    assert stored["proxies"]["attic"]["state"] == "absent"
    assert stored["proxies"]["attic"]["raw_ft"] is None


def test_belief_forms():
    log = ObservationLog()
    stored = log.append(rec(0.0, belief=[
        {"room": "kitchen", "probability": 0.3},
        {"room": "living_room", "confidence": 0.7},
    ]))
    assert stored["top_room"] == "living_room"
    stored = log.append(rec(1.0, belief=None, top_rooms=["attic",
                                                          "basement"]))
    assert stored["top_room"] == "attic"
    assert stored["belief"][0]["probability"] is None


def test_iso_timestamp_accepted():
    log = ObservationLog()
    stored = log.append(rec("2026-12-15T22:00:00-05:00"))
    assert stored["ts"] > 0
    assert log.records(since="2026-12-15T21:00:00-05:00")


def test_invalid_records_rejected_and_store_nothing():
    log = ObservationLog()
    bad_records = [
        {"device_ref": "x"},                                  # no ts
        {"ts": 0.0},                                          # no device
        rec(0.0, proxies={"p": {"state": "loud"}}),           # bad state
        rec(0.0, proxies={"p": {"raw_ft": -3.0}}),            # negative ft
        rec(0.0, belief={"kitchen": 82}),                     # percent, not prob
        rec("not-a-time"),
    ]
    for bad in bad_records:
        try:
            log.append(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"record should be rejected: {bad!r}")
    assert len(log) == 0


def test_record_keyword_wrapper_and_clear():
    log = ObservationLog()
    log.record(ts=5.0, device_ref="dev_a", status="between",
               params_version=2, belief={"kitchen": 0.5, "hall": 0.5})
    assert log.count("dev_a") == 1
    assert log.records()[0]["status"] == "between"
    log.clear("dev_a")
    assert len(log) == 0
    assert log.device_refs() == []
