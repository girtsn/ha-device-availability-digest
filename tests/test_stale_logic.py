"""Regression tests for stale reports and the opt-in frozen-value heuristic."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "device_availability_digest"))
from stale_logic import (
    classify, eligible_measurement, group_for, is_pm25,
    low_variation_pm25, pm25_low_variation_details, timeout_hours,
    is_operational_value, retained_stale_events, is_redundant_sma_grid_import,
)

NOW = datetime(2026, 11, 9, 20, 0, tzinfo=timezone.utc)


def ago(hours):
    return NOW - timedelta(hours=hours)


def assessment(value="21.0", reported=1, changed=30, bad_since=None,
               group="ambient", timeout=48, frozen=False):
    return classify(
        now=NOW, state=value, last_reported=ago(reported),
        last_changed=ago(changed),
        bad_since=ago(bad_since) if bad_since is not None else None,
        timeout=timeout, group=group, frozen_watch=frozen,
    )


class StaleLogicTests(unittest.TestCase):
    def test_group_thresholds_and_overrides(self):
        self.assertEqual(group_for("sensor.bedroom_pm2_5", ""), "air")
        self.assertEqual(group_for("sensor.voc_index", ""), "air")
        self.assertEqual(group_for("sensor.living_room", "humidity"), "ambient")
        self.assertEqual(group_for("sensor.solar", "power"), "electrical")
        self.assertEqual(timeout_hours("air", set()), 12)
        self.assertEqual(timeout_hours("ambient", set()), 48)
        self.assertEqual(timeout_hours("electrical", set()), 72)
        self.assertEqual(timeout_hours("other", set()), 168)
        self.assertEqual(timeout_hours("ambient", {"stale_monitor_fast"}), 3)
        self.assertEqual(timeout_hours("air", {"stale_monitor_slow"}), 168)

    def test_real_device_numeric_measurements(self):
        self.assertTrue(eligible_measurement(
            "sensor.bedroom_temperature", "22", {"device_class": "temperature"},
            True, None, set(),
        ))
        self.assertTrue(eligible_measurement(
            "sensor.bedroom_pm2_5", "unavailable", {"device_class": "pm25"},
            True, None, set(),
        ))
        self.assertTrue(eligible_measurement(
            "sensor.custom_ambient", "0", {"unit_of_measurement": "ppm"},
            True, None, set(),
        ))

    def test_no_link_speed_battery_total_or_virtual_devices(self):
        examples = [
            ("sensor.tv_link_speed", "2400", {"unit_of_measurement": "Mbit/s"}, None, False),
            ("sensor.battery_level", "89", {"device_class": "battery"}, None, False),
            ("sensor.energy", "1", {"state_class": "total_increasing"}, None, False),
            ("sensor.device_rssi", "-70", {"unit_of_measurement": "dBm"}, None, False),
            ("sensor.cpu_temp", "50", {"device_class": "temperature"}, "diagnostic", False),
            ("sensor.real_temperature", "20", {"device_class": "temperature"}, None, True),
        ]
        for eid, state, attrs, category, virtual in examples:
            with self.subTest(eid=eid):
                self.assertFalse(eligible_measurement(
                    eid, state, attrs, True, category, set(), virtual,
                ))
        self.assertFalse(eligible_measurement(
            "sensor.template_temperature", "20", {"device_class": "temperature"},
            False, None, set(),
        ))

    def test_labels_are_explicit_and_ignore_wins(self):
        args = ("sensor.frozen", "unknown", {}, False, "diagnostic")
        self.assertTrue(eligible_measurement(*args, {"stale_monitor_include"}))
        self.assertFalse(eligible_measurement(
            *args, {"stale_monitor_include", "stale_monitor_ignore"}
        ))

    def test_recent_report_is_healthy_even_when_value_is_unchanged(self):
        self.assertEqual(assessment(value="0", reported=0.2, changed=200)[0], "healthy")
        self.assertEqual(assessment(value="0", reported=0.2, changed=200, frozen=True)[0], "suspect")
        self.assertEqual(assessment(reported=49)[0:2], ("stale", "no_report"))
        self.assertEqual(assessment(reported=48)[0], "stale")
        self.assertEqual(assessment(reported=47.9)[0], "healthy")

    def test_pm25_stuck_low_with_occasional_2_to_5(self):
        self.assertTrue(is_pm25("sensor.kitchen_pm2_5", ""))
        self.assertTrue(is_pm25("sensor.kitchen", "pm25"))
        self.assertFalse(is_pm25("sensor.kitchen_temperature", "temperature"))
        start = NOW - timedelta(hours=24)
        readings = [(start + timedelta(minutes=15 * i), 0.0 if i % 11 else 1.0)
                    for i in range(97)]
        readings[12] = (readings[12][0], 3.0)
        readings[40] = (readings[40][0], 5.0)
        readings[73] = (readings[73][0], 2.0)
        result = pm25_low_variation_details(readings)
        self.assertTrue(result["stuck"], result)
        self.assertGreater(result["low_fraction"], 0.7)

    def test_pm25_requires_full_displayed_observation_window(self):
        start = NOW - timedelta(hours=24)
        samples = [(start + timedelta(minutes=15 * i), 0.0)
                   for i in range(97)]
        self.assertTrue(pm25_low_variation_details(samples, now=NOW)["stuck"])
        # 23.75h coverage previously passed despite displaying 24h.
        almost_24h = samples[1:]
        result = pm25_low_variation_details(almost_24h, now=NOW)
        self.assertFalse(result["stuck"], result)
        self.assertLess(result["window_hours"], 24)
        # Retaining one checkpoint preceding the cutoff provides complete
        # coverage even when no checkpoint is exactly on the window edge.
        earlier = [(start - timedelta(minutes=15), 0.0)]
        with_previous = earlier + almost_24h
        result = pm25_low_variation_details(with_previous, now=NOW)
        self.assertTrue(result["stuck"], result)
        self.assertEqual(result["window_hours"], 24.0)

    def test_pm25_living_room_and_sustained_recovery(self):
        start = NOW - timedelta(hours=24)
        normal = [(start + timedelta(minutes=15 * i), float(2 + i % 16))
                  for i in range(97)]
        self.assertFalse(low_variation_pm25(normal))
        kitchen = [(start + timedelta(minutes=15 * i), 0.0)
                   for i in range(97)]
        # A brief excursion above 5 is NOT a convincing recovery.
        kitchen[15] = (kitchen[15][0], 8.0)
        self.assertTrue(low_variation_pm25(kitchen))
        # At least 45 continuous minutes above 5 is meaningful.
        kitchen[70:74] = [(kitchen[i][0], 8.0) for i in range(70, 74)]
        result = pm25_low_variation_details(kitchen)
        self.assertFalse(result["stuck"])
        self.assertTrue(result["sustained_high"])

    def test_configurable_pm25_window_and_recovery(self):
        start = NOW - timedelta(hours=12)
        samples = [(start + timedelta(minutes=15 * i), 0.0) for i in range(49)]
        self.assertTrue(pm25_low_variation_details(samples, window_hours=12)["stuck"])
        samples[12] = (samples[12][0], 6.0)
        self.assertTrue(pm25_low_variation_details(samples, window_hours=12,
                        recovery_threshold=7.0)["stuck"])
        self.assertFalse(pm25_low_variation_details(samples, window_hours=24)["stuck"])

    def test_pm25_coverage_and_sensor_exclusions(self):
        start = NOW - timedelta(hours=24)
        samples = [(start + timedelta(minutes=15 * i), 0.0)
                   for i in range(97)]
        self.assertFalse(low_variation_pm25(samples[-40:]))
        self.assertFalse(low_variation_pm25(samples[::4]))
        excluded = [
            "sensor.dishw_siemens_program_progress",
            "sensor.sauna_standby_active",
            "sensor.sma_active_power_limitation",
            "sensor.sma_power_limit_i0",
            "sensor.towel_dryer_effective_target_temperature",
        ]
        for eid in excluded:
            with self.subTest(eid=eid):
                self.assertFalse(eligible_measurement(
                    eid, "unknown", {"unit_of_measurement": "W"},
                    True, None, set(),
                ))
        self.assertTrue(eligible_measurement(
            "sensor.kitchen_pm25", "0", {"device_class": "pm25"},
            True, None, set(),
        ))

    def test_operational_names_excluded_even_with_unrelated_entity_id(self):
        examples = [
            ("sensor.device_1", "sample-sauna-tylo Standby active", None),
            ("sensor.device_2", "sma-inverter-plant Active Power Limitation", "power"),
            ("sensor.device_3", "sma-inverter-plant Power Limit (I0)", "power"),
            ("sensor.device_4", "DishW-Siemens Program progress", None),
            ("sensor.device_5", "sample_b towel dryer Effective target temperature",
             "temperature"),
            ("sensor.device_6", "DishW Siemens Programme Progress", "power"),
        ]
        for eid, label, dc in examples:
            with self.subTest(name=label):
                self.assertTrue(is_operational_value(eid, label))
                self.assertFalse(eligible_measurement(
                    eid, "unknown", {"device_class": dc or "",
                                     "state_class": "measurement"},
                    True, None, set(), False, friendly_name=label,
                ))
        # An entity explicitly included by its user is still eligible.
        self.assertTrue(eligible_measurement(
            "sensor.device_1", "unknown", {"device_class": "power"},
            True, None, {"stale_monitor_include"}, False,
            friendly_name="sample-sauna-tylo Standby active",
        ))

    def test_redundant_sma_import_requires_shm2(self):
        optional = is_redundant_sma_grid_import
        self.assertTrue(optional("sensor.sbse4_0_50_metering_power_absorbed", True))
        self.assertFalse(optional("sensor.sbse4_0_50_metering_power_absorbed", False))
        self.assertFalse(optional("sensor.shm2_em_metering_power_absorbed", True))
        self.assertFalse(optional("sensor.sbse4_0_50_pv_power", True))
        self.assertFalse(optional("sensor.sbse4_0_50_metering_power_supplied", True))

    def test_real_metering_power_kept_and_retired_queue_purged(self):
        # Do not discard genuine power telemetry merely because it is
        # unavailable; it might be a legitimate measurement.
        self.assertTrue(eligible_measurement(
            "sensor.metering_power_absorbed", "unknown",
            {"device_class": "power"}, True, None, set(),
            friendly_name="sma-inverter Metering Power Absorbed",
        ))
        queued = [
            {"entity_id": "sensor.device_1", "event": "FLAGGED"},
            {"entity_id": "sensor.kitchen_pm25", "event": "FLAGGED"},
            {"entity_id": "sensor.device_2", "event": "CLEARED"},
        ]
        self.assertEqual(retained_stale_events(
            queued, {"sensor.kitchen_pm25"}),
            [{"entity_id": "sensor.kitchen_pm25", "event": "FLAGGED"}],
        )

    def test_unknown_and_unavailable_have_independent_grace(self):
        self.assertEqual(assessment(value="unknown", reported=100, changed=10)[0], "pending")
        self.assertEqual(assessment(value="unknown", reported=1, changed=25)[0], "stale")
        self.assertEqual(assessment(value="unavailable", reported=0.1, changed=1, bad_since=30)[0], "stale")
        self.assertEqual(assessment(value="unavailable", changed=1, bad_since=20)[0], "pending")
        self.assertEqual(assessment(value="unavailable", changed=12, group="air", timeout=12)[0], "stale")

    def test_fast_grace_and_time_clamping(self):
        self.assertEqual(assessment(value="unknown", changed=4, timeout=3)[0], "stale")
        self.assertEqual(assessment(reported=-4, changed=-5)[2], 0.0)


if __name__ == "__main__":
    unittest.main()

class AnalyticalMeasurementTests(unittest.TestCase):
    def test_derived_values_never_monitored_even_when_unavailable(self):
        for name in ("temperature_deficit","temperature_discrepancy","independent_reference_temperature","temperature_offset_history","temperature_sensor_spread","high_heating_demand_percentage"):
            for state in ("0","-1.63","22","unavailable"):
                self.assertFalse(eligible_measurement("sensor."+name,state,{"unit_of_measurement":"°C","state_class":"measurement"},True,None,{"stale_monitor_include"}))
        self.assertFalse(eligible_measurement("sensor.renamed","unavailable",{"feature":"tado_x_household_optimisation"},True,None,set()))
        self.assertTrue(eligible_measurement("sensor.physical_temperature","unavailable",{"device_class":"temperature"},True,None,set()))
