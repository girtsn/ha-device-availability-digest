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
from model import AvailabilityState, format_subject, parse

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
MIN = timedelta(minutes=1)
VALVE = "binary_sensor.renamed"


def monitor_class():
    """Load production methods without requiring a Home Assistant install in CI."""
    tree = ast.parse((ROOT / "__init__.py").read_text())
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef)
               and node.name == "AvailabilityDigest")
    env = {
        **vars(const), "asyncio": asyncio, "timedelta": timedelta, "parse": parse,
        "format_subject": format_subject, "AvailabilityState": AvailabilityState,
        "Store": lambda *args, **kwargs: SimpleNamespace(async_save=AsyncMock()),
        "entity_registry": SimpleNamespace(async_get=lambda hass: hass.entities),
        "device_registry": SimpleNamespace(async_get=lambda hass: hass.devices),
    }
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(ROOT / "__init__.py"), "exec"), env)
    return env["AvailabilityDigest"]


Monitor = monitor_class()


class ValveDelayTests(unittest.IsolatedAsyncioTestCase):
    def make_monitor(self, **options):
        self.entries, self.devices, self.states = {}, {}, {}
        hass = SimpleNamespace(
            entities=SimpleNamespace(async_get=self.entries.get),
            devices=SimpleNamespace(async_get=self.devices.get), states=self.states,
        )
        self.monitor = Monitor(hass, {
            "notify_entity": "notify.test", "offline_minutes": 5, "window_minutes": 20,
            **options,
        })
        self.monitor._monitored = lambda eid, attrs: True
        self.monitor._when = str
        self.monitor._send = AsyncMock(return_value=True)
        return self.monitor

    def add(self, eid=VALVE, *, model="VA04", platform="tado", scope="device",
            device_class="connectivity", translation_key=None):
        self.entries[eid] = SimpleNamespace(
            platform=platform, device_id=eid, original_device_class=device_class,
            translation_key=translation_key,
        )
        self.devices[eid] = SimpleNamespace(model=model)
        self.states[eid] = SimpleNamespace(state="off", attributes={"connectivity_scope": scope})
        self.monitor.state.observe(
            eid, "bad", {"cloud": True, "scope": scope, "name": eid, "area": "Test"}, START, self.monitor.window,
        )

    def test_only_valve_connectivity_gets_the_minimum(self):
        monitor = self.make_monitor()
        for overrides in (
            {"model": "Home"}, {"model": "Zone"}, {"model": "IB02"}, {"model": "RU05"},
            {"model": None}, {"model": "VALVE"}, {"platform": "other"},
            {"device_class": "battery"}, {"scope": "main_api"}, {"scope": "settings_api"},
        ):
            with self.subTest(**overrides):
                self.add(**overrides)
                self.assertEqual(monitor.confirmation_delay(VALVE), 5 * MIN)
        self.add(model=" va04 ", translation_key="connection_state", device_class=None)
        self.states[VALVE].attributes.clear()
        self.assertEqual(monitor.confirmation_delay(VALVE), 60 * MIN)
        self.add("sensor.temperature")
        self.assertEqual(monitor.confirmation_delay("sensor.temperature"), 5 * MIN)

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
        await monitor._tick_locked(START + 5 * MIN)
        self.assertEqual(set(monitor.state.pending), {VALVE})
        self.assertEqual(len(monitor.state.active), 3)
        self.assertIn("at least 5 minutes", monitor._send.await_args.args[1])
        await monitor._tick_locked(START + 25 * MIN)
        self.assertIsNone(monitor.state.batch)
        self.assertNotIn(VALVE, monitor._send.await_args.args[1])
        await monitor._tick_locked(START + 60 * MIN)
        self.assertIn(VALVE, monitor.state.active)
        self.assertIn("at least 60 minutes", monitor._send.await_args.args[1])
