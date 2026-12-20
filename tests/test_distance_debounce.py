"""Tests for per-proxy Bermuda distance debouncing.

Includes the phase 1 noise trace observed live Dec 15, 2026:
distance_to_ble_proxy_tablet jumped 15 -> 67 -> 131 ft in 20 seconds
indoors. Debounced output must stay sane through that trace.
"""

import importlib.util
import sys
from pathlib import Path

_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"
_spec = importlib.util.spec_from_file_location(
    "distance_debounce", _BASE / "distance_debounce.py"
)
_dd = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _dd
_spec.loader.exec_module(_dd)
DebounceBank = _dd.DebounceBank
DebounceConfig = _dd.DebounceConfig
DistanceDebouncer = _dd.DistanceDebouncer


def test_phase1_noise_trace_stays_sane():
    d = DistanceDebouncer()
    # Settled on the couch, tablet about 15 ft by Bermuda's estimate.
    for i in range(6):
        out = d.add(i * 10.0, 15.0)
    assert abs(out - 15.0) < 1.0
    # The observed trace: 67 ft, then 131 ft, 10 s apart.
    out = d.add(60.0, 67.0)
    assert out < 20.0, out
    out = d.add(70.0, 131.0)
    assert out < 20.0, out
    # Back to normal readings; output never left the sane band.
    out = d.add(80.0, 16.0)
    assert 12.0 < out < 20.0, out
    assert d.rejected >= 2


def test_sanity_gate_rejects_absurd():
    d = DistanceDebouncer()
    assert d.add(0.0, 20.0) == 20.0
    for bad in (0.0, -5.0, 500.0, float("inf"), float("nan")):
        out = d.add(10.0, bad)
        assert out == 20.0
    assert d.rejected == 5


def test_real_move_confirmed_by_agreeing_samples():
    d = DistanceDebouncer()
    for i in range(6):
        d.add(i * 10.0, 40.0)
    # Pete walks to the kitchen: sustained ~9 ft readings. First is a
    # pending step, agreeing samples confirm, output ramps down.
    out = d.add(60.0, 9.0)
    assert out > 30.0  # not yet confirmed
    d.add(70.0, 10.0)
    out = d.add(80.0, 9.0)
    for i in range(9, 16):
        out = d.add(i * 10.0, 9.5)
    assert out < 14.0, out


def test_single_spike_killed_by_median():
    d = DistanceDebouncer()
    for i in range(8):
        out = d.add(i * 10.0, 20.0)
    out = d.add(80.0, 34.0)  # within ratio gate, median ignores it
    assert out < 24.0, out
    out = d.add(90.0, 20.0)
    assert out < 22.0, out


def test_jump_limit_caps_rate():
    d = DistanceDebouncer(DebounceConfig(outlier_ratio=100.0, ema_alpha=1.0))
    d.add(0.0, 10.0)
    # Even with gates open, output moves at most ~6 ft/s + slack.
    out = d.add(1.0, 100.0)
    assert out <= 10.0 + 7.0 + 1.0, out


def test_stale_proxy_goes_absent_not_frozen():
    d = DistanceDebouncer()
    d.add(0.0, 20.0)
    assert d.value(30.0) == 20.0
    # Recency hysteresis (v0.16.3): readings stay usable through
    # the 180 s stale window, then go absent rather than freezing.
    assert d.value(180.0) == 20.0
    assert d.value(181.0) is None
    # After a stale gap a far reading is a fresh seed, not an outlier.
    out = d.add(300.0, 60.0)
    assert out is not None and out > 20.0


def test_bank_snapshot_omits_stale():
    bank = DebounceBank()
    bank.add("tablet", 0.0, 12.0)
    bank.add("attic", 0.0, 35.0)
    bank.add("tablet", 170.0, 13.0)
    snap = bank.snapshot(190.0)
    assert "tablet" in snap
    assert "attic" not in snap  # stale > 180 s
    assert bank.active_proxies(190.0) == {"tablet"}
    stats = bank.stats()
    assert stats["tablet"]["accepted"] == 2


def test_offline_proxy_reading_retained_until_refuted():
    retain = _dd.apply_offline_retention
    # Watch 1.5 ft from office proxy; office then goes offline,
    # only the attic proxy still reports (36 ft).
    merged, store, used = retain(
        {"office": 1.5, "attic": 36.0}, {}, {"office", "attic"}, 0.0)
    assert used == set()
    merged, store, used = retain(
        {"attic": 36.0}, store, {"attic"}, 300.0)
    assert merged["office"] == 1.5
    assert used == {"office"}
    # Two more far proxies reporting do not refute a close reading.
    merged, store, used = retain(
        {"attic": 36.0, "kitchen": 20.0, "tablet": 15.0},
        store, {"attic", "kitchen", "tablet"}, 360.0)
    assert merged["office"] == 1.5
    # 3+ other proxies with same-room-scale evidence elsewhere
    # (kitchen 3 ft) refute it: device has moved.
    merged, store, used = retain(
        {"attic": 30.0, "kitchen": 3.0, "tablet": 8.0},
        store, {"attic", "kitchen", "tablet"}, 420.0)
    assert "office" not in merged
    assert "office" not in store
    assert used == set()


def test_retained_reading_dropped_when_proxy_returns():
    retain = _dd.apply_offline_retention
    _, store, _ = retain({"office": 1.5}, {}, {"office"}, 0.0)
    # Proxy back online but not hearing the device: its silence
    # supersedes the retained reading.
    merged, store, used = retain({}, store, {"office"}, 300.0)
    assert merged == {}
    assert store == {}
    assert used == set()


def test_retained_reading_expires():
    retain = _dd.apply_offline_retention
    _, store, _ = retain({"office": 1.5}, {}, {"office"}, 0.0)
    merged, store, used = retain(
        {}, store, set(), _dd.RETAINED_MAX_AGE_S + 1.0)
    assert merged == {}
    assert used == set()


def test_retained_not_used_when_every_proxy_offline():
    retain = _dd.apply_offline_retention
    _, store, _ = retain(
        {"office": 1.5, "attic": 36.0}, {}, {"office", "attic"}, 0.0)
    # All proxies offline: retained readings must not pin belief;
    # caller diffuses. Unexpired store survives for resumption.
    merged, store, used = retain({}, store, set(), 300.0)
    assert merged == {}
    assert used == set()
    assert set(store) == {"office", "attic"}
    # A different proxy returns (online, hearing far): the office
    # reading resumes; the attic reading is superseded by its
    # own proxy being back online.
    merged, store, used = retain(
        {"attic": 36.0}, store, {"attic"}, 360.0)
    assert merged["office"] == 1.5
    assert used == {"office"}


def test_bank_ages_report_last_accepted():
    bank = _dd.DebounceBank()
    for t in range(0, 30, 5):
        bank.add("office", float(t), 2.0)
    ages = bank.ages(55.0)
    assert ages["office"] == 30.0
    # Past the stale horizon the value leaves the snapshot and ages.
    assert bank.ages(25.0 + 181.0) == {}


def test_recency_defaults_step_response():
    # Pete Dec 19 2026 recency tuning: a confirmed step to a close
    # proxy lands near the new level within two further samples,
    # while the 3-sample step confirm still gates single spikes.
    d = _dd.DistanceDebouncer()
    t = 0.0
    for _ in range(6):
        d.add(t, 20.0)
        t += 5.0
    assert d.value(t) == 20.0
    d.add(t, 2.0)
    assert d.value(t) == 20.0  # pending, not yet confirmed
    t += 5.0
    d.add(t, 2.0)
    t += 5.0
    d.add(t, 2.0)  # third agreeing sample confirms the step
    assert d.value(t) < 3.5
    t += 5.0
    d.add(t, 2.0)
    assert d.value(t) < 2.6
