"""Room-level BLE location classifier (phase 2: debounced distances).

Pure Python, no Home Assistant imports, so it is unit-testable outside HA.
Per Pete's Dec 15, 2026 direction this complements Bermuda: the input is
Bermuda's per-proxy distances after the debounce layer
(``distance_debounce.py``), transformed to log10(feet). Log-distance is
the natural feature: Bermuda distance is exponential in RSSI, so equal
RSSI steps are equal log-distance steps, and a Gaussian over
log-distance matches the multipath noise shape far better than a
Gaussian over raw feet.

Primary model: naive-Bayes Gaussian classifier over per-proxy
log-distance. Each room, per proxy, is a Gaussian (mean, sigma) fitted
from calibration samples, plus a detection rate P(proxy hears device |
room). A missing proxy in an observation contributes
log(1 - detection_rate) instead of being ignored, so "attic hears it
close, basement does not hear it at all" is evidence, and a proxy that
is offline for everyone can be excluded by the caller via
``active_proxies``.

Fallback model: weighted kNN over raw calibration fingerprints, used
while any room has too few samples to fit a stable Gaussian.

Temporal layer: exponential smoothing of the posterior plus hysteresis
(a challenger room must beat the incumbent by a margin for a dwell
period before the reported room switches), so the room does not flap
when Pete sits on a boundary like the living-room couch.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# Observations are {proxy_id: log10(distance_ft)}. Proxies not in the
# dict were not heard (or were stale) in the observation window.
Observation = dict[str, float]


def distance_feature(distance_ft: float) -> float:
    """Debounced distance in feet -> classifier feature."""
    return math.log10(min(max(distance_ft, 1.0), 150.0))


def observation_from_distances(distances: dict[str, float]) -> Observation:
    return {proxy: distance_feature(d) for proxy, d in distances.items()}


@dataclass
class ProxyStats:
    mean: float
    sigma: float
    detection_rate: float  # 0..1, fraction of calibration windows heard


@dataclass
class RoomModel:
    room: str
    proxies: dict[str, ProxyStats]
    samples: int
    prior: float = 1.0


@dataclass
class Classification:
    room: str | None
    confidence: float  # posterior of the winning room, 0..1
    posteriors: dict[str, float]
    model_used: str  # "bayes" | "knn" | "none"


MIN_SIGMA = 0.08  # log10-ft floor (~20% distance spread, indoor multipath)
MAX_SIGMA = 0.60
# A proxy heard in calibration but missing now is evidence, but never
# infinitely strong: clamp the miss probability.
MISS_FLOOR = 0.02
MISS_CEIL = 0.98
# Naive Bayes treats proxies as independent; they are not (one wall
# attenuates several paths at once), so raw posteriors saturate at
# 1.0. Temperature < 1 softens log-scores before the softmax so the
# reported confidence stays meaningful. Tune against calibration
# hold-out data in phase 2.
POSTERIOR_TEMPERATURE = 0.5


def fit_room(
    room: str,
    windows: list[Observation],
    all_proxies: list[str],
    prior: float = 1.0,
) -> RoomModel:
    """Fit per-proxy Gaussian + detection rate from calibration windows.

    Each window is one observation snapshot (e.g. median RSSI per proxy
    over a few seconds) taken while the device was known to be in
    ``room``.
    """
    proxies: dict[str, ProxyStats] = {}
    n = max(len(windows), 1)
    for proxy in all_proxies:
        heard = [w[proxy] for w in windows if proxy in w]
        rate = len(heard) / n
        if heard:
            mean = sum(heard) / len(heard)
            var = sum((v - mean) ** 2 for v in heard) / len(heard)
            sigma = min(max(math.sqrt(var), MIN_SIGMA), MAX_SIGMA)
        else:
            # Never heard in this room: mean is meaningless, keep a
            # very-far placeholder; the miss term does the work.
            mean, sigma = distance_feature(150.0), MAX_SIGMA
        proxies[proxy] = ProxyStats(mean=mean, sigma=sigma, detection_rate=rate)
    return RoomModel(room=room, proxies=proxies, samples=len(windows), prior=prior)


def _log_gaussian(x: float, mean: float, sigma: float) -> float:
    z = (x - mean) / sigma
    return -0.5 * z * z - math.log(sigma) - 0.5 * math.log(2 * math.pi)


def bayes_posteriors(
    models: list[RoomModel],
    obs: Observation,
    active_proxies: set[str] | None = None,
) -> dict[str, float]:
    """Posterior per room for one observation window.

    ``active_proxies`` restricts scoring to proxies known to be online;
    a proxy that dropped out (tablet backgrounded, S10 rebooting) must
    not count as "not heard" evidence against every room.
    """
    if not models:
        return {}
    log_scores: dict[str, float] = {}
    for model in models:
        score = math.log(max(model.prior, 1e-9))
        for proxy, stats in model.proxies.items():
            if active_proxies is not None and proxy not in active_proxies:
                continue
            if proxy in obs:
                # Heard: detection term + distance likelihood. Clamp the
                # detection term so a proxy never heard in calibration
                # for this room is strong evidence, not a veto.
                score += math.log(max(stats.detection_rate, MISS_FLOOR))
                score += _log_gaussian(obs[proxy], stats.mean, stats.sigma)
            else:
                miss = min(max(1.0 - stats.detection_rate, MISS_FLOOR), MISS_CEIL)
                score += math.log(miss)
        log_scores[model.room] = score
    scaled = {r: s * POSTERIOR_TEMPERATURE for r, s in log_scores.items()}
    top = max(scaled.values())
    weights = {r: math.exp(s - top) for r, s in scaled.items()}
    total = sum(weights.values())
    return {r: w / total for r, w in weights.items()}


def knn_posteriors(
    fingerprints: list[tuple[str, Observation]],
    obs: Observation,
    k: int = 5,
    missing_penalty: float = 0.5,
) -> dict[str, float]:
    """Weighted kNN over raw calibration fingerprints.

    Distance is RMS log-distance difference over the union of proxies;
    a proxy heard in one vector but not the other costs
    ``missing_penalty`` (0.5 log10-ft is about a 3x distance ratio).
    Weight is 1 / (1 + distance).
    """
    if not fingerprints:
        return {}
    scored: list[tuple[float, str]] = []
    for room, fp in fingerprints:
        proxies = set(fp) | set(obs)
        if not proxies:
            continue
        sq = 0.0
        for proxy in proxies:
            if proxy in fp and proxy in obs:
                sq += (fp[proxy] - obs[proxy]) ** 2
            else:
                sq += missing_penalty**2
        scored.append((math.sqrt(sq / len(proxies)), room))
    scored.sort(key=lambda t: t[0])
    votes: dict[str, float] = {}
    for dist, room in scored[:k]:
        votes[room] = votes.get(room, 0.0) + 1.0 / (1.0 + dist)
    total = sum(votes.values())
    return {r: v / total for r, v in votes.items()}


@dataclass
class RoomClassifier:
    """Stateful classifier: model selection + smoothing + hysteresis."""

    models: list[RoomModel] = field(default_factory=list)
    fingerprints: list[tuple[str, Observation]] = field(default_factory=list)
    # Rooms below this many calibration windows use kNN instead of Bayes.
    min_bayes_samples: int = 8
    # Posterior smoothing: new = alpha*instant + (1-alpha)*previous.
    smoothing_alpha: float = 0.35
    # Challenger must exceed incumbent posterior by this margin...
    switch_margin: float = 0.15
    # ...for this many consecutive windows before the room switches.
    switch_dwell_windows: int = 3

    _smoothed: dict[str, float] = field(default_factory=dict)
    _current_room: str | None = None
    _challenger: str | None = None
    _challenger_windows: int = 0

    @property
    def current_room(self) -> str | None:
        return self._current_room

    def _instant_posteriors(
        self, obs: Observation, active_proxies: set[str] | None
    ) -> tuple[dict[str, float], str]:
        if self.models and all(
            m.samples >= self.min_bayes_samples for m in self.models
        ):
            return bayes_posteriors(self.models, obs, active_proxies), "bayes"
        if self.fingerprints:
            return knn_posteriors(self.fingerprints, obs), "knn"
        if self.models:
            return bayes_posteriors(self.models, obs, active_proxies), "bayes"
        return {}, "none"

    def update(
        self, obs: Observation, active_proxies: set[str] | None = None
    ) -> Classification:
        instant, model_used = self._instant_posteriors(obs, active_proxies)
        if not instant:
            return Classification(None, 0.0, {}, "none")

        if not self._smoothed:
            self._smoothed = dict(instant)
        else:
            rooms = set(self._smoothed) | set(instant)
            self._smoothed = {
                r: self.smoothing_alpha * instant.get(r, 0.0)
                + (1 - self.smoothing_alpha) * self._smoothed.get(r, 0.0)
                for r in rooms
            }
            total = sum(self._smoothed.values())
            if total > 0:
                self._smoothed = {r: v / total for r, v in self._smoothed.items()}

        best = max(self._smoothed, key=lambda r: self._smoothed[r])

        if self._current_room is None:
            self._current_room = best
        elif best != self._current_room:
            incumbent = self._smoothed.get(self._current_room, 0.0)
            if self._smoothed[best] >= incumbent + self.switch_margin:
                if self._challenger == best:
                    self._challenger_windows += 1
                else:
                    self._challenger, self._challenger_windows = best, 1
                if self._challenger_windows >= self.switch_dwell_windows:
                    self._current_room = best
                    self._challenger, self._challenger_windows = None, 0
            else:
                self._challenger, self._challenger_windows = None, 0
        else:
            self._challenger, self._challenger_windows = None, 0

        return Classification(
            room=self._current_room,
            confidence=self._smoothed.get(self._current_room, 0.0),
            posteriors=dict(self._smoothed),
            model_used=model_used,
        )
