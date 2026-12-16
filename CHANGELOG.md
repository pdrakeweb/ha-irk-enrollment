# Changelog

## 0.5.1 — 2026-12-15

- Calibration session summaries sent to the panel carry a proxy count,
  not proxy addresses.

## 0.5.0 — 2026-12-15

Room classifier shadow mode, complementing Bermuda:

- Ingests Bermuda per-proxy `distance_to_*` entities for IRK-tracked
  devices only (enables them if disabled; untracked devices untouched).
- Per-proxy distance debouncing: sanity cap, outlier/step confirmation,
  rolling median, EMA, walking-speed jump limit, stale-proxy absence.
  The observed 15 -> 67 -> 131 ft noise trace stays in a sane band.
- Bayesian room classifier over debounced log-distance with weighted
  kNN fallback, smoothing, hysteresis, and confidence. Displayed on
  Device Locations beside Bermuda area; Bermuda stays authoritative
  and no automations consume classifier output.
- Calibration capture in the panel: room + spot label, 60 s dwell,
  windows stored versioned in HA `.storage`, export/import JSON,
  session delete, refit from raw windows.
