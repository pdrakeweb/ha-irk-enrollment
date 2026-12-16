# Noise / debounce research — per-proxy Bermuda distances

Date: 2026-12-15. Scope: debounce layer only, complementing Bermuda.
Primary input per Pete's direction: per-proxy debounced
`distance_to_<proxy>` estimates (Bermuda's RSSI path-loss transform).
No HA changes proposed here; no code changed by this research.

Labels: **FACT** = observed here or stated by a cited source.
**INFERENCE** = my reasoning / simulation assumption, not measured in
this house. Simulation traces B/E/F and the couch multi-proxy raw
values are invented-but-plausible; only trace A's 15 → 67 → 131 ft,
the −93 dBm / 130.6 ft reading, ~10 s cadence, and the couch truth
distances (tablet ~12 ft, kitchen S10 ~20 ft, basement ~25 ft through
floor, attic ~35 ft through floor, Bermuda estimate 56.1 ft / wrong
room) are observed (FACT, Pete / phase-1 design doc, 2026-12-15).

## 0. Headline numbers

| Quantity | Value | Kind |
|---|---|---|
| Observed excursion | 15 → 67 → 131 ft in 20 s, indoors | FACT |
| Ratio 131/15 | 8.7× = 0.94 dex (log₁₀ units) | arithmetic |
| Implied RSSI drop for that ratio | 18.8 dB if path-loss exponent n=2; 23.5 dB if n=2.5; 28.2 dB if n=3 | INFERENCE (n unknown) |
| Couch bias 56.1 ft vs ~12 ft truth | 4.7× = 0.67 dex ≈ 13–20 dB depending on n | FACT + arithmetic |
| −93 dBm, ref −59 dBm @1 m | 164 ft at n=2, 75 ft at n=2.5, 45 ft at n=3; observed 130.6 ft implies n≈2.13 *if* ref is −59 | INFERENCE |
| Best single-proxy filters on trace A | output stays 14–15 ft through the excursion (median-5, gated hybrids, Hampel, level-agree adaptive Kalman) | simulation |
| Fundamental limit at 10 s cadence | rejecting a 20 s excursion and confirming a genuine step in <20–30 s from one proxy are mutually exclusive; escape is multi-proxy corroboration + room-level hysteresis | INFERENCE from simulation |
| Debounce fixes variance, not bias | couch debounced tablet distance settles ~29–38 ft (filter-dependent) vs 12 ft truth; per-(device,proxy) offsets / fingerprint calibration must absorb the bias | simulation + INFERENCE |

## 1. Why the input is this noisy

### 1.1 Log-distance model: dB noise becomes multiplicative distance noise

FACT: Bermuda converts RSSI to distance with
`distance = 10^((ref_power − rssi)/(10·attenuation))`, ref_power
default −59 dBm, per-scanner RSSI offsets and per-device ref_power
are its calibration knobs (Bermuda wiki, Calibration, n.d., accessed
2026-12-15; DeepWiki scanner page, n.d., accessed 2026-12-15 — verify
defaults against installed v0.8.7 config before relying on them).
The log-distance model generally is
PL(d) = PL(d₀) + 10·n·log₁₀(d/d₀) + Xσ, with n≈2 free space and
higher indoors, plus per-wall/per-floor loss terms in multi-wall
variants (path-loss review, PMC9739514, 2022).

Consequence (arithmetic): RSSI noise σ dB maps to log₁₀-distance
noise σ/(10n) dex, i.e. a *multiplicative* factor. σ=5 dB, n=2 →
0.25 dex → ×/÷1.78 at 1σ. σ=5 dB, n=3 → ×/÷1.47. Filtering must
therefore happen in log domain (or equivalently on RSSI); linear
filtering lets upward spikes dominate and biases the mean up
(simulation §3: linear EMA/Kalman bias +0.03…+0.04 dex, log versions
≈0). INFERENCE: this is the single highest-value change vs a naive
linear debouncer.

FACT: stationary BLE RSSI fluctuations of ±10 dBm are reported even
with a fixed receiver (Kalynchuk, Electronics and Information
Technologies 33, 2026); a 2025 Sensors study saw ±7 dBm swings under
a mean filter at fixed position and >±1.5 dBm residual after
median-average filtering (Sensors 25:4496, 2025-07-19). Shen et al.
(IEEE Access, 2020-12-17) show raw RSSI −80…−64 dBm at fixed 1.8 m,
Kalman-smoothed to −72…−68 dBm, mapped-distance variance still
~1–1.2 m there and worse at 4.05 m.

### 1.2 Noise sources, sized

| Source | Size | Kind / source |
|---|---|---|
| Multipath / fast fading | several dB, up to ±10 dBm stationary | FACT, above |
| Body shadowing / orientation | up to ~5 dBm by facing direction; 6 dB NLOS / 10 dB LOS orientation spread in cited experiments; SD 0.6→3.0 dBm with user present | FACT: Della Rosa, Int. J. Navigation and Observation, 2012; body-shadowing review, MDPI 1223592, 2021 |
| Advertising channel (37/38/39 @ 2402/2426/2480 MHz) | per-channel RSSI means differ (e.g. −68 / −64.5 / −68 dBm, SDs 1.8/2/5 dBm in one static test); channel not reported in standard advertisement reports, so per-channel correction is normally impossible | FACT: Gentner et al., IEEE Access, 2022-01-06; Sensors 19:3487, 2019-08-08 |
| TX power / device differences | 1 m calibration value varies per beacon/device (typical −59 dBm); configured TX differences don't translate 1:1 into RSSI across vendors/platforms | FACT: Radius Networks, 2014-12-04; Paek, Mobile Information Systems, 2016 |
| Walls / floors | additive dB losses per partition; n rises toward 4–6.5 on obstructed paths | FACT: PMC9739514, 2022 |
| Advertisement / scan rate | BLE ads typically every ~1–10 s per device class; proxy scan signal sample/interval duty cycle decides what fraction is heard; ESPHome recommends interval=signal sample=1100 ms for near-continuous listening on Ethernet proxies | FACT: ESPHome Bluetooth Proxy docs, n.d., accessed 2026-12-15 |
| Bermuda's own pre-filtering | max-velocity rejection (default 3 m/s; humans ~1.42 m/s), smoothing_samples (10 moderate, 20 reliable, asymmetric: slows distance *increases*), area decisions ~1 s, sensor update interval default 5 s | FACT: Bermuda wiki Settings, n.d., accessed 2026-12-15 |

INFERENCE — double smoothing: the ~10 s entity cadence observed here
is already downstream of Bermuda's ~1 s backend, velocity filter,
and smoothing signal sample. Stacking a 50 s median on top makes the
effective memory ~60 s+. That is acceptable for room presence (not
for motion tracking) *only if* the room classifier's hysteresis is
budgeted against the same total lag (§4), not added blindly.
INFERENCE: because Bermuda's smoothing already prefers shorter
distances ("noise makes distance longer", Bermuda wiki), the
residual noise in `distance_to_*` is probably less upward-tailed
than raw RSSI — but trace A proves large excursions still pass.

INFERENCE — couch bias: a 4.7× overestimate at 12 ft with a boundary
proxy is not zero-mean noise; it is bias (body/orientation, antenna
pattern, ref_power/offset miscalibration, multipath null at that
seat, or some mix). No debounce stack fixes bias. The classifier
must learn per-(device,proxy) log offsets or per-room fingerprint
means on debounced log-distances, and room decisions must use the
*pattern across 5 proxies*, never nearest-proxy alone — nearest is
exactly what already failed (kitchen gateway debounces to ~20 ft in
the simulated couch pattern while the tablet sits at ~29–38 ft
debounced vs 12 ft truth).

## 2. Candidate techniques

**Rolling median (log domain).** FACT: median/MAD have 50% breakdown;
a spike cannot contaminate the statistic judging it (Hampel
identifier literature, SAS blog 2021-06-01). Causal median-k rejects
excursions shorter than (k+1)/2 samples and steps after the same
count — symmetric, predictable lag. Median-5 at 10 s cadence:
rejects trace A's 2-sample excursion entirely, confirms a sustained
step at +20 s. Failure: signal sample by sample count stretches in wall
time when a proxy hears intermittently — bound by time as well (§4).

**Lower-quantile signal sample (q30–q35 of 5, log domain).** INFERENCE,
motivated by Bermuda's own asymmetry: fades only ever make distance
longer, so a below-median quantile estimates the least-faded level.
Simulation: q35+EMA matches median on trace A, settles couch at
~31 ft (vs median ~38 ft, truth 12), and caps a 30 s sustained fade
far better than median (16–20 ft vs 41–48 ft for plain median-5 /
median+EMA in trace E variants). Cost: constant downward bias
(−0.06…−0.08 dex in symmetric-noise Monte Carlo) that varies with
per-proxy noise σ — absorb in per-proxy offset; do not compare raw
q35 distances across proxies without offsets.

**EMA, alpha tuning.** Effective time constant τ = −Δt/ln(1−α):
α=0.20 → τ≈45 s, 90% step ≈103 s; α=0.35 → τ≈23 s, t₉₀≈53 s;
α=0.50 → τ≈14 s, t₉₀≈33 s (Δt=10 s). EMA alone never rejects
trace A (α=0.35 log peaks 44 ft; α=0.20 peaks 28 ft but lags a
genuine step 70 s to reach 28 ft). EMA is a polisher after a robust
stage, not the robust stage. Median-5+EMA α=0.35 double-smooths:
step to 28 ft takes 50 s. Median-5+EMA α=0.50: 40 s. Keep α≥0.5
after a median, or skip EMA.

**Kalman (random-walk, log domain).** FACT: Q/R ratio sets
bandwidth; R from stationary variance, Q tuned for innovation
consistency (control.education tuning lesson, n.d., accessed
2026-12-15; Sensors 2025 used R=Var(RSSI)=1.69 dB² in their setup).
Steady-state Kalman ≈ EMA with gain set by Q/R — same lag/variance
tradeoff, better bookkeeping (covariance = confidence, grows during
absence). Simulation (Q=(0.08 dex)², R=(0.20 dex)²): trace A peak
42.7 ft ungated — no better than EMA log α=0.35.

**Adaptive Kalman + innovation gating.** FACT: normalized innovation
squared is χ² under a correct model; 3σ gate (NIS>9) rejects gross
outliers; sustained large NIS means Q/R are wrong, not that every
sample is an outlier (robust/adaptive filtering references,
accessed 2026-12-15). Simulation warning: gating on innovation
*sign/magnitude only* fails trace A — 67 gated, then 131 accepted as
"sustained surprise", output 74.6 ft. Gating that additionally
requires the second gated sample to agree in *level* with the first
(within ×1.4) rejects A (peak 14.3 ft) and still confirms a genuine
step at +10 s (crosses 20.5 ft) / +30 s (28 ft). Level agreement is
the load-bearing detail.

**Hampel / MAD outlier rejection.** FACT: flag if
|x − rolling median| > h·1.4826·MAD, h≈3 (SAS 2021-06-01).
Simulation: perfect on trace A (peak 14.5 ft) but *locks out a
genuine step forever* — replaced outliers keep the signal sample median at
the old level, so every new-level sample is also an outlier
(step traces: never crosses). Hampel needs a step-escape (consecutive
agreeing outliers re-seed the signal sample), at which point it converges
to the gated-hybrid design in §4. Also needs a MAD floor (flat
signal sample → MAD=0 → everything rejected); floor σ at 0.12 dex in sim.

**Particle filtering.** FACT: PF + Kalman-preprocessed RSSI reached
1.16 m median accuracy in a beacon testbed, +24.1% vs legacy IPS
(Shen et al. 2020); PF over fingerprint likelihoods also published
(Kim & Yoo, Future Internet 16:211, 2024-06-15). Simulation
(per-proxy 1-D log-distance PF, N=500): trace A peak 28.8 ft,
step to 28 ft in 60 s — worse lag than gated median, plus seed
variance and degeneracy tuning. INFERENCE: PF earns its keep at
*room/coordinate* level with a motion model and wall constraints,
not per-proxy. A discrete HMM over rooms (transition matrix =
walking adjacency) captures most of that benefit with 5 proxies and
no particles; that is the fingerprint-smoothing layer below.

**Fingerprint / posterior smoothing.** Smooth the room posterior,
not just distances: posterior EMA α=0.35 crosses 0.5 one sample
after a sustained challenger posterior of 0.8 appears (0.20→0.41→
0.55); α=0.20 takes 3 samples. Hysteresis (challenger margin +
consecutive-signal sample confirm) is what absorbs a 30 s single-proxy
fade that no per-proxy filter can distinguish from a move.
INFERENCE: budget total lag = debounce confirm (≈20–30 s) +
posterior/hysteresis (≈10–30 s); target room-change latency
30–60 s, and do not stack 3-signal sample hysteresis on top of a 50 s
median without checking the sum.

**Walking-speed jump limits.** FACT: usual adult walking speed
1.31 m/s, medium 1.47, fast 1.72 (Murtagh et al., Sports Medicine
51:125–141, 2021; online 2020-10-08); Bermuda default max velocity
3 m/s. INFERENCE from simulation: at 10 s cadence a linear jump
limit is nearly non-binding — 4.6 ft/s (1.4 m/s) allows 46 ft per
sample, so trace A passes to 107 ft; even 2 ft/s reaches 55 ft.
Radial speed is also the wrong geometry through floors/walls
(apparent distance jumps when a door closes). Use a *log-rate* cap
instead (dex/s, §4) as a sanity bound only; the gate does the work.

**Per-proxy / per-device offsets.** FACT: Bermuda already exposes
both (scanner offsets, per-device ref_power). INFERENCE: in log
domain, model offset(device,proxy) = device_offset + proxy_offset
(sum-to-zero constraint for identifiability), estimated as median
(log debounced − log truth) over calibration dwells, shrunk toward
0 by sample count. A phone-vs-tag TX difference is then one number,
a hot basement antenna (big external antenna, FACT per brief) is
another, and neither contaminates room fingerprints. Re-estimate
after any proxy move; log offset drift as a health signal (§5).

**Body shadowing / orientation.** Cannot be filtered per-proxy:
a sustained 30 s shadow *is* a level shift (trace E). Mitigations
are structural: 5 proxies in different directions/floors (shadow
rarely hits all coherently), lower-quantile estimation, room
hysteresis, and calibration in normal carry position. INFERENCE:
expect couch-seat orientation (phone on arm vs pocket vs hand) to
move the tablet reading by several dB — calibrate the seat as
actually used.

**Advertisement rate / channel.** FACT: channel is not in standard
advertisement reports (Gentner 2022), and Bermuda distance entities
carry no channel, so per-channel debiasing is unavailable on this
input; median/quantile over ≥5 samples averages across channels
only if samples actually span channels — at 10 s entity cadence
that is Bermuda's backend averaging, already done. INFERENCE: if a
future raw-advertisement feed is used, log adv count per signal sample;
signal samples with <3 ads get low confidence regardless of value.

## 3. Simulation

Scratch: `/tmp/irk-noise/sim*.py` (pure Python, deterministic seeds;
not part of the repo). Cadence 10 s throughout. Traces:

- **A (observed + invented return):** 14,15,13,15,**67,131**,18,14,15,14
- **B (invented couch, tablet, truth 12 ft):** 18,42,56.1,23,71,15,38,56,29,64,21,47,33,58,26,44
- **C / D (genuine step):** 12×6 → 35×10 and reverse. Crossings at
  20.5 ft (log-midpoint) and 28 / 15 ft (within ~20% of target).
- **E (sustained fade, truth 12):** 12,13,12,50,55,48,13,12,12,12
- **F (walking ramp):** 12,12,12,19,27,35,36,34,35,35
- **Monte Carlo:** stationary truth 12 ft, log-noise σ=0.20 dex,
  iid and AR(1) ρ=0.5, 4,000 post-warm-up samples; plus a fade-tail
  variant (Gaussian 0.12 dex + exponential fade, mean 0.12 dex).

| Filter | A@67 | A@131 | A max | B median (range) | C >20.5 / ≥28 | D <20.5 / ≤15 | E max | F ≥28 |
|---|---|---|---|---|---|---|---|---|
| raw | 67 | 131 | 131 | 38 (15–71) | 0 / 0 s | 0 / 0 s | 55 | 20 s |
| median-3 | 15 | 67 | 67 | 38 (23–56) | 10 / 10 | 10 / 10 | 50 | 30 |
| median-5 (log) | 15 | 15 | 18 | 38 (31–47) | 20 / 20 | 20 / 20 | 48 | 40 |
| EMA linear α=.35 | 32.7 | 67.1 | 67.1 | 38.5 (32–47) | 10 / 20 | 20 / 40 | 40.1 | 30 |
| EMA log α=.20 | 19.3 | 28.3 | 28.3 | 32.9 (25–39) | 30 / 70 | 30 / 70 | 24.4 | — |
| EMA log α=.35 | 24.5 | 44.0 | 44.0 | 36.0 (28–43) | 10 / 30 | 10 / 30 | 34.2 | 40 |
| median-5+EMA log .35 | 14.5 | 14.7 | 17.0 | 37.5 (28–41) | 30 / 50 | 30 / 50 | 33.2 | 60 |
| Hampel log w7 3σ | 14.5 | 14.5 | 18 | 38 (15–71) | never | never | 50 | never |
| Kalman linear | 27.1 | 50.1 | 50.1 | 39.7 (35–44) | 20 / 50 | 40 / 90 | 34.6 | 60 |
| Kalman log | 24.3 | 42.7 | 42.7 | 36.1 (30–43) | 10 / 30 | 10 / 30 | 34.1 | 40 |
| Kalman adapt, sign-gate | 14.3 | 74.6 | 74.6 | 36.1 (30–43) | 10 / 30 | 10 / 30 | 34.1 | 40 |
| Kalman adapt, level-agree gate | 14.3 | 14.3 | 15.9 | 36.1 (30–43) | 10 / 30 | 10 / 30 | 34.1 | 40 |
| jump limit 4.6 ft/s | 61 | 107 | 107 | 38 (21–69) | 0 / 0 | 0 / 0 | 55 | 20 |
| jump limit 2 ft/s | 35 | 55 | 55 | 38 (33–57) | 0 / 0 | 0 / 0 | 52 | 20 |
| particle log N=500 | 19.9 | 28.8 | 28.8 | 34.1 (26–40) | 20 / 60 | 20 / 60 | 26.3 | 60 |
| q30-of-5 log | 14.2 | 15.0 | 15.6 | 29.8 (22–35) | 30 / 30 | 10 / 10 | 16.9 | 40 |
| q35-of-5 + EMA log .50, cap 90 | 14.2 | 14.2 | 14.7 | 31.2 (25–35) | 30 / 40 | 20 / 30 | 20.4 | 60 |
| existing phase-2 defaults* | 14.2 | 14.2 | 14.9 | 19→33 rising† | 20 / 20 | 20 / 20 | 40.2 | 40 |
| **recommended hybrid (§4)** | **14.4** | **14.4** | **14.8** | **31.6 (28–35)** | **20 / 30** | **20 / 30** | **30.1‡** | **50** |

\* `distance_debounce.py` defaults as read 2026-12-15 (concurrent
phase-2 build; evaluated read-only, not edited): sanity ≤150 ft,
outlier ratio 2.2, step-agree 1.4, confirm = 3 total samples
(`step_confirm_samples=2` + first), median 60 s/12 samples linear,
EMA α=0.35 linear, jump 6 ft/s, stale 60 s.
† Anchor dependence: starting trace B at 18 ft it settles low and
creeps 19→33 ft; starting the same couch sequence at 56.1 ft it
settles 45–58 ft. The gate locks in whatever level it starts at
because wide couch noise rarely produces 3 consecutive agreeing
samples beyond the gate. Warm-up seeding (§4) is the fix.
‡ Trace E with steady pre-warm-up: third agreeing fade sample
confirms a step to ~30 ft. No single-proxy filter avoids this;
room hysteresis + multi-proxy incoherence must absorb it.

Monte Carlo (log-RMSE in dex; bias dex; p90 ratio error):

| Filter | iid σ=.20 | AR(1) ρ=.5 | fade-tail |
|---|---|---|---|
| raw | .201 / −.002 / ×2.13 | .201 / ×2.14 | — |
| median-5 | .108 / −.002 / ×1.50 | .145 / ×1.72 | — |
| EMA log α=.20 | .067 / −.002 / ×1.29 | .103 / ×1.47 | — |
| EMA log α=.35 | .093 / −.002 / ×1.43 | .130 / ×1.64 | — |
| median-5+EMA .50 | .089 / −.003 / ×1.40 | .128 / ×1.62 | .130 / +.109 |
| q35-of-5+EMA .50 | .106 / −.063 / ×~1.5 | .137 / −.055 | .091 / +.063 |
| Kalman log adapt level-agree | .089 / −.002 / ×1.41 | .127 / ×1.61 | — |
| existing phase-2 defaults | .079 / +.002 | .112 / +.008 | .073 / +.050 |
| recommended hybrid q35 | .119 / −.076 | — | .082 / +.050 |

INFERENCE reading: (1) correlated noise (AR ρ=.5, the realistic
case — body, channel, multipath persist) roughly halves the benefit
of averaging; budget σ≈0.13 dex residual, i.e. ×/÷1.35 typical,
×1.6 at p90, *after* debounce. Room fingerprints must be separated
by more than that in log-pattern space or rooms will flap.
(2) q35 wins only under fade-tail noise and loses under symmetric
noise — which regime Bermuda's pre-filtered output is in is an
empirical question for the logs (§5); q35 is the bet that fades
dominate, consistent with Bermuda's stated asymmetry.
(3) The existing gated design is already near the front on every
trace; the gaps are warm-up anchoring, linear-domain median/EMA,
the 150 ft sanity cap, and the non-binding linear jump limit.

Failure modes worth naming: clamp-before-gate destroys level
disagreement (clamping 131→80 makes it "agree" with 67 within
×1.4 and confirms a false step — gate on raw, clamp only accepted
values); Hampel lockout; sign-only innovation gating; gate
anchoring at warm-up; median signal sample stretching when a proxy hears
intermittently; stale value frozen as evidence; absent proxy
imputed as "far" when the proxy itself is offline (tablet
backgrounding, FACT per brief).

## 4. Recommended debounce stack

Per (device, proxy), all math in log₁₀(ft). Parameters are starting
points for log-driven tuning (§5), not constants of nature.

1. **Sanity / censoring.** Reject non-finite / ≤0. Raw >90 ft
   (configurable house diagonal + margin; existing 150 ft is too
   permissive — 131 ft indoors is censored-far evidence, not a
   distance): do not feed the estimator, increment `censored_far`
   counter; 3 consecutive censored → mark proxy far/absent for this
   device. Clamp accepted values to [1.5, 90] ft *after* gating.
2. **Warm-up.** Collect first 5 valid samples (≤90 s span); seed =
   q35 of their log values; output flagged low-confidence until
   seeded; gate disarmed during warm-up. Same re-warm-up after
   absence >180 s; abbreviated 3-sample seed after 60–180 s absence.
   (Fixes the anchor lock-in: couch sequence settles ~31.6 ft
   whether it starts at 18 or 56.1 ft, vs 19→33 / 45–58 ft
   unseeded in simulation.)
3. **Ratio gate with level-agreeing step confirm.** Sample beyond
   ×2.2 (0.342 dex) from current output is held pending, not
   applied. Confirm a step when 3 total pending samples agree
   pairwise within ×1.4 (0.146 dex) of their median — or 2 total if
   another proxy shows a coherent opposite move or the room
   classifier's challenger already agrees (multi-proxy
   corroboration; INFERENCE, needs classifier integration).
   Pending sample that disagrees with pending level *and* with
   output (the 67→131 pattern) clears pending as noise. A normal
   in-gate sample also clears pending.
4. **Robust signal sample + light EMA.** Accepted samples → trailing
   signal sample of last 5 accepted within 70 s (min 3, else
   low-confidence); signal sample statistic q35 of log values; EMA
   α=0.50 on that statistic (τ≈14 s). On confirmed step, re-seed
   signal sample with pending samples and move output 65% of the log gap
   immediately, then EMA takes over. Expected: trace A peak
   ~14.4 ft; genuine step crosses log-midpoint at +20 s, within
   20% at +30 s; walking ramp ≥28 ft ~20 s after arrival.
5. **Log-rate cap.** Output moves at most 0.035 dex/s (×2.24 per
   10 s sample) outside confirmed steps. Replaces the linear
   ft/s jump limit, which simulation shows is non-binding at this
   cadence (46 ft/sample at walking speed).
6. **Stale / absent.** Confidence decays after 25 s without an
   accepted sample; output = absent (None) after 60 s stale
   (≈6 missed cadences). Absent proxy is *excluded* from room
   scoring, never imputed far — unless the proxy is known online
   (heard any device in last 60 s) while this device is absent
   >120 s, in which case it contributes weak censored-far evidence
   only, capped in influence. Distinguish proxy-offline from
   device-not-heard in state and logs.
7. **Offsets + classifier interface.** Classifier consumes
   debounced log-distance minus offset(device,proxy) (§2), plus
   per-proxy confidence (warm-up / signal sample fill / staleness /
   censored count). Room posterior EMA α≈0.4, challenger margin
   0.12, confirm 2 signal samples with multi-proxy coherence else 3.
   Total budgeted room-change latency ≈30–60 s; if that is too
   slow for a use case, shorten confirm counts — do not shrink the
   median signal sample below 5, which re-admits trace-A excursions.

Justification vs cadence: every constant is in samples at ~10 s.
If Bermuda's update interval is later lowered (FACT: default 5 s,
backend ~1 s), re-derive signal sample/confirm counts in seconds, not
samples, or the stack silently halves its memory.

## 5. What to log for evidence-based tuning

Per sample, per (device, proxy), append-only, cheap enough to keep
weeks: timestamp; raw Bermuda distance (unclamped, ft) and entity
id; debounced output + confidence; gate decision
(accepted / pending / step-confirmed / cleared-as-noise /
censored-far / rejected-sanity) with pending level and count;
signal sample fill and span; seconds since last accepted; proxy-online
flag (last advertisement heard from that scanner, any device);
Bermuda area + nearest scanner/RSSI at that moment for comparison.

Per room decision: posterior per room, incumbent/challenger,
hysteresis counters, which proxies were present/absent/censored,
offset version used. Per calibration dwell: room/spot label,
truth distances if known, carry position, debounced log values —
this is the dataset that estimates offsets and per-proxy σ.

Derived diagnostics to compute weekly from those logs:
per-(device,proxy) residual σ in dex during labeled dwells
(decides q35 vs median and gate ratio: gate should sit ≈2.5–3σ);
gate fire / step-confirm / cleared-as-noise rates (a healthy gate
fires rarely; frequent fires = σ underestimated or anchor drift);
censored-far rate per proxy (attic/basement through-floor expect
more); absence episodes split proxy-offline vs device-not-heard;
room-flip count and dwell-time distribution vs Bermuda area;
offset drift per proxy (antenna moved? tablet relocated?).
Tuning rule: change one parameter at a time, replay logged raw
traces through the debouncer offline, and require improvement on
both excursion rejection and step lag before deploying — the
simulation traces above are the seed regression set, logged traces
replace them as they accumulate.

## 6. Sources

- Bermuda wiki, Calibration; Settings; Troubleshooting (n.d.,
  accessed 2026-12-15): https://github.com/agittins/bermuda/wiki/Calibration
  · https://github.com/agittins/bermuda/wiki/Settings
  · https://github.com/agittins/bermuda/wiki/Troubleshooting
- Bermuda v0.8.0-rc1 release notes (accessed 2026-12-15):
  https://github.com/agittins/bermuda/releases/tag/v0.8.0-rc1
- DeepWiki, Bermuda scanner integration (n.d., accessed 2026-12-15;
  secondary — verify defaults in installed config):
  https://deepwiki.com/agittins/bermuda/4.2-scanner-integration
- BLE signal processing / Kalman RSSI smoothing, Sensors 25:4496,
  2025-07-19: https://mdpi-res.com/d_attachment/sensors/sensors-25-04496/article_deploy/sensors-25-04496.pdf
- Shen et al., Particle Filtering-Based IPS for Beacon Tag Tracking,
  IEEE Access, 2020-12-17: http://iotlab.skku.edu/publications/international-journal/IPS-Access-2020.pdf
- Gentner et al., Identifying the BLE Advertising Channel, IEEE
  Access, 2022-01-06: https://elib.dlr.de/id/eprint/187947/contents
- Robust indoor positioning with separate channel information,
  Sensors 19:3487, 2019-08-08: https://doi.org/10.3390/s19163487
- Della Rosa, Human-Induced Effects on RSS Ranging, 2012:
  https://onlinelibrary.wiley.com/doi/10.1155/2012/959140
- Body-shadowing compensation review, MDPI 1223592, 2021:
  https://www.mdpi.com/1223592
- Hampel identifier, SAS blog, 2021-06-01:
  https://blogs.sas.com/content/iml/2021/06/01/hampel-filter-robust-outliers.html
- Kalman tuning / innovation gating (n.d., accessed 2026-12-15):
  https://control.education/lessons/tuning-and-outlier-rejection/
- Radius Networks, Fundamentals of Beacon Ranging, 2014-12-04:
  http://developer.radiusnetworks.com/2014/12/04/fundamentals-of-beacon-ranging.html
- Paek, Measurement Study of BLE iBeacon, 2016:
  https://onlinelibrary.wiley.com/doi/10.1155/2016/8367638
- Path-loss models review, PMC9739514, 2022:
  https://pmc.ncbi.nlm.nih.gov/articles/PMC9739514/
- Kim & Yoo, Improved Particle Filter BLE Fingerprinting, Future
  Internet 16:211, 2024-06-15:
  https://pdfs.semanticscholar.org/8eac/9f22d0eaf799bdb04cf6cc2e78037dc0c810.pdf
- Murtagh et al., Outdoor Walking Speeds, Sports Medicine 51,
  2021 (online 2020-10-08):
  https://link.springer.com/content/pdf/10.1007/s40279-020-01351-3.pdf
- ESPHome Bluetooth Proxy docs (n.d., accessed 2026-12-15):
  https://esphome-docs.pages.dev/components/bluetooth_proxy/
