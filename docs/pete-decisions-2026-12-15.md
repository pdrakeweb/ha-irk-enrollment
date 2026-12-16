# Pete decisions — 2026-12-15 22:46 EST

Verbatim: "1. Room connections should be built in the app UI in a wizard or admin form. 2. Proxy spots should be assumed to be at the intersection of two rooms or in one room, same wizard can give those more precise locations. 3. All areas that are in HA should be supported with a subset selected in the wizard. 4. Figure out the possible sensors, etc and brainstorm possible automations someone might want and build all the underlying building blocks to make that possible."

## Applied
- Adjacency: UI wizard/admin form is source of truth; stored versioned in HA storage; exportable/importable in irk-house-map format; unknown pairs stay unknown; placeholder graph never presented as fact.
- Proxy location: mode `room` (one room) or `intersection` (two rooms); wizard optional precise x/y/z (map coordinates when available). Tablet defaults to intersection living room/kitchen only when Pete confirms in wizard.
- Areas: all HA areas supported; wizard selects locating subset; classifier states = selected subset + outside_or_unseen.
- Sensors/automations: brainstorm in docs/sensor-automation-brainstorm.md + docs/automation-examples.md; building blocks = sensors, event entity, bus events, services, device triggers/conditions where clean, blueprints/examples. No physical-state automations created live; shadow until calibration + walk test + Pete promotion.
