# AFK Session — Room triangulation extension

Status: ACTIVE
Started: Tue Dec 15, 2026, 22:12 EST
Expected return: unknown; Pete directed AFK mode with council confirmations until completed project.
Remote Control: unknown (Muse chat; conservative on irreversible actions)

## Pete's direction, verbatim
"Do deep research on algorithms for noise canceling our metrics, debounce, triangulation, etc. Figure out a format of file for our map. I have claude building a quest 3 app for generating 3d and 2d house layouts which I could teach whatever format you choose. Do deep investigation on how to narrow locations when mutliple distances are not available. Let me telly ou what rooms are connected so maybe room to room transitions can also be detected. Figure all this out, write the extension, install and test it, etc. Keep going in AFKmode using a council for confirmations or to answer questions until you have a completed project with high quality UI, interface revisions, wizards, workflows, automation integrations, sensors, etc"

Earlier same evening, verbatim: "Hmm, ok. So lets build ours as an extension that compliments bermuda and uses per-proxy debounced distnaces"

## Authorized
- Deep research, design, council decisions (medium tier), code, tests, UI/wizards/workflows/sensors/automation integration points in ~/workspace/irk-enrollment/
- Install and test in Pete's HA following existing IRK release pattern, with config backups before HA changes and verification after
- Publish release to pdrakeweb/ha-irk-enrollment following existing pattern (already public repo, prior releases authorized)
- Enable per-proxy Bermuda distance entities for tracked devices only

## Reserved / blocked without Pete
- Deleting data, force-push, credentials, purchases, messages to people, automations that change physical state (locks/doors/HVAC/power/water), enabling entities for untracked devices, dashboard changes outside IRK panel
- Room adjacency facts only Pete knows: asked Dec 15 22:12 EST; until answered, build adjacency as editable config with clearly marked placeholder/default graph, never present guessed adjacency as fact

## Work queue
1. Phase 2 build already running: governor 20261215-220953-room-triangulation-phase-2-bermuda-debou-9003 (debounced distances, calibration capture, shadow mode)
2. Deep research: noise cancellation/debounce, triangulation/classification, sparse-distance narrowing, transition detection
3. Map file format spec for Quest 3 layout app + sample + validator
4. Complete extension: UI revisions, wizards, workflows, sensors, automation integration, install, test
5. Council for medium decisions; log every decision; checkpoint progress to ~/workspace/.resume/room-triangulation-afk.md

Council: installed ~/workspace/custom-skills/council/SKILL.md
Ports: local servers only 45211-45220

## Pete expertise answers Tue Dec 15, 2026 22:46 EST, verbatim
"1. Room connections should be built in the app UI in a wizard or admin form. 2. Proxy spots should be assumed to be at the intersection of two rooms or in one room, same wizard can give those more precise locations. 3. All areas that are in HA should be supported with a subset selected in the wizard. 4. Figure out the possible sensors, etc and brainstorm possible automations someone might want and build all the underlying building blocks to make that possible."

Governing decisions:
1. Adjacency built/edited in UI wizard/admin form; wizard is source of truth, stored versioned, exportable in map format; no placeholder graph as fact.
2. Proxy location: intersection of two rooms OR in one room; same wizard gives precise locations (map coordinates when available).
3. All HA areas supported; wizard selects subset used for locating.
4. Brainstorm sensors/automations; build all underlying building blocks (sensors, events, services, device triggers/conditions, blueprints/examples). No physical-state automations live.
