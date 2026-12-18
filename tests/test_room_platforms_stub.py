"""HA-facing wiring tests with stubbed homeassistant modules.

No HA install exists in this environment, so these tests stub the
exact HA surface the integration imports and exercise: tracker tick
(heartbeat-gated absent, empty-tick diffusion, shadow payload),
rediscover disabled_by handling, wizard locating save, map
import/export, observation export redaction, sensor/event entity
behaviour, admin service registration + handlers, websocket command
registration, and entry setup platform forwarding.
"""

import asyncio
import enum
import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"


def _module(name, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


def _install_stubs():
    if "homeassistant" in sys.modules and getattr(
        sys.modules["homeassistant"], "_irk_stub", False
    ):
        return sys.modules["homeassistant"]

    # voluptuous stub
    class _Marker:
        def __init__(self, key, default=None):
            self.key = key
            self.default = default

        def __hash__(self):
            return hash(self.key)

        def __eq__(self, other):
            return isinstance(other, _Marker) and other.key == self.key

    _module(
        "voluptuous",
        Schema=lambda schema: schema,
        Required=lambda key, default=None: _Marker(key, default),
        Optional=lambda key, default=None: _Marker(key, default),
        In=lambda options: options,
        All=lambda *args: args,
        Coerce=lambda fn: fn,
        Range=lambda **kwargs: kwargs,
    )

    class EntityCategory(enum.Enum):
        CONFIG = "config"
        DIAGNOSTIC = "diagnostic"

    class UnitOfLength(enum.Enum):
        FEET = "ft"

    class UnitOfTime(enum.Enum):
        SECONDS = "s"

    class SupportsResponse(enum.Enum):
        NONE = "none"
        OPTIONAL = "optional"
        ONLY = "only"

    class DeviceEntryType(enum.Enum):
        SERVICE = "service"

    class RegistryEntryDisabler(enum.Enum):
        CONFIG_ENTRY = "config_entry"
        DEVICE = "device"
        INTEGRATION = "integration"
        USER = "user"

    class SensorDeviceClass(enum.Enum):
        DISTANCE = "distance"
        DURATION = "duration"
        ENUM = "enum"
        TIMESTAMP = "timestamp"

    class DeviceInfo(dict):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)

    class Entity:
        hass = None

        def async_write_ha_state(self):
            self.__dict__["_writes"] = self.__dict__.get("_writes", 0) + 1

    class SensorEntity(Entity):
        pass

    class EventEntity(Entity):
        def _trigger_event(self, event_type, data=None):
            self.__dict__.setdefault("_triggered", []).append(
                (event_type, data)
            )
            self._attr_event_type = event_type

    class Store:
        def __init__(self, hass, version, key):
            self.hass = hass
            self.key = key

        async def async_load(self):
            return self.hass._store_data.get(self.key)

        async def async_save(self, data):
            self.hass._store_data[self.key] = data

    class ServiceValidationError(Exception):
        pass

    ha = _module("homeassistant")
    ha._irk_stub = True
    ha.__path__ = []
    _module(
        "homeassistant.const",
        STATE_OFF="off", STATE_ON="on",
        STATE_UNAVAILABLE="unavailable", STATE_UNKNOWN="unknown",
        EntityCategory=EntityCategory, PERCENTAGE="%",
        UnitOfLength=UnitOfLength, UnitOfTime=UnitOfTime,
    )
    _module(
        "homeassistant.core",
        Event=object, HomeAssistant=object, ServiceCall=object,
        SupportsResponse=SupportsResponse,
        callback=lambda fn: fn,
    )
    _module(
        "homeassistant.config_entries",
        ConfigEntry=object, ConfigFlow=object, OptionsFlow=object,
    )
    _module(
        "homeassistant.exceptions",
        ServiceValidationError=ServiceValidationError,
    )
    helpers = _module("homeassistant.helpers")
    helpers.__path__ = []
    _module(
        "homeassistant.helpers.config_validation",
        config_entry_only_config_schema=lambda domain: {},
        string=str, boolean=bool,
    )
    _module(
        "homeassistant.helpers.device_registry",
        DeviceEntryType=DeviceEntryType, DeviceInfo=DeviceInfo,
        async_get=lambda hass: hass._device_registry,
    )
    _module(
        "homeassistant.helpers.entity_registry",
        RegistryEntryDisabler=RegistryEntryDisabler,
        async_get=lambda hass: hass._entity_registry,
    )
    _module(
        "homeassistant.helpers.aiohttp_client",
        async_get_clientsession=lambda hass: hass._http_session,
    )
    _module(
        "homeassistant.helpers.area_registry",
        async_get=lambda hass: hass._area_registry,
    )
    _module(
        "homeassistant.helpers.floor_registry",
        async_get=lambda hass: hass._floor_registry,
    )
    _module(
        "homeassistant.helpers.event",
        async_track_state_change_event=lambda hass, ids, cb: (lambda: None),
        async_track_time_interval=lambda hass, cb, delta: (lambda: None),
        async_call_later=lambda hass, delay, cb: (lambda: None),
    )
    _module("homeassistant.helpers.storage", Store=Store)
    _module("homeassistant.helpers.entity", Entity=Entity)
    admin_services = {}

    def async_register_admin_service(hass, domain, name, handler, **kwargs):
        admin_services[name] = (handler, kwargs)
        hass._admin_services = admin_services

    _module(
        "homeassistant.helpers.service",
        async_register_admin_service=async_register_admin_service,
    )
    _module("homeassistant.helpers.selector", selector=object)
    components = _module("homeassistant.components")
    components.__path__ = []
    _module(
        "homeassistant.components.sensor",
        SensorDeviceClass=SensorDeviceClass, SensorEntity=SensorEntity,
    )
    _module("homeassistant.components.event", EventEntity=EventEntity)

    registered_ws = []

    def websocket_command(schema):
        def decorator(fn):
            fn._ws_schema = schema
            return fn

        return decorator

    _module(
        "homeassistant.components.websocket_api",
        require_admin=lambda fn: fn,
        websocket_command=websocket_command,
        async_response=lambda fn: fn,
        async_register_command=lambda hass, fn: registered_ws.append(fn),
        ActiveConnection=object,
        _registered=registered_ws,
    )
    _module(
        "homeassistant.components.frontend",
        async_remove_panel=lambda hass, path: None,
    )
    _module(
        "homeassistant.components.panel_custom",
        async_register_panel=lambda *a, **k: asyncio.sleep(0),
        async_remove_panel=lambda hass, path: None,
    )
    _module(
        "homeassistant.components.http",
        StaticPathConfig=lambda *a, **k: SimpleNamespace(args=a, kwargs=k),
    )
    # Fake package so relative imports resolve without running the
    # real __init__ until a test explicitly imports it.
    package = types.ModuleType("irk_enrollment")
    package.__path__ = [str(_BASE)]
    sys.modules["irk_enrollment"] = package
    return ha


_install_stubs()
rt = importlib.import_module("irk_enrollment.room_tracking")
sensor_mod = importlib.import_module("irk_enrollment.sensor")
event_mod = importlib.import_module("irk_enrollment.event")
services_mod = importlib.import_module("irk_enrollment.services")
websocket_mod = importlib.import_module("irk_enrollment.websocket")
locating = importlib.import_module("irk_enrollment.locating_config")
calibration = importlib.import_module("irk_enrollment.calibration")


class FakeServices:
    def __init__(self):
        self.registered = {}

    def has_service(self, domain, name):
        return name in self.registered

    def async_register(self, domain, name, handler, schema=None):
        self.registered[name] = handler

    def async_remove(self, domain, name):
        self.registered.pop(name, None)

    async def async_call(self, *args, **kwargs):
        return None


class FakeHass:
    def __init__(self):
        self.data = {}
        self._store_data = {}
        self._states = {}
        self.states = SimpleNamespace(get=lambda eid: self._states.get(eid))
        self.bus_events = []
        self.bus = SimpleNamespace(
            async_fire=lambda name, payload: self.bus_events.append(
                (name, payload)
            ),
            async_listen=lambda name, cb: (lambda: None),
        )
        self.services = FakeServices()
        self.forwarded = []
        self.config_entries = SimpleNamespace(
            async_entries=lambda domain: [],
            async_forward_entry_setups=self._forward,
            async_unload_platforms=self._unload_platforms,
            async_reload=lambda entry_id: asyncio.sleep(0),
        )
        self.http = SimpleNamespace(
            async_register_static_paths=lambda paths: asyncio.sleep(0)
        )
        self._area_registry = SimpleNamespace(
            areas={
                "living_room": SimpleNamespace(
                    id="living_room", name="Living Room",
                    floor_id="main_floor",
                ),
                "kitchen": SimpleNamespace(
                    id="kitchen", name="Kitchen", floor_id="main_floor"
                ),
                "basement": SimpleNamespace(
                    id="basement", name="Basement",
                    floor_id="basement_floor",
                ),
            }
        )
        self._floor_registry = SimpleNamespace(
            floors={
                "main_floor": SimpleNamespace(
                    id="main_floor", name="Main", level=0
                ),
                "basement_floor": SimpleNamespace(
                    id="basement_floor", name="Basement", level=-1
                ),
            }
        )
        self._entity_registry = FakeEntityRegistry()
        self._device_registry = SimpleNamespace(
            devices={}, async_get=lambda device_id: None
        )

    async def _forward(self, entry, platforms):
        self.forwarded.append(list(platforms))
        return True

    async def _unload_platforms(self, entry, platforms):
        return True

    def async_create_task(self, coro):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return None
        return asyncio.ensure_future(coro)


class FakeEntityRegistry:
    def __init__(self):
        self.entries = {}
        self.updates = []

    def async_get(self, entity_id):
        return self.entries.get(entity_id)

    def async_update_entity(self, entity_id, disabled_by=None):
        self.updates.append((entity_id, disabled_by))
        if entity_id in self.entries:
            self.entries[entity_id].disabled_by = disabled_by


TABLET = "aa:bb:cc:dd:ee:01"
KITCHEN_PROXY = "aa:bb:cc:dd:ee:02"


def make_tracker():
    hass = FakeHass()
    devices = [
        {
            "_entry_id": "entry-1",
            "person_label": "Pete",
            "device_label": "Phone",
            "area": "Living Room",
            "_distance_entities": [
                {
                    "entity_id": "sensor.phone_distance_to_tablet",
                    "proxy_id": TABLET,
                    "proxy_name": "Tablet",
                },
                {
                    "entity_id": "sensor.phone_distance_to_kitchen",
                    "proxy_id": KITCHEN_PROXY,
                    "proxy_name": "Kitchen S10",
                },
            ],
        }
    ]
    manager = SimpleNamespace(_private_ble_devices=lambda: devices)
    tracker = rt.RoomTracker(hass, manager)
    manager.room_tracker = tracker
    # Calibration: 12 windows each room.
    for room, distances in (
        ("Living Room", {TABLET: 12, KITCHEN_PROXY: 20}),
        ("Kitchen", {TABLET: 14, KITCHEN_PROXY: 8}),
    ):
        tracker.calibration["sessions"].append(
            calibration.new_session(
                "entry-1", room, "spot",
                [{"ts": float(i * 5), "distances": dict(distances)}
                 for i in range(12)],
                "2026-12-15T22:00:00+00:00",
            )
        )
    tracker._proxy_names = {TABLET: "Tablet", KITCHEN_PROXY: "Kitchen S10"}
    tracker._device_proxies = {"entry-1": {TABLET, KITCHEN_PROXY}}
    tracker._refit("entry-1")
    return hass, manager, tracker


class TrackerTickTest(unittest.TestCase):
    def setUp(self):
        self.hass, self.manager, self.tracker = make_tracker()
        self.clock = [1000.0]
        self.epoch = [1_800_000_000.0]
        self._real_time = rt.time
        rt.time = SimpleNamespace(
            monotonic=lambda: self.clock[0],
            time=lambda: self.epoch[0],
        )

    def tearDown(self):
        rt.time = self._real_time

    def _tick(self, distances, seconds=5.0):
        self.clock[0] += seconds
        self.epoch[0] += seconds
        bank = self.tracker._banks.setdefault(
            "entry-1", rt.DebounceBank()
        )
        for proxy, feet in distances.items():
            bank.add(proxy, self.clock[0], feet)
            self.tracker._proxy_heartbeat[proxy] = self.clock[0]
            self.tracker._raw.setdefault("entry-1", {})[proxy] = (
                self.epoch[0], feet,
            )
            self.tracker._last_seen_epoch["entry-1"] = self.epoch[0]
        asyncio.run(self.tracker._async_tick(None))
        return self.tracker.shadow_for("entry-1")

    def test_tick_shadow_payload_and_confirmed_event(self):
        shadow = None
        for _ in range(16):
            shadow = self._tick({TABLET: 12, KITCHEN_PROXY: 20})
        self.assertTrue(shadow["shadow"])
        self.assertIn("living_room", shadow["belief"])
        self.assertEqual(shadow["classifier_room"], "Living Room")
        self.assertIn(shadow["status"], ("known", "between"))
        self.assertEqual(shadow["confirmed_room"], "Living Room")
        self.assertEqual(shadow["proxies_heard"], 2)
        self.assertEqual(shadow["nearest_proxy"], "Tablet")
        # Initial entered event mirrored on the bus, shadow-flagged.
        kinds = [p["event_kind"] for _, p in self.hass.bus_events]
        self.assertIn("entered", kinds)
        payload = self.hass.bus_events[0][1]
        self.assertTrue(payload["shadow"])
        self.assertEqual(payload["to_area_id"], "living_room")
        self.assertNotIn(TABLET, json.dumps(payload))
        self.assertNotIn("entry-1", json.dumps(payload))

        # Walk to the kitchen: sustained contrary evidence confirms
        # a transition event (min dwell 45 s of fake clock).
        for _ in range(24):
            shadow = self._tick({TABLET: 14, KITCHEN_PROXY: 8})
        self.assertEqual(shadow["confirmed_room"], "Kitchen")
        kinds = [p["event_kind"] for _, p in self.hass.bus_events]
        self.assertIn("transition", kinds)

    def test_empty_tick_absent_gated_by_heartbeat(self):
        for _ in range(16):
            self._tick({TABLET: 12, KITCHEN_PROXY: 20})
        # Proxies online, device silent past 180 s grace: absent
        # evidence accrues, belief leaves Living Room.
        for _ in range(80):
            self.clock[0] += 5
            self.epoch[0] += 5
            for proxy in (TABLET, KITCHEN_PROXY):
                self.tracker._proxy_heartbeat[proxy] = self.clock[0]
            asyncio.run(self.tracker._async_tick(None))
        shadow = self.tracker.shadow_for("entry-1")
        self.assertGreater(
            shadow["belief"].get("outside_or_unseen", 0), 0.3
        )
        self.assertNotEqual(shadow["status"], "known")

    def test_empty_tick_offline_diffuses_not_absent(self):
        for _ in range(16):
            shadow = self._tick({TABLET: 12, KITCHEN_PROXY: 20})
        living_before = shadow["belief"]["living_room"]
        # Heartbeat stale + no distances: diffusion only, outside
        # must not be declared from silence alone.
        self.tracker._banks["entry-1"] = rt.DebounceBank()
        self.tracker._proxy_heartbeat = {}
        for _ in range(24):
            self.clock[0] += 5
            self.epoch[0] += 5
            asyncio.run(self.tracker._async_tick(None))
        shadow = self.tracker.shadow_for("entry-1")
        self.assertLess(shadow["belief"]["living_room"], living_before)
        self.assertLess(shadow["belief"]["outside_or_unseen"], 0.7)

    def test_contradicted_confirmed_yields_to_classifier(self):
        # Confirmed Kitchen contradicted by belief (0.0001) while
        # the classifier publishes Office: last-known/display must
        # follow the classifier, not refresh the stale room.
        shadow = {
            "confirmed_room": "Kitchen",
            "confirmed_area_id": "kitchen",
            "classifier_room": "Office",
            "classifier_confidence": 0.62,
            "belief": {"kitchen": 0.0001, "office": 0.62},
            "bermuda_area": None,
            "data_age_seconds": 10.0,
            "nearest_proxy": "Office Proxy",
            "nearest_proxy_distance_ft": 1.5,
            "status": "between",
        }
        self.tracker._apply_last_known(
            "entry-1", shadow, self.epoch[0])
        self.assertEqual(shadow["display_room"], "Office")
        self.assertEqual(shadow["display_room_source"], "classifier")
        self.assertEqual(shadow["last_known_room"], "Office")
        self.assertAlmostEqual(
            shadow["last_known_confidence"], 0.62, places=3)

    def test_retained_offline_excluded_from_calibration_paths(self):
        for _ in range(16):
            self._tick({TABLET: 12, KITCHEN_PROXY: 20})
        # Tablet proxy goes offline; kitchen keeps reporting.
        # Advance past the debouncer stale window (180 s) and the
        # online heartbeat window (90 s) for the tablet only.
        self.tracker._proxy_heartbeat.pop(TABLET, None)
        shadow = None
        for _ in range(48):
            shadow = self._tick({KITCHEN_PROXY: 20})
        # Retained tablet reading is in classifier/display evidence.
        self.assertEqual(
            shadow["retained_offline_proxies"], ["Tablet"])
        self.assertIn(
            "Tablet",
            [r["proxy"] for r in shadow["debounced_distances"]],
        )
        # Observation log + collector: fresh only, no stale raw.
        record = self.tracker.observation_log.records()[-1]
        tablet_ref = locating.proxy_ref(TABLET)
        sighting = record["proxies"][tablet_ref]
        self.assertEqual(sighting["state"], "offline")
        self.assertIsNone(sighting["debounced_ft"])
        self.assertIsNone(sighting["raw_ft"])
        row = self.tracker.collector.rows()[-1]
        self.assertEqual(
            row["proxies"][tablet_ref]["state"], "offline")
        self.assertIsNone(
            row["proxies"][tablet_ref]["debounced_ft"])
        # Self-calibration receives fresh distances only.
        seen = {}

        async def record_self_cal(
                device, device_key, shadow_, distances, *args):
            seen["distances"] = dict(distances)

        self.tracker._async_self_calibration_tick = record_self_cal
        self._tick({KITCHEN_PROXY: 20})
        self.assertNotIn(TABLET, seen["distances"])
        # Guided/manual capture windows come from the bank
        # snapshot, never the merged retained set.
        self.tracker._capture = {
            "device_key": "entry-1",
            "device_keys": ["entry-1"],
            "windows": [],
            "windows_by_device": {},
            "next_sample_mono": 0.0,
            "started_mono": self.clock[0],
            "duration": 3600.0,
        }
        asyncio.run(
            self.tracker._async_capture_tick(self.clock[0]))
        window = self.tracker._capture["windows"][-1]
        self.assertNotIn(TABLET, window["distances"])
        self.tracker._capture = None

    def test_observation_export_redacted(self):
        for _ in range(4):
            self._tick({TABLET: 12, KITCHEN_PROXY: 20})
        export = self.tracker.export_observations()
        self.assertTrue(export["redacted"])
        self.assertGreater(export["summary"]["records"], 0)
        self.assertNotIn(TABLET, export["observations"])
        self.assertNotIn("entry-1", export["observations"])


class RediscoverTest(unittest.TestCase):
    def test_disabled_by_user_respected_rollback_recorded(self):
        hass, manager, tracker = make_tracker()
        hass._entity_registry.entries = {
            "sensor.phone_distance_to_tablet": SimpleNamespace(
                disabled_by="user"
            ),
            "sensor.phone_distance_to_kitchen": SimpleNamespace(
                disabled_by="integration"
            ),
        }
        tracker._rediscover()
        updates = dict(hass._entity_registry.updates)
        self.assertNotIn("sensor.phone_distance_to_tablet", updates)
        self.assertIn("sensor.phone_distance_to_kitchen", updates)
        self.assertEqual(
            tracker.enabled_entities,
            ["sensor.phone_distance_to_kitchen"],
        )
        self.assertEqual(len(tracker._user_disabled_entities), 1)


class WizardBackendTest(unittest.TestCase):
    def test_locating_save_validate_and_payload(self):
        hass, manager, tracker = make_tracker()
        payload = tracker.locating_payload()
        self.assertEqual(payload["selection_source"], "default")
        self.assertIn(
            "living_room", payload["effective_selected_area_ids"]
        )
        area_ids = {a["area_id"] for a in payload["areas"]}
        self.assertEqual(area_ids, {"living_room", "kitchen", "basement"})
        proxy_ids = {p["proxy_id"] for p in payload["proxies"]}
        self.assertEqual(
            proxy_ids, {locating.proxy_ref(TABLET),
                        locating.proxy_ref(KITCHEN_PROXY)}
        )
        self.assertNotIn(TABLET, json.dumps(payload))

        config = {
            "version": 1,
            "selected_area_ids": ["living_room", "kitchen", "basement"],
            "adjacency": [
                {"a": "living_room", "b": "kitchen", "type": "open",
                 "confirmed": True}
            ],
            "proxy_locations": [
                {"proxy_id": locating.proxy_ref(TABLET),
                 "mode": "intersection",
                 "room_ids": ["living_room", "kitchen"],
                 "x": 1.0, "y": 2.0, "z": 1.2}
            ],
        }
        saved = asyncio.run(tracker.async_save_locating_config(config))
        self.assertEqual(saved["selection_source"], "wizard")
        self.assertIsNotNone(saved["config"]["updated_at"])
        with self.assertRaises(ValueError):
            asyncio.run(
                tracker.async_save_locating_config(
                    {"selected_area_ids": ["nope"]}
                )
            )
        adjacency = tracker.get_adjacency()
        self.assertTrue(adjacency["edges"][0]["adjacent"])
        self.assertTrue(adjacency["unknown_pairs"])

    def test_scanner_alias_split_does_not_sink_calibrated_room(self):
        # Live Dec 17 2026: calibration heard the Attic gateway
        # under alias A; live ticks hear alias B (same name). The
        # phone 1.5 ft from the office proxy read unknown with
        # uniform belief because hearing alias B scored as a
        # near-impossible event for every calibrated room.
        hass, manager, tracker = make_tracker()
        attic_a = "aa:bb:cc:dd:ee:10"
        attic_b = "aa:bb:cc:dd:ee:13"
        tracker._proxy_names[attic_a] = "Attic Gateway"
        tracker._proxy_names[attic_b] = "Attic Gateway"
        tracker.calibration["sessions"] = []
        for room, distances in (
            ("Kitchen", {KITCHEN_PROXY: 6.5, attic_a: 13.8}),
            ("Living Room", {KITCHEN_PROXY: 20.0, attic_a: 25.0}),
        ):
            tracker.calibration["sessions"].append(
                calibration.new_session(
                    "entry-1", room, "center",
                    [{"ts": float(i * 5), "distances": dict(distances)}
                     for i in range(12)],
                    "2026-12-16T22:00:00+00:00",
                )
            )
        tracker.locating["selected_area_ids"] = [
            "kitchen", "living_room", "basement",
        ]
        tracker.locating["proxy_locations"] = [
            {"proxy_id": locating.proxy_ref(KITCHEN_PROXY),
             "mode": "room", "room_ids": ["kitchen"],
             "x": None, "y": None, "z": None},
            {"proxy_id": locating.proxy_ref(attic_b),
             "mode": "room", "room_ids": ["living_room"],
             "x": None, "y": None, "z": None},
        ]
        tracker._refit("entry-1")
        pid_map = tracker._canonical_pid_map()
        self.assertEqual(pid_map[attic_a], pid_map[attic_b])
        config, _ = tracker._effective_config()
        distances = tracker._canonicalize_distances(
            {KITCHEN_PROXY: 1.5, attic_b: 12.74}, pid_map)
        loglik, _model = tracker._log_likelihoods(
            "entry-1",
            ["kitchen", "living_room", "basement"],
            distances,
            set(distances),
            config,
        )
        self.assertGreater(loglik["kitchen"], loglik["basement"])
        self.assertGreater(loglik["kitchen"], loglik["living_room"])

    def test_duplicate_scanner_aliases_collapse_and_migrate(self):
        hass, manager, tracker = make_tracker()
        alias = "aa:bb:cc:dd:ee:99"
        tracker._proxy_names[alias] = "Kitchen  S10"
        tracker._proxy_heartbeat[KITCHEN_PROXY] = 100.0
        tracker.locating["proxy_locations"] = [{
            "proxy_id": locating.proxy_ref(alias), "mode": "room",
            "room_ids": ["kitchen"], "x": None, "y": None, "z": None,
        }]
        payload = tracker.locating_payload()
        self.assertEqual(
            [p["proxy"] for p in payload["proxies"]],
            ["Kitchen S10", "Tablet"],
        )
        kitchen = payload["proxies"][0]
        self.assertEqual(
            kitchen["proxy_id"], locating.proxy_ref(KITCHEN_PROXY)
        )
        self.assertEqual(kitchen["location"]["room_ids"], ["kitchen"])
        self.assertEqual(
            payload["config"]["proxy_locations"][0]["proxy_id"],
            locating.proxy_ref(KITCHEN_PROXY),
        )

    def test_alias_adjustment_migrates_to_canonical(self):
        # A profile saved under a stale scanner alias must stay
        # visible on the canonical proxy and survive a wizard save.
        hass, manager, tracker = make_tracker()
        alias = "aa:bb:cc:dd:ee:99"
        tracker._proxy_names[alias] = "Kitchen  S10"
        tracker._proxy_heartbeat[KITCHEN_PROXY] = 100.0
        tracker.locating["proxy_adjustment_profiles"] = [{
            "id": "atom", "name": "ATOM proxy", "rssi_offset_db": 34.0,
        }]
        tracker.locating["proxy_adjustments"] = [{
            "proxy_id": locating.proxy_ref(alias),
            "profile_id": "atom", "rssi_offset_override_db": None,
        }]
        payload = tracker.locating_payload()
        kitchen = payload["proxies"][0]
        self.assertEqual(
            kitchen["proxy_id"], locating.proxy_ref(KITCHEN_PROXY))
        self.assertEqual(kitchen["adjustment"]["profile_id"], "atom")
        self.assertEqual(kitchen["effective_offset_db"], 34.0)
        self.assertEqual(
            payload["config"]["proxy_adjustments"][0]["proxy_id"],
            locating.proxy_ref(KITCHEN_PROXY),
        )
        saved = asyncio.run(
            tracker.async_save_locating_config(payload["config"]))
        self.assertEqual(
            saved["config"]["proxy_adjustments"][0]["proxy_id"],
            locating.proxy_ref(KITCHEN_PROXY),
        )

    def test_saved_undiscovered_proxy_preserved_on_save(self):
        # A saved placement/adjustment for a proxy whose entities
        # disappeared must not make every wizard save fail; a
        # brand-new unknown proxy is still rejected.
        hass, manager, tracker = make_tracker()
        saved_ref = locating.proxy_ref("11:22:33:44:55:66")
        tracker.locating["proxy_locations"] = [{
            "proxy_id": saved_ref, "mode": "room",
            "room_ids": ["kitchen"], "x": None, "y": None, "z": None,
        }]
        tracker.locating["proxy_adjustments"] = [{
            "proxy_id": saved_ref, "profile_id": None,
            "rssi_offset_override_db": 7.0,
        }]
        config = {
            "version": 1,
            "selected_area_ids": ["living_room", "kitchen", "basement"],
            "adjacency": [],
            "proxy_locations": tracker.locating["proxy_locations"],
            "proxy_adjustments": tracker.locating["proxy_adjustments"],
        }
        saved = asyncio.run(tracker.async_save_locating_config(config))
        self.assertEqual(
            saved["config"]["proxy_locations"][0]["proxy_id"], saved_ref)
        self.assertEqual(
            saved["config"]["proxy_adjustments"][0]
            ["rssi_offset_override_db"], 7.0)
        config["proxy_locations"] = [{
            "proxy_id": locating.proxy_ref("22:33:44:55:66:77"),
            "mode": "room", "room_ids": ["kitchen"],
            "x": None, "y": None, "z": None,
        }]
        with self.assertRaises(ValueError):
            asyncio.run(tracker.async_save_locating_config(config))

    def test_map_export_import_dry_run_and_apply(self):
        hass, manager, tracker = make_tracker()
        asyncio.run(
            tracker.async_save_locating_config(
                {
                    "selected_area_ids": [
                        "living_room", "kitchen", "basement"
                    ],
                    "adjacency": [
                        {"a": "living_room", "b": "kitchen",
                         "type": "open", "confirmed": True}
                    ],
                    "proxy_locations": [],
                }
            )
        )
        exported = tracker.export_map()
        self.assertEqual(exported["source"], "wizard")
        dry = asyncio.run(
            tracker.async_import_map(exported["map_json"], dry_run=True)
        )
        self.assertFalse(dry["applied"])
        self.assertIn("rooms_added", dry["diff"])
        applied = asyncio.run(
            tracker.async_import_map(exported["map_json"], dry_run=False)
        )
        self.assertTrue(applied["applied"])
        self.assertIsNotNone(tracker.house_map)
        self.assertEqual(tracker.export_map()["source"], "stored")
        with self.assertRaises(ValueError):
            asyncio.run(tracker.async_import_map("not json"))


class EntityTest(unittest.TestCase):
    def _shadow(self, **overrides):
        shadow = {
            "classifier_room": "Living Room",
            "classifier_confidence": 0.80,
            "classifier_runner_up": "Kitchen",
            "classifier_model": "hmm_bayes",
            "classifier_agrees": True,
            "confirmed_room": "Living Room",
            "confirmed_area_id": "living_room",
            "best_area_id": "living_room",
            "runner_up_area_id": "kitchen",
            "floor": "Main",
            "floor_id": "main_floor",
            "status": "known",
            "credible_rooms": ["Living Room"],
            "credible_set": ["living_room"],
            "effective_rooms": 1.2,
            "entropy": 0.2,
            "nearest_proxy": "Tablet",
            "nearest_proxy_distance_ft": 12.0,
            "proxies_heard": 2,
            "proxies_online": 2,
            "last_seen": "2026-12-15T22:00:00+00:00",
            "calibration_status": "collecting",
            "calibration_windows": 24,
            "data_age_seconds": 4.0,
            "bermuda_area": "Living Room",
        }
        shadow.update(overrides)
        return shadow

    def test_sensors_values_unique_ids_quantization(self):
        hass, manager, tracker = make_tracker()
        device = tracker.tracked_devices()[0]
        entities = {
            spec[0]: sensor_mod.RoomSensor(tracker, device, spec)
            for spec in sensor_mod._SENSORS
        }
        self.assertEqual(
            set(entities),
            {"room", "confirmed_room", "room_confidence", "floor",
             "room_status", "nearest_proxy", "nearest_proxy_distance",
             "proxies_heard", "last_seen", "runner_up_room",
             "calibration_status", "data_age"},
        )
        for entity in entities.values():
            self.assertTrue(entity._attr_unique_id.startswith("irk_room_"))
            self.assertNotIn("entry-1", entity._attr_unique_id)
            entity.hass = hass
            entity._apply(self._shadow(), None, force=True)
        self.assertEqual(entities["room"]._attr_native_value, "Living Room")
        self.assertEqual(entities["room_confidence"]._attr_native_value, 80)
        self.assertEqual(entities["floor"]._attr_native_value, "Main")
        self.assertEqual(entities["room_status"]._attr_native_value, "known")
        self.assertTrue(
            entities["room"]._attr_extra_state_attributes["shadow"]
        )
        # Confidence quantization: +1 point does not rewrite, +5 does.
        confidence = entities["room_confidence"]
        writes = confidence.__dict__["_writes"]
        confidence._apply(
            self._shadow(classifier_confidence=0.81), None
        )
        self.assertEqual(confidence.__dict__["_writes"], writes)
        confidence._apply(
            self._shadow(classifier_confidence=0.85), None
        )
        self.assertEqual(confidence.__dict__["_writes"], writes + 1)
        self.assertEqual(confidence._attr_native_value, 85)

    def test_event_entity_trigger(self):
        hass, manager, tracker = make_tracker()
        device = tracker.tracked_devices()[0]
        entity = event_mod.RoomTransitionEvent(tracker, device)
        entity.hass = hass
        entity._apply(self._shadow(), None)
        self.assertNotIn("_triggered", entity.__dict__)
        entity._apply(
            self._shadow(),
            {"event_kind": "transition", "to_room": "Kitchen",
             "shadow": True},
        )
        self.assertEqual(
            entity.__dict__["_triggered"][0][0], "transition"
        )


class ServicesWebsocketSetupTest(unittest.TestCase):
    def test_services_admin_and_handlers(self):
        hass, manager, tracker = make_tracker()
        hass.data["irk_enrollment"] = {"entry-x": manager}
        asyncio.run(services_mod.async_setup_services(hass))
        expected = {
            "start_calibration", "stop_calibration",
            "delete_calibration_session", "refit_classifier",
            "import_map", "export_map", "set_adjacency",
            "get_adjacency", "get_room_state", "export_observations",
        }
        self.assertTrue(expected <= set(hass._admin_services))
        handler, kwargs = hass._admin_services["get_room_state"]
        result = asyncio.run(handler(SimpleNamespace(data={})))
        self.assertTrue(result["shadow"])
        self.assertEqual(len(result["devices"]), 1)
        handler, _ = hass._admin_services["set_adjacency"]
        result = asyncio.run(
            handler(
                SimpleNamespace(
                    data={
                        "area_a": "living_room", "area_b": "kitchen",
                        "adjacent": True, "edge_type": "open",
                    }
                )
            )
        )
        self.assertTrue(result["edges"][0]["adjacent"])
        handler, _ = hass._admin_services["export_observations"]
        result = asyncio.run(
            handler(SimpleNamespace(data={"format": "jsonl"}))
        )
        self.assertTrue(result["redacted"])

    def test_websocket_commands_registered(self):
        hass, manager, tracker = make_tracker()
        hass.data["irk_enrollment"] = {"entry-x": manager}
        websocket_mod.async_register_websocket(hass)
        types_registered = set()
        for fn in sys.modules[
            "homeassistant.components.websocket_api"
        ]._registered:
            schema = getattr(fn, "_ws_schema", {})
            for marker, value in schema.items():
                if getattr(marker, "key", None) == "type":
                    types_registered.add(value)
        for command in (
            "irk_enrollment/locating",
            "irk_enrollment/locating_save",
            "irk_enrollment/map_export",
            "irk_enrollment/map_import",
            "irk_enrollment/room_state",
            "irk_enrollment/proxy_health",
            "irk_enrollment/locations",
            "irk_enrollment/calibration",
            "irk_enrollment/guided",
            "irk_enrollment/guided_start",
            "irk_enrollment/guided_action",
            "irk_enrollment/guided_thresholds",
            "irk_enrollment/guided_export",
        ):
            self.assertIn(command, types_registered)
        # Locating handler returns the wizard payload.
        connection = SimpleNamespace(
            results=[],
            send_result=lambda msg_id, payload: connection.results.append(
                payload
            ),
            send_error=lambda *a: None,
        )
        asyncio.run(
            websocket_mod.ws_locating(
                hass, connection, {"id": 1, "type": "irk_enrollment/locating"}
            )
        )
        self.assertIn("areas", connection.results[0])
        self.assertIn("proxies", connection.results[0])

    def test_entry_setup_forwards_platforms(self):
        integration = importlib.import_module("irk_enrollment.__init__")
        hass = FakeHass()
        entry = SimpleNamespace(
            entry_id="entry-x",
            options={},
            data={},
            async_on_unload=lambda cb: None,
            add_update_listener=lambda cb: (lambda: None),
        )
        self.assertTrue(
            asyncio.run(integration.async_setup_entry(hass, entry))
        )
        self.assertEqual(hass.forwarded, [["sensor", "event"]])
        self.assertIn("start_ceremony", hass.services.registered)
        self.assertTrue(
            asyncio.run(integration.async_unload_entry(hass, entry))
        )


class GuidedTrackerTest(unittest.TestCase):
    def setUp(self):
        self.hass, self.manager, self.tracker = make_tracker()
        self.clock = [1000.0]
        self.epoch = [1_800_000_000.0]
        self._real_time = rt.time
        rt.time = SimpleNamespace(
            monotonic=lambda: self.clock[0],
            time=lambda: self.epoch[0],
        )
        self.tracker.locating = locating.validate_locating_config({
            "version": 1,
            "selected_area_ids": ["kitchen", "living_room"],
            "adjacency": [{
                "a": "kitchen", "b": "living_room",
                "type": "open", "confirmed": True,
            }],
            "proxy_locations": [],
            "updated_at": "2026-12-16T12:00:00+00:00",
        })
        bank = self.tracker._banks.setdefault("entry-1", rt.DebounceBank())
        bank.add(TABLET, self.clock[0], 12)
        bank.add(KITCHEN_PROXY, self.clock[0], 20)
        self.tracker._shadow["entry-1"] = {
            "proxies_heard": 2,
            "confirmed_area_id": "kitchen",
            "belief": {"kitchen": 0.9, "living_room": 0.1},
            "credible_set": ["kitchen"],
            "status": "known",
            "nearest_proxy": "Tablet",
            "last_seen": "2026-12-16T12:00:00+00:00",
            "data_age_seconds": 1,
        }

    def tearDown(self):
        rt.time = self._real_time

    def _advance(self, seconds):
        self.clock[0] += seconds
        self.epoch[0] += seconds

    def test_guided_calibration_sequence_transit_excluded_and_resume(self):
        before = len(self.tracker.calibration["sessions"])
        payload = asyncio.run(self.tracker.async_start_guided({
            "run_type": "calibration",
            "device_index": 0,
            "area_ids": ["kitchen", "living_room"],
            "spots": ["center"],
            "duration_seconds": 15,
            "settle_seconds": 0,
            "carry": "pocket",
            "door": "closed",
            "pass_label": "Pass A",
        }))
        run = payload["active_run"]
        self.assertEqual(run["phase"], "move")
        self.assertNotIn("entry-1", json.dumps(payload))
        # Transit records nothing and manual capture conflicts.
        asyncio.run(self.tracker._async_guided_tick(self.clock[0], self.epoch[0]))
        self.assertEqual(len(self.tracker.calibration["sessions"]), before)
        with self.assertRaises(ValueError):
            asyncio.run(self.tracker.async_start_capture(0, "Kitchen", "manual", 15))

        payload = asyncio.run(
            self.tracker.async_guided_action({"action": "arrived"})
        )
        self.assertEqual(payload["active_run"]["phase"], "settle")
        asyncio.run(self.tracker._async_guided_tick(self.clock[0], self.epoch[0]))
        self.assertEqual(self.tracker._active_guided_run()["phase"], "capture")
        for _ in range(3):
            self._advance(5)
            asyncio.run(self.tracker._async_capture_tick(self.clock[0]))
        asyncio.run(self.tracker._async_guided_tick(self.clock[0], self.epoch[0]))
        run = self.tracker._active_guided_run()
        self.assertEqual(run["phase"], "result")
        self.assertEqual(run["items"][0]["status"], "done")
        self.assertGreaterEqual(run["items"][0]["windows"], 3)
        session = self.tracker.calibration["sessions"][-1]
        self.assertEqual(session["metadata"]["carry"], "pocket")
        self.assertEqual(session["metadata"]["door"], "closed")
        self.assertEqual(session["metadata"]["pass_label"], "Pass A")

        payload = asyncio.run(
            self.tracker.async_guided_action({"action": "continue"})
        )
        self.assertEqual(payload["active_run"]["current_item"]["room"], "Living Room")
        payload = asyncio.run(
            self.tracker.async_guided_action({"action": "pause"})
        )
        self.assertEqual(payload["active_run"]["status"], "paused")
        # Persisted paused run survives a tracker reload (HA restart).
        self.hass._store_data["irk_enrollment.guided"] = self.tracker.guided
        reloaded = rt.RoomTracker(self.hass, self.manager)
        asyncio.run(reloaded.async_load())
        self.assertEqual(reloaded._active_guided_run()["status"], "paused")
        self.assertEqual(reloaded._active_guided_run()["phase"], "paused")

        asyncio.run(self.tracker.async_guided_action({"action": "resume"}))
        payload = asyncio.run(
            self.tracker.async_guided_action({"action": "skip"})
        )
        self.assertIsNone(payload["active_run"])
        self.assertEqual(payload["recent_runs"][0]["status"], "completed")

    def test_guided_transition_labels_scoring_and_export_redaction(self):
        payload = asyncio.run(self.tracker.async_start_guided({
            "run_type": "transition",
            "device_index": 0,
            "start_area_id": "kitchen",
            "dwell_seconds": 10,
            "carry": "pocket",
            "door": "as_found",
            "pass_label": "Pass A",
            "repeat_reverse": False,
        }))
        self.assertEqual(payload["active_run"]["phase"], "start_dwell")
        asyncio.run(self.tracker._async_guided_tick(self.clock[0], self.epoch[0]))
        self._advance(10)
        asyncio.run(self.tracker._async_guided_tick(self.clock[0], self.epoch[0]))
        self.assertEqual(self.tracker._active_guided_run()["phase"], "walk")
        asyncio.run(self.tracker.async_guided_action({"action": "threshold"}))
        self._advance(5)
        self.tracker._shadow["entry-1"].update({
            "confirmed_area_id": "living_room",
            "belief": {"kitchen": 0.2, "living_room": 0.8},
            "credible_set": ["living_room"],
        })
        asyncio.run(self.tracker._async_guided_tick(self.clock[0], self.epoch[0]))
        asyncio.run(self.tracker.async_guided_action({"action": "arrived"}))
        asyncio.run(self.tracker._async_guided_tick(self.clock[0], self.epoch[0]))
        self._advance(10)
        asyncio.run(self.tracker._async_guided_tick(self.clock[0], self.epoch[0]))
        run = self.tracker._active_guided_run()
        self.assertEqual(run["phase"], "result")
        self.assertEqual(run["items"][0]["latency_seconds"], 5.0)
        self.assertTrue(any(
            sample["truth_area_id"] is None for sample in run["samples"]
        ))
        payload = asyncio.run(
            self.tracker.async_guided_action({"action": "continue"})
        )
        self.assertIsNone(payload["active_run"])
        score = payload["recent_runs"][0]["score"]
        self.assertEqual(
            score["metrics"]["transition_latency_median_seconds"], 5.0
        )
        exported = self.tracker.export_guided()["guided_json"]
        self.assertNotIn("entry-1", exported)
        self.assertNotIn(TABLET, exported)
        self.assertIn("threshold_crossed", exported)

    def test_guided_transition_blocked_without_confirmed_edges(self):
        self.tracker.locating["adjacency"] = []
        with self.assertRaises(ValueError):
            asyncio.run(self.tracker.async_start_guided({
                "run_type": "transition",
                "device_index": 0,
                "start_area_id": "kitchen",
            }))
        payload = self.tracker.guided_payload()
        self.assertEqual(payload["prechecks"]["confirmed_edges"], 0)
        self.assertEqual(payload["prechecks"]["unknown_pairs"], 1)


class ProxyHealthAllBleTest(unittest.TestCase):
    def test_stationary_devices_count_not_stale(self):
        hass, manager, tracker = make_tracker()
        basement = "00:e0:4c:43:c0:d4"
        barn = "3c:8a:1f:86:84:20"
        tracker._proxy_names = {
            basement: "Basement Bluetooth Adapter",
            barn: "Barn Bluetooth Gateway",
        }
        tracker._proxy_heartbeat = {}
        tracker._scanner_snapshot = lambda: [
            {"source": basement, "devices": {"cc:b5:4c:42:4d:72": 995.0}, "last_stamp": 995.0},
            {"source": "3c:8a:1f:86:84:22", "devices": {"aa:bb:cc:dd:ee:99": 990.0}, "last_stamp": 990.0},
        ]
        real_time = rt.time
        rt.time = SimpleNamespace(monotonic=lambda: 1000.0, time=lambda: 0.0)
        try:
            tracker._async_ble_advertisement(
                SimpleNamespace(source=basement, address="cc:b5:4c:42:4d:72", time=995.0),
                None,
            )
            tracker._async_ble_advertisement(
                SimpleNamespace(source=barn, address="aa:bb:cc:dd:ee:99", time=990.0),
                None,
            )
            rows = {r["proxy"]: r for r in tracker.proxy_health_payload()["proxies"]}
        finally:
            rt.time = real_time
        for name, age in (
            ("Basement Bluetooth Adapter", 5.0),
            ("Barn Bluetooth Gateway", 10.0),
        ):
            row = rows[name]
            self.assertTrue(row["connected"])
            self.assertTrue(row["online"])
            self.assertEqual(row["heartbeat_state"], "connected")
            self.assertEqual(row["last_ble_advertisement_age_s"], age)
            self.assertIsNone(row["last_tracked_device_age_s"])
            self.assertEqual(row["ble_devices_heard"], 1)
            self.assertEqual(row["tracked_devices_heard"], 0)
            self.assertEqual(row["online_basis"], "scanner_connection")
            # No debouncer for this proxy: unknown, not 0/0/0.
            self.assertIsNone(row["accepted"])
            self.assertNotIn("stale", json.dumps(row))

    def test_unknown_connection_and_no_ble_channel_stay_unknown(self):
        hass, manager, tracker = make_tracker()
        proxy = "00:e0:4c:43:c0:d4"
        tracker._proxy_names = {proxy: "Basement"}
        tracker._proxy_heartbeat = {}
        tracker._ble_last_advertisement = {}
        tracker._ble_devices = {}
        tracker._ble_callback_unsub = None
        tracker._scanner_snapshot = lambda: None
        real_time = rt.time
        rt.time = SimpleNamespace(monotonic=lambda: 1000.0, time=lambda: 0.0)
        try:
            row = tracker.proxy_health_payload()["proxies"][0]
        finally:
            rt.time = real_time
        self.assertIsNone(row["connected"])
        self.assertIsNone(row["online"])
        self.assertEqual(row["online_basis"], "unknown")
        self.assertIsNone(row["ble_devices_heard"])
        self.assertIsNone(row["devices_heard"])
        self.assertEqual(row["sighting_state"], "unknown")

    def test_disconnected_keeps_recent_ble_separate(self):
        hass, manager, tracker = make_tracker()
        proxy = "00:e0:4c:43:c0:d4"
        tracker._proxy_names = {proxy: "Basement"}
        tracker._proxy_heartbeat = {proxy: 900.0}
        tracker._ble_last_advertisement = {proxy: 995.0}
        tracker._ble_devices = {proxy: {"abc123": 995.0}}
        tracker._scanner_snapshot = lambda: []
        real_time = rt.time
        rt.time = SimpleNamespace(monotonic=lambda: 1000.0, time=lambda: 0.0)
        try:
            row = tracker.proxy_health_payload()["proxies"][0]
        finally:
            rt.time = real_time
        self.assertFalse(row["connected"])
        self.assertFalse(row["online"])
        self.assertEqual(row["last_ble_advertisement_age_s"], 5.0)
        self.assertEqual(row["last_tracked_device_age_s"], 100.0)
        self.assertEqual(row["ble_devices_heard"], 1)

    def test_alias_with_debouncers_supplies_counts(self):
        hass, manager, tracker = make_tracker()
        fresh = "00:e0:4c:43:c0:d4"   # heartbeat alias, no bank
        counted = "00:e0:4c:43:c0:d6"  # same name, has debouncer
        tracker._proxy_names = {fresh: "Basement", counted: "Basement"}
        tracker._proxy_heartbeat = {fresh: 999.0}
        debouncer = SimpleNamespace(
            accepted=7, rejected=2, censored_far=1,
            last_accepted_ts=998.0, value=lambda now: 6.0,
        )
        tracker._banks = {
            "entry-1": SimpleNamespace(
                get=lambda pid: debouncer if pid == counted else None
            )
        }
        tracker._scanner_snapshot = lambda: [
            {"source": fresh, "devices": {}, "last_stamp": None}
        ]
        real_time = rt.time
        rt.time = SimpleNamespace(monotonic=lambda: 1000.0, time=lambda: 0.0)
        try:
            rows = tracker.proxy_health_payload()["proxies"]
        finally:
            rt.time = real_time
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["accepted"], 7)
        self.assertEqual(rows[0]["rejected"], 2)
        self.assertEqual(rows[0]["tracked_devices_heard"], 1)


if __name__ == "__main__":
    unittest.main()
