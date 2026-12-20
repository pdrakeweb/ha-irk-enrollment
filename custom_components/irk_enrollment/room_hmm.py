"""Graph-constrained HMM belief layer over rooms (AFK phase 3, shadow).

Pure Python, no Home Assistant imports, stdlib only, so it is
unit-testable outside HA like ``room_classifier.py``.

This module is the temporal/state layer recommended by
``docs/research-classification-sparse-transitions.md`` (§2.3, §2.6,
§3.1, §3.3, §3.5) and scheduled in
``docs/afk-integration-plan-2026-12-15.md`` step 3. It replaces
posterior smoothing + hysteresis in the belief path: the belief moves
as fast as evidence plus the room graph allow, and hysteresis lives
only in the confirmed-room event layer, which is the only output
automations should consume. Everything emitted here carries
``shadow=True`` by default; promotion out of shadow is Pete's call,
not this module's.

States
------
The caller's rooms plus one explicit ``outside_or_unseen`` state.
The outside state is not optional: without it, "no proxy hears the
device" forces the model to pick the farthest room and confidently
report Pete there when he has left the house or the phone is off.

Transition model (continuous time, rates per minute)
-----------------------------------------------------
A generator ``Q`` is built once; ``A(dt) = expm(Q * dt)`` is applied
by uniformization (small state count, stdlib only), so a 60 s silence
can legitimately cross two edges (room -> hall -> room) with the
correct small probability instead of zero.

- Each room has an exit hazard ``lambda_r = 1 / mean_dwell_minutes``
  (scalar for all rooms, or a per-room dict; dwell classes from the
  research doc: transit ~0.5-1 min, short 3-10, medium 5-20,
  long 20-90, sleep 3-8 h).
- Confirmed adjacency: ``lambda_r`` is distributed uniformly over the
  room's confirmed neighbours. Non-neighbour rooms get only
  ``epsilon_teleport_per_minute`` each (default 5e-4/min, research
  range 1e-4..1e-3): impossible transitions are suppressed by a
  log-odds budget, never made impossible, so a wrong/incomplete
  graph cannot trap the belief and a teleport that wins anyway is
  diagnostic (missing edge / moved proxy / stale calibration).
- Placeholder adjacency (the default until Pete supplies/confirms
  the graph): supplied edges are *not* trusted for rates. The exit
  hazard is distributed uniformly over all other rooms (generic
  transition), and events report ``adjacency=None``. Pass
  ``adjacency_placeholder=False`` only for a confirmed graph.
- Partially confirmed graph (wizard store): pass confirmed edges as
  ``adjacency`` with ``adjacency_placeholder=False`` and every
  not-yet-decided pair as ``unknown_pairs``. Confirmed neighbours
  share the exit hazard at weight 1, unknown pairs at
  ``unknown_edge_weight`` (default 0.35), and pairs in neither set
  are explicit non-neighbours reachable only at the epsilon teleport
  rate. ``adjacency_between`` then returns True / None / False
  respectively -- unknown is never silently treated as a wall.
  Note the stationary room mass under silence is proportional to
  degree x mean dwell, so per-room dwell classes matter: a
  high-degree hall needs its short transit dwell or silence will
  accumulate belief there.
- ``outside_or_unseen``: each room exits to outside at
  ``outside_rate_per_minute`` (default 0.002/min); outside returns
  with hazard ``1 / outside_mean_dwell_minutes`` (default 60 min)
  spread uniformly over rooms. The stationary outside mass under
  total silence is therefore ~11%, not a majority: silence alone
  degrades to ``unknown``, it does not declare Pete outside.
  Declaring outside requires observation evidence (see contract).

Observation contract (absent/offline is handled upstream)
---------------------------------------------------------
Each tick the caller supplies exactly one of:

- ``log_likelihoods``: ``{state: log L(observation | state)}``,
  preferred. This is where the spot-mixture Bayes layer's
  heard/absent terms belong, including a likelihood for
  ``outside_or_unseen`` (e.g. all proxies online and silent favours
  outside; proxies offline/unknown must contribute a factor of 1,
  i.e. equal log-likelihood for every state, or simply a
  zero-observation tick). This module never sees proxies and cannot
  distinguish absent-but-online from offline; that three-valued
  distinction is upstream's job, and getting it wrong upstream
  (counting a backgrounded tablet as absence evidence) will move
  this belief exactly as if Pete left the area.
- ``posteriors``: ``{state: p}`` from a spot-Bayes/kNN layer.
  Converted as ``log L ~= log p - log prior`` with ``observation_prior``
  (default uniform over all states). Note the phase-2 classifier's
  posteriors are already temperature-softened; feeding them here
  tempers twice. Prefer raw log-likelihoods when available.
- Neither (or an empty dict): a zero-observation tick. Only
  diffusion acts; belief spreads along the graph, entropy rises,
  status walks known -> between -> unknown. It never freezes.

Dicts should cover every state including ``outside_or_unseen``.
Missing states are treated conservatively so an unscored state
cannot win by omission: missing log-likelihood = the minimum
provided value; missing posterior = 1e-6 before conversion.

Likelihood tempering: consecutive 5 s ticks share almost all their
debounced samples, so the full likelihood each tick would count one
minute of evidence ~12 times and saturate the belief. The update
applies ``L ** w`` with ``w = min(1, dt / tau_corr_seconds)``
(default tau 12 s, so w ~= 0.167 at dt = 2 s; Pete
Dec 19 2026 asked for recency weighting and faster updates, and
the 30 s tau was the largest single designed latency: a walk to a
new room needed ~30 s of evidence accumulation before belief
could cross, on top of debouncing and the confirm sustain): one full-strength
observation per correlation time. Do not stack EMA posterior
smoothing on top of this; the HMM is the temporal filter.

Reporting
---------
Every tick returns a :class:`BeliefSnapshot`: full belief, top-1 and
runner-up with margin, entropy (nats) and effective rooms
``exp(H)``, the smallest credible set reaching ``credible_mass``
(default 90%), a status (``known`` / ``between`` / ``unknown`` /
``outside``), the confirmed room, and any events emitted this tick.

Status thresholds (research §2.6 starting values, all configurable):
``outside`` if P(outside) >= 0.70; ``unknown`` if top-1 < 0.35 or
the credible set has > 3 states; ``known`` if top-1 >= 0.70 and the
credible set is a singleton; otherwise ``between`` (report the
credible set, ordered, e.g. "between Kitchen / Living Room").

Event layer (confirmed room)
----------------------------
A state machine over belief, separate from it. A candidate state
(including outside) must hold belief >= ``entry_threshold``
(default 0.75) continuously for ``confirm_seconds`` (default 10 s),
and at least ``min_dwell_seconds`` (default 45 s) must have passed
since the last confirmed entry, before it confirms. Boundary
flapping (belief oscillating ~0.45/0.55) therefore emits nothing.

On a confirmed change, three event dicts are emitted together, in
order ``exited`` / ``entered`` / ``transition``, sharing a
``transition_id``. Fields include ``from_room`` / ``to_room``,
``confirmed_at``, ``estimated_crossing_at`` (when the candidate's
belief first exceeded the confirmed room's), ``confidence``,
``runner_up_room`` / ``runner_up_probability``, ``dwell_seconds``
(time spent in ``from_room``), ``adjacency`` (True/False for a
confirmed graph, None for placeholder graph, initial acquisition,
or a move involving outside), ``credible_set``, ``status``,
``reason``, ``adjacency_placeholder`` and ``shadow``.

First acquisition emits a single ``entered`` event with
``reason="initial"`` and ``from_room=None`` (configurable via
``emit_initial_event=False`` to set the confirmed room silently).
There is deliberately no unknown-timeout exit and no retraction:
exits happen only via the next confirmed entry (including outside).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

OUTSIDE = "outside_or_unseen"

# Belief floor applied after every update so no state is ever exactly
# zero (underflow must not trap the belief in a graph component).
BELIEF_FLOOR = 1e-12
# Posterior assigned to a state missing from a posteriors dict.
MISSING_POSTERIOR = 1e-6


def tempering_weight(dt_seconds: float, tau_corr_seconds: float) -> float:
    """Likelihood exponent w = dt / tau_corr, capped at 1.

    One full-strength observation per correlation time; a long gap
    earns at most one full observation, never several.
    """
    if tau_corr_seconds <= 0:
        raise ValueError("tau_corr_seconds must be positive")
    if dt_seconds <= 0:
        return 0.0
    return min(1.0, dt_seconds / tau_corr_seconds)


@dataclass
class BeliefSnapshot:
    """One tick's belief + reporting + events. See module docstring."""

    timestamp: float  # seconds; caller timestamp if given, else elapsed
    belief: dict[str, float]
    best_room: str
    confidence: float  # top-1 probability
    runner_up_room: str | None
    runner_up_probability: float
    margin: float  # top1 - top2
    entropy: float  # nats
    effective_rooms: float  # exp(entropy)
    credible_set: list[str]  # ordered, smallest set reaching credible_mass
    credible_set_probs: dict[str, float]
    status: str  # "known" | "between" | "unknown" | "outside"
    confirmed_room: str | None
    events: list[dict] = field(default_factory=list)
    adjacency_placeholder: bool = True
    shadow: bool = True

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp,
            "belief": dict(self.belief),
            "best_room": self.best_room,
            "confidence": self.confidence,
            "runner_up_room": self.runner_up_room,
            "runner_up_probability": self.runner_up_probability,
            "margin": self.margin,
            "entropy": self.entropy,
            "effective_rooms": self.effective_rooms,
            "credible_set": list(self.credible_set),
            "credible_set_probs": dict(self.credible_set_probs),
            "status": self.status,
            "confirmed_room": self.confirmed_room,
            "events": [dict(e) for e in self.events],
            "adjacency_placeholder": self.adjacency_placeholder,
            "shadow": self.shadow,
        }


def _normalize(values: dict[str, float], states: list[str]) -> dict[str, float]:
    total = sum(values[s] for s in states)
    if total <= 0 or not math.isfinite(total):
        raise ValueError("probabilities must have a positive finite sum")
    return {s: values[s] / total for s in states}


class RoomHMM:
    """HMM belief + confirmed-room event layer over rooms + outside."""

    def __init__(
        self,
        rooms: list[str],
        adjacency: dict[str, list[str]] | list[tuple[str, str]] | None = None,
        *,
        adjacency_placeholder: bool = True,
        unknown_pairs: list[tuple[str, str]] | None = None,
        unknown_edge_weight: float = 0.35,
        mean_dwell_minutes: float | dict[str, float] = 15.0,
        outside_mean_dwell_minutes: float = 60.0,
        epsilon_teleport_per_minute: float = 5e-4,
        outside_rate_per_minute: float = 0.002,
        tau_corr_seconds: float = 12.0,
        entry_threshold: float = 0.75,
        confirm_seconds: float = 10.0,
        min_dwell_seconds: float = 45.0,
        emit_initial_event: bool = True,
        shadow: bool = True,
        initial_belief: dict[str, float] | None = None,
        initial_confirmed_room: str | None = None,
        outside_prior: float = 0.05,
        known_threshold: float = 0.70,
        outside_status_threshold: float = 0.70,
        unknown_top1_threshold: float = 0.35,
        credible_mass: float = 0.90,
    ) -> None:
        if not rooms:
            raise ValueError("rooms must be non-empty")
        if len(set(rooms)) != len(rooms):
            raise ValueError("rooms must be unique")
        if OUTSIDE in rooms:
            raise ValueError(f"{OUTSIDE!r} is reserved; do not list it in rooms")
        if not 0.0 < entry_threshold <= 1.0:
            raise ValueError("entry_threshold must be in (0, 1]")
        if confirm_seconds < 0 or min_dwell_seconds < 0:
            raise ValueError("confirm_seconds/min_dwell_seconds must be >= 0")
        if epsilon_teleport_per_minute < 0 or outside_rate_per_minute < 0:
            raise ValueError("teleport/outside rates must be >= 0")
        if outside_mean_dwell_minutes <= 0:
            raise ValueError("outside_mean_dwell_minutes must be positive")
        if not 0.0 <= outside_prior < 1.0:
            raise ValueError("outside_prior must be in [0, 1)")
        if not 0.0 < credible_mass <= 1.0:
            raise ValueError("credible_mass must be in (0, 1]")
        if unknown_edge_weight < 0:
            raise ValueError("unknown_edge_weight must be >= 0")
        if initial_confirmed_room is not None and (
            initial_confirmed_room not in rooms
            and initial_confirmed_room != OUTSIDE
        ):
            raise ValueError("initial_confirmed_room is not a room")

        self.rooms = list(rooms)
        self.states = [*self.rooms, OUTSIDE]
        self.adjacency_placeholder = adjacency_placeholder
        self.tau_corr_seconds = tau_corr_seconds
        self.entry_threshold = entry_threshold
        self.confirm_seconds = confirm_seconds
        self.min_dwell_seconds = min_dwell_seconds
        self.emit_initial_event = emit_initial_event
        self.shadow = shadow
        self.known_threshold = known_threshold
        self.outside_status_threshold = outside_status_threshold
        self.unknown_top1_threshold = unknown_top1_threshold
        self.credible_mass = credible_mass
        self._outside_prior = outside_prior

        self._neighbours = self._normalize_adjacency(adjacency)
        self._adjacency_supplied = any(self._neighbours.values())
        self.unknown_edge_weight = unknown_edge_weight
        self._unknown_neighbours: dict[str, set[str]] | None = None
        if unknown_pairs is not None:
            unknown = self._normalize_adjacency(list(unknown_pairs))
            # A confirmed edge wins over an unknown listing.
            for room in self.rooms:
                unknown[room] -= self._neighbours[room]
            self._unknown_neighbours = unknown
        self._generator = self._build_generator(
            mean_dwell_minutes,
            outside_mean_dwell_minutes,
            epsilon_teleport_per_minute,
            outside_rate_per_minute,
        )

        self._belief = self._initial_belief(initial_belief)
        self._elapsed = 0.0
        self._last_timestamp: float | None = None
        # Seeded on rebuild (config/calibration change) so a restart
        # or wizard save does not re-emit an initial entered event.
        # _confirmed_since stays None: dwell/min-dwell are unknown
        # for a seeded room and must not block the next transition.
        self._confirmed_room: str | None = initial_confirmed_room
        self._confirmed_since: float | None = None
        self._candidate: str | None = None
        self._candidate_since: float | None = None
        self._crossing_since: float | None = None
        self._transition_counter = 0

    # -- construction helpers -------------------------------------------

    def _normalize_adjacency(self, adjacency) -> dict[str, set[str]]:
        neighbours: dict[str, set[str]] = {r: set() for r in self.rooms}
        if adjacency is None:
            return neighbours
        pairs: list[tuple[str, str]] = []
        if isinstance(adjacency, dict):
            for room, others in adjacency.items():
                pairs.extend((room, other) for other in others)
        else:
            pairs = [tuple(p) for p in adjacency]
        for a, b in pairs:
            if a not in neighbours or b not in neighbours:
                raise ValueError(f"adjacency edge ({a!r}, {b!r}) names an unknown room")
            if a == b:
                continue
            # Adjacency is undirected; close it symmetrically.
            neighbours[a].add(b)
            neighbours[b].add(a)
        return neighbours

    def _build_generator(
        self,
        mean_dwell_minutes,
        outside_mean_dwell_minutes,
        epsilon_teleport_per_minute,
        outside_rate_per_minute,
    ) -> list[list[float]]:
        n = len(self.states)
        index = {s: i for i, s in enumerate(self.states)}
        q = [[0.0] * n for _ in range(n)]

        def dwell(room: str) -> float:
            value = (
                mean_dwell_minutes[room]
                if isinstance(mean_dwell_minutes, dict)
                else mean_dwell_minutes
            )
            if value <= 0:
                raise ValueError("mean_dwell_minutes must be positive")
            return float(value)

        for room in self.rooms:
            i = index[room]
            hazard = 1.0 / dwell(room)
            neighbours = self._neighbours[room]
            if (
                not self.adjacency_placeholder
                and self._unknown_neighbours is not None
            ):
                # Partially confirmed graph: confirmed weight 1,
                # unknown weight w, explicit non-neighbour epsilon.
                unknown = self._unknown_neighbours[room]
                weights = {
                    other: (
                        1.0
                        if other in neighbours
                        else self.unknown_edge_weight
                    )
                    for other in self.rooms
                    if other != room
                    and (other in neighbours or other in unknown)
                }
                total_weight = sum(weights.values())
                if total_weight > 0:
                    for other, weight in weights.items():
                        q[i][index[other]] += hazard * weight / total_weight
                for other in self.rooms:
                    if (
                        other != room
                        and other not in neighbours
                        and other not in unknown
                    ):
                        q[i][index[other]] += epsilon_teleport_per_minute
            elif self.adjacency_placeholder or not self._adjacency_supplied:
                # Generic transition: no trusted graph, spread the exit
                # hazard uniformly over all other rooms.
                others = [r for r in self.rooms if r != room]
                if others:
                    for other in others:
                        q[i][index[other]] += hazard / len(others)
            elif neighbours:
                for other in neighbours:
                    q[i][index[other]] += hazard / len(neighbours)
                for other in self.rooms:
                    if other != room and other not in neighbours:
                        q[i][index[other]] += epsilon_teleport_per_minute
            else:
                # Confirmed graph, isolated room: epsilon escape only.
                for other in self.rooms:
                    if other != room:
                        q[i][index[other]] += epsilon_teleport_per_minute
            q[i][index[OUTSIDE]] += outside_rate_per_minute

        outside_hazard = 1.0 / outside_mean_dwell_minutes
        for room in self.rooms:
            q[index[OUTSIDE]][index[room]] += outside_hazard / len(self.rooms)

        for i in range(n):
            q[i][i] = -sum(q[i][j] for j in range(n) if j != i)
        return q

    def _initial_belief(self, initial_belief) -> dict[str, float]:
        if initial_belief is not None:
            unknown = set(initial_belief) - set(self.states)
            if unknown:
                raise ValueError(f"initial_belief names unknown states: {sorted(unknown)}")
            values = {s: max(float(initial_belief.get(s, 0.0)), 0.0) for s in self.states}
            return self._floor(_normalize(values, self.states))
        room_mass = (1.0 - self._outside_prior) / len(self.rooms)
        values = {r: room_mass for r in self.rooms}
        values[OUTSIDE] = self._outside_prior
        return values

    @staticmethod
    def _floor(belief: dict[str, float]) -> dict[str, float]:
        floored = {s: max(p, BELIEF_FLOOR) for s, p in belief.items()}
        total = sum(floored.values())
        return {s: p / total for s, p in floored.items()}

    # -- introspection ----------------------------------------------------

    @property
    def belief(self) -> dict[str, float]:
        return dict(self._belief)

    @property
    def confirmed_room(self) -> str | None:
        return self._confirmed_room

    @property
    def neighbours(self) -> dict[str, list[str]]:
        return {r: sorted(self._neighbours[r]) for r in self.rooms}

    def adjacency_between(self, a: str | None, b: str | None) -> bool | None:
        """True/False on a confirmed graph; None when not knowable.

        None when the graph is a placeholder, either side is missing,
        or either side is ``outside_or_unseen`` (entry adjacency is
        not modelled generically).
        """
        if self.adjacency_placeholder:
            return None
        if a is None or b is None:
            return None
        if a == OUTSIDE or b == OUTSIDE:
            return None
        if a not in self._neighbours or b not in self._neighbours:
            return None
        if b in self._neighbours[a]:
            return True
        if self._unknown_neighbours is not None:
            if b in self._unknown_neighbours[a]:
                return None  # not yet decided in the wizard
            return False  # explicit non-neighbour
        if not self._adjacency_supplied:
            return None
        return False

    def generator(self) -> list[list[float]]:
        """Continuous-time generator Q (rates per minute), states order."""
        return [row[:] for row in self._generator]

    def transition_matrix(self, dt_seconds: float) -> list[list[float]]:
        """A(dt) = expm(Q * dt) via uniformization. Rows sum to 1."""
        if dt_seconds < 0:
            raise ValueError("dt_seconds must be >= 0")
        n = len(self.states)
        if dt_seconds == 0:
            return [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
        total = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
        for chunk_minutes in self._chunks(dt_seconds / 60.0):
            chunk = self._uniformized_matrix(chunk_minutes)
            # Row-vector convention: belief' = belief @ A1 @ A2 @ ...
            total = self._matmul(total, chunk)
        return total

    # -- uniformization ---------------------------------------------------

    def _chunks(self, dt_minutes: float) -> list[float]:
        """Split dt so nu*dt per chunk stays numerically tame."""
        nu = max(-self._generator[i][i] for i in range(len(self.states)))
        if nu <= 0 or dt_minutes <= 0:
            return [dt_minutes]
        count = max(1, math.ceil(nu * dt_minutes / 50.0))
        return [dt_minutes / count] * count

    def _uniformization_terms(self, dt_minutes: float):
        """Yield (poisson_weight, P) steps for one chunk.

        P = I + Q/nu is stochastic; expm(Q dt) is the Poisson mixture
        sum_k e^{-nu dt} (nu dt)^k / k! * P^k.
        """
        n = len(self.states)
        nu = max(-self._generator[i][i] for i in range(n))
        if nu <= 0 or dt_minutes <= 0:
            yield 1.0, [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
            return
        p = [
            [
                (1.0 if i == j else 0.0) + self._generator[i][j] / nu
                for j in range(n)
            ]
            for i in range(n)
        ]
        lam = nu * dt_minutes
        weight = math.exp(-lam)
        cumulative = 0.0
        k = 0
        while True:
            yield weight, p
            cumulative += weight
            if cumulative >= 1.0 - 1e-15 and k > lam:
                return
            k += 1
            weight *= lam / k
            if k > 10000:  # pragma: no cover - unreachable for sane dt
                return

    def _uniformized_matrix(self, dt_minutes: float) -> list[list[float]]:
        n = len(self.states)
        result = [[0.0] * n for _ in range(n)]
        power = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
        for weight, p in self._uniformization_terms(dt_minutes):
            for i in range(n):
                row_r, row_p = result[i], power[i]
                for j in range(n):
                    row_r[j] += weight * row_p[j]
            power = self._matmul(p, power)
        # Renormalize rows against truncation error.
        for i in range(n):
            total = sum(result[i])
            if total > 0:
                result[i] = [v / total for v in result[i]]
        return result

    @staticmethod
    def _matmul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
        n = len(a)
        return [
            [sum(a[i][k] * b[k][j] for k in range(n)) for j in range(n)]
            for i in range(n)
        ]

    def _predict(self, belief: dict[str, float], dt_seconds: float) -> dict[str, float]:
        if dt_seconds <= 0:
            return dict(belief)
        vector = [belief[s] for s in self.states]
        for chunk_minutes in self._chunks(dt_seconds / 60.0):
            result = [0.0] * len(self.states)
            power_vec = vector[:]
            for weight, p in self._uniformization_terms(chunk_minutes):
                for i, v in enumerate(power_vec):
                    result[i] += weight * v
                # power_vec <- P^T power_vec (belief is a row vector,
                # stored as a column here: new[j] = sum_i vec[i] P[i][j])
                power_vec = [
                    sum(power_vec[i] * p[i][j] for i in range(len(self.states)))
                    for j in range(len(self.states))
                ]
            vector = result
        predicted = {s: vector[i] for i, s in enumerate(self.states)}
        return self._floor(_normalize(predicted, self.states))

    # -- observation handling ----------------------------------------------

    def _log_likelihoods(
        self,
        log_likelihoods: dict[str, float] | None,
        posteriors: dict[str, float] | None,
        observation_prior: dict[str, float] | None,
    ) -> dict[str, float] | None:
        if log_likelihoods and posteriors:
            raise ValueError("supply log_likelihoods or posteriors, not both")
        if log_likelihoods:
            unknown = set(log_likelihoods) - set(self.states)
            if unknown:
                raise ValueError(f"log_likelihoods names unknown states: {sorted(unknown)}")
            floor = min(float(v) for v in log_likelihoods.values())
            return {
                s: float(log_likelihoods.get(s, floor)) for s in self.states
            }
        if posteriors:
            unknown = set(posteriors) - set(self.states)
            if unknown:
                raise ValueError(f"posteriors names unknown states: {sorted(unknown)}")
            if observation_prior is not None:
                prior = {
                    s: max(float(observation_prior.get(s, 0.0)), 1e-12)
                    for s in self.states
                }
            else:
                prior = {s: 1.0 / len(self.states) for s in self.states}
            return {
                s: math.log(max(float(posteriors.get(s, MISSING_POSTERIOR)), 1e-12))
                - math.log(prior[s])
                for s in self.states
            }
        return None

    # -- main update ---------------------------------------------------------

    def reset(self, initial_belief: dict[str, float] | None = None) -> None:
        """Reset belief, clock, confirmed room and event counters."""
        self._belief = self._initial_belief(initial_belief)
        self._elapsed = 0.0
        self._last_timestamp = None
        self._confirmed_room = None
        self._confirmed_since = None
        self._candidate = None
        self._candidate_since = None
        self._crossing_since = None
        self._transition_counter = 0

    def update(
        self,
        dt_seconds: float | None = None,
        *,
        log_likelihoods: dict[str, float] | None = None,
        posteriors: dict[str, float] | None = None,
        observation_prior: dict[str, float] | None = None,
        timestamp: float | None = None,
    ) -> BeliefSnapshot:
        """Advance one tick: predict over dt, then tempered update.

        ``dt_seconds`` is time since the previous tick. If
        ``timestamp`` (monotonic seconds) is supplied and a previous
        timestamp exists, dt is derived from it when ``dt_seconds``
        is None; event/snapshot timestamps then use the caller's
        clock. With neither, dt defaults to 0 (observation-only tick
        with tempering weight 0, i.e. no evidence applied — pass a
        real dt for real ticks).
        """
        if timestamp is not None and self._last_timestamp is not None:
            derived = timestamp - self._last_timestamp
            if derived < 0:
                raise ValueError("timestamp must be monotonic")
            if dt_seconds is None:
                dt_seconds = derived
        if dt_seconds is None:
            dt_seconds = 0.0
        if dt_seconds < 0:
            raise ValueError("dt_seconds must be >= 0")
        self._elapsed += dt_seconds
        if timestamp is not None:
            self._last_timestamp = timestamp
        now = timestamp if timestamp is not None else self._elapsed

        predicted = self._predict(self._belief, dt_seconds)
        loglik = self._log_likelihoods(log_likelihoods, posteriors, observation_prior)
        if loglik is None:
            self._belief = predicted
        else:
            w = tempering_weight(dt_seconds, self.tau_corr_seconds)
            top = max(loglik.values())
            log_belief = {
                s: math.log(max(predicted[s], BELIEF_FLOOR)) + w * (loglik[s] - top)
                for s in self.states
            }
            peak = max(log_belief.values())
            weights = {s: math.exp(v - peak) for s, v in log_belief.items()}
            self._belief = self._floor(_normalize(weights, self.states))

        snapshot = self._snapshot(now)
        snapshot.events = self._event_layer(now, snapshot)
        snapshot.confirmed_room = self._confirmed_room
        return snapshot

    def predict_only(self, dt_seconds: float, *, timestamp: float | None = None) -> BeliefSnapshot:
        """Zero-observation tick: diffusion only (proxies offline/unknown)."""
        return self.update(dt_seconds, timestamp=timestamp)

    # -- reporting -----------------------------------------------------------

    def _snapshot(self, now: float) -> BeliefSnapshot:
        ordered = sorted(self.states, key=lambda s: -self._belief[s])
        best = ordered[0]
        runner = ordered[1] if len(ordered) > 1 else None
        entropy = -sum(
            p * math.log(p) for p in self._belief.values() if p > 0
        )
        credible: list[str] = []
        cumulative = 0.0
        for state in ordered:
            credible.append(state)
            cumulative += self._belief[state]
            if cumulative >= self.credible_mass:
                break
        confidence = self._belief[best]
        if self._belief[OUTSIDE] >= self.outside_status_threshold:
            status = "outside"
        elif confidence < self.unknown_top1_threshold or len(credible) > 3:
            status = "unknown"
        elif confidence >= self.known_threshold and len(credible) == 1:
            status = "known"
        else:
            status = "between"
        return BeliefSnapshot(
            timestamp=now,
            belief=dict(self._belief),
            best_room=best,
            confidence=confidence,
            runner_up_room=runner,
            runner_up_probability=self._belief[runner] if runner else 0.0,
            margin=confidence - (self._belief[runner] if runner else 0.0),
            entropy=entropy,
            effective_rooms=math.exp(entropy),
            credible_set=credible,
            credible_set_probs={s: self._belief[s] for s in credible},
            status=status,
            confirmed_room=self._confirmed_room,
            adjacency_placeholder=self.adjacency_placeholder,
            shadow=self.shadow,
        )

    # -- event layer -----------------------------------------------------------

    def _event_layer(self, now: float, snapshot: BeliefSnapshot) -> list[dict]:
        candidate = snapshot.best_room
        # Track when a challenger first out-believes the confirmed room,
        # for estimated_crossing_at backdating.
        if (
            self._confirmed_room is not None
            and candidate != self._confirmed_room
            and snapshot.belief[candidate] > snapshot.belief[self._confirmed_room]
        ):
            if self._crossing_since is None:
                self._crossing_since = now
        else:
            self._crossing_since = None

        if candidate == self._confirmed_room or snapshot.confidence < self.entry_threshold:
            self._candidate = None
            self._candidate_since = None
            return []

        if self._candidate != candidate:
            self._candidate = candidate
            self._candidate_since = now
            return [] if self.confirm_seconds > 0 else self._maybe_confirm(now, snapshot)

        return self._maybe_confirm(now, snapshot)

    def _maybe_confirm(self, now: float, snapshot: BeliefSnapshot) -> list[dict]:
        assert self._candidate is not None and self._candidate_since is not None
        if now - self._candidate_since < self.confirm_seconds:
            return []
        if (
            self._confirmed_since is not None
            and now - self._confirmed_since < self.min_dwell_seconds
        ):
            # Candidate stays pending; confirms once min dwell elapses
            # if belief still holds (checked again next tick).
            return []

        from_room = self._confirmed_room
        to_room = self._candidate
        dwell_seconds = (
            now - self._confirmed_since if self._confirmed_since is not None else None
        )
        self._transition_counter += 1
        transition_id = self._transition_counter
        base = {
            "transition_id": transition_id,
            "from_room": from_room,
            "to_room": to_room,
            "confirmed_at": now,
            "timestamp": now,
            "estimated_crossing_at": self._crossing_since,
            "confidence": snapshot.belief[to_room],
            "runner_up_room": snapshot.runner_up_room,
            "runner_up_probability": snapshot.runner_up_probability,
            "dwell_seconds": dwell_seconds,
            "adjacency": self.adjacency_between(from_room, to_room),
            "adjacency_placeholder": self.adjacency_placeholder,
            "credible_set": list(snapshot.credible_set),
            "status": snapshot.status,
            "shadow": self.shadow,
        }
        events: list[dict] = []
        if from_room is None:
            if self.emit_initial_event:
                events.append(
                    {**base, "event": "entered", "room": to_room, "reason": "initial"}
                )
        else:
            reason = "outside" if to_room == OUTSIDE else "confirmed"
            events.append(
                {**base, "event": "exited", "room": from_room, "reason": reason}
            )
            events.append(
                {**base, "event": "entered", "room": to_room, "reason": reason}
            )
            events.append(
                {**base, "event": "transition", "room": to_room, "reason": reason}
            )

        self._confirmed_room = to_room
        self._confirmed_since = now
        self._candidate = None
        self._candidate_since = None
        self._crossing_since = None
        return events


# -- step-response latency -----------------------------------------------------


def _synthetic_loglik(favoured: str, rival: str, states: list[str]) -> dict[str, float]:
    """Couch/kitchen-style synthetic log-likelihoods.

    Favoured room 0, the boundary rival -6 nats, other rooms -10,
    outside -12. A 6-nat gap is roughly what a spot-Bayes layer with
    several proxies heard produces between adjacent rooms (the phase-2
    couch fixture's 0.998 posterior implies a larger raw gap).
    """
    result = {}
    for state in states:
        if state == favoured:
            result[state] = 0.0
        elif state == rival:
            result[state] = -6.0
        elif state == OUTSIDE:
            result[state] = -12.0
        else:
            result[state] = -10.0
    return result


def step_response_latency(
    *,
    rooms: list[str] | None = None,
    adjacency: dict[str, list[str]] | list[tuple[str, str]] | None = None,
    adjacency_placeholder: bool = False,
    dt_seconds: float = 5.0,
    settle_windows: int = 60,
    max_windows: int = 200,
    before_log_likelihoods: dict[str, float] | None = None,
    after_log_likelihoods: dict[str, float] | None = None,
    **hmm_kwargs,
) -> dict:
    """Windows from a likelihood step to the confirmed transition.

    Settles the belief in the first room (default Living Room, couch)
    for ``settle_windows`` ticks, then steps the observation to the
    second room (default Kitchen) and counts windows until the event
    layer confirms the move. The count includes the first
    after-step window and the confirmation sustain, so
    ``seconds = windows * dt_seconds`` is the event latency an
    automation would see. Returns windows=None if unconfirmed within
    ``max_windows``.
    """
    rooms = rooms or ["Living Room", "Kitchen", "Bedroom", "Bathroom"]
    if adjacency is None and not adjacency_placeholder:
        adjacency = {
            rooms[0]: [rooms[1]],
            rooms[1]: [rooms[0], *rooms[2:]],
        }
    hmm = RoomHMM(
        rooms,
        adjacency,
        adjacency_placeholder=adjacency_placeholder,
        **hmm_kwargs,
    )
    before = before_log_likelihoods or _synthetic_loglik(rooms[0], rooms[1], hmm.states)
    after = after_log_likelihoods or _synthetic_loglik(rooms[1], rooms[0], hmm.states)

    snapshot = None
    for _ in range(settle_windows):
        snapshot = hmm.update(dt_seconds, log_likelihoods=before)
    settled_room = hmm.confirmed_room
    settled_belief = dict(hmm.belief)

    belief_crossing_window = None
    for window in range(1, max_windows + 1):
        snapshot = hmm.update(dt_seconds, log_likelihoods=after)
        if belief_crossing_window is None and snapshot.best_room == rooms[1]:
            belief_crossing_window = window
        for event in snapshot.events:
            if event["event"] == "entered" and event["to_room"] == rooms[1]:
                return {
                    "from_room": settled_room,
                    "to_room": rooms[1],
                    "windows": window,
                    "seconds": window * dt_seconds,
                    "dt_seconds": dt_seconds,
                    "belief_crossing_window": belief_crossing_window,
                    "settled_belief": settled_belief,
                    "confidence_at_confirm": event["confidence"],
                    "adjacency": event["adjacency"],
                    "shadow": event["shadow"],
                }
    return {
        "from_room": settled_room,
        "to_room": rooms[1],
        "windows": None,
        "seconds": None,
        "dt_seconds": dt_seconds,
        "belief_crossing_window": belief_crossing_window,
        "settled_belief": settled_belief,
        "confidence_at_confirm": None,
        "adjacency": None,
        "shadow": hmm.shadow,
    }
