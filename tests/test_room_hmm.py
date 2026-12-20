"""Tests for the HMM room belief + confirmed-event layer (room_hmm.py).

Synthetic likelihood sequences only; no HA, no calibration data.
Rooms form a chain Living Room - Kitchen - Bedroom - Bathroom so
adjacency vs teleport behaviour is distinguishable.
"""

import importlib.util
import math
import sys
import unittest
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


_hmm = _load("room_hmm")
OUTSIDE = _hmm.OUTSIDE
RoomHMM = _hmm.RoomHMM
step_response_latency = _hmm.step_response_latency
tempering_weight = _hmm.tempering_weight

ROOMS = ["Living Room", "Kitchen", "Bedroom", "Bathroom"]
ADJACENCY = {
    "Living Room": ["Kitchen"],
    "Kitchen": ["Living Room", "Bedroom"],
    "Bedroom": ["Kitchen", "Bathroom"],
    "Bathroom": ["Bedroom"],
}
DT = 5.0


def make_hmm(**kwargs):
    kwargs.setdefault("adjacency_placeholder", False)
    return RoomHMM(ROOMS, ADJACENCY, **kwargs)


def loglik(favoured, rival=None, gap=6.0):
    """Favoured room 0, rival -gap, other rooms -10, outside -12."""
    result = {}
    for room in ROOMS:
        if room == favoured:
            result[room] = 0.0
        elif room == rival:
            result[room] = -gap
        else:
            result[room] = -10.0
    result[OUTSIDE] = 0.0 if favoured == OUTSIDE else -12.0
    if favoured == OUTSIDE:
        result = {room: -8.0 for room in ROOMS}
        result[OUTSIDE] = 0.0
    return result


def settle(hmm, room, rival, windows=60):
    snapshot = None
    for _ in range(windows):
        snapshot = hmm.update(DT, log_likelihoods=loglik(room, rival))
    return snapshot


def windows_to_confirm(hmm, favoured, rival, max_windows=200):
    for window in range(1, max_windows + 1):
        snapshot = hmm.update(DT, log_likelihoods=loglik(favoured, rival))
        if any(
            e["event"] == "entered" and e["to_room"] == favoured
            for e in snapshot.events
        ):
            return window
    return None


class TestRoomHMM(unittest.TestCase):
    # -- diffusion

    def test_zero_observation_diffusion_decays_top1(self):
        hmm = make_hmm(initial_belief={"Living Room": 0.999})
        tops = []
        entropies = []
        snapshot = None
        for _ in range(30):  # 30 silent minutes, 1 tick/min
            snapshot = hmm.predict_only(60.0)
            tops.append(snapshot.confidence)
            entropies.append(snapshot.entropy)
        assert tops[0] < 0.999
        assert all(b < a for a, b in zip(tops, tops[1:10]))
        assert entropies[-1] > entropies[0]
        # Silence degrades to unknown, not outside: stationary outside
        # mass is ~11%, well under the 0.70 outside threshold.
        assert snapshot.status == "unknown"
        assert 0.03 < snapshot.belief[OUTSIDE] < 0.25
        assert abs(sum(snapshot.belief.values()) - 1.0) < 1e-9
        # Long silence approaches that stationary outside mass.
        snapshot = hmm.predict_only(3 * 3600.0)
        assert snapshot.status == "unknown"
        assert 0.08 < snapshot.belief[OUTSIDE] < 0.15


    def test_diffusion_spreads_to_neighbours_first(self):
        hmm = make_hmm(initial_belief={"Living Room": 0.999})
        snapshot = hmm.predict_only(300.0)  # 5 silent minutes
        # Kitchen is adjacent; Bathroom is two hops away.
        assert snapshot.belief["Kitchen"] > snapshot.belief["Bathroom"] > 0.0


    def test_transition_matrix_rows_sum_and_dt_scaling(self):
        hmm = make_hmm()
        identity = hmm.transition_matrix(0.0)
        assert identity[0][0] == 1.0 and identity[0][1] == 0.0
        a30 = hmm.transition_matrix(30.0)
        a60 = hmm.transition_matrix(60.0)
        for row in a60:
            assert abs(sum(row) - 1.0) < 1e-9
            assert all(v >= 0.0 for v in row)
        # Longer dt = more diffusion away from the start state.
        assert a60[0][0] < a30[0][0] < 1.0
        # Semigroup: A(60) ~= A(30)^2 (continuous-time consistency).
        squared00 = sum(a30[0][k] * a30[k][0] for k in range(len(a30)))
        assert abs(a60[0][0] - squared00) < 1e-6


    # -- adjacency vs teleport ----------------------------------------------


    def test_impossible_transition_suppressed_but_not_zero(self):
        # One strong window favouring non-adjacent Bathroom from a settled
        # Living Room: belief moves, but far less than the same window
        # favouring adjacent Kitchen.
        hmm_far = make_hmm()
        settle(hmm_far, "Living Room", "Kitchen")
        far = hmm_far.update(DT, log_likelihoods=loglik("Bathroom", "Living Room"))

        hmm_near = make_hmm()
        settle(hmm_near, "Living Room", "Kitchen")
        near = hmm_near.update(DT, log_likelihoods=loglik("Kitchen", "Living Room"))

        assert 0.0 < far.belief["Bathroom"] < near.belief["Kitchen"]
        assert far.best_room == "Living Room"


    def test_adjacency_transition_faster_than_teleport(self):
        hmm_near = make_hmm()
        settle(hmm_near, "Living Room", "Kitchen")
        near_windows = windows_to_confirm(hmm_near, "Kitchen", "Living Room")

        hmm_far = make_hmm()
        settle(hmm_far, "Living Room", "Kitchen")
        far_windows = windows_to_confirm(hmm_far, "Bathroom", "Living Room")

        assert near_windows is not None and far_windows is not None
        assert near_windows < far_windows


    def test_teleport_event_reports_adjacency_false(self):
        hmm = make_hmm()
        settle(hmm, "Living Room", "Kitchen")
        events = []
        for _ in range(60):
            snapshot = hmm.update(DT, log_likelihoods=loglik("Bathroom", "Living Room"))
            events.extend(snapshot.events)
            if hmm.confirmed_room == "Bathroom":
                break
        transition = [e for e in events if e["event"] == "transition"]
        assert len(transition) == 1
        assert transition[0]["adjacency"] is False
        assert transition[0]["shadow"] is True


    def test_placeholder_adjacency_reported_null_and_generic_rates(self):
        hmm = RoomHMM(ROOMS, ADJACENCY, adjacency_placeholder=True)
        settle(hmm, "Living Room", "Kitchen")
        events = []
        for _ in range(60):
            snapshot = hmm.update(DT, log_likelihoods=loglik("Kitchen", "Living Room"))
            events.extend(snapshot.events)
            if hmm.confirmed_room == "Kitchen":
                break
        assert events, "expected a confirmed move"
        assert all(e["adjacency"] is None for e in events)
        assert all(e["adjacency_placeholder"] is True for e in events)
        assert hmm.adjacency_between("Living Room", "Kitchen") is None
        # Generic transition: placeholder edges earn no rate boost, so
        # one-step room-to-room probabilities are equal across rooms.
        a = hmm.transition_matrix(60.0)
        living = ROOMS.index("Living Room")
        assert abs(a[living][ROOMS.index("Kitchen")] - a[living][ROOMS.index("Bathroom")]) < 1e-12


    # -- event layer ----------------------------------------------------------


    def test_flapping_sequence_produces_no_events(self):
        hmm = make_hmm()
        settle(hmm, "Living Room", "Kitchen")
        assert hmm.confirmed_room == "Living Room"
        events = []
        # Boundary oscillation: alternating moderate evidence, belief
        # swings but never sustains >= 0.75 for the other room.
        for i in range(120):  # 10 minutes of flapping
            favoured, rival = (
                ("Kitchen", "Living Room") if i % 2 else ("Living Room", "Kitchen")
            )
            snapshot = hmm.update(DT, log_likelihoods=loglik(favoured, rival, gap=2.0))
            events.extend(snapshot.events)
        assert events == []
        assert hmm.confirmed_room == "Living Room"


    def test_genuine_move_produces_one_paired_transition(self):
        hmm = make_hmm()
        settle(hmm, "Living Room", "Kitchen")
        events = []
        for _ in range(60):
            snapshot = hmm.update(DT, log_likelihoods=loglik("Kitchen", "Living Room"))
            events.extend(snapshot.events)
        assert [e["event"] for e in events] == ["exited", "entered", "transition"]
        assert len({e["transition_id"] for e in events}) == 1
        transition = events[-1]
        assert transition["from_room"] == "Living Room"
        assert transition["to_room"] == "Kitchen"
        assert transition["adjacency"] is True
        assert transition["confidence"] >= 0.75
        assert transition["runner_up_room"] == "Living Room"
        assert transition["dwell_seconds"] >= 45.0
        assert transition["estimated_crossing_at"] is not None
        assert transition["estimated_crossing_at"] <= transition["confirmed_at"]
        assert all(e["shadow"] is True for e in events)
        assert hmm.confirmed_room == "Kitchen"


    def test_initial_acquisition_event_configurable(self):
        hmm = make_hmm()
        events = []
        for _ in range(60):
            events.extend(hmm.update(DT, log_likelihoods=loglik("Kitchen", "Living Room")).events)
        assert [e["event"] for e in events] == ["entered"]
        assert events[0]["reason"] == "initial"
        assert events[0]["from_room"] is None
        assert events[0]["adjacency"] is None
        assert events[0]["dwell_seconds"] is None

        quiet = make_hmm(emit_initial_event=False)
        events = []
        for _ in range(60):
            events.extend(quiet.update(DT, log_likelihoods=loglik("Kitchen", "Living Room")).events)
        assert events == []
        assert quiet.confirmed_room == "Kitchen"


    def test_min_dwell_delays_second_transition(self):
        hmm = make_hmm(confirm_seconds=0.0, min_dwell_seconds=120.0)
        settle(hmm, "Living Room", "Kitchen", windows=10)
        assert hmm.confirmed_room == "Living Room"
        # Immediately step to Kitchen with overwhelming evidence; the
        # event must wait out the 120 s min dwell from initial entry.
        confirm_window = windows_to_confirm(hmm, "Kitchen", "Living Room")
        assert confirm_window is not None
        assert confirm_window * DT >= 60.0  # settle used 50 s of the dwell


    def test_outside_evidence_confirms_outside(self):
        hmm = make_hmm()
        settle(hmm, "Living Room", "Kitchen")
        events = []
        snapshot = None
        for _ in range(60):
            snapshot = hmm.update(DT, log_likelihoods=loglik(OUTSIDE))
            events.extend(snapshot.events)
            if hmm.confirmed_room == OUTSIDE:
                break
        assert hmm.confirmed_room == OUTSIDE
        assert snapshot.status == "outside"
        assert [e["event"] for e in events] == ["exited", "entered", "transition"]
        assert events[-1]["adjacency"] is None  # entry adjacency not modelled


    # -- reporting --------------------------------------------------------------


    def test_credible_set_sparse_case(self):
        hmm = make_hmm(
            initial_belief={
                "Living Room": 0.44,
                "Kitchen": 0.31,
                "Bedroom": 0.16,
                "Bathroom": 0.04,
                OUTSIDE: 0.05,
            }
        )
        snapshot = hmm.predict_only(0.0)
        assert snapshot.credible_set == ["Living Room", "Kitchen", "Bedroom"]
        assert sum(snapshot.credible_set_probs.values()) >= 0.90
        assert snapshot.status == "between"
        assert snapshot.best_room == "Living Room"
        assert abs(snapshot.margin - 0.13) < 0.01
        assert snapshot.effective_rooms > 3.0


    def test_status_known_and_unknown(self):
        known = make_hmm(initial_belief={"Kitchen": 0.95, "Living Room": 0.05})
        snapshot = known.predict_only(0.0)
        assert snapshot.status == "known"
        assert snapshot.credible_set == ["Kitchen"]

        uniform = make_hmm()
        snapshot = uniform.predict_only(0.0)
        assert snapshot.status == "unknown"
        assert len(snapshot.credible_set) > 3


    # -- tempering / observation inputs ------------------------------------------


    def test_tempering_weight_capped(self):
        assert tempering_weight(5.0, 30.0) == 5.0 / 30.0
        assert tempering_weight(30.0, 30.0) == 1.0
        assert tempering_weight(3600.0, 30.0) == 1.0
        assert tempering_weight(0.0, 30.0) == 0.0


    def test_tempering_prevents_saturation(self):
        strong = loglik("Kitchen", "Living Room", gap=10.0)
        # Default tau_corr is 12 s (recency tuning, Dec 19 2026);
        # at the 2 s room tick w = 1/6, as the old 30 s / 5 s pair.
        tempered = make_hmm()
        snapshot = tempered.update(2.0, log_likelihoods=strong)
        assert snapshot.confidence < 0.90

        untempered = make_hmm(tau_corr_seconds=DT)  # w = 1 every tick
        snapshot = untempered.update(DT, log_likelihoods=strong)
        assert snapshot.confidence > 0.99

        # Repeated tempered ticks still accumulate evidence, just slowly:
        # one full-strength observation per tau_corr.
        for _ in range(5):
            snapshot = tempered.update(2.0, log_likelihoods=strong)
        assert snapshot.best_room == "Kitchen"
        assert snapshot.confidence > 0.95


    def test_posteriors_input_accepted(self):
        hmm = make_hmm()
        snapshot = None
        for _ in range(60):
            snapshot = hmm.update(
                DT,
                posteriors={
                    "Living Room": 0.90,
                    "Kitchen": 0.07,
                    "Bedroom": 0.02,
                    "Bathroom": 0.005,
                    OUTSIDE: 0.005,
                },
            )
        assert snapshot.best_room == "Living Room"
        assert hmm.confirmed_room == "Living Room"


    def test_missing_state_cannot_win_by_omission(self):
        hmm = make_hmm()
        snapshot = hmm.update(DT, log_likelihoods={"Kitchen": 0.0, "Living Room": -6.0})
        assert snapshot.best_room == "Kitchen"
        assert snapshot.belief[OUTSIDE] < snapshot.belief["Kitchen"]


    def test_both_observation_kinds_rejected(self):
        hmm = make_hmm()
        try:
            hmm.update(DT, log_likelihoods={"Kitchen": 0.0}, posteriors={"Kitchen": 1.0})
        except ValueError:
            pass
        else:  # pragma: no cover
            raise AssertionError("expected ValueError")


    # -- latency -------------------------------------------------------------------


    def test_step_response_latency_couch_to_kitchen(self):
        result = step_response_latency()
        assert result["from_room"] == "Living Room"
        assert result["to_room"] == "Kitchen"
        assert result["windows"] is not None
        # Belief crosses before the event confirms (confirm sustain), and
        # the whole step confirms inside the research 15-75 s event
        # latency band at 5 s ticks for this synthetic 6-nat step.
        assert result["belief_crossing_window"] < result["windows"]
        # Recency tuning (Pete, Dec 19 2026): tau_corr 12 s and a
        # 10 s confirm sustain bring the synthetic step to ~24 s at
        # 2 s ticks (45 s under the old 30 s / 15 s constants),
        # while entry threshold and min dwell stay put.
        fast = step_response_latency(dt_seconds=2.0)
        assert fast["seconds"] <= 30.0
        assert fast["belief_crossing_window"] * 2.0 <= 15.0
        assert 15.0 <= result["seconds"] <= 75.0
        assert result["adjacency"] is True
        assert result["shadow"] is True
        print(
            f"\nstep response couch->kitchen: {result['windows']} windows "
            f"({result['seconds']:.0f} s at {result['dt_seconds']:.0f} s ticks), "
            f"belief crossed at window {result['belief_crossing_window']}"
        )


    def test_entropy_bounds(self):
        hmm = make_hmm()
        snapshot = hmm.predict_only(0.0)
        assert 0.0 <= snapshot.entropy <= math.log(len(ROOMS) + 1) + 1e-9


if __name__ == "__main__":
    unittest.main()
