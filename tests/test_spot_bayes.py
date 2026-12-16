"""Spot-mixture Bayes, absent evidence, calibration fit defects."""

import importlib.util
import math
import sys
import unittest
from pathlib import Path

_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _BASE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


rc = _load("room_classifier")
cal = _load("calibration")
obs = rc.observation_from_distances


def _models():
    living = [obs({"tablet": 12, "kitchen": 20, "attic": 35})] * 12
    kitchen = [obs({"tablet": 14, "kitchen": 8, "attic": 45})] * 12
    return [
        rc.fit_room("Living Room", living, ["tablet", "kitchen", "attic"]),
        rc.fit_room("Kitchen", kitchen, ["tablet", "kitchen", "attic"]),
    ]


class SpotBayesTest(unittest.TestCase):
    def test_absent_evidence_only_when_online(self):
        models = _models()
        # Nobody heard, all proxies online: absent terms fire and
        # outside beats every room.
        loglik = rc.bayes_log_likelihoods(
            models, {}, {"tablet", "kitchen", "attic"}
        )
        outside = rc.outside_log_likelihood(
            {}, {"tablet", "kitchen", "attic"}
        )
        self.assertGreater(outside, max(loglik.values()))
        # Proxies offline (active empty): no absent evidence at all,
        # likelihoods are flat zero -> HMM diffusion only.
        offline = rc.bayes_log_likelihoods(models, {}, set())
        self.assertEqual(set(offline.values()), {0.0})
        self.assertEqual(rc.outside_log_likelihood({}, set()), 0.0)

    def test_detection_rate_beta_smoothed(self):
        model = rc.fit_room(
            "Room", [obs({"a": 10})] * 18, ["a", "b"]
        )
        self.assertAlmostEqual(
            model.proxies["a"].detection_rate, 19 / 20
        )
        self.assertAlmostEqual(model.proxies["b"].detection_rate, 1 / 20)

    def test_spot_mixture_beats_room_average(self):
        # Two spots far apart; observation at the couch spot must
        # score Living Room well, not be averaged away.
        couch = [obs({"tablet": 12, "kitchen": 20})] * 9
        corner = [obs({"tablet": 30, "kitchen": 38})] * 9
        living = rc.fit_room(
            "Living Room", couch + corner, ["tablet", "kitchen"],
            spot_windows={"couch": couch, "corner": corner},
        )
        kitchen = rc.fit_room(
            "Kitchen", [obs({"tablet": 14, "kitchen": 8})] * 18,
            ["tablet", "kitchen"],
        )
        loglik = rc.bayes_log_likelihoods(
            [living, kitchen], obs({"tablet": 12, "kitchen": 20}),
            {"tablet", "kitchen"},
        )
        self.assertGreater(loglik["Living Room"], loglik["Kitchen"])
        self.assertEqual(len(living.spots), 2)

    def test_temperature_does_not_scale_prior(self):
        # Strong prior, identical likelihoods: posterior ratio must
        # reflect the full prior, not its square root.
        windows = [obs({"a": 10})] * 12
        models = [
            rc.fit_room("A", windows, ["a"], prior=9.0),
            rc.fit_room("B", windows, ["a"], prior=1.0),
        ]
        posteriors = rc.bayes_posteriors(models, obs({"a": 10}), {"a"})
        self.assertAlmostEqual(posteriors["A"], 0.9, delta=0.01)

    def test_classifier_no_smoothing_hysteresis(self):
        classifier = rc.RoomClassifier(models=_models())
        result = classifier.update(
            obs({"tablet": 12, "kitchen": 20, "attic": 35}),
            {"tablet", "kitchen", "attic"},
        )
        self.assertEqual(result.room, "Living Room")
        # Immediate switch on contrary evidence: temporal smoothing
        # is the HMM's job, not stacked here.
        result = classifier.update(
            obs({"tablet": 14, "kitchen": 8, "attic": 45}),
            {"tablet", "kitchen", "attic"},
        )
        self.assertEqual(result.room, "Kitchen")
        self.assertEqual(result.runner_up, "Living Room")

    def test_calibration_keeps_all_absent_and_universe(self):
        store = cal.empty_store()
        windows = (
            [{"ts": float(i * 5), "distances": {"tablet": 12}}
             for i in range(6)]
            + [{"ts": float(100 + i * 5), "distances": {}}
               for i in range(6)]
        )
        store["sessions"].append(
            cal.new_session(
                "entry-1", "Living Room", "couch", windows,
                "2026-12-15T22:00:00+00:00",
            )
        )
        classifier = cal.fit_classifier(
            store, "entry-1", known_proxies=["tablet", "attic"]
        )
        model = classifier.models[0]
        # All-absent windows kept in the denominator.
        self.assertEqual(model.samples, 12)
        self.assertAlmostEqual(
            model.proxies["tablet"].detection_rate, 7 / 14
        )
        # Proxy universe includes never-heard attic.
        self.assertIn("attic", model.proxies)
        # All-absent fingerprints kept for kNN.
        self.assertEqual(len(classifier.fingerprints), 12)
        self.assertIn(("Living Room", {}), classifier.fingerprints)

    def test_broad_and_outside_scale(self):
        heard = obs({"tablet": 12})
        broad = rc.broad_log_likelihood(heard, {"tablet", "kitchen"})
        outside = rc.outside_log_likelihood(heard, {"tablet", "kitchen"})
        self.assertGreater(broad, outside)
        self.assertTrue(math.isfinite(broad))


if __name__ == "__main__":
    unittest.main()
