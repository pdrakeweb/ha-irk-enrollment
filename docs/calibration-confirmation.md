# Calibration confirmation mode

Default off. Enable in panel Notifications > Calibration
confirmation and pick notify targets (phone/watch/tablet).

Prompt: "Are you in room X?" Actions Center / Corner / Edge /
NA / No. Center/Corner/Edge records a ground-truth label
(room + spot, source confirmation). No records a negative.
NA and timeout (10 min, no answer) are discarded.

Guards: stable fix dwell 120 s, confidence 0.35-0.95, data age
<=60 s, per-room cooldown >=60 min persisted across restarts,
global cooldown 60 min, max 6 prompts/day, quiet 22:00-07:00,
one pending prompt at a time.
