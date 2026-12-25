"""Room-level BLE observation model: spot-mixture Bayes over log-distance.

Pure Python, no Home Assistant imports, so it is unit-testable outside HA.
Input is Bermuda's per-proxy distances after the debounce layer
(``distance_debounce.py``), transformed to log10(feet). Log-distance is
the natural feature: Bermuda distance is exponential in RSSI, so equal
RSSI steps are equal log-distance steps.

This module is the *observation* layer of the single stack
(``docs/research-classification-sparse-transitions.md`` section 4):
spot-mixture Bayes here, graph HMM belief + event layer in
``room_hmm.py``. There is deliberately no posterior smoothing and no
hysteresis here any more -- the HMM is the temporal filter and
hysteresis lives only in its confirmed-room event layer. Stacking
smoothing + HMM + hysteresis was triple lag.

Observation model, per room r, calibration spot s, proxy p:

- Spot mixture: a room is a mixture over its calibration spots
  (couch, far corner, occupied spot), weighted by window count. A
  couch spot and a far-corner spot no longer average into one wide
  Gaussian centred where nobody sits.
- Three-valued proxies: heard(value), absent-but-online, and
  unknown/offline. The caller passes ``active_proxies`` = proxies
  known online (heartbeat-gated in ``room_tracking``); a proxy not
  in that set contributes a factor of 1 (excluded), a proxy in the
  set but not heard contributes ``log(1 - q)``. Absence is evidence
  only when the proxy is known to be listening.
- Detection rate q is Beta-smoothed, ``(heard + 1) / (windows + 2)``,
  so 18/18 heard gives q=0.95 (not 1.0) and 0/18 gives q=0.05.
  All-absent calibration windows count in the denominator (the
  caller must keep them; see ``calibration.fit_classifier``).
- Heard values: Gaussian in log-distance with a heavy-tail outlier
  mixture, plus a common-mode offset ``b ~ N(0, sigma_b^2)`` shared
  across proxies (pocket vs hand shifts every distance at once).
  Integrating b out gives covariance ``diag(sigma_p^2) +
  sigma_b^2 * 11^T``, computed in O(P) via the matrix determinant
  lemma / Sherman-Morrison. With one proxy heard the effective
  sigma widens; with two or more, distance *ratios* dominate and
  absolute level is discounted, which is the robust sparse feature.
- ``bayes_log_likelihoods`` returns raw per-room log-likelihoods
  (no prior, no temperature) for the HMM, which applies its own
  transition prior and likelihood tempering. ``bayes_posteriors``
  is the instant, temperature-softened posterior for display and
  for the kNN-fallback comparison; temperature applies to the
  likelihood only, never to the prior.

Fallback model: weighted kNN over raw calibration fingerprints,
used while any room has too few windows to fit a stable Gaussian.
Its posteriors convert to pseudo-log-likelihoods for the HMM.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# Observations are {proxy_id: log10(distance_ft)}. Proxies not in the
# dict were not heard (or were stale) in the observation window.
Observation = dict[str, float]

OUTSIDE = "outside_or_unseen"


def distance_feature(distance_ft: float) -> float:
    """Debounced distance in feet -> classifier feature."""
    return math.log10(min(max(distance_ft, 1.0), 150.0))


def observation_from_distances(distances: dict[str, float]) -> Observation:
    return {proxy: distance_feature(d) for proxy, d in distances.items()}


@dataclass
class ProxyStats:
    mean: float
    sigma: float
    detection_rate: float  # Beta-smoothed P(proxy hears device | spot)


@dataclass
class SpotModel:
    spot: str
    proxies: dict[str, ProxyStats]
    samples: int
    weight: float = 1.0  # mixture weight within the room
    geometry: bool = False


@dataclass
class RoomModel:
    room: str
    proxies: dict[str, ProxyStats]  # pooled over spots (display/fallback)
    samples: int
    prior: float = 1.0
    spots: list[SpotModel] = field(default_factory=list)
    measured_samples: int | None = None
    geometry_weight: float = 0.0

    @property
    def geometry_only(self) -> bool:
        measured = self.samples if self.measured_samples is None else self.measured_samples
        return measured == 0 and self.geometry_weight > 0


@dataclass
class Classification:
    room: str | None
    confidence: float  # posterior of the winning room, 0..1
    posteriors: dict[str, float]
    model_used: str  # "bayes" | "knn" | "none"
    runner_up: str | None = None
    runner_up_confidence: float = 0.0


MIN_SIGMA = 0.08  # log10-ft floor (~20% distance spread, indoor multipath)
MAX_SIGMA = 0.60
# A proxy heard in calibration but missing now is evidence, but never
# infinitely strong: clamp the miss probability.
MISS_FLOOR = 0.02
MISS_CEIL = 0.98
# Instant-posterior temperature (display only; the HMM tempers raw
# log-likelihoods itself). Naive Bayes treats proxies as independent;
# they are not, so raw posteriors saturate at 1.0.
POSTERIOR_TEMPERATURE = 0.5
# Common-mode offset sigma (dex): pocket/hand/TX shift shared by all
# proxies at once.
COMMON_MODE_SIGMA = 0.15
# Heavy-tail outlier mixture weight for heard values. 0.10, not
# 0.03: sitting at an uncalibrated spot in a calibrated room (desk
# 1.5 ft from the office proxy vs center/far-corner spots at
# 6.5/13.9 ft mean) is routine, not a 3% outlier. At 0.03 the
# calibrated Office log-likelihood (-5.03) lost to the broad
# uncalibrated model (-2.94) on every tick, draining belief to
# the 18 uncalibrated rooms uniformly (Dec 17 2026, phone in
# Office reported unknown / last-confirmed Upstairs Bedroom).
# In-sample calibration accuracy is unchanged at 0.10.
OUTLIER_WEIGHT = 0.10
# Uniform outlier density over log10[1, 150] ft.
_LOG_UNIFORM = -math.log(distance_feature(150.0) - distance_feature(1.0))
# Boundary discriminator (Dec 24 2026, see
# proxy_location_adjustments): an intersection proxy heard at
# least this many times closer than a sole-room proxy in one of
# its rooms puts the device on the far side of the intersection
# from that room. 2.5 sits above the kitchen eat-in-border
# calibration ratio (~2.2) and below the living-room lap ratio
# (~2.7-3.8).
BOUNDARY_RATIO = 2.5
# Largest log-odds shift the boundary discriminator can apply
# (approached as the ratio grows; ~0.54 at the Dec 24 lap ratio,
# enough to overcome the symmetric term's kitchen advantage of
# ~0.8 log-odds between the two sides; the +/-cap clamp on the
# total still applies).
BOUNDARY_MAX_SHIFT = 1.6
# Per-proxy absent log-likelihood floor: one sick proxy cannot veto
# a room with more than ~3 nats in a single tick.
ABSENT_LOG_FLOOR = -3.0


# Published-confidence cap while the evidence gate is on (below).
GATED_CONFIDENCE_CAP = 0.5


def evidence_gate_reason(
    selected_count: int,
    calibration_status: str | None,
    model_used: str | None,
    measured_windows: int | None = None,
) -> str | None:
    """Why room identity must not be published as known, or None.

    Dec 15 2026 defect: selected areas defaulted to [living_room],
    model was none, calibration empty, and belief Living Room 1.0 vs
    outside 0.0 published as known at 99% while the phone was in the
    master bedroom. A single candidate room (or no calibration, or
    no model) cannot distinguish rooms, so identity is unknown no
    matter how strongly the proxies hear the device.
    """
    if model_used in (None, "none"):
        return "model_none"
    if calibration_status == "geometry_prior" or (
        measured_windows == 0 and model_used == "geometry"
    ):
        return "geometry_prior_only"
    if calibration_status in (None, "not_calibrated"):
        return "not_calibrated"
    if selected_count < 2:
        return "single_selected_area"
    return None


def cap_belief(
    belief: dict[str, float], cap: float = GATED_CONFIDENCE_CAP
) -> dict[str, float]:
    """Mix belief toward uniform so no state exceeds ``cap``.

    Used while the evidence gate is on: the widened belief is what
    gets published (confidence, credible set, panel bars), so a
    gated state can never display ~99% for one room.
    """
    if not belief:
        return {}
    top = max(belief.values())
    if top <= cap:
        return dict(belief)
    uniform = 1.0 / len(belief)
    # belief' = (1-w)*belief + w*uniform; solve (1-w)*top + w*uniform = cap
    w = (top - cap) / (top - uniform) if top > uniform else 1.0
    w = min(max(w, 0.0), 1.0)
    return {k: (1.0 - w) * v + w * uniform for k, v in belief.items()}


def _fit_proxies(
    windows: list[Observation],
    all_proxies: list[str],
    weights: list[float] | None = None,
) -> dict[str, ProxyStats]:
    proxies: dict[str, ProxyStats] = {}
    weights = weights or [1.0] * len(windows)
    n = sum(weights)
    # Sparse spots (seed data, short dwells) get a wider sigma floor:
    # few windows must not fit an overconfident narrow Gaussian.
    sigma_floor = MIN_SIGMA * math.sqrt(8.0 / max(n, 1)) if n < 8 else MIN_SIGMA
    for proxy in all_proxies:
        heard = [(w[proxy], wt) for w, wt in zip(windows, weights) if proxy in w]
        heard_weight = sum(wt for _, wt in heard)
        # Beta(1,1) smoothing: encodes how much data backs the rate.
        rate = (heard_weight + 1.0) / (n + 2.0) if n else 0.5
        if heard:
            mean = sum(v * wt for v, wt in heard) / heard_weight
            var = sum(wt * (v - mean) ** 2 for v, wt in heard) / heard_weight
            sigma = min(max(math.sqrt(var), sigma_floor), MAX_SIGMA)
        else:
            # Never heard here: mean is meaningless, keep a very-far
            # placeholder; the miss term does the work.
            mean, sigma = distance_feature(150.0), MAX_SIGMA
        proxies[proxy] = ProxyStats(mean=mean, sigma=sigma, detection_rate=rate)
    return proxies


def fit_room(
    room: str,
    windows: list[Observation],
    all_proxies: list[str],
    prior: float = 1.0,
    spot_windows: dict[str, list[Observation]] | None = None,
) -> RoomModel:
    """Fit per-proxy Gaussian + detection rate from calibration windows.

    ``windows`` must include all-absent windows (empty observations):
    they are the denominator that makes detection rates honest.
    ``spot_windows`` optionally groups the same windows by spot label
    for the spot mixture; spots with no windows are skipped.
    """
    spots: list[SpotModel] = []
    if spot_windows:
        total = sum(len(w) for w in spot_windows.values()) or 1
        for spot, windows_for_spot in sorted(spot_windows.items()):
            if not windows_for_spot:
                continue
            spots.append(
                SpotModel(
                    spot=spot,
                    proxies=_fit_proxies(windows_for_spot, all_proxies),
                    samples=len(windows_for_spot),
                    weight=len(windows_for_spot) / total,
                )
            )
    return RoomModel(
        room=room,
        proxies=_fit_proxies(windows, all_proxies),
        samples=len(windows),
        prior=prior,
        spots=spots,
        measured_samples=len(windows),
    )


def _log_gaussian(x: float, mean: float, sigma: float) -> float:
    z = (x - mean) / sigma
    return -0.5 * z * z - math.log(sigma) - 0.5 * math.log(2 * math.pi)


def _heard_log_likelihood(
    heard: list[tuple[float, ProxyStats]],
) -> float:
    """Log P(heard values | spot), common-mode offset integrated out.

    ``heard`` is [(observed log-distance, stats)]. Gaussian core with
    covariance diag(sigma^2) + sigma_b^2 11^T, mixed with a uniform
    outlier component so one wild proxy cannot veto the room.
    Detection-rate terms are added by the caller.
    """
    if not heard:
        return 0.0
    residuals = [x - stats.mean for x, stats in heard]
    variances = [stats.sigma**2 for _, stats in heard]
    sb2 = COMMON_MODE_SIGMA**2
    # Sherman-Morrison: (D + sb2 11^T)^-1 = D^-1 - sb2 D^-1 11^T D^-1
    # / (1 + sb2 * sum(1/var)). Determinant lemma for logdet.
    inv = [1.0 / v for v in variances]
    denom = 1.0 + sb2 * sum(inv)
    quad = sum(r * r * i for r, i in zip(residuals, inv))
    cross = sum(r * i for r, i in zip(residuals, inv))
    quad -= sb2 * cross * cross / denom
    logdet = sum(math.log(v) for v in variances) + math.log(denom)
    gaussian = -0.5 * (
        quad + logdet + len(heard) * math.log(2 * math.pi)
    )
    outlier = len(heard) * _LOG_UNIFORM
    top = max(gaussian, outlier)
    return top + math.log(
        (1.0 - OUTLIER_WEIGHT) * math.exp(gaussian - top)
        + OUTLIER_WEIGHT * math.exp(outlier - top)
    )


def _spot_log_likelihood(
    proxies: dict[str, ProxyStats],
    obs: Observation,
    active_proxies: set[str] | None,
) -> float:
    heard: list[tuple[float, ProxyStats]] = []
    score = 0.0
    for proxy, stats in proxies.items():
        if active_proxies is not None and proxy not in active_proxies:
            continue  # unknown/offline: factor 1, no evidence either way
        if proxy in obs:
            score += math.log(max(stats.detection_rate, MISS_FLOOR))
            heard.append((obs[proxy], stats))
        else:
            miss = min(max(1.0 - stats.detection_rate, MISS_FLOOR), MISS_CEIL)
            score += max(math.log(miss), ABSENT_LOG_FLOOR)
    # Proxies heard now but absent from the model (never in the
    # calibration universe): weak uniform evidence, same for every
    # room, so they cannot swing the ranking by omission.
    for proxy in obs:
        if proxy not in proxies and (
            active_proxies is None or proxy in active_proxies
        ):
            score += math.log(0.5) + _LOG_UNIFORM
    score += _heard_log_likelihood(heard)
    return score


def bayes_log_likelihoods(
    models: list[RoomModel],
    obs: Observation,
    active_proxies: set[str] | None = None,
    obs_by_room: dict[str, Observation] | None = None,
) -> dict[str, float]:
    """Raw per-room log-likelihood of one observation (HMM input).

    No prior, no temperature: the HMM supplies both. Spot mixture via
    log-sum-exp over spots weighted by calibration window count.
    """
    out: dict[str, float] = {}
    for model in models:
        room_obs = (obs_by_room or {}).get(model.room, obs)
        if model.spots:
            terms = [
                math.log(max(spot.weight, 1e-9))
                + _spot_log_likelihood(
                    spot.proxies, room_obs, active_proxies
                )
                for spot in model.spots
            ]
            top = max(terms)
            out[model.room] = top + math.log(
                sum(math.exp(t - top) for t in terms)
            )
        else:
            out[model.room] = _spot_log_likelihood(
                model.proxies, room_obs, active_proxies
            )
    return out


def broad_log_likelihood(
    obs: Observation,
    active_proxies: set[str] | None = None,
    *,
    heard_rate: float = 0.5,
) -> float:
    """Log-likelihood for a room with no calibration model.

    Broad/uninformative: each online proxy is heard with probability
    ``heard_rate`` at a uniform log-distance. Comparable in scale to
    calibrated likelihoods, so an uncalibrated selected room neither
    wins by omission nor is vetoed.
    """
    proxies = set(obs) | (active_proxies or set())
    score = 0.0
    for proxy in proxies:
        if active_proxies is not None and proxy not in active_proxies:
            continue
        if proxy in obs:
            score += math.log(heard_rate) + _LOG_UNIFORM
        else:
            score += math.log(1.0 - heard_rate)
    return score


def uncalibrated_proxy_bonus(distance_ft: float) -> float:
    """Log-likelihood bonus for a heard proxy placed in a room.

    Weight curve for proxy_location_adjustments (all rooms). A proxy heard
    1.5 ft away is strong same-room evidence (about +1.0 log
    units); a proxy heard across the house is nearly none. The
    previous 0.4*exp(-feet/20) curve gave a 1.5 ft sighting only
    +0.37, which let HMM history for a neighbouring uncalibrated
    room (attic proxy at 36 ft, +0.065) outvote a watch sitting
    next to the office proxy.
    """
    if distance_ft is None or distance_ft < 0:
        return 0.0
    return 1.2 * math.exp(-float(distance_ft) / 8.0)


def proxy_location_adjustments(
    distances: dict[str, float],
    locations: dict[str, list[str]],
    room_ids: list[str],
    cap: float = 1.6,
    ages_s: dict[str, float] | None = None,
    age_tau_s: float = 30.0,
) -> dict[str, float]:
    """Symmetric proxy-location log-odds per room.

    A proxy heard close by is evidence for the room(s) it is
    placed in AND evidence against every other room: a device
    1.5 ft from the office proxy is not equally likely to be in
    any uncalibrated room in the house. The previous bonus-only
    form left the broad uncalibrated likelihood unpenalized, so
    18 uncalibrated rooms each outscored calibrated Office and
    split the belief uniformly (Dec 17 2026). Applies to
    calibrated rooms too: spot fingerprints under-represent
    within-room positions, and the location prior is what keeps
    a close same-room proxy from being outvoted. Totals are
    clamped to +/- ``cap`` so several proxies cannot stack
    unbounded log-odds in one tick.

    Recency weighting (Pete, Dec 19 2026): each proxy's weight is
    multiplied by ``exp(-age_s / age_tau_s)`` when ``ages_s`` is
    supplied. A debounced distance remains in the snapshot for up
    to 180 s after its last accepted sample, so an unweighted
    close reading from the room just left (tablet 2.6 ft, basement
    3.8 ft while sitting in the Office, Dec 19 2026) voted at full
    strength against the fresh 1.5 ft Office reading and saturated
    every room at the -cap. Fresh evidence now dominates; a sparse
    watch sighting 30 s old still carries 37% weight rather than
    being dropped.

    Boundary discriminator (Pete, Dec 24 2026): an intersection
    proxy sits between its rooms (the tablet proxy between the
    kitchen and the living room), so hearing it close is, by
    itself, evidence for both sides equally. But when it is heard
    significantly closer than a proxy placed solely in one of
    those rooms (tablet ~2.3 ft vs Kitchen gateway ~8.7 ft, ratio
    ~3.8, phone and watch together on Pete's lap in the living
    room), the device is probably on the far side of the
    intersection from that sole-room proxy, with the intersection
    proxy between it and that room. The symmetric term above
    cannot express that: it gave the kitchen the tablet bonus
    plus the gateway bonus, outvoting the living room. So for
    each intersection room whose closest sole-room proxy is at
    least ``BOUNDARY_RATIO`` times farther than the intersection
    proxy, shift log-odds away from that room toward the other
    intersection room(s), scaled smoothly with the ratio and
    age-decayed with the intersection proxy. The 2.5 threshold
    sits above the kitchen eat-in-border calibration median
    ratio (~2.2, tablet 2.5 ft vs gateway 5.5 ft), so a device
    actually on the kitchen side of the boundary does not trip
    it, and below the living-room lap ratio (~2.7-3.8).
    """
    adjustments: dict[str, float] = {}
    weights: dict[str, float] = {}
    for proxy_id, feet in distances.items():
        room_list = locations.get(proxy_id)
        if not room_list:
            continue
        weight = uncalibrated_proxy_bonus(feet)
        if ages_s is not None and age_tau_s > 0:
            weight *= math.exp(
                -max(ages_s.get(proxy_id, 0.0), 0.0) / age_tau_s
            )
        if weight <= 0:
            continue
        weights[proxy_id] = weight
        containing = set(room_list)
        for room_id in room_ids:
            delta = weight if room_id in containing else -weight
            adjustments[room_id] = adjustments.get(room_id, 0.0) + delta
    # Boundary discriminator: intersection proxy much closer than
    # a sole-room proxy in one of its rooms => far side of the
    # intersection from that room.
    for proxy_id, feet in distances.items():
        room_list = locations.get(proxy_id) or []
        if len(room_list) < 2 or feet <= 0 or proxy_id not in weights:
            continue
        age_factor = weights[proxy_id] / max(
            uncalibrated_proxy_bonus(feet), 1e-9
        )
        for room_id in room_list:
            sole_distances = [
                other_feet
                for other_id, other_feet in distances.items()
                if other_id != proxy_id
                and locations.get(other_id) == [room_id]
                and other_feet > 0
            ]
            if not sole_distances:
                continue
            ratio = min(sole_distances) / feet
            if ratio < BOUNDARY_RATIO:
                continue
            shift = (
                BOUNDARY_MAX_SHIFT
                * (1.0 - BOUNDARY_RATIO / ratio)
                * age_factor
            )
            if shift <= 0:
                continue
            others = [r for r in room_list if r != room_id]
            adjustments[room_id] = (
                adjustments.get(room_id, 0.0) - shift
            )
            for other in others:
                adjustments[other] = (
                    adjustments.get(other, 0.0) + shift / len(others)
                )
    return {
        room_id: min(max(value, -cap), cap)
        for room_id, value in adjustments.items()
    }


def outside_log_likelihood(
    obs: Observation,
    active_proxies: set[str] | None = None,
    *,
    heard_rate: float = 0.02,
) -> float:
    """Log-likelihood of outside_or_unseen: proxies rarely hear it."""
    return broad_log_likelihood(obs, active_proxies, heard_rate=heard_rate)


def bayes_posteriors(
    models: list[RoomModel],
    obs: Observation,
    active_proxies: set[str] | None = None,
    obs_by_room: dict[str, Observation] | None = None,
) -> dict[str, float]:
    """Instant posterior per room (display; HMM does temporal work).

    ``active_proxies`` restricts scoring to proxies known online; a
    proxy that dropped out (tablet backgrounded, S10 rebooting) must
    not count as "not heard" evidence against every room. Temperature
    softens the likelihood only, not the prior.
    """
    if not models:
        return {}
    loglik = bayes_log_likelihoods(
        models, obs, active_proxies, obs_by_room=obs_by_room
    )
    scaled = {
        model.room: math.log(max(model.prior, 1e-9))
        + POSTERIOR_TEMPERATURE * loglik[model.room]
        for model in models
    }
    top = max(scaled.values())
    weights = {r: math.exp(s - top) for r, s in scaled.items()}
    total = sum(weights.values())
    return {r: w / total for r, w in weights.items()}


def knn_posteriors(
    fingerprints: list[tuple[str, Observation]],
    obs: Observation,
    k: int = 5,
    missing_penalty: float = 0.5,
    obs_by_room: dict[str, Observation] | None = None,
) -> dict[str, float]:
    """Weighted kNN over raw calibration fingerprints.

    Distance is RMS log-distance difference over the union of proxies;
    a proxy heard in one vector but not the other costs
    ``missing_penalty`` (0.5 log10-ft is about a 3x distance ratio).
    All-absent fingerprints are kept: an empty observation matching
    an empty fingerprint is real evidence. Weight is 1 / (1 + dist).
    """
    if not fingerprints:
        return {}
    scored: list[tuple[float, str]] = []
    for room, fp in fingerprints:
        room_obs = (obs_by_room or {}).get(room, obs)
        proxies = set(fp) | set(room_obs)
        if not proxies:
            scored.append((0.0, room))
            continue
        sq = 0.0
        for proxy in proxies:
            if proxy in fp and proxy in room_obs:
                sq += (fp[proxy] - room_obs[proxy]) ** 2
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
    """Observation model selection: spot Bayes, kNN while sparse.

    Stateless across ticks by design (single-stack): ``update``
    returns the instant posterior; temporal belief, credible sets
    and confirmed-room events belong to ``room_hmm.RoomHMM`` fed by
    ``log_likelihoods``. Legacy smoothing/hysteresis fields are kept
    for constructor compatibility and ignored.
    """

    models: list[RoomModel] = field(default_factory=list)
    fingerprints: list[tuple[str, Observation]] = field(default_factory=list)
    # Rooms below this many calibration windows use kNN instead of Bayes.
    min_bayes_samples: int = 8
    smoothing_alpha: float = 0.35  # legacy, ignored (HMM tempers)
    switch_margin: float = 0.15  # legacy, ignored (HMM event layer)
    switch_dwell_windows: int = 3  # legacy, ignored

    _current_room: str | None = None

    @property
    def current_room(self) -> str | None:
        return self._current_room

    @property
    def rooms(self) -> list[str]:
        return [model.room for model in self.models]

    def model_used(self) -> str:
        # Bayes once at least half the rooms (and at least one) have
        # enough windows: one sparse seed room (e.g. 5 Saturday
        # kitchen windows beside 10-13 elsewhere) must not force the
        # whole classifier onto kNN, whose vote posteriors saturate.
        # Sparse rooms are handled by Beta-smoothed detection rates
        # and the widened sigma floor in _fit_proxies.
        if self.models and all(m.geometry_only for m in self.models):
            return "geometry"
        if self.models:
            ready = sum(
                1 for m in self.models
                if (m.measured_samples or 0) >= self.min_bayes_samples
            )
            if ready >= max(1, (len(self.models) + 1) // 2):
                return "bayes"
            # Geometry seed spots are Bayes models; kNN fingerprints
            # cannot represent an uncalibrated geometry room.
            if any(m.geometry_weight > 0 for m in self.models):
                return "bayes"
        if self.fingerprints:
            return "knn"
        if self.models:
            return "bayes"
        return "none"

    def log_likelihoods(
        self,
        obs: Observation,
        active_proxies: set[str] | None = None,
        obs_by_room: dict[str, Observation] | None = None,
    ) -> tuple[dict[str, float], str]:
        """Per-room log-likelihoods for the HMM + which model made them.

        kNN posteriors convert as log(posterior) pseudo-likelihoods;
        the HMM's tempering keeps their scale honest.
        """
        used = self.model_used()
        if used in ("bayes", "geometry"):
            return (
                bayes_log_likelihoods(
                    self.models, obs, active_proxies,
                    obs_by_room=obs_by_room,
                ),
                used,
            )
        if used == "knn":
            posteriors = knn_posteriors(
                self.fingerprints, obs, obs_by_room=obs_by_room
            )
            return (
                {r: math.log(max(p, 1e-6)) for r, p in posteriors.items()},
                used,
            )
        return {}, used

    def update(
        self,
        obs: Observation,
        active_proxies: set[str] | None = None,
        obs_by_room: dict[str, Observation] | None = None,
    ) -> Classification:
        """Instant classification (no smoothing, no hysteresis)."""
        used = self.model_used()
        if used in ("bayes", "geometry"):
            posteriors = bayes_posteriors(
                self.models, obs, active_proxies, obs_by_room=obs_by_room
            )
        elif used == "knn":
            posteriors = knn_posteriors(
                self.fingerprints, obs, obs_by_room=obs_by_room
            )
        else:
            posteriors = {}
        if not posteriors:
            self._current_room = None
            return Classification(None, 0.0, {}, "none")
        ranked = sorted(posteriors.items(), key=lambda kv: -kv[1])
        self._current_room = ranked[0][0]
        return Classification(
            room=ranked[0][0],
            confidence=ranked[0][1],
            posteriors=dict(posteriors),
            model_used=used,
            runner_up=ranked[1][0] if len(ranked) > 1 else None,
            runner_up_confidence=ranked[1][1] if len(ranked) > 1 else 0.0,
        )
