# Room classification, sparse-proxy narrowing, and transitions — research

Date: 2026-12-15. Status: research only. No Home Assistant changes, no code
changes. This complements `room-triangulation-design.md` (phase 1) and reads
the phase-2 code as it stood on 2026-12-15.

How to read this document:

- **FACT** — measured in this house, read in the current code/design doc, or
  reported in a cited source (with its date and URL). Literature numbers are
  facts *about those studies*, not predictions for this house.
- **INFERENCE** — my reasoning, worked examples with invented-but-labelled
  numbers, and recommendations. Every threshold I propose is INFERENCE until
  it is fitted on Pete's calibration/walk-test data.

## Executive summary

**INFERENCE — recommended stack, in one paragraph.** Keep the Bayesian
Gaussian fingerprint, but make it a *mixture over calibration spots* per room
(couch is a spot, not a room average), with a smoothed detection-rate
(hurdle) term for absent proxies, a heavy-tailed outlier component, and a
common-mode offset so pocket-vs-hand does not move every distance at once.
Put that observation model inside a **graph-constrained hidden Markov model
(HMM)** over rooms plus an explicit `outside_or_unseen` state: hand-set
adjacency from Pete, hand-set dwell priors by room type, a small non-zero
"teleport" probability so a wrong/incomplete graph cannot trap the belief,
and likelihood tempering so autocorrelated 5-second ticks do not count the
same debounced sample twelve times. Report three things, not one: the full
posterior, a 90% credible set ("unknown between Kitchen / Living Room" when
that set has more than one room), and a separate *confirmed room* produced by
an event layer with entry threshold + minimum dwell, which is the only thing
automations should consume. Weighted kNN stays as an independent cross-check
and disagreement alarm, not as the primary. Particle filters, trilateration,
and Gaussian-process radio maps are rejected for this house and this input —
reasons and evidence in §1.

Three findings from reading the current code matter more than any algorithm
choice (§0.2): absent-proxy evidence currently never fires, the zero-proxy
case currently freezes instead of diffusing to unknown, and calibration
signal samples in which *no* proxy heard the device are dropped before fitting.
Fixing those three is what makes Pete's "narrowing when multiple distances
are not available" possible at all; the HMM is what makes it honest.

---

## 0. Ground truth for this house and this code

### 0.1 House and input facts

- **FACT (design doc, read live 2026-12-15 ~22:00 EST):** 5 active Bermuda
  proxies — tablet between living room and kitchen, two GL-S10s in/near the
  kitchen, one GL-S10 in the attic, and a basement Realtek USB adapter with a
  big external antenna. Multi-floor house. Bermuda distance for Pete's phone
  was observed jumping 15 ft → 67 ft → 131 ft in 20 s indoors; nearest RSSI
  −93 dBm / 130.6 ft at one read. Bermuda updates roughly every 10 s.
- **FACT (task brief):** the extension complements Bermuda; its input is
  per-proxy *debounced distances*, not raw RSSI. Phase-1 prototype is
  Bayesian Gaussian per room/proxy + weighted kNN fallback +
  smoothing/hysteresis; the couch fixture gives Living Room 0.998.
- **FACT (task brief):** the room adjacency graph will be supplied by Pete
  and is currently unknown/placeholder. Nothing in this document assumes a
  specific floor plan. Room names below (Living Room, Kitchen, …) are the
  ones already in the design doc; adjacency examples use `room_a`/`room_b`
  placeholders.
- **FACT (code, `distance_debounce.py`):** debouncer defaults — 60 s rolling
  median signal sample, max 12 samples, EMA alpha 0.35 per accepted sample, outlier
  ratio gate 2.2×, step confirmation needs 2 agreeing samples, output rate
  limit 6 ft/s, stale/absent after 60 s without an accepted sample.
- **FACT (code, `const.py` / `room_tracking.py`):** classification tick every
  5 s; calibration signal samples sampled every 5 s.
- **FACT (code, `room_classifier.py`):** feature is `log10(distance_ft)`
  clipped to [1, 150] ft; per room/proxy Gaussian (mean, sigma floored at
  0.08, capped at 0.60 log10-ft) plus detection rate; miss probability
  clamped to [0.02, 0.98]; posterior temperature 0.5 applied to the whole
  log-score; exponential posterior smoothing alpha 0.35; hysteresis margin
  0.15 for 3 consecutive signal samples; kNN fallback when any room has < 8 signal samples,
  missing-proxy penalty 0.5 log10-ft, k = 5.

### 0.2 Code audit findings that block sparse narrowing (FACT, read 2026-12-15)

These are stated as design inputs for phase 2/3, not as criticism of phase 2
in flight; the code may already have moved by the time this is read.

1. **Absent-proxy evidence never fires.** `room_tracking.py` calls
   `classifier.update(obs, active_proxies=set(distances))` — i.e. the
   "active" set is exactly the set of proxies that heard the device. In
   `bayes_posteriors`, any proxy not in `active_proxies` is skipped, so the
   `log(1 − detection_rate)` miss term is unreachable in the live path. The
   classifier currently sees only positive evidence. With 1–2 proxies
   hearing the device, the other 3–4 proxies' silence — often the strongest
   narrowing signal (§2) — is discarded.
2. **Zero-proxy case freezes.** The tick only classifies `if classifier is
   not None and distances:` — with no debounced distances, no update happens,
   so the reported room/confidence simply persists at its last value
   indefinitely. There is no diffusion toward unknown and no `outside`
   state. This is the exact opposite of honest degradation (§2.6).
3. **All-absent calibration signal samples are dropped.** `fit_classifier` skips
   signal samples with empty `obs`, and the proxy universe is built only from
   proxies heard in some signal sample. Consequences: detection rates are biased
   upward (denominator excludes the most informative signal samples), and a proxy
   never heard during calibration vanishes from the model instead of
   contributing "heard now ⇒ not in any calibrated room" evidence.
4. **Spot identity is stored but not fitted.** Calibration sessions record
   `room` + `spot`, but `fit_classifier` pools all signal samples by room. A room
   with a couch spot and a far-corner spot becomes one wide Gaussian whose
   mean sits where Pete never sits. §4.2 recommends fitting a mixture over
   spots instead — this is also the most likely reason weighted kNN beats
   naive Bayes in the literature (§1.2).
5. **Temperature scales the prior too.** `bayes_posteriors` multiplies the
   full log-score (log-prior + log-likelihood) by 0.5. Tempering should
   apply to the likelihood only; scaling the prior silently flattens room
   priors toward uniform and will fight the HMM transition prior later.
6. **"Absent" conflates four different things.** A proxy missing from the
   debounced snapshot can mean: proxy offline/backgrounded, device out of
   range (the informative case), samples rejected by the outlier gate, or
   the Bermuda entity unavailable. The observation model in §2 needs a
   three-valued per-proxy input — `heard(value)`, `absent_but_online`,
   `unknown_offline` — which requires a proxy-health signal independent of
   this device (e.g. scanner last-seen across *any* device). The phase-1
   design doc already proposed tracking last-advertisement time per scanner;
   with the entity-based ingestion chosen in phase 2, an equivalent health
   signal has to be found or the absent term must be weakened (§5).

---

## 1. Classification stack comparison

### 1.1 What the literature actually measured (FACT, with transfer caveats)

Coordinate-error studies and room-classification studies measure different
things. A 2 m coordinate error is a wrong room near a wall and a correct room
in a large space; do not convert one into the other.

| Study | Setup | Result (as reported) |
|---|---|---|
| Faragher & Harle, IEEE JSAC, Nov 2015 [1] | 19 BLE beacons, ~600 m² testbed, fingerprinting, one-shot fixes | < 2.6 m error 95% of the time at 1 beacon/30 m²; < 4.8 m at 1/100 m²; WiFi in same space < 8.5 m. Mean accuracy improved up to ~8–10 beacons heard per fix. |
| Sadowski et al., arXiv, May 2020 [2] | KNN vs naive Bayes vs trilateration; Zigbee/BLE/WiFi; 3 rooms/environments, 16–49 fingerprints | Overall reported error: KNN 1.602 m, naive Bayes 2.567 m, trilateration 3.259 m (paper labels the metric MSE but reports it in metres — treat as their error figure, not a clean RMSE). KNN best in every scenario; trilateration worst and most variable. |
| García-Paterna et al., Sensors, Jun 2021 [3] | Room-as-class kNN fingerprinting, BLE beacons, house + university scenarios, several days | 70–90% room accuracy "with just a few beacons". |
| Tegou et al., Sensors, 22 Jan 2019 [4] | BLE beacon room-level system for home monitoring, realistic settings | > 93% room estimation accuracy (95.31% in the earlier 2018 version). |
| Nguyen & Le, IEEE Access, 21 Oct 2021 [5] | Gaussian-process regression + improved weighted kNN, noisy BLE dataset, 10 m × 25 m room | RMSE 1.78 m, better than plain/weighted kNN on that dataset. |
| Floor-plan-assisted BLE + pedestrian dead reckoning (PDR), arXiv, Apr 2025 [6] | BLE + phone inertial PDR + particle filter + floor-plan correction, ceiling beacons | 1.19 m mean error, > 28% better than their floor-plan-fused baselines. Requires PDR step/heading stream and a floor plan. |
| MobileRF, UbiComp 2014 [7] | Device-free RF tomography-ish tracking, neural-net + HMM region classifier | > 90% region-level accuracy over extended testing. Different sensing modality; cited only as evidence that an HMM over regions with a learned transition matrix is a sound structure. |
| Movement-constrained BLE semantic positioning, Sensors, 17 Jan 2020 [8] | HMM/kNN/DNN + floor-plan movement constraints on real BLE datasets | Constraints eliminate impossible/jumpy trajectories (room-to-room through a wall) and improve semantic trajectory quality; HMM transitions are the natural place to encode the constraint. |

**INFERENCE from [1]–[4]:** room-level accuracy in the 70–95% range is what
BLE fingerprinting delivers in houses, with the top of the range coming from
beacon-per-room density this house does not have (5 proxies, two of them
effectively in the kitchen, one on a boundary, one in the attic, one in the
basement hearing through floors). A realistic planning target here is:
high accuracy in rooms near proxies (living room/kitchen), honest
"between X/Y" in far rooms, and near-perfect *event* behaviour (no flapping,
no impossible jumps) even when the label is uncertain. Automations should be
designed against the credible set, not the argmax.

**FACT (physics, [9][10]):** indoor RSSI at a fixed spot commonly shows
5–10 dB standard deviation; a human body in the path adds roughly 5–17 dB
loss (median values across studies); with path-loss exponent n = 2.5, a 6 dB
error multiplies/divides estimated distance by ≈ 1.74. In log10-distance
terms, 6 dB at n = 2.5 is 0.24 log10 units — three times the current
`MIN_SIGMA` floor of 0.08. **INFERENCE:** per-room/proxy sigmas fitted from a
single 60 s dwell in one carry position will be too narrow for real life
(pocket vs hand, orientation, other people, doors). Sigma needs a floor
nearer 0.12–0.18 log10-ft and/or shrinkage to a pooled value, fitted by
hold-out likelihood (§4.5), not by within-dwell variance alone.

### 1.2 Method-by-method

Notation: R rooms (+1 outside state), P = 5 proxies, N calibration signal samples,
M particles, G grid cells. Compute is per classification tick, pure Python,
no numpy assumption (HA core environment; INFERENCE: keep it dependency-free
like the current modules).

#### (a) Bayesian Gaussian fingerprint (naive Bayes over log-distance) — keep as observation model

- **How it works here:** per room/proxy Gaussian over log10-distance +
  detection rate; missing proxy contributes `log(1 − q)` (§2).
- **Evidence:** second to KNN in [2] (2.567 m vs 1.602 m reported error);
  the gap is consistent with naive Bayes pooling each room into one
  axis-aligned Gaussian while KNN keeps every fingerprint (multimodality).
  **INFERENCE:** a per-spot mixture (§4.2) closes much of that gap while
  keeping the probabilistic absent-term that KNN lacks.
- **Data needs:** lowest of the fingerprint methods. ~3 spots/room × 60–90 s
  is enough to fit means/detection rates if sigma is pooled/shrunk; it
  degrades gracefully with 0–2 proxies heard because absence is a term, not
  a missing feature.
- **Compute:** O(R·P) ≈ 60 multiply-adds/tick for R = 12. Negligible.
- **Weaknesses:** conditional-independence assumption double-counts
  correlated proxies (two kitchen GL-S10s hearing the same wall) → posteriors
  saturate near 0/1. **FACT:** naive Bayes is known to push probabilities to
  extremes when features are correlated; a single temperature fitted on
  held-out data is the standard repair [11]. The couch 0.998 is a fixture
  pass, not evidence the confidence is calibrated.
- **Verdict:** primary observation model, with spot mixture + tempering +
  outlier component + common-mode offset (§4.2).

#### (b) Weighted kNN over fingerprints — keep as cross-check, not primary

- **Evidence:** best coordinate accuracy in [2]; 70–90% room accuracy in [3];
  > 93% in [4] (that system is fingerprint-matching, kNN-family).
- **Data needs:** needs the fingerprint database to *cover* the spots Pete
  actually occupies; interpolation between spots is vote-averaging, and a
  spot never calibrated (new chair) matches whatever is nearest in signal
  space, confidently or not.
- **Sparse behaviour is the problem:** with 1 proxy heard, the distance
  metric is dominated by the missing-proxy penalty (currently a fixed
  0.5 log10-ft per mismatch). That penalty is an uncalibrated stand-in for
  the detection-rate term, identical for a proxy that hears the device 95%
  of the time in that room and one that hears it 5%. Vote share is not a
  posterior and does not degrade honestly to "unknown between X/Y".
- **Compute:** O(N·P); N ≈ R × 18 ≈ 216 signal samples → ~1k operations/tick.
  Negligible. Storage trivial.
- **Verdict:** run it in parallel forever as (i) cold-start fallback before
  Bayes has data, (ii) a disagreement detector — when kNN and Bayes/HMM
  persistently disagree, the calibration is stale or a proxy moved, which is
  exactly the signal Pete wants surfaced. Do not switch between models
  abruptly at a sample-count threshold in the live path; that creates a
  behaviour discontinuity no test will catch. **INFERENCE:** if an ensemble
  is wanted, log-pool the two posteriors with a small kNN weight (e.g. 0.25)
  fitted on hold-out — but only after the HMM exists, and only if hold-out
  log-loss actually improves.

#### (c) HMM over rooms — adopt; this is the missing layer

- **How it works:** hidden state = room; forward recursion
  `belief_t(r) ∝ L_t(r) · Σ_s belief_{t−1}(s)·A_{s→r}(dt)`. The transition
  matrix A encodes adjacency + dwell (§3). This replaces both the current
  exponential smoothing and (for the belief) the hysteresis.
- **Evidence:** HMMs with Gaussian RSSI emissions and Viterbi/forward
  decoding beat nearest-neighbour in room-level WiFi localisation [12];
  movement constraints expressed as HMM transitions remove impossible
  trajectories on real BLE data [8]; region-HMM structure validated in [7].
- **Data needs:** none beyond the observation model + Pete's adjacency graph
  + dwell priors. Transition *weights* can be learned later from confirmed
  transitions with shrinkage (§3.2); they do not need to be learned to start.
- **Compute:** O(R²) dense ≈ 144/tick, or O(R·degree) sparse. Negligible.
- **Weaknesses:** geometric dwell-time distribution (constant exit hazard —
  the model believes you are most likely to leave immediately after
  arriving). Mitigations: minimum dwell in the event layer (§3.5), or an
  age-augmented/semi-Markov state if data demands it (§3.4). **FACT:**
  hidden semi-Markov models exist precisely to fix the geometric-dwell
  constraint [13].
- **Verdict:** adopt as the state model. This single change delivers
  last-known narrowing, transition priors, impossible-transition
  suppression, and confidence diffusion during silence — four of Pete's
  asks — with ~50 lines of pure Python.

#### (d) Particle filter over a floor plan — reject for this input

- **Evidence:** strong results exist, but they fuse a motion stream:
  floor-plan + PDR + particle filter reached 1.19 m mean [6]. The filter's
  job there is to propagate step/heading hypotheses and kill particles that
  cross walls.
- **Why not here (INFERENCE):** this system has no step/heading/IMU input —
  only debounced distances every ~5–10 s. A particle filter with a
  random-walk motion model and an RSSI likelihood is a Monte Carlo
  approximation to a grid Bayes filter, with sampling noise added. If a
  floor plan ever becomes available, a *deterministic* grid HMM over cells
  (say 0.5 m cells, wall-masked transitions) dominates the particle filter
  on reproducibility and debuggability, at O(G·degree) with G in the low
  thousands — still feasible in Python at 0.1 Hz if transitions are sparse
  and precomputed, but it needs surveyed proxy coordinates and a wall map
  Pete has not supplied, to answer a question (which room?) that the room
  HMM already answers.
- **Verdict:** reject now. Revisit only if (i) a floor plan with proxy
  coordinates exists and (ii) a within-room position is actually wanted.
  Even then, prefer grid-HMM over particles.

#### (e) Trilateration with wall attenuation — reject as classifier; possible feature

- **Evidence:** worst and most variable in [2] (3.259 m, variance 4.04);
  Bermuda's own distances swung 15→131 ft in 20 s in this house (FACT,
  §0.1). **FACT:** Bermuda itself describes RSSI distance as "a horribly
  inaccurate and unreliable method of measuring a distance" and its area
  estimate is essentially nearest-scanner contest, with 2D trilateration
  not yet shipped [14].
- **Structural problems here (INFERENCE):** needs ≥3 heard proxies for a 2D
  fix (≥4 for 3D/multi-floor) — undefined in exactly the sparse case Pete
  cares about; proxy geometry is poor (two kitchen proxies + boundary
  tablet cluster horizontally; attic/basement give vertical spread but
  through-floor paths violate any single path-loss exponent); wall
  attenuation per path is a second calibration problem larger than the
  fingerprint one, and its errors are correlated with the fingerprint's.
- **Verdict:** do not classify by trilateration. At most, log a
  least-squares position as a diagnostic when ≥3 proxies are heard. The
  fingerprint already encodes wall attenuation implicitly, per room, which
  is the only form in which Pete needs it.

#### (f) Graph-constrained inference — adopt (it is the HMM transition matrix)

- **FACT:** topological/graph models of indoor space (rooms = nodes,
  doorways/stairs = edges) are the standard way to forbid wall-crossing
  trajectories and to reason about reachability instead of Euclidean
  distance [8][15].
- **INFERENCE:** in this system "graph-constrained inference" should not be
  a separate module. It is three concrete choices: (1) A_{s→r} ≈ 0 for
  non-adjacent s≠r (with epsilon escape, §3.3); (2) diffusion during
  silence follows graph distance, so "last known Kitchen, silent 3 minutes"
  narrows to Kitchen + neighbours, not to the whole house (§2.5); (3) the
  credible set is reported with graph context ("Kitchen or Living Room —
  adjacent" vs "Kitchen or Bedroom — something is wrong").
- **Compute:** free, inside the HMM.

#### (g) Gaussian-process / radio-map interpolation — reject now, note the condition

- **Evidence:** GP regression can interpolate a radio map from fewer survey
  points while retaining accuracy [16]; GP + weighted kNN reached 1.78 m
  RMSE on a noisy BLE set [5]. **FACT:** GP model choice (kernel, mean
  function) materially affects fit; the default zero-mean squared-exponential
  is inappropriate for RSSI [16].
- **Why not here (INFERENCE):** GP interpolation needs (x, y) labels for
  calibration spots. Pete's calibration is room+spot labels; without
  coordinates there is nothing to interpolate over. Worse, a smooth spatial
  kernel interpolates *across walls*, where RSSI is discontinuous — the
  exact places room classification is decided. A graph-kernel GP over rooms
  would mostly re-derive the spot mixture with more machinery. Training is
  O(N³) per proxy offline (fine at N ≈ 200) and prediction O(N²) or O(G·N)
  (fine), so compute is not the objection; label geometry is.
- **Verdict:** reject until/unless Pete supplies spot coordinates on a floor
  plan, at which point it becomes an offline challenger in the evaluation
  harness (§4.6), not a live-path change.

#### (h) Not asked, briefly: discriminative classifiers (logistic regression / random forest)

**INFERENCE:** multinomial logistic regression on
`[log-distance_p, heard_p]` features would handle proxy correlation better
than naive Bayes and often wins with enough labelled signal samples. It loses here
on the sparse axis: missing values need imputation, absence-as-evidence must
be hand-encoded, and extrapolation to "proxy offline" patterns never seen in
calibration is uncontrolled. Keep as an offline challenger in evaluation;
adopt only if it beats the spot-mixture Bayes on held-out walk data by a
margin that survives the sparse-masking ablation (§4.6).

### 1.3 Summary table

| Method | Room accuracy evidence | Data needed | Sparse (0–2 proxies) | Compute/tick (pure Python) | Verdict |
|---|---|---|---|---|---|
| Bayes Gaussian fingerprint | 2nd to KNN [2]; spot mixture untested here | 3 spots/room, pooled sigma | **Native** (absent term) | O(R·P) ~10² | **Observation model** |
| Weighted kNN | 70–90% room [3], >93% [4], best coords [2] | Coverage of occupied spots | Poor (penalty hack) | O(N·P) ~10³ | Cross-check / cold start |
| HMM over rooms | Beats NN [12]; kills impossible jumps [8] | Adjacency graph + dwell priors | **Native** (diffusion) | O(R²) ~10² | **State model** |
| Particle filter + floor plan | 1.19 m mean with PDR [6] | Floor plan, proxy coords, IMU | Undefined without motion | O(M·P) ~10⁴ + resampling | Reject (grid-HMM if ever) |
| Trilateration + wall atten. | Worst in [2]; Bermuda caveat [14] | Proxy coords, per-path attenuation | Undefined <3 proxies | O(P·iters) | Reject |
| Graph constraints | Standard [8][15] | Pete's adjacency | **Native** | Free in HMM | **Adopt via A** |
| GP radio map | 1.78 m RMSE w/ wkNN [5]; fewer survey pts [16] | (x,y)-labelled spots | Interpolates across walls | Train O(N³), pred O(N²) | Reject until coords exist |

**INFERENCE — compute reality check:** everything recommended here is
< 10⁴ simple operations per 5 s tick per device. That is microseconds-to-
low-milliseconds in CPython. Compute is not a constraint on any decision in
this document; calibration data and honest uncertainty are.


---

## 2. Sparse narrowing: 0, 1, or 2 proxies hearing the device

### 2.1 Missing is not one thing (FACT)

**FACT:** the radio-map literature distinguishes *missing not at random*
(MNAR — receiver too far / signal below detection threshold; the absence
itself encodes location) from *missing at random* (MAR — packet loss,
temporary obstruction, scan asynchrony) [17]. Treating MNAR absences as
random, or imputing them with a constant, distorts the map; Li et al. show
differentiating the two improves both imputation and positioning [17].
**FACT:** negative evidence (using *which* APs are not detected) can also
hurt when devices are heterogeneous — detection sets differ across hardware
even in the same room [18]. **INFERENCE for this house:** calibration is
per-device (Pete's phone), so the heterogeneity warning in [18] is mostly
defused; but it returns the moment a second device reuses Pete's calibration
with only an offset. Detection-rate terms should be trusted per-device and
discounted cross-device.

In this system there are actually four absence causes, and only one is
location evidence:

| Cause | Example here | Correct treatment |
|---|---|---|
| MNAR: out of range / attenuated | Attic proxy silent while Pete is in the basement | `log(1 − q_rp)` term — the narrowing signal |
| MAR: random loss | Advertisement missed, scan collision | Absorbed into q_rp if calibration used the same pipeline/window; plus a miss floor |
| Proxy offline | Tablet backgrounded (FACT: this has happened repeatedly) | Exclude proxy entirely (factor 1) — needs independent proxy-health signal (§0.2.6) |
| Pipeline rejection | Outlier gate discards samples; entity unavailable | Must not count as absence; ideally surfaced as `unknown` for that proxy |

**INFERENCE:** the single most valuable instrumentation addition is the
three-valued per-proxy observation (`heard` / `absent_but_online` /
`unknown_offline`) plus a per-proxy "last heard *any* device" health
timestamp. Without it, every tablet-backgrounding episode becomes false
evidence that Pete left the living-room/kitchen area.

### 2.2 Observation model (concrete formulation)

For room r, calibration spot s in r, proxy p, tick t:

```
x_p        = log10(clip(distance_ft, 1, 150))          # heard value, if heard
q_rsp      = P(proxy p hears device in signal sample | room r, spot s)
mu_rsp     = mean of x_p when heard
sigma_rp   = pooled/shrunk sigma (shared across spots, maybe across rooms)
b          ~ N(0, sigma_b^2)   # common-mode offset: pocket/hand, TX variation
eps        = outlier mixture weight, ~0.02-0.05
```

Likelihood of one tick's observation `o_t` given room r (mixture over spots,
product over proxies, three-valued):

```
L_t(r) = Σ_s w_rs · Π_p  f_p(o_t | r, s)

f_p = 1                                            if p unknown_offline
    = 1 - q_rsp                                    if p absent_but_online
    = q_rsp · [ (1-eps)·N(x_p; mu_rsp + b, sigma_rp^2)
                + eps·U(x_p; log10(1), log10(150)) ]   if p heard
```

with `b` integrated out. **INFERENCE — common-mode offset:** body shadowing
and carry position shift *all* proxies' apparent distances in the same
direction at once (FACT: body loss 5–17 dB [9]). Integrating over a shared
offset b turns the heard-proxy Gaussian into a multivariate Gaussian with
covariance `diag(sigma_p^2) + sigma_b^2·11ᵀ`, computable in O(P) via
Sherman–Morrison, no matrix library needed. Consequences that matter for
sparse cases:

- **1 proxy heard:** effective sigma widens to `sqrt(sigma^2 + sigma_b^2)`
  (e.g. sigma 0.15, sigma_b 0.20 → 0.25 log10-ft). One distance alone
  honestly says less. Correct.
- **2+ proxies heard:** the *difference* `x_p − x_q` is offset-free. The
  ratio of distances to two proxies is the robust sparse feature; absolute
  level is discounted. This is exactly the behaviour wanted when the tablet
  and one kitchen proxy are the only witnesses.
- Calibration in one carry position stops being a trap: pocket days shift b,
  not the room ranking, as long as ≥2 proxies are heard.

**Detection-rate estimation (INFERENCE):** never use the raw fraction.
Beta-smooth it: `q = (h + α) / (n + α + β)` with α = β = 1 (or shrink
toward the proxy's global detection rate). Worked values: 18/18 heard →
q = 0.95 (miss term log 0.05); 0/18 → q = 0.05; 3/3 → q = 0.80, not 1.0.
The current clamp [0.02, 0.98] on miss probability is a cruder version of
the same idea; Beta smoothing additionally encodes *how much data* backs
each q, which matters when rooms have unequal calibration. Cap the
per-proxy absent log-likelihood-ratio contribution (e.g. ±3 nats per
independent signal sample) so one sick proxy cannot veto a room.

**Window-matching requirement (INFERENCE, important):** q_rsp is defined
relative to an absence signal sample — currently "no accepted sample in 60 s"
(debouncer stale time). Calibration signal samples must be scored with the *same*
absence definition as live ticks, or q is meaningless. If the stale signal sample
changes, q must be refit from stored raw signal samples (another reason raw signal samples
are kept). Note the corollary: absence evidence arrives on a ~60 s timescale
no matter how fast the tick is. A proxy that goes silent at t contributes
nothing until t + 60 s, then contributes its full miss term. The HMM
tempering below must respect that.

### 2.3 Posterior update, all sparsity levels (the formulation Pete asked for)

State: belief `B_{t−1}(r)` over R rooms + `outside`. Each tick:

```
# 1. Predict (transition / diffusion), dt = seconds since last tick
B_pred(r) = Σ_s B_{t-1}(s) · A_{s→r}(dt)          # §3.1 builds A from graph

# 2. Update (observation), w_t = likelihood tempering weight (§2.4)
B_t(r) ∝ B_pred(r) · L_t(r)^{w_t} · M_t(r)        # M_t = motion/activity LR, §2.7

# 3. Report: argmax, top-1 prob, margin, entropy, 90% credible set (§2.6)
```

This one recursion covers every sparsity level with no special cases:

- **≥3 proxies heard:** L_t is sharp; B_t ≈ observation posterior, lightly
  regularised by where Pete could have walked from. Normal operation.
- **2 proxies heard:** L_t = two heard terms (ratio-dominated, offset-free)
  × three absent terms. **INFERENCE:** in this house the absent terms will
  usually do more narrowing than the second distance — e.g. "tablet + kitchen
  hear it, attic + basement + other kitchen proxy don't" already excludes
  most of the house before distances are even consulted.
- **1 proxy heard:** L_t = one wide Gaussian (offset-inflated sigma) × four
  absent terms. The heard distance gives an annulus (level set) through
  several rooms; the absences cut it. Output will often be a 2–3 room
  credible set. That is the honest answer; §2.6 is about reporting it as
  such instead of forcing a label.
- **0 proxies heard, proxies online:** L_t(r) = Π_p (1 − q_rp). This is
  real evidence: it favours rooms where *every* proxy rarely hears the
  device, and above all favours `outside_or_unseen` (q ≈ 0 everywhere).
  Without an outside state, the model is forced to pick the "farthest" room
  and will confidently report Pete in a far bedroom when he has left the
  house or the phone is off. **The outside state is not optional.**
- **0 proxies heard, proxies offline/unknown:** L_t(r) = 1 for all r. Only
  diffusion acts: belief spreads along the graph toward the stationary
  distribution, entropy rises, and the report degrades to unknown on a
  timescale set by dwell priors (§2.5). No freezing (§0.2.2).

**Worked example (INFERENCE, invented detection rates, detection terms
only, uniform prior, no distances):** proxies = [tablet, kitchen1, kitchen2,
attic, basement]; q by room: Living Room [.95,.90,.90,.20,.95], Kitchen
[.95,.98,.98,.15,.95], Office [.60,.30,.30,.40,.90], Bedroom
[.20,.10,.10,.90,.70], Basement [.30,.20,.20,.05,.98], Outside [.02×5].

| Heard set | Posterior (top entries) | Entropy | Effective rooms e^H |
|---|---|---|---|
| none | Outside 0.958, Bedroom 0.021, Office 0.013 | 0.22 nats | 1.2 |
| tablet only | Outside 0.410, Office 0.392, Bedroom 0.108, Basement 0.081 | 1.22 nats | 3.4 |
| tablet + kitchen1 | Office 0.556, Living Room 0.252, Basement 0.067, Kitchen 0.058 | 1.25 nats | 3.5 |

Two lessons, both **INFERENCE** but robust to the invented numbers:
(1) absence evidence is powerful — "nobody hears it" is nearly decisive for
outside *if* proxies are known online; (2) detection pattern alone, without
distances, still leaves 3+ effective rooms at 1–2 proxies heard — distances,
last-known belief, and motion signals are what close the rest. Note also
the trap in row 2: tablet-only hearing is *more* consistent with outside
(near the house, one proxy catching it) than with Living Room (where four
other proxies should also hear it). A nearest-proxy system can never express
that; this formulation expresses it automatically.

### 2.4 Tempering: autocorrelated ticks must not multiply evidence

**FACT:** tick = 5 s, debouncer median signal sample = 60 s, stale signal sample = 60 s,
Bermuda cadence ≈ 10 s. **INFERENCE:** consecutive ticks share almost all
their underlying samples. Applying the full likelihood every 5 s counts one
minute of evidence ~12 times; posteriors saturate and the HMM becomes
unable to change its mind (the transition prior is overwhelmed). The current
stack has the same disease in milder form (EMA smoothing alpha 0.35 per 5 s
tick ≈ 12 s time constant, stacked on a 60 s median).

Fix: temper the likelihood, `L_t^{w_t}` with `w_t ≈ dt / tau_corr`, where
tau_corr is the observation correlation time (start with 30–60 s, so
w ≈ 0.08–0.17 at dt = 5 s; fit tau_corr / w by held-out log-loss, §4.6).
Equivalently: one full-strength observation per tau_corr. This is the same
single-parameter temperature idea as [11], applied per-unit-time. Do not
stack EMA posterior smoothing on top of the HMM — the HMM *is* the temporal
filter; smoothing + HMM + hysteresis is triple lag. Hysteresis survives only
in the event layer (§3.5).

The same correction applies to calibration: signal samples sampled every 5 s during
a 60 s dwell are ~1–2 effective samples, not 12 (at lag-1 autocorrelation
ρ = 0.9, N_eff ≈ N(1−ρ)/(1+ρ) ≈ 0.6 for N = 12). **INFERENCE:** all
sample-count thresholds ("≥8 signal samples ⇒ Bayes") and sigma estimates should
be thought of in *sessions/spots*, not signal samples. Leave-one-session-out is the
honest validation split (§4.6); random signal sample splits will flatter every
method.

### 2.5 Last-known + transition priors, dwell and time-of-day priors

- **Last-known** is B_{t−1}; the graph diffusion B_pred is "where could he
  be by now". **Worked example (INFERENCE):** 8 rooms, start certain,
  mean dwell 10 min, no observations at all, belief mixing toward uniform:
  top-1 probability ≈ 0.92 at 1 min, 0.66 at 5 min, 0.32 at 15 min,
  0.17 at 30 min; effective rooms 1.6 → 3.7 → 7.0 → 7.9. With a real graph
  the spread is slower and structured (neighbours first), and with a
  time-of-day stationary distribution it spreads toward *likely* rooms, not
  uniform. Either way: **confidence has a half-life of minutes during
  silence, and the UI/automations must see it decay.**
- **Dwell priors** enter as per-room exit hazards λ_r = 1/mean-dwell
  (§3.1). They are also the sparse-case workhorse: "silent for 2 minutes"
  barely moves belief out of a bedroom at night (λ small) and moves it a
  lot out of a hallway (λ large).
- **Time-of-day priors (INFERENCE):** use π_r(hour) only as (i) the initial
  belief after restart/long silence and (ii) the stationary distribution
  diffusion spreads toward — *never* as a per-tick multiplier (that counts
  the same prior thousands of times). Smooth over hours (e.g. 2-hour bins,
  Dirichlet-smoothed), cap its influence (no room below ~1% or above ~60%
  from time-of-day alone), and learn it from *confirmed* history with the
  feedback-loop warning in §5: a prior learned from the classifier's own
  output will entrench its mistakes. Hand-set day/night priors are a fine
  v1; learned ones are a v2 with hold-out checks.

### 2.6 Honest output: credible sets and "unknown between X/Y"

**INFERENCE — output contract.** Every tick, publish:

```
belief:        {room: prob, ..., outside: prob}     # full posterior
best_room:     argmax                                # for display only
confidence:    top-1 probability
margin:        top1 - top2
credible_set:  smallest set of rooms with cumulative prob >= 0.90
entropy:       H(B_t), and effective_rooms = exp(H)
status:        known | between | unknown | outside
confirmed:     event-layer room or null              # §3.5, for automations
```

Status rules (starting thresholds, to be fitted): `known` if top-1 ≥ 0.70
and credible set is a singleton; `between` if credible set has 2–3 rooms
(report "between Kitchen / Living Room", ordered, with probabilities);
`unknown` if credible set > 3 rooms or top-1 < 0.35; `outside` if
P(outside) ≥ 0.70. **Confidence degradation is then automatic and
quantitative:** as proxies drop out, L_t flattens, B_t diffuses, entropy
rises, the credible set grows, and status walks known → between → unknown
without any special-case code. The failure mode to avoid is the current
one: a single room + a confidence number that stays at 0.998 while the
evidence evaporates.

Calibration of the confidence itself: **FACT:** a probability is calibrated
if events predicted at p happen ~p of the time; measure with reliability
bins / expected calibration error / Brier / log-loss on held-out data and
repair with the single temperature parameter [11]. **INFERENCE:** report
ECE and log-loss in every evaluation (§4.6); a room system whose "0.9"
means 0.6 will eventually fire an automation Pete regrets.

### 2.7 HA motion/activity signals as likelihood ratios

No specific motion sensors are assumed to exist in this house; this is the
fusion form *if/when* Pete maps signals to rooms. **FACT:** HA's own
Bayesian binary sensor combines observations via prior + per-observation
`prob_given_true/false` [19] — the same likelihood-ratio algebra, one room
at a time. Here it generalises to a per-room factor M_t(r) in §2.3:

```
motion in room r within last T:   M(r) = LR_motion        (cap ~3-10x)
                                  M(other) = 1, renormalised by belief update
no motion in r for T:             M(r) = LR_quiet         (~0.7-0.95 PIR; stronger for mmWave)
door contact / light / TV / desk: event LRs, decaying with time since event
```

**INFERENCE — rules that keep this honest:**

1. **Cap every LR.** Other occupants, the dog, and guests trigger motion in
   rooms Pete is not in. An uncapped motion LR will teleport belief across
   the graph faster than BLE can correct it. Motion says "someone is
   there", and only weakly "Pete is there".
2. **Asymmetry:** motion-present is decent positive evidence; motion-absent
   is weak negative evidence (still person, PIR blind spots). mmWave
   presence is stronger both ways but still not identity.
3. **Decay:** an event's LR should relax to 1 over its relevance signal sample
   (motion: ~1–3 min; door: ~30 s), implemented as log-LR × exp(−age/tau),
   applied once per event — not re-applied every tick while a sensor stays
   "on" (that is the tempering bug again, §2.4). Edge-trigger on state
   changes; level signals need their own correlation time.
4. **Sparse-case value:** motion is most valuable exactly when BLE is
   sparse — 1 proxy heard + motion in one of the credible-set rooms usually
   collapses the set to one room. It is a tie-breaker, not a primary sensor.
5. **Do not double-count Bermuda area** as an independent observation. It is
   derived from the same advertisements; fusing it as independent evidence
   squares the BLE likelihood. Bermuda stays a displayed comparison and a
   disagreement alarm.


---

## 3. Room-to-room transitions

### 3.1 Adjacency-graph HMM transition matrix

Pete supplies adjacency (undirected edges = can walk directly between,
including stairs and open-plan boundaries; hallway/stairwell/landing should
be nodes if Pete passes through them — they are where transitions are
decided). Placeholder format (INFERENCE — schema suggestion only, not this
house's layout):

```yaml
rooms:
  room_a: {dwell_class: living,  adjacent: [room_b, hall]}
  room_b: {dwell_class: kitchen, adjacent: [room_a, hall]}
  hall:   {dwell_class: transit, adjacent: [room_a, room_b, stairs]}
  # ... plus implicit outside_or_unseen, adjacent to entry rooms
```

Build a continuous-time generator Q, then A(dt) = expm(Q·dt):

```
Q[r][r] = -lambda_r                              # exit hazard, 1/mean dwell
Q[r][j] =  lambda_r * w_rj / Σ_k w_rk            # j adjacent, w = edge weight
Q[r][j] =  epsilon_teleport                      # j non-adjacent (see §3.3)
Q[r][outside] / Q[outside][r]: entry/exit hazards for entry-adjacent rooms,
                               small epsilon elsewhere
```

**INFERENCE — implementation:** R ≈ 10–15, so A(dt) can be computed by
uniformization or a truncated Taylor series in pure Python each tick
(O(R³) ≈ 3k operations, still negligible), or precomputed for the nominal
dt and recomputed when dt deviates. Using expm rather than a one-hop
per-tick matrix matters: in a 30–60 s silence Pete can legitimately cross
two edges (room → hall → room), and A(dt) assigns that path its correct
small probability instead of zero. Sub-stepping the forward recursion at
1–5 s is an equivalent simpler implementation.

**Dwell classes (INFERENCE, starting values to fit):**

| Class | Rooms (examples) | Mean dwell | λ (per min) |
|---|---|---|---|
| transit | hall, stairs, landing | 0.5–1 min | 1.0–2.0 |
| short | bathroom, pantry, laundry | 3–10 min | 0.10–0.33 |
| medium | kitchen, dining | 5–20 min | 0.05–0.20 |
| long | living, office, bedroom (day) | 20–90 min | 0.011–0.05 |
| sleep | bedroom (night hours) | 3–8 h | 0.002–0.006 |

Time-of-day can modulate λ (bedroom at 03:00 vs 15:00) via the same capped
mechanism as §2.5. Edge weights w_rj start uniform over neighbours; a
doorway that is actually an open-plan boundary (living/kitchen here, FACT:
tablet sits on that boundary) should get a higher weight and, crucially,
its two rooms should be *expected* to confuse — the credible set will say
so, and automations for those two rooms should be designed accordingly.

### 3.2 Learned vs hand-set transitions

**INFERENCE — hand-set first, learn second, never learn zeros:**

1. **v1 hand-set:** graph + dwell classes + uniform edge weights. This is
   fully specified by Pete's floor-plan knowledge and needs zero training
   data. It is also debuggable: every surprising transition can be traced
   to a named parameter.
2. **v2 learned edge weights / dwell:** count *confirmed* transitions
   (§3.5) over weeks; posterior edge weight ∝ Dirichlet prior (hand-set,
   strength ~20–50 pseudo-counts) + observed counts. Dwell λ_r similarly
   shrunk toward its class prior. Cap how far learning can move any
   parameter (e.g. 3×) without Pete reviewing it.
3. **Never** learn non-edges into existence or edges out of existence from
   counts alone. An unobserved edge (guest room door) is not an impossible
   edge. Graph edits are Pete's, prompted by the unmodelled-transition log
   (§3.3).
4. **Avoid full EM / Baum–Welch on unlabelled belief** as the learning
   mechanism: with a misspecified observation model it happily learns
   transitions that explain away calibration errors, and it learns from its
   own output (feedback loop). Supervised counts from confirmed events +
   shrinkage is slower and much safer. If EM is ever used, offline only,
   with held-out walk data as the judge.

### 3.3 Impossible-transition suppression — strong, never absolute

**FACT:** movement constraints that forbid wall-crossing trajectories
improve semantic positioning on real BLE data [8]. **INFERENCE:** the
suppression strength is a log-odds budget. Per tick, an adjacent move might
have probability ~0.01 while a teleport has epsilon ~1e-4: ratio 100× =
4.6 nats. The observation likelihood must favour the non-adjacent room by
more than 4.6 nats (after tempering — at w = 0.15 that is ~31 raw nats,
i.e. overwhelming sustained evidence) before belief jumps the wall. Tune
epsilon by asking: "how many seconds of strong contrary evidence should
overrule the graph?" — then set epsilon so the answer matches. Starting
point: epsilon_teleport ≈ 1e-4–1e-3 per minute per non-edge, plus a
slightly larger epsilon into/out of `outside` (phone left in car, Pete
exits via a door the graph calls non-entry).

When a teleport *does* win, that is diagnostic gold: either the graph is
missing an edge, a room is missing from the room list, a proxy moved, or
calibration drifted. Log every confirmed non-adjacent transition as
`unmodelled_transition` with the belief trace, and surface a count. A
rising count is a maintenance signal, not noise to suppress harder.
Setting epsilon = 0 would hide all of that and can trap belief in the wrong
component of the graph forever after one bad minute — never do it.

### 3.4 Doorway-crossing signatures in per-proxy distance traces

**INFERENCE — what a crossing looks like, and why the debouncer smears it:**

Idealised signature of A → B through a doorway, in log-distance traces:
proxies in/near A recede (x rising), proxies in/near B approach (x falling),
the difference `x_Aprox − x_Bprox` crosses zero near the doorway, detection
set churns (far proxies drop/appear), and trace variance spikes (body
occlusion turning through the door, multipath in the frame). A change-point
/ slope feature — e.g. CUSUM on `x_tablet − x_kitchen` — can in principle
timestamp the crossing to a few seconds.

But the input here is *debounced* distance: 60 s median + EMA + 2.2× step
gate + 6 ft/s rate limit (FACT, §0.1). A real doorway step in raw distance
is exactly what the step gate holds pending and the median/EMA then ramp
over tens of seconds. **Consequences:**

1. Derivative features on the debounced stream are lagged and attenuated;
   treat them as weak evidence, not a crossing detector. The HMM belief
   crossing 0.5 is the transition estimate; its lag is set by tempering +
   dwell priors, and should be measured in the walk test (§4.6) rather
   than assumed.
2. The *detection-set change* (proxy appears/disappears) survives debouncing
   better than distance slope, but on the 60 s stale timescale for
   disappearances. Appearances are faster (first accepted sample).
3. Best use of signature features: **hazard modulation.** When a
   change-point statistic fires (large |Δx| on ≥2 proxies in opposite
   directions, or detection-set churn), temporarily multiply exit hazards
   λ by ~5–20× for ~30 s. This makes the HMM *ready* to move without
   telling it where — responsiveness when walking, stability when seated,
   which is the hysteresis/responsiveness tradeoff (§3.5) resolved
   adaptively instead of by a fixed margin. Cap the modulation and require
   multi-proxy agreement, or every multipath excursion becomes a false
   "he's moving" signal. This is INFERENCE and needs walk-test validation;
   ship v1 without it, add it only if transition latency is the measured
   problem.
4. If Pete ever wants true doorway timestamps (sub-10 s), that needs a
   parallel fast channel (raw/light-filtered RSSI or distance) for change
   detection while the debounced channel does room ID. Out of scope for
   the current input contract; note it as a possible phase-4 input, not a
   reason to weaken the debouncer that room ID depends on.

### 3.5 Hysteresis vs responsiveness; minimum dwell; event semantics

Keep two layers strictly separate:

- **Belief layer (HMM):** moves as fast as evidence + graph allow. No
  hysteresis, no minimum dwell. This is what the panel shows (with
  credible set). It is allowed to be uncertain and to change its mind.
- **Event layer (confirmed room):** a state machine over belief, the only
  output automations consume. Hysteresis and minimum dwell live here,
  where they delay *events*, not *knowledge*.

**INFERENCE — event-layer rules (starting values, fit on walk data):**

```
enter candidate r when:  B(r) >= 0.75  (or B(r) >= 0.60 and r adjacent to
                         confirmed room and margin over confirmed >= 0.35)
confirm entry when:      candidate holds for T_confirm (10-20 s)
                         AND time since last confirmed entry >= T_min_dwell
                         (30-60 s; transit rooms exempt or shorter)
exit:                    only on next confirmed entry, or on
                         P(outside) >= 0.75 sustained, or unknown timeout
                         (credible set > 3 rooms for > 5 min -> confirmed=null)
```

Semantics to publish per transition event:

```
{from_room, to_room, confirmed_at, estimated_crossing_at,  # backdated to
                                                           # when B(to) first
                                                           # exceeded B(from)
 confidence_at_confirm, credible_set_at_confirm,
 adjacent: bool,            # false => unmodelled_transition, log it
 sparse: bool,              # <=2 proxies heard at confirm time
 reason: [ble, motion:<room>, hazard_modulation, ...]}
```

Flapping at a boundary (couch on the living/kitchen line is the known case,
FACT §0.1): belief may oscillate 0.45/0.55 for an hour; the event layer
must emit *nothing* — entry threshold 0.75 is never reached, confirmed room
stays whichever it was, and status reports `between`. If A→B confirms and
B→A confirms within T_min_dwell, that is a boundary excursion: suppress the
second event pair and log a flap count instead. Automations get
entered/exited pairs that are always matched (exit of A is implied by entry
to B, emitted together), never a bare exit into nowhere except
outside/unknown, and never a retraction — which is why confirmation delay
exists. **Tradeoff, stated plainly:** T_confirm + T_min_dwell buy flap-free
events at the cost of 15–75 s event latency. For lights/HVAC that is
usually right; for a "Pete entered the office" announcement it may not be.
Make both parameters per-automation-tier if needed (fast tier: 0.85
threshold, no dwell; slow tier: as above) rather than compromising one
global setting.

**Semi-Markov upgrade path (INFERENCE):** if walk data shows the geometric
dwell prior causing systematic early-exit belief drift (belief leaking out
of a room Pete just entered, before evidence accumulates), augment the
state with age buckets — (room, 0–15 s / 15–60 s / 1–5 min / 5+ min) — with
hazard rising across buckets. State count ×4 (~48), transitions still
sparse, forward recursion unchanged in form. This is a contained upgrade;
do not build it until the simpler model's failure is measured. **FACT:**
explicit-duration (semi-Markov) models are the principled fix for geometric
dwell [13]; the age-bucket HMM is their practical approximation.

---

## 4. Recommended final stack

### 4.1 State model

- Hidden state: R rooms (Pete's list, HA area names) + `outside_or_unseen`.
  Hall/stairs/landing are rooms if Pete transits them. No coordinates, no
  particles.
- Belief: full posterior vector, updated by HMM forward recursion (§2.3).
- Reported: belief + credible set + status (§2.6) + confirmed room (§3.5).
- Cold start / restart: belief = time-of-day prior (capped) or uniform;
  status `unknown` until evidence accumulates. Persist belief + confirmed
  room + timestamps across HA restarts, diffused by elapsed time on load —
  a restart must not resurrect a confident stale room.

### 4.2 Observation model (over debounced log-distances, incl. absent term)

Per §2.2, concretely:

1. Three-valued per-proxy input: `heard(x_p)` / `absent_but_online` /
   `unknown_offline`, with proxy health from an any-device last-seen signal.
2. Spot-mixture naive Bayes: `L(r) = Σ_s w_rs Π_p f_p`, spots from
   calibration sessions, w_rs ∝ spot dwell share (or uniform; fit on
   hold-out). Rooms with one spot degenerate to current model.
3. Detection rates Beta-smoothed; absent term capped at ±3 nats/proxy/
   independent signal sample; all-absent calibration signal samples retained (§0.2.3).
4. Sigma pooled: `sigma_rp` shrunk toward per-proxy pooled sigma; floor
   0.12 log10-ft initially (fit, §1.1); outlier mixture eps ≈ 0.03 uniform
   over the clipped range so one wild debounced value cannot veto a room.
5. Common-mode offset b integrated out (sigma_b ≈ 0.15–0.25, fit).
6. Likelihood tempering `w_t = dt/tau_corr`, tau_corr ≈ 30–60 s initially,
   fitted by held-out log-loss. Temperature applies to likelihood only
   (§0.2.5).
7. Motion/activity LRs as capped, decaying, edge-triggered factors (§2.7),
   only for signals Pete maps to rooms. Bermuda area never fused as
   independent evidence.
8. Weighted kNN in parallel as cross-check/disagreement alarm (§1.2b);
   disagreement = argmax differs while both claim ≥0.7, sustained 2 min →
   surface as calibration/proxy-health warning.

### 4.3 Transition model

Per §3.1: continuous-time generator from Pete's adjacency + dwell classes +
uniform edge weights + epsilon teleport (1e-4–1e-3/min/non-edge) + outside
entry/exit hazards; A(dt) = expm(Q·dt) or 1–5 s sub-stepping. Hand-set v1;
Dirichlet-shrunk learning of edge weights/dwell from confirmed transitions
in v2 (§3.2). Optional hazard modulation on change-point features only if
walk-test latency demands it (§3.4).

### 4.4 Confidence output

Per §2.6: full posterior, top-1, margin, entropy/effective rooms, 90%
credible set, status known/between/unknown/outside, confirmed room +
event stream (§3.5). Confidence is *calibrated* confidence: temperature
fitted on held-out data, ECE/log-loss reported in evaluation, and the panel
shows the credible set whenever it has >1 room. The couch fixture should
still read Living Room — but at a calibrated ~0.85–0.95, not 0.998, unless
hold-out data says 0.998 is honest.

### 4.5 Calibration data requirements per room

Building on the phase-1 protocol (3 spots/room, 60 s dwells) — additions
marked ★:

| Requirement | Minimum viable | Good |
|---|---|---|
| Spots per room | 3 (centre, far corner, occupied spot e.g. couch/desk) | 3–5, incl. every boundary seat and doorway-adjacent spot ★ |
| Dwell per spot | 60 s | 90 s, and repeat the whole room on a different day ★ |
| Carry position | One consistent (note which) | Both pocket and hand, labelled ★ (fits sigma_b) |
| Door state | As-found, noted | Open and closed for rooms with doors ★ |
| Other people | Note if present | One session with household moving normally ★ |
| Absent signal samples | Retained, never dropped ★ | Same; verify q_rp table looks sane per proxy |
| Transit data | Discarded | ★ Labelled walks kept as a *separate* transition dataset (route + timestamps), never mixed into room fingerprints |
| Outside | Hand-set q ≈ 0.02 | ★ 2 min just outside each entry + phone-off/left-behind episode, labelled |
| Proxy health | Note proxy set online during session | ★ Session invalid if a proxy was offline; record health alongside signal samples |

**INFERENCE on quantities:** the binding constraint is *sessions*, not
signal samples (§2.4). 3 spots × 2 days = 6 sessions/room is a reasonable "good"
target; at ~10 rooms that is roughly 1.5–2.5 hours of Pete's time total,
splittable by floor. Rooms Pete rarely enters can stay at minimum viable —
the credible set will honestly widen there, which is acceptable if
automations do not depend on them. Recalibration triggers: proxy moved/
added/removed, furniture rearrangement in a boundary room, sustained
kNN/Bayes disagreement, rising unmodelled-transition count. A 5-minute
spot-check (couch, kitchen counter, desk — phase-1 protocol) after any
proxy change; full recalibration only on topology change.

Per-device: calibration is per enrolled device (FACT, current design). A
second device starts from Pete's model + fitted offset b and *discounted*
detection terms (§2.1, [18]) until it has its own sessions in at least the
rooms automations care about.

### 4.6 Evaluation protocol

**Offline (from stored calibration + labelled walks), before any automation
consumes this:**

1. **Splits:** leave-one-session-out and leave-one-spot-out per room.
   Never random-signal sample splits (§2.4). Report per-room and overall.
2. **Confusion matrix:** time-weighted (seconds in true room i reported as
   j, belief argmax and confirmed room separately) + event-based
   (confirmed transitions vs labelled crossings).
3. **Probabilistic scores:** log-loss, Brier, ECE/reliability bins for
   top-1 confidence; 90% credible-set coverage (should be ≈90% — if it is
   99%, sets are too wide; if 70%, confidence is overclaimed) and mean set
   size, overall and conditioned on proxies-heard count (0/1/2/3+).
4. **Sparse ablation:** replay held-out data masking proxies to force
   2/1/0-heard ticks (drop tablet; drop basement; drop both kitchen
   proxies; all-but-one). This directly tests Pete's narrowing ask and the
   absent-term implementation. A model that only works with 4–5 proxies
   heard fails this gate regardless of headline accuracy.
5. **Transition metrics:** crossing detection latency (labelled doorway
   time → confirmed event), flap rate (confirmed events/hour while
   stationary at boundary spots, couch first), impossible-transition count,
   unmodelled-transition count.
6. **Challengers:** current phase-1/2 stack (pooled Bayes + smoothing +
   hysteresis), weighted kNN alone, spot-mixture Bayes without HMM,
   full stack. Same splits, same metrics. Adopt complexity only where it
   pays in log-loss / latency / flap rate.
7. **Parameter fitting:** tau_corr/temperature, sigma floor, sigma_b, eps,
   dwell classes, event thresholds — fitted on training sessions, judged
   on held-out sessions/walks. One parameter at a time, recorded.

**Walk test (live, shadow mode):** scripted route visiting every room,
dwelling 1–2 min in occupied spots, including boundary seats, stairs,
basement, outside-and-back, phone in pocket and in hand, doors open/closed;
ground truth = Pete's timestamped room log (tap in panel or voice note),
never the classifier. Repeat on a second day. Then 1–2 weeks shadow mode
alongside Bermuda: log belief, credible set, confirmed events,
unmodelled transitions, kNN disagreement; Pete spot-checks disagreements.

**Suggested acceptance gates (INFERENCE, Pete to set):** confirmed-room
time-weighted accuracy ≥ 90% in proxy-adjacent rooms; flap rate < 1
confirmed event/hour stationary at the couch; median transition latency
≤ 45 s; credible-set coverage 85–95%; zero impossible confirmed transitions
that are not logged as unmodelled; sparse ablation (1 proxy) credible set
contains true room ≥ 85% of time. Automations consume `confirmed` only
after gates pass; display can show belief from day one.

---

## 5. Failure modes specific to this house, and mitigations

| # | Failure mode | Mechanism | Mitigation in this design |
|---|---|---|---|
| 1 | **Tablet backgrounding** (FACT: recurring) | Boundary proxy vanishes; without health signal, absence reads as "left living/kitchen" | Three-valued observation + any-device proxy health (§0.2.6, §2.1); tablet-offline ticks exclude it entirely; panel shows proxy health |
| 2 | **Couch on living/kitchen boundary** (FACT) | Belief legitimately ~50/50; nearest-proxy flips to Kitchen | Spot mixture (couch is a spot), credible set "between", event-layer threshold+dwell (§3.5); automations for these rooms designed for `between` |
| 3 | **Two kitchen proxies + tablet cluster** | Correlated evidence triple-counted → overconfident kitchen/living; far rooms starved of witnesses | Tempering (§2.4), common-mode offset (§2.2), pooled sigma; honest wide credible sets upstairs/basement |
| 4 | **Basement big-antenna adapter hears through floors** (FACT, task brief) | Basement proxy heard from living room etc.; "heard by basement" ≠ "in basement"; its distance is weakly informative vertically | Fingerprint learns this (q and mu per room absorb it) — *provided* calibration includes basement-heard signal samples from other rooms, which it will; cap its absent/heard LR like any proxy; never use nearest-proxy logic |
| 5 | **Attic proxy hears upstairs through ceiling** | Same vertical leakage, mirrored | Same as #4; bedroom vs attic-adjacent confusion shows in credible set |
| 6 | **Phone left behind / charging / off** | Device location ≠ Pete location; belief confidently reports the charger's room | Outside/unseen state handles off/away; left-behind is indistinguishable from BLE alone — motion LRs (§2.7) and "no transitions + no motion for hours" can raise a `device_stationary` flag; automations should not equate device-room with Pete-room without that check |
| 7 | **Other household members + dog** | Motion in rooms Pete is not in; bodies shadow BLE paths | Capped motion LRs (§2.7); sigma floor + outlier mixture absorb shadowing; calibration session with household active (§4.5) |
| 8 | **Pocket vs hand vs couch-arm carry** | Common-mode distance shift on all proxies | Offset integration (§2.2); calibrate both carries (§4.5) |
| 9 | **Proxy moved / replaced / firmware change** | Fingerprint silently stale; confident wrong rooms | kNN-vs-Bayes disagreement alarm, unmodelled-transition count, 5-min spot-check protocol (§4.5); key proxies by scanner MAC, not name (FACT: stale names exist in registry) |
| 10 | **Graph incomplete / room missing** | Pete transits a space not in the room list; belief forced into wrong rooms | Epsilon teleport + unmodelled-transition log (§3.3); add node, don't suppress harder |
| 11 | **Doors closed vs open** | Attenuation step-change on paths through a doorway | Calibrate both states for doored rooms (§4.5); outlier mixture + tempering ride out single-door changes |
| 12 | **2.4 GHz interference / microwave / WiFi load** | MAR loss bursts; detection rates dip house-wide | Miss floor + capped absent LR; house-wide simultaneous absence should raise P(outside)/unknown, not pick a far room — check: if all proxies' absence is simultaneous and abrupt, suspect pipeline, weight absent terms down for that signal sample (INFERENCE) |
| 13 | **Feedback loops** | Time-of-day prior / learned transitions trained on own output entrench errors | Caps, shrinkage, hand-set v1, hold-out judgement (§2.5, §3.2) |
| 14 | **HA restart / long silence** | Stale confident room resurrected | Persist belief with timestamp; diffuse by elapsed time on load (§4.1) |
| 15 | **Debouncer step-gate rejects a real move** | Fast walk through a doorway held as pending step; distance lags | HMM transition prior + detection-set changes carry the move; hazard modulation if latency measured bad (§3.4); do not loosen debouncer for room ID |

---

## 6. Decisions needed from Pete, and build order

**Decisions (INFERENCE — these are Pete's, not the algorithm's):**

1. Room list + adjacency graph, incl. whether hall/stairs/landing are nodes
   and which rooms are entry-adjacent to outside. (Placeholder schema §3.1.)
2. Dwell class per room (or accept §3.1 defaults and correct from the
   unmodelled-transition log).
3. Which HA motion/activity signals, if any, map to which rooms (§2.7).
4. Event-tier latencies: which automations (if any) need fast entry vs
   flap-free entry (§3.5).
5. Acceptance gates (§4.6) before automations consume `confirmed`.

**Build order (INFERENCE):**

1. Three-valued observation + proxy health; retain all-absent calibration
   signal samples; fix `active_proxies` semantics so absent terms fire (§0.2).
   *This alone* enables sparse narrowing in the current classifier.
2. Spot-mixture fit + Beta-smoothed q + pooled sigma + outlier mixture +
   common-mode offset; tempering on likelihood only.
3. HMM forward recursion with hand-set graph/dwell + outside state;
   credible-set/status output; remove EMA smoothing from the belief path.
4. Event layer (confirmed room, transition events, flap suppression,
   unmodelled-transition log).
5. Evaluation harness (§4.6) + labelled walk capture; fit parameters;
   shadow-mode comparison vs Bermuda and vs current stack.
6. Only then: learned edge weights, hazard modulation, age-bucket dwell —
   each gated on a measured failure of the simpler model.

---

## References

All URLs accessed 2026-12-15. Dates are publication dates.

1. Faragher & Harle, "Location Fingerprinting With Bluetooth Low Energy
   Beacons," IEEE Journal on Selected Areas in Communications, Nov 2015.
   https://smedia.hkust.edu.hk/james/projects/people_aware_smart_city_applications/paper/1.pdf
2. Sadowski, Spachos & Plataniotis, "Memoryless Techniques and Wireless
   Technologies for Indoor Localization with the Internet of Things,"
   arXiv, May 2020. https://arxiv.org/html/2005.01877
3. García-Paterna, Martínez-Sala & Sánchez-Aarnoutse, "Empirical Study of a
   Room-Level Localization System Based on Bluetooth Low Energy Beacons,"
   Sensors, Jun 2021. https://pmc.ncbi.nlm.nih.gov/articles/PMC8197460/
4. Tegou et al., "A Low-Cost Indoor Activity Monitoring System for
   Detecting Frailty in Older Adults," Sensors, 22 Jan 2019.
   https://www.mdpi.com/1424-8220/19/3/452
5. Nguyen & Le, "Enhanced Indoor Localization Based BLE Using Gaussian
   Process Regression and Improved Weighted kNN," IEEE Access,
   21 Oct 2021. DOI 10.1109/ACCESS.2021.3122011
   (https://storage.googleapis.com/hust-files/2021-10-29/4920505354158080/enhanced_indoor_localization_based_ble_using_gaussian_process_regression_and_improved_weighted_knn_2.1m.pdf)
6. "Fusing Bluetooth with Pedestrian Dead Reckoning: A Floor Plan-Assisted
   Positioning Approach," arXiv, Apr 2025.
   https://arxiv.org/html/2504.09905v1
7. Zhao et al., "MobileRF: A Robust Device-Free Tracking System Based On a
   Hybrid Neural Network HMM Classifier," UbiComp 2014.
   https://pmc.ncbi.nlm.nih.gov/articles/PMC4275659/
8. "Applying Movement Constraints to BLE RSSI-Based Indoor Positioning for
   Extracting Valid Semantic Trajectories," Sensors, 17 Jan 2020.
   https://www.mdpi.com/1424-8220/20/2/527
9. Cisco Spaces, "The Hidden Radio — BLE Location Done Right" (secondary
   summary citing IEEE 802.15-08-0434 body loss; Leith & Farrell 2020 RSSI
   variation; Faragher & Harle 2015), accessed 2026-12-15.
   https://community.cisco.com/t5/tkb/articleprintpage/tkb-id/4461-docs-network-infrastructure/article-id/12650
10. "Assessment of Receiver Signal Strength Sensing for Location Estimation
    Based on Fisher Information," Sensors, 2016 (RSSI uncertainty budget:
    temporal, multipath, orientation, body absorption).
    https://pmc.ncbi.nlm.nih.gov/articles/PMC5087359/
11. Guo, Pleiss, Sun & Weinberger, "On Calibration of Modern Neural
    Networks," ICML 2017 (temperature scaling fitted by held-out NLL).
    https://proceedings.mlr.press/v70/guo17a.html
12. Ziegeldorf et al., "POSTER: Privacy-preserving Indoor Localization,"
    WiSec 2014 (HMM + Gaussian RSSI emissions, room-level, beats
    nearest-neighbour). https://arxiv.org/pdf/1410.3270
13. "Target Location Method Based on Compressed Sensing in Hidden Semi
    Markov Model," Electronics, 2022 (HMM cannot reflect dwell time; HSMM
    explicit-duration fix). https://www.mdpi.com/2079-9292/11/11/1715/htm
14. Bermuda BLE Trilateration documentation/wiki, accessed 2026-12-15
    (area = nearest-scanner contest; 2D trilateration not yet shipped;
    RSSI distance caveats). https://github.com/agittins/bermuda/wiki
15. "Topological Graph Representations of Indoor Spaces" (survey summary,
    accessed 2026-12-15; rooms = nodes, doorways/stairs = edges).
    https://lacuna.tiptreesystems.com/direction/topological-graph-representations-of-indoor-spaces/txn_05247723883844c889e359219321e79d
16. Toledano-Ayala et al., "Revisiting Gaussian Process Regression Modeling
    for Localization in Wireless Sensor Networks," Sensors, 8 Sep 2015.
    https://www.mdpi.com/1424-8220/15/9/22587
17. Li, Li, Chan, Lu & Jensen, "Data Imputation for Sparse Radio Maps in
    Indoor Positioning," arXiv, Feb 2023 (MNAR vs MAR missing RSSI).
    https://ar5iv.labs.arxiv.org/html/2302.13022
18. Park et al., "Implications of Device Diversity for Organic
    Localization," IEEE INFOCOM 2011 (negative evidence / detection-rate
    features degrade under device heterogeneity).
    http://people.csail.mit.edu/jgpark/docs/PCTL11.pdf
19. Home Assistant Bayesian binary sensor documentation, accessed
    2026-12-15. https://www.home-assistant.io/integrations/bayesian

Local sources (FACT, read 2026-12-15): `docs/room-triangulation-design.md`,
`custom_components/irk_enrollment/room_classifier.py`,
`distance_debounce.py`, `room_tracking.py`, `calibration.py`, `const.py`.
