"""Wizard performs the dual-mode capture switch (v0.22.0)."""

import asyncio
import importlib
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_room_platforms_stub as stub  # noqa: E402  (installs HA stubs)

_BASE = Path(__file__).resolve().parents[1] / "custom_components/irk_enrollment"
_spec = importlib.util.spec_from_file_location(
    "irk_enrollment", _BASE / "__init__.py",
    submodule_search_locations=[str(_BASE)],
)
manager_mod = importlib.util.module_from_spec(_spec)
sys.modules["irk_enrollment"] = manager_mod
_spec.loader.exec_module(manager_mod)
core = importlib.import_module("irk_enrollment.core")

MODE = "sensor.office_irk_capture_firmware_mode"
TOGGLE = "button.office_irk_capture_toggle_capture_window"
ADV = "switch.irk_capture_ble_advertising"
PROFILE = "select.irk_capture_ble_profile"


class ActionMatrixTest(unittest.TestCase):
    def test_matrix(self):
        a = core.station_switch_action
        self.assertEqual(a("proxy", False, True), "press_toggle")
        self.assertEqual(a("proxy", False, False), "fail_no_toggle")
        self.assertEqual(a("capture", True, True), "ready")
        self.assertEqual(a("capture", False, True), "turn_advertising_on")
        self.assertEqual(a("capture", None, True), "wait")
        self.assertEqual(
            a("capture", False, True, profile_ready=False), "set_profile")
        self.assertEqual(a("unavailable", None, True), "wait")
        self.assertEqual(a(None, True, False), "ready")
        self.assertEqual(a(None, False, False), "legacy")


class RecordingServices(stub.FakeServices):
    def __init__(self, hass):
        super().__init__()
        self.hass = hass
        self.calls = []

    async def async_call(self, domain, name, data=None, blocking=False):
        self.calls.append((domain, name, data))
        eid = (data or {}).get("entity_id")
        if domain == "button" and name == "press":
            mode = self.hass._states[MODE].state
            self.hass._states[MODE] = SimpleNamespace(
                state="capture" if mode == "proxy" else "proxy")
            if mode == "proxy":
                self.hass._states[PROFILE] = SimpleNamespace(
                    state="Heart Sensor")
                self.hass._states[ADV] = SimpleNamespace(state="off")
        elif domain == "switch" and name == "turn_on":
            self.hass._states[ADV] = SimpleNamespace(state="on")
        elif domain == "switch" and name == "turn_off":
            self.hass._states[ADV] = SimpleNamespace(state="off")
        elif domain == "select":
            self.hass._states[PROFILE] = SimpleNamespace(
                state=data["option"])


def make_manager(mode="proxy", with_toggle=True, advertising="off"):
    hass = stub.FakeHass()
    hass.services = RecordingServices(hass)
    hass._states = {
        MODE: SimpleNamespace(state=mode),
        ADV: SimpleNamespace(state=advertising),
    }
    reg = hass._entity_registry
    for eid in [ADV, MODE] + ([TOGGLE] if with_toggle else []):
        reg.entries[eid] = SimpleNamespace(
            entity_id=eid, device_id="station-1", disabled=False)
    entry = SimpleNamespace(
        entry_id="entry-1", data={}, options={})
    manager = manager_mod.EnrollmentManager(hass, entry)
    return hass, manager


class WizardSwitchTest(unittest.TestCase):
    def setUp(self):
        self._poll = manager_mod.STATION_WAIT_POLL_SECONDS
        manager_mod.STATION_WAIT_POLL_SECONDS = 0.01

    def tearDown(self):
        manager_mod.STATION_WAIT_POLL_SECONDS = self._poll

    def test_proxy_mode_presses_toggle_and_advertises(self):
        async def run():
            hass, manager = make_manager()
            await manager.async_start_ceremony("Pete", "Watch",
                                               "Heart Sensor")
            await manager._station_wait_task
            return hass, manager
        hass, manager = asyncio.run(run())
        calls = [(d, n) for d, n, _ in hass.services.calls]
        self.assertIn(("button", "press"), calls)
        self.assertIn(("switch", "turn_on"), calls)
        self.assertFalse(manager.waiting_for_station)
        self.assertEqual(hass._states[MODE].state, "capture")
        self.assertEqual(hass._states[ADV].state, "on")
        self.assertEqual(manager.status_payload()["firmware_mode"],
                         "capture")

    def test_proxy_without_toggle_fails_fast(self):
        async def run():
            hass, manager = make_manager(with_toggle=False)
            with self.assertRaisesRegex(ValueError, "press the station"):
                await manager.async_start_ceremony(
                    "Pete", "Watch", "Heart Sensor")
            self.assertIsNone(manager.pending)
        asyncio.run(run())

    def test_unavailable_station_fails_fast(self):
        async def run():
            hass, manager = make_manager(mode="unavailable",
                                         advertising="unavailable")
            with self.assertRaisesRegex(ValueError, "unavailable"):
                await manager.async_start_ceremony(
                    "Pete", "Watch", "Heart Sensor")
            self.assertIsNone(manager.pending)
        asyncio.run(run())

    def test_already_capture_advertising_no_press(self):
        async def run():
            hass, manager = make_manager(mode="capture",
                                         advertising="on")
            hass._states[PROFILE] = SimpleNamespace(
                state="Heart Sensor")
            await manager.async_start_ceremony("Pete", "Watch",
                                               "Heart Sensor")
            return hass, manager
        hass, manager = asyncio.run(run())
        self.assertEqual(hass.services.calls, [])
        self.assertFalse(manager.waiting_for_station)

    def test_stop_returns_wizard_switched_station_to_proxy(self):
        async def run():
            hass, manager = make_manager()
            await manager.async_start_ceremony("Pete", "Watch",
                                               "Heart Sensor")
            await manager._station_wait_task
            await manager.async_stop_ceremony()
            return hass, manager
        hass, manager = asyncio.run(run())
        self.assertEqual(hass._states[MODE].state, "proxy")
        presses = [c for c in hass.services.calls
                   if c[0] == "button" and c[1] == "press"]
        self.assertEqual(len(presses), 2)


if __name__ == "__main__":
    unittest.main()


class MappingRegistryTest(unittest.TestCase):
    """Live HA registry.entities is mapping-like, not a dict."""

    def test_sibling_discovery_with_mapping_entities(self):
        hass, manager = make_manager()
        reg = hass._entity_registry
        entries = dict(reg.entries)

        class MappingLike:
            def __iter__(self):
                return iter(entries)  # keys, like HA

            def values(self):
                return entries.values()

            def __bool__(self):
                return True

        reg.entities = MappingLike()
        self.assertEqual(manager.firmware_mode_sensor, MODE)
        self.assertEqual(manager.capture_toggle_button, TOGGLE)
        self.assertEqual(manager._firmware_mode(), "proxy")


class RegistryFallbackTest(unittest.TestCase):
    def test_unique_suffix_fallback_without_device_match(self):
        hass, manager = make_manager()
        reg = hass._entity_registry
        # Advertising switch on a different/unknown device.
        reg.entries[ADV] = SimpleNamespace(
            entity_id=ADV, device_id="other-device", disabled=False)
        self.assertEqual(manager.firmware_mode_sensor, MODE)
        self.assertEqual(manager.capture_toggle_button, TOGGLE)
