"""Per-proxy Bermuda distance debouncing. Pure Python, no HA imports.

Bermuda per-proxy distances are a path-loss transform of RSSI and can
swing wildly (observed Dec 15, 2026: distance to the tablet proxy
15 -> 67 -> 131 ft in 20 seconds indoors). Pete's direction for phase 2
is to complement Bermuda using those per-proxy distances, debounced
hard enough to tame that noise. This module is that layer, one
debouncer per (device, proxy):

1. Sanity gate: non-finite, <= 0, or > ``max_distance_ft`` samples are
   rejected outright. A house diagonal bounds any real indoor reading.
2. Outlier / step gate: a sample whose ratio to the current debounced
   value exceeds ``outlier_ratio`` is held as a *pending step*, not
   applied. If the next ``step_confirm_samples`` samples agree with the
   pending level (within ``step_agree_ratio``), it is a real move and
   the debouncer re-seeds at the new level. If they do not agree (the
   15 -> 67 -> 131 ft trace: 131 does not agree with 67), the pending
   samples are discarded as noise and output never moved.
3. Rolling median over the accepted samples in the time window, which
   kills single-sample spikes that pass the ratio gate.
4. EMA smoothing of the median, plus a jump limit: output cannot move
   faster than ``max_rate_ft_per_s`` (walking speed, radial), so even a
   confirmed step ramps instead of teleporting.
5. Stale handling: if no accepted sample arrives within
   ``stale_after_s``, the proxy is reported absent (``value()`` returns
   None) rather than frozen at its last distance. A silent proxy is
   excluded from classifier scoring by the caller; it is not treated
   as "far away".
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field


@dataclass
class DebounceConfig:
    window_s: float = 60.0  # rolling median window
    max_samples: int = 12
    ema_alpha: float = 0.35
    max_distance_ft: float = 150.0  # sanity cap, house diagonal
    min_distance_ft: float = 0.5
    outlier_ratio: float = 2.2  # vs current output; beyond = pending step
    step_agree_ratio: float = 1.4  # samples agreeing with pending level
    step_confirm_samples: int = 2  # agreeing samples to accept a step
    max_rate_ft_per_s: float = 6.0  # radial walking-speed jump limit
    stale_after_s: float = 60.0


@dataclass
class DistanceDebouncer:
    config: DebounceConfig = field(default_factory=DebounceConfig)
    _samples: list[tuple[float, float]] = field(default_factory=list)
    _output: float | None = None
    _output_ts: float | None = None
    _last_accepted_ts: float | None = None
    _pending: list[tuple[float, float]] = field(default_factory=list)
    accepted: int = 0
    rejected: int = 0

    def _sane(self, value: float) -> bool:
        return (
            math.isfinite(value)
            and self.config.min_distance_ft <= value <= self.config.max_distance_ft
        )

    def _prune(self, now: float) -> None:
        cutoff = now - self.config.window_s
        self._samples = [s for s in self._samples if s[0] >= cutoff]
        if len(self._samples) > self.config.max_samples:
            self._samples = self._samples[-self.config.max_samples :]

    def _apply(self, ts: float, value: float) -> None:
        self._samples.append((ts, value))
        self._prune(ts)
        self.accepted += 1
        self._last_accepted_ts = ts
        median = statistics.median(v for _, v in self._samples)
        if self._output is None or self._output_ts is None:
            self._output = median
        else:
            target = self.config.ema_alpha * median + (
                1 - self.config.ema_alpha
            ) * self._output
            dt = max(ts - self._output_ts, 0.0)
            max_move = self.config.max_rate_ft_per_s * dt + 1.0
            self._output += max(-max_move, min(max_move, target - self._output))
        self._output_ts = ts

    def add(self, ts: float, value: float) -> float | None:
        """Feed one raw Bermuda distance sample; return debounced value."""
        if not self._sane(value):
            self.rejected += 1
            return self.value(ts)
        if self._output is not None and self._last_accepted_ts is not None:
            fresh = ts - self._last_accepted_ts <= self.config.stale_after_s
            ratio = max(value, self._output) / min(value, self._output)
            if fresh and ratio > self.config.outlier_ratio:
                # Possible step or spike. Hold it; only a run of
                # agreeing samples promotes it to a real move.
                if self._pending:
                    level = statistics.median(v for _, v in self._pending)
                    agree = (
                        max(value, level) / min(value, level)
                        <= self.config.step_agree_ratio
                    )
                    if not agree:
                        # Disagrees with the pending level too: the
                        # whole excursion is noise (15 -> 67 -> 131).
                        self.rejected += len(self._pending) + 1
                        self._pending = []
                        return self.value(ts)
                self._pending.append((ts, value))
                if len(self._pending) >= self.config.step_confirm_samples + 1:
                    pending, self._pending = self._pending, []
                    # Real move: re-seed the median window at the new
                    # level; EMA + jump limit still ramp the output.
                    self._samples = []
                    for p_ts, p_value in pending:
                        self._apply(p_ts, p_value)
                return self.value(ts)
        # Normal sample: any pending excursion was noise.
        if self._pending:
            self.rejected += len(self._pending)
            self._pending = []
        self._apply(ts, value)
        return self.value(ts)

    def value(self, now: float) -> float | None:
        """Debounced distance, or None if stale/absent."""
        if self._output is None or self._last_accepted_ts is None:
            return None
        if now - self._last_accepted_ts > self.config.stale_after_s:
            return None
        return self._output

    @property
    def last_accepted_ts(self) -> float | None:
        return self._last_accepted_ts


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

    def snapshot(self, now: float) -> dict[str, float]:
        """Current debounced distances; stale proxies omitted."""
        out: dict[str, float] = {}
        for proxy, debouncer in self._by_proxy.items():
            value = debouncer.value(now)
            if value is not None:
                out[proxy] = value
        return out

    def active_proxies(self, now: float) -> set[str]:
        return set(self.snapshot(now))

    def stats(self) -> dict[str, dict[str, int]]:
        return {
            proxy: {"accepted": d.accepted, "rejected": d.rejected}
            for proxy, d in self._by_proxy.items()
        }
