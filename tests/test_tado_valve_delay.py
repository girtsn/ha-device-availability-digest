"""Run the real monitor with synthetic registries, clock and delivery."""
from __future__ import annotations

import ast
import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "device_availability_digest"
sys.path.insert(0, str(ROOT))
import const
from model import (
    AvailabilityState, device_metadata, format_subject, is_nonphysical_device,
    is_optional_availability_device, parse,
)

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
MIN = timedelta(minutes=1)
VALVE = "binary_sensor.renamed"


def monitor_methods():
    """Load production methods without requiring a Home Assistant install in CI."""
    tree = ast.parse((ROOT / "__init__.py").read_text())
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef)
               and node.name == "AvailabilityDigest")
    migrate = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                   and node.name == "async_migrate_entry")
    env = {
        **vars(const), "asyncio": asyncio, "timedelta": timedelta, "parse": parse,
        "format_subject": format_subject, "AvailabilityState": AvailabilityState,
        "device_metadata": device_metadata, "is_nonphysical_device": is_nonphysical_device,
        "is_optional_availability_device": is_optional_availability_device,
        "Store": lambda *args, **kwargs: SimpleNamespace(async_save=AsyncMock()),
        "entity_registry": SimpleNamespace(async_get=lambda hass: hass.entities),
        "device_registry": SimpleNamespace(async_get=lambda hass: hass.devices),
    }
    exec(compile(ast.Module(body=[cls, migrate], type_ignores=[]), str(ROOT / "__init__.py"), "exec"), env)
    return env["AvailabilityDigest"], env["async_migrate_entry"]


Monitor, migrate_entry = monitor_methods()


class UpgradeTests(unittest.IsolatedAsyncioTestCase):
    async def test_migrate_effective_default_only_and_allow_later_five(self):
        for original, override, expected in (
            (5, None, 20), (5, 5, 20), (10, 5, 20), (5, 10, 10),
            (2, None, 2), (90, None, 90), (None, None, 20), ("5", None, 20),
        ):
            with self.subTest(data=original, options=override):
                data = {"window_minutes": 37, "notify_entity": "notify.test"}
                options = {"tado_valve_minimum_minutes": 0, "stale_monitor_enabled": False}
                if original is not None:
                    data["offline_minutes"] = original
                if override is not None:
                    options["offline_minutes"] = override
                entry = SimpleNamespace(version=1, minor_version=1, data=data, options=options)
                writes = []

                def update(target, **changes):
                    writes.append(changes)
                    vars(target).update(changes)

                hass = SimpleNamespace(config_entries=SimpleNamespace(async_update_entry=update))
                self.assertTrue(await migrate_entry(hass, entry))
                self.assertEqual(entry.minor_version, 2)
                self.assertEqual(entry.version, 1)
                self.assertEqual(entry.data, data if override is not None else
                                 {**data, "offline_minutes": expected})
                self.assertEqual(entry.options, options if override is None else
                                 {**options, "offline_minutes": expected})
                entry.options["offline_minutes"] = 5
                self.assertTrue(await migrate_entry(hass, entry))
                self.assertEqual(len(writes), 1)
                self.assertEqual(entry.options["offline_minutes"], 5)

    async def test_future_versions_are_not_rewritten(self):
        for version, minor, supported in ((1, 3, True), (2, 1, False)):
            entry = SimpleNamespace(version=version, minor_version=minor)
            self.assertIs(await migrate_entry(None, entry), supported)


class ValveDelayTests(unittest.IsolatedAsyncioTestCase):
    def make_monitor(self, **options):
        self.entries, self.devices, self.states = {}, {}, {}
        hass = SimpleNamespace(
            entities=SimpleNamespace(async_get=self.entries.get, entities=self.entries),
            devices=SimpleNamespace(async_get=self.devices.get), states=self.states,
        )
        self.monitor = Monitor(hass, {
            "notify_entity": "notify.test", "window_minutes": const.DEFAULT_WINDOW_MINUTES,
            **options,
        })
        self.monitor._monitored = lambda eid, attrs: True
        self.monitor._when = str
        self.monitor._send = AsyncMock(return_value=True)
        return self.monitor

    def test_stale_recipient_is_local_to_this_entry(self):
        self.assertEqual(self.make_monitor().stale_notify_entity, "notify.test")
        self.assertEqual(self.make_monitor(stale_notify_entity="notify.synthetic_backup").stale_notify_entity,
                         "notify.synthetic_backup")

    def add(self, eid=VALVE, *, model="VA04", platform="tado", scope="device",
            device_class="connectivity", translation_key=None):
        self.entries[eid] = SimpleNamespace(
            platform=platform, device_id=eid, entity_id=eid, original_device_class=device_class,
            translation_key=translation_key,
        )
        self.devices[eid] = SimpleNamespace(
            name="Synthetic device", name_by_user=None,
            entry_type=None, manufacturer="Tado", model=model,
        )
        self.states[eid] = SimpleNamespace(state="off", attributes={"connectivity_scope": scope})
        self.monitor.state.observe(
            eid, "bad", {"cloud": True, "scope": scope, "name": eid, "area": "Test"}, START, self.monitor.window,
        )

    def test_child_keeps_own_name_and_delay_without_hardware_lookups(self):
        class Child:
            parent_device_id = "parent"
            name_by_user = None
            name = "Outlet"

            def __getattr__(self, field):
                raise AssertionError(f"Unexpected child lookup: {field}")

        monitor = self.make_monitor()
        self.add()
        self.devices["parent"] = self.devices[VALVE]
        self.devices[VALVE] = Child()
        self.assertEqual(device_metadata(self.devices[VALVE]), (None, None, None))
        self.assertFalse(monitor._nonphysical_endpoint(VALVE))
        self.assertFalse(monitor._ignored(VALVE, VALVE))
        self.assertEqual(monitor.confirmation_delay(VALVE), monitor.delay)
        self.entries["media_player.example"] = SimpleNamespace(
            platform="test", device_id=VALVE, entity_id="media_player.example",
        )
        self.devices[VALVE].name_by_user = "Example TV"
        self.assertTrue(monitor._ignored(VALVE, VALVE))

    def test_ordinary_entries_and_missing_device(self):
        monitor = self.make_monitor()
        self.add(model="Zone")
        self.assertTrue(monitor._nonphysical_endpoint(VALVE))
        self.assertTrue(monitor._ignored(VALVE, VALVE))
        self.add()
        self.devices[VALVE].entry_type = "service"
        self.assertTrue(monitor._ignored(VALVE, VALVE))
        del self.devices[VALVE]
        self.assertFalse(monitor._nonphysical_endpoint(VALVE))
        self.assertEqual(monitor.confirmation_delay(VALVE), monitor.delay)

    def test_only_valve_connectivity_gets_the_minimum(self):
        monitor = self.make_monitor()
        for overrides in (
            {"model": "Home"}, {"model": "Zone"}, {"model": "IB02"}, {"model": "RU05"},
            {"model": None}, {"model": "VALVE"}, {"platform": "other"},
            {"device_class": "battery"}, {"scope": "main_api"}, {"scope": "settings_api"},
        ):
            with self.subTest(**overrides):
                self.add(**overrides)
                self.assertEqual(monitor.confirmation_delay(VALVE), 20 * MIN)
        self.add(model=" va04 ", translation_key="connection_state", device_class=None)
        self.states[VALVE].attributes.clear()
        self.assertEqual(monitor.confirmation_delay(VALVE), 60 * MIN)
        self.add("sensor.temperature")
        self.assertEqual(monitor.confirmation_delay("sensor.temperature"), 20 * MIN)

    def test_configurable_minimum_and_longer_general_delay(self):
        for general, minimum, expected in ((5, 0, 5), (5, 30, 30), (90, 60, 90)):
            monitor = self.make_monitor(offline_minutes=general, tado_valve_minimum_minutes=minimum)
            self.add()
            self.assertEqual(monitor.confirmation_delay(VALVE), expected * MIN)

    async def test_short_outage_never_opens_a_batch(self):
        monitor = self.make_monitor()
        self.add()
        await monitor._tick_locked(START + 40 * MIN)
        self.assertIn(VALVE, monitor.state.pending)
        monitor.state.observe(VALVE, "good", {}, START + 56 * MIN, monitor.window)
        await monitor._tick_locked(START + 61 * MIN)
        self.assertIsNone(monitor.state.batch)
        self.assertFalse(monitor.state.active)
        monitor._send.assert_not_awaited()

    async def test_restart_boundary_first_email_and_recovery(self):
        monitor = self.make_monitor()
        self.add()
        # The previous release persisted only the original pending observation.
        monitor.state = AvailabilityState(json.loads(json.dumps(monitor.state.snapshot())))
        await monitor._tick_locked(START + 60 * MIN - timedelta(seconds=1))
        monitor._send.assert_not_awaited()
        await monitor._tick_locked(START + 60 * MIN)
        self.assertEqual(monitor.state.active[VALVE]["since"], START.isoformat())
        self.assertIn("at least 60 minutes", monitor._send.await_args.args[1])
        self.assertEqual(parse(monitor.state.batch["deadline"]), START + 80 * MIN)
        monitor.state.observe(VALVE, "good", {}, START + 70 * MIN, monitor.window)
        self.assertEqual(monitor.state.batch["events"][-1]["minutes"], 70)
        monitor._send.assert_awaited_once()

    async def test_mixed_apis_and_devices_do_not_wait_for_valve(self):
        monitor = self.make_monitor()
        self.add()
        self.add("binary_sensor.a", model="Home", scope="main_api")
        self.add("binary_sensor.b", model="Home", scope="settings_api")
        self.add("binary_sensor.c", platform="other")
        monitor.state = AvailabilityState(json.loads(json.dumps(monitor.state.snapshot())))
        await monitor._tick_locked(START + 20 * MIN - timedelta(seconds=1))
        monitor._send.assert_not_awaited()
        await monitor._tick_locked(START + 20 * MIN)
        self.assertEqual(set(monitor.state.pending), {VALVE})
        self.assertEqual(len(monitor.state.active), 3)
        self.assertIn("at least 20 minutes", monitor._send.await_args.args[1])
        self.assertEqual(parse(monitor.state.batch["deadline"]), START + 40 * MIN)
        await monitor._tick_locked(START + 40 * MIN)
        self.assertIsNone(monitor.state.batch)
        self.assertNotIn(VALVE, monitor._send.await_args.args[1])
        await monitor._tick_locked(START + 60 * MIN)
        self.assertIn(VALVE, monitor.state.active)
        self.assertIn("at least 60 minutes", monitor._send.await_args.args[1])

    async def test_general_recovery_before_twenty_never_opens_a_batch(self):
        monitor = self.make_monitor()
        eid = "binary_sensor.other"
        self.add(eid, platform="other")
        await monitor._tick_locked(START + 5 * MIN)
        self.assertIn(eid, monitor.state.pending)
        monitor.state.observe(eid, "good", {}, START + 19 * MIN, monitor.window)
        await monitor._tick_locked(START + 20 * MIN)
        self.assertIsNone(monitor.state.batch)
        monitor._send.assert_not_awaited()

    async def test_existing_confirmed_outage_keeps_original_window_on_upgrade(self):
        previous = self.make_monitor(offline_minutes=5)
        eid = "binary_sensor.other"
        self.add(eid, platform="other")
        await previous._tick_locked(START + 5 * MIN)
        previous._send.assert_awaited_once()
        saved = json.loads(json.dumps(previous.state.snapshot()))
        monitor = self.make_monitor()
        monitor.state = AvailabilityState(saved)
        self.states[eid] = SimpleNamespace(state="off", attributes={})
        await monitor._tick_locked(START + 20 * MIN)
        self.assertIn(eid, monitor.state.active)
        monitor._send.assert_not_awaited()
        await monitor._tick_locked(START + 25 * MIN)
        self.assertIn("AVAILABILITY SUMMARY", monitor._send.await_args.args[0])
        monitor._send.assert_awaited_once()
