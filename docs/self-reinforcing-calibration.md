# Self-reinforcing calibration (shadow pseudo-labels)

Manual calibration is ground truth. Self-calibration only adds
pseudo-labeled signal samples under independent agreement, and only
after holdout validation plus explicit promotion.

## Recording gates (all required)

| Gate | Default |
|---|---|
| Classifier status | known, confirmed room = classifier room |
| Classifier confidence | >= 90% |
| Margin over runner-up | >= 0.50 |
| Bermuda area | agrees with classifier room |
| Nearest proxy | located in (or intersecting) that room |
| Stable dwell | >= 120 s, no transition in that window |
| Proxies heard | >= 2 |
| Data age | <= 15 s |
| Manual seed in room | >= 8 signal samples |
| Sample interval | at most 1 per 60 s per device |
| Cap | 200 pseudo samples per device+room, oldest dropped |

Pseudo samples live in a separate store
(`irk_enrollment.self_calibration`) with provenance
(`source: pseudo`, confidence, margin, dwell). They are never mixed
into manual sessions and never create a room.

## Batch analysis (periodic, deterministic)

Every 24 h once 20 new pseudo samples exist (or Run batch now):
manual-only vs manual+pseudo classifiers are scored on held-out
manual signal samples (every 5th per room; pseudo data never grades
itself): accuracy, log-loss, confusion, per-room median drift
(dex), outlier share (>0.5 dex from manual median on a majority of
shared proxies). Promotion is recommended only when holdout >= 10,
accuracy and log-loss are not worse, and outliers < 20%.

## Promotion and weight caps

Promotion is a panel action by the owner; a blocked batch cannot be
promoted. Promoted pseudo samples join as one extra spot per room
with mixture share = effective weight / (manual + effective).
Effective weight decays with a 30-day half-life and is capped per
room at min(60, 50% of manual samples). Refit recomputes decay/caps
every time, so stale pseudo data fades out on its own. Clearing
pseudo samples removes the spot entirely.

Triangulation remains shadow/experimental throughout; no physical
automations are driven by this.
