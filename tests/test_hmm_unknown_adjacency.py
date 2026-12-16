"""HMM with partially confirmed wizard adjacency + empty ticks."""

import importlib.util
import sys
import unittest
from pathlib import Path

_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"
_spec = importlib.util.spec_from_file_location(
    "room_hmm", _BASE / "room_hmm.py"
)
_hmm = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _hmm
_spec.loader.exec_module(_hmm)
RoomHMM = _hmm.RoomHMM
OUTSIDE = _hmm.OUTSIDE

ROOMS = ["living", "kitchen", "basement", "bedroom"]


class UnknownAdjacencyTest(unittest.TestCase):
    def _hmm(self):
        # living-kitchen confirmed; kitchen-basement unknown;
        # bedroom explicitly non-adjacent to living (not listed).
        return RoomHMM(
            ROOMS,
            [("living", "kitchen")],
            adjacency_placeholder=False,
            unknown_pairs=[("kitchen", "basement"), ("living", "basement"),
                           ("kitchen", "bedroom"), ("basement", "bedroom")],
        )

    def test_adjacency_three_valued(self):
        hmm = self._hmm()
        self.assertTrue(hmm.adjacency_between("living", "kitchen"))
        self.assertIsNone(hmm.adjacency_between("kitchen", "basement"))
        self.assertFalse(hmm.adjacency_between("living", "bedroom"))
        self.assertIsNone(hmm.adjacency_between("living", OUTSIDE))

    def test_unknown_edge_rate_between_confirmed_and_teleport(self):
        hmm = self._hmm()
        q = hmm.generator()
        index = {s: i for i, s in enumerate(hmm.states)}
        living = q[index["living"]]
        self.assertGreater(living[index["kitchen"]], living[index["basement"]])
        self.assertGreater(living[index["basement"]], living[index["bedroom"]])
        # Explicit non-neighbour is epsilon teleport, never zero.
        self.assertGreater(living[index["bedroom"]], 0.0)
        self.assertAlmostEqual(sum(living), 0.0, delta=1e-9)

    def test_empty_tick_diffuses_not_freezes(self):
        hmm = RoomHMM(ROOMS, adjacency_placeholder=True)
        strong = {r: -10.0 for r in ROOMS}
        strong["living"] = 0.0
        strong[OUTSIDE] = -12.0
        for _ in range(30):
            snap = hmm.update(5.0, log_likelihoods=strong)
        self.assertGreater(snap.confidence, 0.9)
        start_entropy = snap.entropy
        for _ in range(120):  # 10 minutes of silence, proxies offline
            snap = hmm.predict_only(5.0)
        self.assertGreater(snap.entropy, start_entropy)
        self.assertLess(snap.confidence, 0.9)
        self.assertIn(snap.status, ("between", "unknown"))

    def test_initial_confirmed_seed_no_initial_event(self):
        hmm = RoomHMM(
            ROOMS,
            adjacency_placeholder=True,
            initial_confirmed_room="kitchen",
            initial_belief={"kitchen": 0.9, "living": 0.1},
        )
        self.assertEqual(hmm.confirmed_room, "kitchen")
        strong = {r: -10.0 for r in ROOMS}
        strong["kitchen"] = 0.0
        strong[OUTSIDE] = -12.0
        snap = hmm.update(5.0, log_likelihoods=strong)
        self.assertEqual(snap.events, [])


if __name__ == "__main__":
    unittest.main()
