"""Per-proxy Bermuda distance debouncing. Pure Python, no HA imports.

Bermuda per-proxy distances are a path-loss transform of RSSI and can
swing wildly (observed Dec 15, 2026: distance to the tablet proxy
15 -> 67 -> 131 ft in 20 seconds indoors). This is the log-domain
stack from ``docs/research-noise-debounce.md`` section 4, one
debouncer per (device, proxy). All estimator math is in log10(feet):
RSSI noise is additive in dB, hence multiplicative in distance, so
linear filtering lets upward spikes dominate and biases output up.

1. Sanity / censoring: non-finite or <= 0 samples are rejected. Raw
   values above ``max_distance_ft`` (default 90 ft, a house diagonal
   plus margin) are *censored-far* evidence, not distances: they do
   not feed the estimator, they increment ``censored_far``, they clear
   any pending step (a fade worsening past the censor is not a move
   to the pending level), and 3 in a row mark the proxy far/absent
   for this device. Accepted values are clamped to
   [``min_distance_ft``, ``max_distance_ft``] after gating.
2. Warm-up: the first ``warmup_samples`` valid samples (gate
   disarmed) seed the output at the q35 of their log values. Output
   is provisional (low confidence, see ``confidence()``) until seeded.
   Re-warm-up after a long absence: abbreviated
   ``rewarmup_samples`` seed after 60-180 s, full warm-up after
   ``rewarmup_after_s``. This removes anchor lock-in: a couch
   sequence settles at the same level whether it starts near or far.
3. Ratio gate with level-agreeing step confirm: a sample beyond
   ``outlier_ratio`` (x2.2) from current output is held pending.
   ``step_confirm_samples`` further samples agreeing with the pending
   level (all within ``step_agree_ratio`` x1.4 of the pending median)
   confirm a real move: the window re-seeds from the pending samples
   and output moves ``step_move_fraction`` (80%) of the log gap at
   once. A pending sample that disagrees with the pending level and
   with output (the 67 -> 131 pattern), or a normal in-gate sample,
   clears the pending run as noise.
4. Robust window + light EMA: accepted samples go into a trailing
   window (last ``max_samples`` within ``window_s``); the window
   statistic is q35 of log values (fades only ever lengthen
   distance, so a below-median quantile estimates the least-faded
   level; its small downward bias is absorbed by calibration
   fingerprints, which are fitted on this same output). An EMA with
   ``ema_alpha`` 0.65 polishes the statistic.
5. Log-rate cap: outside confirmed steps, output moves at most
   ``max_log_rate_dex_per_s`` (0.06 dex/s, x2.0 per 5 s sample).
6. Stale / absent: confidence decays after ``stale_decay_after_s``
   (60 s) without an accepted sample; output is absent (``None``)
   after ``stale_after_s`` (180 s). Sparse advertisers (watches)
   routinely gap 30-90 s; 60 s expiry erased a 4 ft sighting. Absent is excluded from room
   scoring by the caller unless the proxy is known online (the
   caller's heartbeat gate decides that; see ``room_tracking``).

Phase-2 API is preserved: ``DebounceConfig``, ``DistanceDebouncer``
(``add``/``value``/``last_accepted_ts``/``accepted``/``rejected``)
and ``DebounceBank`` (``add``/``snapshot``/``active_proxies``/
``stats``). ``max_rate_ft_per_s`` remains as a config field for
compatibility but the binding limit is now the log-rate cap.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field


def _quantile(sorted_values: list[float], q: float) -> float:
    """Linear-interpolation quantile of pre-sorted values."""
    if not sorted_values:
        raise ValueError("quantile of empty list")
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = q * (len(sorted_values) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac


@dataclass
class DebounceConfig:
    window_s: float = 35.0  # trailing robust-window span
    max_samples: int = 5  # accepted samples kept in the window
    ema_alpha: float = 0.65  # EMA on the q35 window statistic (log)
    max_distance_ft: float = 90.0  # censor above this (house diagonal)
    min_distance_ft: float = 1.5  # clamp accepted values at this floor
    outlier_ratio: float = 2.2  # vs current output; beyond = pending
    step_agree_ratio: float = 1.4  # pending samples agreeing pairwise
    # Further agreeing samples needed to confirm a step, i.e. a step
    # confirms on 1 + step_confirm_samples = 3 pending samples total.
    step_confirm_samples: int = 2
    step_move_fraction: float = 0.80  # log gap moved on confirmed step
    max_log_rate_dex_per_s: float = 0.06
    max_rate_ft_per_s: float = 6.0  # legacy field; log cap binds now
    stale_after_s: float = 180.0  # absent after this without accepted
    stale_decay_after_s: float = 60.0  # confidence decays after this
    warmup_samples: int = 5
    warmup_span_s: float = 90.0
    rewarmup_samples: int = 3  # abbreviated seed after 60-180 s absent
    rewarmup_after_s: float = 180.0  # full warm-up after this absent
    censored_far_absent_count: int = 3  # consecutive censored -> absent
    quantile: float = 0.35


@dataclass
class DistanceDebouncer:
    config: DebounceConfig = field(default_factory=DebounceConfig)
    _samples: list[tuple[float, float]] = field(default_factory=list)
    _output_log: float | None = None
    _output_ts: float | None = None
    _last_accepted_ts: float | None = None
    _pending: list[tuple[float, float]] = field(default_factory=list)
    _warmup: list[tuple[float, float]] = field(default_factory=list)
    _warmup_needed: int = 0  # 0 = seeded; >0 = collecting seed
    _consecutive_censored: int = 0
    _far_absent: bool = False
    accepted: int = 0
    rejected: int = 0
    censored_far: int = 0
    last_raw_ft: float | None = None
    last_raw_ts: float | None = None
    last_decision: str | None = None

    def __post_init__(self) -> None:
        self._warmup_needed = self.config.warmup_samples

    @property
    def seeded(self) -> bool:
        return self._warmup_needed == 0 and self._output_log is not None

    def _clamp(self, value: float) -> float:
        return min(
            max(value, self.config.min_distance_ft),
            self.config.max_distance_ft,
        )

    def _prune(self, now: float) -> None:
        cutoff = now - self.config.window_s
        self._samples = [s for s in self._samples if s[0] >= cutoff]
        if len(self._samples) > self.config.max_samples:
            self._samples = self._samples[-self.config.max_samples :]

    def _window_statistic_log(self) -> float:
        logs = sorted(math.log10(v) for _, v in self._samples)
        return _quantile(logs, self.config.quantile)

    def _apply(self, ts: float, value: float, *, step: bool = False) -> None:
        """Accept a (clamped) sample into window + EMA output."""
        self._samples.append((ts, value))
        self._prune(ts)
        self.accepted += 1
        self._last_accepted_ts = ts
        self._consecutive_censored = 0
        self._far_absent = False
        statistic = self._window_statistic_log()
        if self._output_log is None or self._output_ts is None:
            self._output_log = statistic
        elif step:
            gap = statistic - self._output_log
            self._output_log += self.config.step_move_fraction * gap
        else:
            alpha = min(max(self.config.ema_alpha, 0.0), 1.0)
            target = alpha * statistic + (1.0 - alpha) * self._output_log
            dt = max(ts - self._output_ts, 0.0)
            max_move = self.config.max_log_rate_dex_per_s * dt
            # A zero-dt burst must not freeze output entirely; allow
            # one second's worth of movement at minimum.
            max_move = max(max_move, self.config.max_log_rate_dex_per_s)
            move = target - self._output_log
            self._output_log += max(-max_move, min(max_move, move))
        self._output_ts = ts

    def _begin_rewarmup(self, gap_s: float) -> None:
        self._samples = []
        self._pending = []
        self._warmup = []
        self._output_log = None
        self._output_ts = None
        self._far_absent = False
        self._consecutive_censored = 0
        self._warmup_needed = (
            self.config.warmup_samples
            if gap_s > self.config.rewarmup_after_s
            else self.config.rewarmup_samples
        )

    def _feed_warmup(self, ts: float, value: float) -> float | None:
        self._warmup = [
            s for s in self._warmup if ts - s[0] <= self.config.warmup_span_s
        ]
        self._warmup.append((ts, value))
        self.accepted += 1
        self._last_accepted_ts = ts
        self._consecutive_censored = 0
        self._far_absent = False
        logs = sorted(math.log10(v) for _, v in self._warmup)
        self._output_log = _quantile(logs, self.config.quantile)
        self._output_ts = ts
        self.last_decision = "warmup"
        if len(self._warmup) >= self._warmup_needed:
            self._samples = list(self._warmup[-self.config.max_samples :])
            self._warmup = []
            self._warmup_needed = 0
            self.last_decision = "seeded"
        return self.value(ts)

    def add(self, ts: float, value: float) -> float | None:
        """Feed one raw Bermuda distance sample; return debounced value."""
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            self.rejected += 1
            self.last_decision = "rejected_sanity"
            return self.value(ts)
        value = float(value)
        self.last_raw_ft = value if math.isfinite(value) else None
        self.last_raw_ts = ts
        if not math.isfinite(value) or value <= 0:
            self.rejected += 1
            self.last_decision = "rejected_sanity"
            return self.value(ts)
        if value > self.config.max_distance_ft:
            # Censored-far: evidence the device is far from this
            # proxy, not a distance. Never feeds the estimator.
            self.censored_far += 1
            self.rejected += 1
            self._consecutive_censored += 1
            if self._pending:
                # Fade worsening past the censor clears the pending
                # step as noise (15 -> 67 -> 131 ft trace).
                self.rejected += len(self._pending)
                self._pending = []
            if (
                self._consecutive_censored
                >= self.config.censored_far_absent_count
            ):
                self._far_absent = True
            self.last_decision = "censored_far"
            return self.value(ts)

        value = self._clamp(value)

        # Absence handling: a sample after a stale gap re-seeds
        # instead of being judged against a dead anchor.
        if self._last_accepted_ts is not None:
            gap = ts - self._last_accepted_ts
            if gap > self.config.stale_after_s and self._warmup_needed == 0:
                self._begin_rewarmup(gap)
            elif gap > self.config.rewarmup_after_s and self._warmup:
                self._begin_rewarmup(gap)

        if self._warmup_needed > 0:
            return self._feed_warmup(ts, value)

        output = self.value(ts)
        if output is not None:
            ratio = max(value, output) / min(value, output)
            if ratio > self.config.outlier_ratio:
                if self._pending:
                    level = 10 ** _quantile(
                        sorted(math.log10(v) for _, v in self._pending), 0.5
                    )
                    agree = (
                        max(value, level) / min(value, level)
                        <= self.config.step_agree_ratio
                    )
                    if not agree:
                        self.rejected += len(self._pending) + 1
                        self._pending = []
                        self.last_decision = "cleared_as_noise"
                        return self.value(ts)
                self._pending.append((ts, value))
                self.last_decision = "pending"
                if len(self._pending) >= self.config.step_confirm_samples + 1:
                    pending, self._pending = self._pending, []
                    logs = sorted(math.log10(v) for _, v in pending)
                    median = _quantile(logs, 0.5)
                    pairwise = all(
                        abs(log - median)
                        <= math.log10(self.config.step_agree_ratio)
                        for log in logs
                    )
                    if pairwise:
                        self._samples = []
                        for p_ts, p_value in pending[:-1]:
                            self._samples.append((p_ts, p_value))
                            self.accepted += 1
                        self._apply(pending[-1][0], pending[-1][1], step=True)
                        self.last_decision = "step_confirmed"
                    else:
                        self.rejected += len(pending)
                        self.last_decision = "cleared_as_noise"
                return self.value(ts)
        # Normal sample: any pending excursion was noise.
        if self._pending:
            self.rejected += len(self._pending)
            self._pending = []
        self._apply(ts, value)
        self.last_decision = "accepted"
        return self.value(ts)

    def value(self, now: float) -> float | None:
        """Debounced distance, or None if stale/absent/far-censored."""
        if self._output_log is None or self._last_accepted_ts is None:
            return None
        if self._far_absent:
            return None
        if now - self._last_accepted_ts > self.config.stale_after_s:
            return None
        return round(10**self._output_log, 6)

    def confidence(self, now: float) -> float:
        """0..1 estimator confidence: warm-up, window fill, staleness."""
        if self.value(now) is None or self._last_accepted_ts is None:
            return 0.0
        if self._warmup_needed > 0:
            base = 0.3 + 0.1 * len(self._warmup)
        else:
            fill = min(len(self._samples), self.config.max_samples)
            base = 0.55 + 0.45 * (fill / max(self.config.max_samples, 1))
        age = now - self._last_accepted_ts
        if age > self.config.stale_decay_after_s:
            span = max(
                self.config.stale_after_s - self.config.stale_decay_after_s,
                1.0,
            )
            base *= max(
                0.0, 1.0 - (age - self.config.stale_decay_after_s) / span
            )
        if self._pending:
            base *= 0.8
        return round(min(max(base, 0.0), 1.0), 3)

    def diagnostics(self, now: float) -> dict:
        """Proxy-health/debounce diagnostics for panel + observation log."""
        current = self.value(now)
        return {
            "debounced_ft": round(current, 2) if current else None,
            "raw_ft": self.last_raw_ft,
            "confidence": self.confidence(now),
            "seeded": self.seeded,
            "warmup_samples": len(self._warmup),
            "window_samples": len(self._samples),
            "pending_samples": len(self._pending),
            "accepted": self.accepted,
            "rejected": self.rejected,
            "censored_far": self.censored_far,
            "far_absent": self._far_absent,
            "last_decision": self.last_decision,
            "last_accepted_age_s": (
                round(now - self._last_accepted_ts, 1)
                if self._last_accepted_ts is not None
                else None
            ),
        }

    @property
    def last_accepted_ts(self) -> float | None:
        return self._last_accepted_ts


RETAINED_MAX_AGE_S = 1800.0  # offline-proxy reading retention cap
RETAINED_REFUTE_PROXIES = 3  # other fresh proxies needed to refute
RETAINED_REFUTE_CLOSE_FT = 12.0  # same-room-scale evidence elsewhere


def apply_offline_retention(
    fresh: dict[str, float],
    retained: dict[str, tuple[float, float]],
    online: set[str],
    now: float,
    *,
    max_age_s: float = RETAINED_MAX_AGE_S,
    refute_proxies: int = RETAINED_REFUTE_PROXIES,
    refute_close_ft: float = RETAINED_REFUTE_CLOSE_FT,
) -> tuple[dict[str, float], dict[str, tuple[float, float]], set[str]]:
    """Keep a recent reading from a proxy that has gone offline.

    Pete, Dec 17 2026: "If there is a proxy offline but we had a
    recent reading, we should still use that reading until the
    proxy comes back online or there are enough (3+) other proxies
    reporting to refute the reading."

    ``retained`` maps proxy -> (last fresh ts, debounced feet) and
    is refreshed from ``fresh`` every tick, so a reading only enters
    retention if the proxy drops offline while the reading is still
    inside the debouncer's stale window. A retained reading is
    dropped when its proxy is online again (fresh data or its
    silence supersedes), when ``refute_proxies`` or more other
    proxies report fresh and at least one of them is within
    ``refute_close_ft`` (same-room-scale evidence the device is
    somewhere else; far readings from other rooms are expected
    alongside a close retained reading and do not refute it), or
    when it exceeds ``max_age_s``.

    Returns (merged distances, updated retained store, proxies
    whose retained reading was used).
    """
    store = dict(retained)
    for proxy, feet in fresh.items():
        store[proxy] = (now, feet)
    if not fresh and not online:
        # Every proxy offline: no live infrastructure to anchor
        # retained evidence. Do not pin belief on stale readings;
        # the caller diffuses instead (never-freeze invariant).
        # Keep unexpired readings so retention can resume if a
        # different proxy comes back first.
        return {}, {
            proxy: entry
            for proxy, entry in store.items()
            if now - entry[0] <= max_age_s
        }, set()
    merged = dict(fresh)
    used: set[str] = set()
    others = sorted(fresh.values())
    refuted = (
        len(others) >= refute_proxies
        and others
        and others[0] <= refute_close_ft
    )
    for proxy, (ts, feet) in list(store.items()):
        if proxy in fresh:
            continue
        if proxy in online or refuted or now - ts > max_age_s:
            del store[proxy]
            continue
        merged[proxy] = feet
        used.add(proxy)
    return merged, store, used


class DebounceBank:
    """Debouncers for one device across proxies, keyed by proxy id."""

    def __init__(self, config: DebounceConfig | None = None) -> None:
        self.config = config or DebounceConfig()
        self._by_proxy: dict[str, DistanceDebouncer] = {}

    def add(self, proxy: str, ts: float, value: float) -> float | None:
        debouncer = self._by_proxy.get(proxy)
        if debouncer is None:
            debouncer = self._by_proxy[proxy] = DistanceDebouncer(self.config)
        return debouncer.add(ts, value)

    def get(self, proxy: str) -> DistanceDebouncer | None:
        return self._by_proxy.get(proxy)

    def known_proxies(self) -> set[str]:
        return set(self._by_proxy)

    def snapshot(self, now: float) -> dict[str, float]:
        """Current debounced distances; stale proxies omitted."""
        out: dict[str, float] = {}
        for proxy, debouncer in self._by_proxy.items():
            value = debouncer.value(now)
            if value is not None:
                out[proxy] = value
        return out

    def active_proxies(self, now: float) -> set[str]:
        """Proxies with a fresh debounced distance for this device.

        This is the *heard* set only. Proxy-online (heartbeat) is
        tracked by the caller across devices; absent evidence must
        be gated on that, never on this set.
        """
        return set(self.snapshot(now))

    def ages(self, now: float) -> dict[str, float]:
        """Seconds since each proxy's last accepted sample.

        A debounced value stays in the snapshot for up to
        ``stale_after_s`` (180 s), so without ages a close reading
        from the room just left votes at full strength for minutes.
        Callers age-decay evidence with this (recency weighting,
        Dec 19 2026) instead of treating snapshot membership as
        fresh.
        """
        out: dict[str, float] = {}
        for proxy, debouncer in self._by_proxy.items():
            if debouncer.value(now) is None:
                continue
            stamp = debouncer.last_accepted_ts
            if stamp is not None:
                out[proxy] = max(0.0, now - stamp)
        return out

    def last_seen_ts(self) -> float | None:
        stamps = [
            d.last_accepted_ts
            for d in self._by_proxy.values()
            if d.last_accepted_ts is not None
        ]
        return max(stamps) if stamps else None

    def stats(self) -> dict[str, dict[str, int]]:
        return {
            proxy: {
                "accepted": d.accepted,
                "rejected": d.rejected,
                "censored_far": d.censored_far,
            }
            for proxy, d in self._by_proxy.items()
        }

    def diagnostics(self, now: float) -> dict[str, dict]:
        return {
            proxy: d.diagnostics(now) for proxy, d in self._by_proxy.items()
        }
