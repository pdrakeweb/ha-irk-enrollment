"""Room notification rules: pure logic + manager with HA stubs.

Run: python3 -m unittest tests.test_notifications
(or pytest tests/test_notifications.py where pytest exists.)
"""

import asyncio
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1] / "custom_components" / "irk_enrollment"),
)

from notifications import (  # noqa: E402
    BUS_EVENT,
    MAX_RULES,
    NOTIFICATIONS_STORAGE_KEY,
    NotificationManager,
    build_message,
    dwell_due,
    example_rules,
    in_quiet_hours,
    match_transition,
    validate_rules,
)

# Local-aware noon; quiet-hour tests move the hour explicitly.
NOON = datetime(2026, 12, 15, 12, 0).astimezone()


def _at(hour, minute=0):
    return NOON.replace(hour=hour, minute=minute)


def _rule(**overrides):
    base = {
        "id": "kitchen_enter",
        "name": "Kitchen entry",
        "enabled": True,
        "person_label": "",
        "device_label": "",
        "room": "Kitchen",
        "trigger": "enter",
        "dwell_minutes": 30,
        "quiet_start": "",
        "quiet_end": "",
        "notify_targets": ["mobile_app_pixel"],
        "cooldown_minutes": 60,
    }
    base.update(overrides)
    return validate_rules([base])[0]


def _event(**overrides):
    base = {
        "person_label": "Example Person",
        "device_label": "Example Phone",
        "device_ref": "device_abc",
        "from_room": "Hallway",
        "to_room": "Kitchen",
    }
    base.update(overrides)
    return base


class TestValidateRules(unittest.TestCase):
    def test_defaults_are_off_and_unarmed(self):
        rule = validate_rules([{"room": "Kitchen"}])[0]
        self.assertFalse(rule["enabled"])
        self.assertEqual(rule["trigger"], "enter")
        self.assertEqual(rule["person_label"], "")
        self.assertEqual(rule["device_label"], "")
        self.assertEqual(rule["notify_targets"], [])
        self.assertEqual(rule["quiet_start"], "")
        self.assertTrue(rule["id"])
        self.assertEqual(rule["name"], "Kitchen enter")

    def test_cleaning_strips_dedupes_and_normalizes_time(self):
        rule = validate_rules(
            [
                {
                    "id": " r1 ",
                    "room": " Kitchen ",
                    "quiet_start": "7:00",
                    "quiet_end": "22:30",
                    "notify_targets": ["mobile_app_pixel", "mobile_app_pixel"],
                    "unknown_key": "dropped",
                }
            ]
        )[0]
        self.assertEqual(rule["id"], "r1")
        self.assertEqual(rule["room"], "Kitchen")
        self.assertEqual(rule["quiet_start"], "07:00")
        self.assertEqual(rule["notify_targets"], ["mobile_app_pixel"])
        self.assertNotIn("unknown_key", rule)

    def test_example_rule_is_disabled_and_targetless(self):
        rules = example_rules()
        self.assertEqual(len(rules), 1)
        self.assertFalse(rules[0]["enabled"])
        self.assertEqual(rules[0]["notify_targets"], [])
        self.assertEqual(validate_rules(rules), rules)

    def test_rejects_bad_trigger_time_and_target(self):
        for bad in (
            {"room": "Kitchen", "trigger": "arrive"},
            {"room": "Kitchen", "quiet_start": "25:00", "quiet_end": "07:00"},
            {"room": "Kitchen", "quiet_start": "22:60", "quiet_end": "07:00"},
            {"room": "Kitchen", "quiet_start": "night", "quiet_end": "07:00"},
            {"room": "Kitchen", "quiet_start": "22:00"},
            {"room": "Kitchen", "quiet_start": "22:00", "quiet_end": "22:00"},
            {"room": "Kitchen", "notify_targets": ["Mobile App"]},
            {"room": "Kitchen", "notify_targets": ["notify.mobile_app"]},
            {"room": "Kitchen", "notify_targets": ["mobile-app"]},
            {"room": "Kitchen", "notify_targets": "mobile_app_pixel"},
        ):
            with self.assertRaises(ValueError, msg=str(bad)):
                validate_rules([bad])

    def test_caps_and_bounds(self):
        with self.assertRaises(ValueError):
            validate_rules([{"room": "Kitchen"}] * (MAX_RULES + 1))
        self.assertEqual(
            len(validate_rules([{"room": "Kitchen"}] * MAX_RULES)), MAX_RULES
        )
        for field, value in (
            ("dwell_minutes", 0),
            ("dwell_minutes", 1441),
            ("dwell_minutes", True),
            ("cooldown_minutes", -1),
            ("cooldown_minutes", 1441),
            ("cooldown_minutes", "soon"),
        ):
            with self.assertRaises(ValueError, msg=f"{field}={value}"):
                validate_rules([{"room": "Kitchen", field: value}])
        rule = validate_rules(
            [{"room": "Kitchen", "dwell_minutes": 1440, "cooldown_minutes": 0}]
        )[0]
        self.assertEqual(rule["dwell_minutes"], 1440)
        self.assertEqual(rule["cooldown_minutes"], 0)

    def test_rejects_bad_shapes(self):
        for bad in (None, "rules", {"room": "Kitchen"}, [None], [{"room": ""}]):
            with self.assertRaises(ValueError, msg=str(bad)):
                validate_rules(bad)
        with self.assertRaises(ValueError):
            validate_rules(
                [
                    {"id": "dup", "room": "Kitchen"},
                    {"id": "dup", "room": "Hallway"},
                ]
            )
        with self.assertRaises(ValueError):
            validate_rules([{"room": "Kitchen", "enabled": "yes"}])


class TestMatchTransition(unittest.TestCase):
    def test_enter_and_exit(self):
        self.assertTrue(match_transition(_rule(), _event(), NOON))
        self.assertFalse(
            match_transition(_rule(), _event(to_room="Hallway"), NOON)
        )
        self.assertFalse(
            match_transition(_rule(), _event(from_room="Kitchen"), NOON)
        )
        exit_rule = _rule(trigger="exit")
        self.assertTrue(
            match_transition(
                exit_rule,
                _event(from_room="Kitchen", to_room=None),
                NOON,
            )
        )
        self.assertFalse(match_transition(exit_rule, _event(), NOON))

    def test_disabled_and_dwell_never_match_transition(self):
        self.assertFalse(
            match_transition(_rule(enabled=False), _event(), NOON)
        )
        self.assertFalse(
            match_transition(_rule(trigger="dwell"), _event(), NOON)
        )

    def test_person_and_device_filters(self):
        self.assertTrue(
            match_transition(
                _rule(person_label="Example Person"), _event(), NOON
            )
        )
        self.assertFalse(
            match_transition(_rule(person_label="Other"), _event(), NOON)
        )
        self.assertFalse(
            match_transition(_rule(device_label="Other Phone"), _event(), NOON)
        )

    def test_quiet_hours_wrap_midnight(self):
        rule = _rule(quiet_start="22:00", quiet_end="07:00")
        self.assertFalse(match_transition(rule, _event(), _at(23, 30)))
        self.assertFalse(match_transition(rule, _event(), _at(6, 59)))
        self.assertFalse(match_transition(rule, _event(), _at(22, 0)))
        self.assertTrue(match_transition(rule, _event(), _at(7, 0)))
        self.assertTrue(match_transition(rule, _event(), _at(21, 59)))
        self.assertTrue(in_quiet_hours(_at(0, 30), "22:00", "07:00"))
        self.assertFalse(in_quiet_hours(_at(12), "", ""))
        # Non-wrapping window.
        self.assertTrue(in_quiet_hours(_at(13), "12:00", "14:00"))
        self.assertFalse(in_quiet_hours(_at(14), "12:00", "14:00"))

    def test_cooldown(self):
        rule = _rule(cooldown_minutes=60)
        last = NOON.timestamp() - 59 * 60
        self.assertFalse(match_transition(rule, _event(), NOON, last))
        last = NOON.timestamp() - 60 * 60
        self.assertTrue(match_transition(rule, _event(), NOON, last))
        self.assertTrue(
            match_transition(
                _rule(cooldown_minutes=0), _event(), NOON, NOON.timestamp()
            )
        )


class TestDwellDue(unittest.TestCase):
    def test_due_boundaries_and_filters(self):
        rule = _rule(trigger="dwell", dwell_minutes=30)
        start = NOON.timestamp() - 29 * 60
        self.assertFalse(dwell_due(rule, start, NOON, current_room="Kitchen"))
        start = NOON.timestamp() - 30 * 60
        self.assertTrue(dwell_due(rule, start, NOON, current_room="Kitchen"))
        self.assertFalse(dwell_due(rule, start, NOON, current_room="Hallway"))
        self.assertFalse(dwell_due(rule, None, NOON))
        self.assertFalse(
            dwell_due(_rule(trigger="enter"), start, NOON)
        )
        self.assertFalse(
            dwell_due(
                _rule(trigger="dwell", enabled=False), start, NOON
            )
        )
        self.assertFalse(
            dwell_due(
                _rule(trigger="dwell", person_label="Other"),
                start,
                NOON,
                person_label="Example Person",
            )
        )

    def test_dwell_quiet_and_cooldown(self):
        rule = _rule(
            trigger="dwell", quiet_start="22:00", quiet_end="07:00"
        )
        start = _at(23).timestamp() - 3600
        self.assertFalse(dwell_due(rule, start, _at(23)))
        start = NOON.timestamp() - 3600
        self.assertFalse(
            dwell_due(rule, NOON.timestamp() - 3600, NOON, NOON.timestamp())
        )
        self.assertTrue(dwell_due(rule, start, NOON, None))


class TestBuildMessage(unittest.TestCase):
    def test_messages(self):
        title, message = build_message(
            _rule(), person_label="Example Person"
        )
        self.assertEqual(title, "Kitchen entry")
        self.assertEqual(message, "Example Person entered Kitchen.")
        _, message = build_message(
            _rule(trigger="exit"),
            person_label="Example Person",
            to_room="Hallway",
        )
        self.assertEqual(message, "Example Person left Kitchen for Hallway.")
        _, message = build_message(
            _rule(trigger="dwell", dwell_minutes=45),
            device_label="Example Phone",
        )
        self.assertEqual(
            message, "Example Phone has been in Kitchen for 45 minutes."
        )


# -- manager with stubbed HA surface ------------------------------------


class _FakeStore:
    def __init__(self, data=None):
        self.data = data
        self.saved = []

    async def async_load(self):
        return self.data

    async def async_save(self, data):
        self.saved.append(data)
        self.data = data


class _FakeServices:
    def __init__(self):
        self.calls = []
        self.fail_targets = set()

    def async_services(self):
        return {
            "notify": {
                "mobile_app_pixel": object(),
                "mobile_app_tablet": object(),
                "send_message": object(),
                "Bad Name": object(),
            },
            "persistent_notification": {"create": object()},
        }

    async def async_call(self, domain, service, data, blocking=False):
        if service in self.fail_targets:
            raise RuntimeError("service unavailable")
        self.calls.append((domain, service, data, blocking))


class _FakeBus:
    def __init__(self):
        self.listeners = {}

    def async_listen(self, event_type, handler):
        self.listeners[event_type] = handler
        return lambda: self.listeners.pop(event_type, None)


class _FakeHass:
    def __init__(self):
        self.services = _FakeServices()
        self.bus = _FakeBus()
        self.tasks = []

    def async_create_task(self, coro):
        self.tasks.append(coro)
        return coro


class _Clock:
    def __init__(self, now=NOON):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, **kwargs):
        self.now += timedelta(**kwargs)


def _manager(hass=None, store=None, clock=None, tracker=None):
    hass = hass or _FakeHass()
    clock = clock or _Clock()
    manager = SimpleNamespace(room_tracker=tracker) if tracker else None
    mgr = NotificationManager(
        hass,
        lambda: manager,
        store=store or _FakeStore(),
        now_fn=clock,
        track_interval_fn=lambda hass_, action, interval: (
            setattr(hass_, "_tick", (action, interval))
            or (lambda: setattr(hass_, "_tick", None))
        ),
    )
    return mgr, hass, clock


class TestManagerPersistence(unittest.TestCase):
    def test_storage_key(self):
        self.assertEqual(
            NOTIFICATIONS_STORAGE_KEY, "irk_enrollment.notifications"
        )

    def test_first_load_seeds_example_stored_empty_stays_empty(self):
        mgr, _, _ = _manager(store=_FakeStore(None))
        asyncio.run(mgr.async_load())
        self.assertEqual(mgr.rules, example_rules())

        mgr, _, _ = _manager(store=_FakeStore({"version": 1, "rules": []}))
        asyncio.run(mgr.async_load())
        self.assertEqual(mgr.rules, [])

    def test_load_stored_rules_and_invalid_falls_back(self):
        stored = {"version": 1, "rules": [_rule()]}
        mgr, _, _ = _manager(store=_FakeStore(stored))
        asyncio.run(mgr.async_load())
        self.assertEqual(mgr.rules[0]["id"], "kitchen_enter")

        mgr, _, _ = _manager(
            store=_FakeStore({"rules": [{"room": "Kitchen", "trigger": "x"}]})
        )
        asyncio.run(mgr.async_load())
        self.assertEqual(mgr.rules, example_rules())

    def test_save_validates_persists_and_returns_payload(self):
        store = _FakeStore()
        mgr, _, _ = _manager(store=store)
        payload = asyncio.run(mgr.async_save([_rule()]))
        self.assertEqual(payload["rules"][0]["id"], "kitchen_enter")
        self.assertEqual(store.saved[0]["version"], 1)
        self.assertEqual(store.saved[0]["rules"], mgr.rules)
        with self.assertRaises(ValueError):
            asyncio.run(mgr.async_save([{"room": "Kitchen", "trigger": "x"}]))
        self.assertEqual(len(store.saved), 1)

    def test_payload_discovers_notify_services(self):
        mgr, _, _ = _manager()
        payload = mgr.payload()
        self.assertEqual(
            payload["notify_services"],
            ["mobile_app_pixel", "mobile_app_tablet"],
        )


class TestManagerEvents(unittest.TestCase):
    def test_enabled_rule_sends_disabled_never_does(self):
        mgr, hass, _ = _manager()
        mgr.rules = [_rule(), _rule(id="off", enabled=False)]
        fired = asyncio.run(mgr.async_handle_event(_event()))
        self.assertEqual(fired, ["kitchen_enter"])
        self.assertEqual(len(hass.services.calls), 1)
        domain, service, data, _blocking = hass.services.calls[0]
        self.assertEqual((domain, service), ("notify", "mobile_app_pixel"))
        self.assertEqual(data["title"], "Kitchen entry")
        self.assertIn("entered Kitchen", data["message"])

        mgr.rules = [_rule(enabled=False)]
        hass.services.calls.clear()
        self.assertEqual(asyncio.run(mgr.async_handle_event(_event())), [])
        self.assertEqual(hass.services.calls, [])

    def test_cooldown_is_per_device(self):
        mgr, hass, clock = _manager()
        mgr.rules = [_rule()]
        asyncio.run(mgr.async_handle_event(_event()))
        asyncio.run(mgr.async_handle_event(_event()))
        self.assertEqual(len(hass.services.calls), 1)
        # A different device is not suppressed by the first one's cooldown.
        asyncio.run(mgr.async_handle_event(_event(device_ref="device_xyz")))
        self.assertEqual(len(hass.services.calls), 2)
        clock.advance(minutes=61)
        asyncio.run(mgr.async_handle_event(_event()))
        self.assertEqual(len(hass.services.calls), 3)

    def test_no_targets_and_failed_service_do_not_consume_cooldown(self):
        mgr, hass, _ = _manager()
        mgr.rules = [_rule(notify_targets=[])]
        self.assertEqual(asyncio.run(mgr.async_handle_event(_event())), [])
        mgr.rules = [_rule()]
        hass.services.fail_targets = {"mobile_app_pixel"}
        self.assertEqual(asyncio.run(mgr.async_handle_event(_event())), [])
        hass.services.fail_targets = set()
        self.assertEqual(
            asyncio.run(mgr.async_handle_event(_event())), ["kitchen_enter"]
        )

    def test_start_registers_bus_and_tick_stop_unregisters(self):
        tracker = SimpleNamespace(
            get_room_state=lambda: {"devices": []}
        )
        mgr, hass, _ = _manager(tracker=tracker)
        asyncio.run(mgr.async_start())
        asyncio.run(mgr.async_start())  # idempotent
        self.assertIn(BUS_EVENT, hass.bus.listeners)
        action, interval = hass._tick
        self.assertEqual(interval, timedelta(seconds=60))

        # Bus handler schedules the async handler with the event data.
        handler = hass.bus.listeners[BUS_EVENT]
        mgr.rules = [_rule()]
        handler(SimpleNamespace(data=_event()))
        self.assertEqual(len(hass.tasks), 1)
        asyncio.run(hass.tasks[0])
        self.assertEqual(len(hass.services.calls), 1)

        mgr.async_stop()
        self.assertEqual(hass.bus.listeners, {})
        self.assertIsNone(hass._tick)
        mgr.async_stop()  # idempotent


class TestManagerDwell(unittest.TestCase):
    def _dwell_manager(self, rule=None, clock=None):
        rows = [
            {
                "device_ref": "device_abc",
                "person_label": "Example Person",
                "device_label": "Example Phone",
                "confirmed_room": "Kitchen",
            }
        ]
        tracker = SimpleNamespace(
            get_room_state=lambda: {"devices": [dict(r) for r in rows]}
        )
        mgr, hass, clock = _manager(clock=clock, tracker=tracker)
        mgr.rules = [
            rule or _rule(trigger="dwell", dwell_minutes=30, cooldown_minutes=0)
        ]
        return mgr, hass, clock, rows

    def test_dwell_fires_once_per_stay_then_again_after_reentry(self):
        mgr, hass, clock, rows = self._dwell_manager()
        self.assertEqual(asyncio.run(mgr.async_dwell_tick()), [])
        clock.advance(minutes=29)
        self.assertEqual(asyncio.run(mgr.async_dwell_tick()), [])
        clock.advance(minutes=1)
        self.assertEqual(
            asyncio.run(mgr.async_dwell_tick()), ["kitchen_enter"]
        )
        self.assertEqual(len(hass.services.calls), 1)
        self.assertIn(
            "has been in Kitchen for 30 minutes",
            hass.services.calls[0][2]["message"],
        )
        # Still dwelling: no repeat on later ticks.
        clock.advance(minutes=30)
        self.assertEqual(asyncio.run(mgr.async_dwell_tick()), [])
        # Leave and re-enter: a new stay can fire again.
        rows[0]["confirmed_room"] = "Hallway"
        asyncio.run(mgr.async_dwell_tick())
        rows[0]["confirmed_room"] = "Kitchen"
        asyncio.run(mgr.async_dwell_tick())
        clock.advance(minutes=30)
        self.assertEqual(
            asyncio.run(mgr.async_dwell_tick()), ["kitchen_enter"]
        )
        self.assertEqual(len(hass.services.calls), 2)

    def test_dwell_disabled_rule_never_sends(self):
        mgr, hass, clock, _rows = self._dwell_manager(
            rule=_rule(trigger="dwell", enabled=False)
        )
        asyncio.run(mgr.async_dwell_tick())
        clock.advance(hours=2)
        self.assertEqual(asyncio.run(mgr.async_dwell_tick()), [])
        self.assertEqual(hass.services.calls, [])

    def test_dwell_due_in_quiet_hours_is_suppressed_for_the_stay(self):
        clock = _Clock(_at(22, 30))
        mgr, hass, clock, _rows = self._dwell_manager(
            rule=_rule(
                trigger="dwell",
                dwell_minutes=30,
                cooldown_minutes=0,
                quiet_start="22:00",
                quiet_end="07:00",
            ),
            clock=clock,
        )
        asyncio.run(mgr.async_dwell_tick())
        clock.advance(minutes=30)  # due at 23:00, inside quiet hours
        self.assertEqual(asyncio.run(mgr.async_dwell_tick()), [])
        clock.now = _at(7, 30) + timedelta(days=1)  # quiet over, same stay
        self.assertEqual(asyncio.run(mgr.async_dwell_tick()), [])
        self.assertEqual(hass.services.calls, [])

    def test_dwell_tick_accepts_utc_now_from_ha_interval(self):
        mgr, hass, clock, _rows = self._dwell_manager()
        asyncio.run(mgr._async_dwell_tick(clock.now.astimezone(timezone.utc)))
        clock.advance(minutes=30)
        asyncio.run(mgr._async_dwell_tick(clock.now.astimezone(timezone.utc)))
        self.assertEqual(len(hass.services.calls), 1)


if __name__ == "__main__":
    unittest.main()
