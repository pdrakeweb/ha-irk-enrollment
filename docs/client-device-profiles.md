# Client device profiles

Proxy adjustment profiles correct the receiving side; client
profiles correct the transmitting side. A watch advertising at
lower TX power reports far larger Bermuda distances than a phone
beside it (Dec 16, 2026: watch 264 ft from attic, phone 20 ft,
same desk).

- Formulas: `constant_db` (default) — `tx_offset_db` positive =
  weaker client; corrected = reported x 10^(-offset/(10*n)),
  n=3. `power_law` — corrected = scale * reported ** exponent,
  for clients whose ratio genuinely changes with range.
- Galaxy Watch fit (Dec 17, 2026): 11 paired phone/watch
  same-room medians across Living Room, Kitchen, Master Bedroom
  (evening + overnight), office desk. Ratio median 12.6 =
  +33.0 dB; power-law exponent 1.003, log-RMSE 0.207 vs 0.217
  constant, leave-one-room-out constant won 3 of 4. Constant dB
  is correct: Bermuda distance is exponential in RSSI, so a
  constant TX-power difference is a constant ratio at all
  ranges. `fit_client_formula(pairs)` reproduces the comparison
  and only recommends power law on a clear win.
- Correction applies at feed time, before the debouncer's 90 ft
  far-censor. That ordering was the actual Master Bedroom
  defect: raw watch median 131 ft to the tablet was censored as
  absent before correction; corrected it is ~10 ft, phone
  scale. Stored calibration windows stay raw (capture inverts
  the transform), refit applies the current profile, and a
  profile change resets the device debounce bank.
- Matching: per-device override, then longest model substring,
  then kind (watch/phone/tablet inferred from device label).
- Bermuda area/distance entities are unchanged.
- Ground-truth labels fit per-client offsets from same-room
  medians (`fit_client_profiles`); apply is review-only and
  confounded with proxy offsets, so fit one side at a time.
- Setup: step 3, Client device profiles section, seed button.
