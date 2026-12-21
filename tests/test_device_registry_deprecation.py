"""HA 2026.12 device-registry deprecation regression tests (v0.23.3).

A device belongs to a single config entry. Reading the deprecated
``DeviceEntry.config_entries`` compatibility property runs
deprecation frame inspection on every access; the room tracker read
it for every registry device on its 2-second tick and pinned the HA
event loop at 98-100% CPU on 2026.12.3. Using
``device_registry.devices`` as a mapping is deprecated as well.

These tests hand the code registry doubles whose deprecated members
raise, so any regression to the old access pattern fails loudly,
and assert the joined device set is unchanged.
"""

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
ota_manager_mod = importlib.import_module("irk_enrollment.ota_manager")


class GuardedDevice:
    """DeviceEntry double: deprecated properties raise on read."""

    def __init__(self, device_id, config_entry_id, identifiers):
        self.id = device_id
        self.config_entry_id = config_entry_id
        self.identifiers = set(identifiers)

    @property
    def config_entries(self):
        raise AssertionError("deprecated DeviceEntry.config_entries read")

    @property
    def config_entries_subentries(self):
        raise AssertionError(
            "deprecated DeviceEntry.config_entries_subentries read")

    @property
    def primary_config_entry(self):
        raise AssertionError(
            "deprecated DeviceEntry.primary_config_entry read")


class GuardedDevices(list):
    """device_registry.devices double: iterable, not a mapping."""

    def values(self):
        raise AssertionError("deprecated devices.values() mapping access")

    def keys(self):
        raise AssertionError("deprecated devices.keys() mapping access")

    def items(self):
        raise AssertionError("deprecated devices.items() mapping access")

    def get(self, *args):
        raise AssertionError("deprecated devices.get() mapping access")


def _entry(entry_id, created_at="2026-12-01"):
    return SimpleNamespace(
        entry_id=entry_id, created_at=created_at, state="loaded")


class PrivateBleDevicesTest(unittest.TestCase):
    def _manager(self):
        hass = stub.FakeHass()
        entries = [_entry("ble-1", "2026-12-01"),
                   _entry("ble-2", "2026-12-02")]
        hass.config_entries = SimpleNamespace(
            async_entries=lambda domain: list(entries))
        addr1 = ("private_ble_device", "AA:BB:CC:DD:EE:01")
        addr2 = ("private_ble_device", "AA:BB:CC:DD:EE:02")
        hass._device_registry = SimpleNamespace(devices=GuardedDevices([
            GuardedDevice("dev-1", "ble-1", {addr1}),
            # Bermuda's own device for the same physical device:
            # different config entry, shared identifier.
            GuardedDevice("dev-1-bermuda", "bermuda-1", {addr1}),
            GuardedDevice("dev-2", "ble-2", {addr2}),
            GuardedDevice("dev-other", "unrelated", {("x", "y")}),
        ]))
        hass._entity_registry = SimpleNamespace(entities={
            "device_tracker.phone": SimpleNamespace(
                entity_id="device_tracker.phone", device_id="dev-1",
                unique_id="uid-1", platform="private_ble_device",
                domain="device_tracker"),
            "sensor.phone_distance_to_kitchen": SimpleNamespace(
                entity_id="sensor.phone_distance_to_kitchen",
                device_id="dev-1-bermuda",
                unique_id="phone_AA:BB:CC:DD:EE:99_range",
                platform="bermuda", domain="sensor"),
            "device_tracker.watch": SimpleNamespace(
                entity_id="device_tracker.watch", device_id="dev-2",
                unique_id="uid-2", platform="private_ble_device",
                domain="device_tracker"),
        })
        hass._states = {
            "device_tracker.phone": SimpleNamespace(
                state="home", last_updated=None),
            "sensor.phone_distance_to_kitchen": SimpleNamespace(
                state="3.5", last_updated=None),
            "device_tracker.watch": SimpleNamespace(
                state="not_home", last_updated=None),
        }
        manager = object.__new__(manager_mod.EnrollmentManager)
        manager.hass = hass
        manager.records = []
        return manager

    def test_same_device_set_without_deprecated_access(self):
        rows = self._manager()._private_ble_devices()
        self.assertEqual([r["_entry_id"] for r in rows],
                         ["ble-1", "ble-2"])
        self.assertEqual(rows[0]["tracker_state"], "home")
        self.assertEqual(rows[1]["tracker_state"], "not_home")
        # The Bermuda device joined ble-1 by shared identifier, so
        # its distance entity is attached to the first row only.
        self.assertEqual(
            [d["entity_id"] for d in rows[0]["_distance_entities"]],
            ["sensor.phone_distance_to_kitchen"])
        self.assertEqual(rows[1]["_distance_entities"], [])


class StationConnectionTest(unittest.TestCase):
    def test_esphome_entry_via_config_entry_id(self):
        hass = stub.FakeHass()
        hass._entity_registry = SimpleNamespace(
            async_get=lambda entity_id: SimpleNamespace(
                device_id="station-dev"))
        hass._device_registry = SimpleNamespace(
            async_get=lambda device_id: GuardedDevice(
                "station-dev", "esphome-1", set()))
        esphome_entry = SimpleNamespace(
            entry_id="esphome-1", domain="esphome",
            data={"host": "192.0.2.10", "noise_psk": "psk"})
        hass.config_entries = SimpleNamespace(
            async_get_entry=lambda entry_id: (
                esphome_entry if entry_id == "esphome-1" else None),
            async_entries=lambda domain: [esphome_entry],
        )
        manager = SimpleNamespace(
            advertising_switch="switch.irk_capture_ble_advertising",
            entry=SimpleNamespace(options={}, data={}),
        )
        ota = ota_manager_mod.OtaManager(hass, manager)
        self.assertEqual(ota.station_connection(),
                         ("192.0.2.10", "psk"))


class NoDeprecatedAccessInSourceTest(unittest.TestCase):
    def test_no_deprecated_registry_access(self):
        import re

        patterns = [
            r"\bdevice\.config_entries\b",
            r"\.devices\.values\(\)",
            r"\.devices\.get\(",
            r"\basync_get_device\(",
            r"\bvia_device\s*=",
            r"\badd_config_entry_id\b",
            r"\bremove_config_entry_id\b",
            r"\.primary_config_entry\b",
            r"\.config_entries_subentries\b",
        ]
        offenders = []
        for path in sorted(_BASE.glob("*.py")):
            for lineno, line in enumerate(
                    path.read_text().splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                for pattern in patterns:
                    if re.search(pattern, line):
                        offenders.append(
                            f"{path.name}:{lineno}: {line.strip()}")
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
