"""Departure strategy with changing Frank-style prices and simulated telemetry."""

from datetime import timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_rolling_plan as helpers


class DepartureTests(unittest.TestCase):
    def setUp(self):
        fixture = helpers.RuntimeTest()
        fixture.setUp()
        self.r = fixture.r
        self.soc = fixture.state
        self.price = fixture.price
        self.full = self.price.attributes["prices"]
        self.now = helpers.NOW
        self.clock = patch.object(helpers.dt, "now", lambda: self.now)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.r._settings.update(
            charging_mode="smart",
            departure=(self.now + timedelta(hours=19)).isoformat(),
        )
        self.power = SimpleNamespace(state="0", attributes={"unit_of_measurement": "kW"})
        self.r.entry.options["charger_power_entity"] = "sensor.power"
        states = {"sensor.soc": self.soc, "sensor.prices": self.price, "sensor.power": self.power}
        self.r.hass.states.get = states.get

    def test_partial_then_full_then_interrupted_then_cheaper(self):
        self.price.attributes["prices"] = self.full[:12]
        self.assertEqual(self.r.status, "waiting_for_price_data")
        self.price.attributes["prices"] = self.full
        self.assertTrue(self.r.preferred_charge_now)
        self.assertFalse(self.r.using_saved_prices)
        for incomplete in (self.full[1:], self.full[:8] + self.full[9:], [],
                           [self.full[0]] + self.full):
            self.price.attributes["prices"] = incomplete
            self.assertTrue(self.r.using_saved_prices)
            self.assertEqual(self.r.requested_power_w, 3600)
            self.assertTrue(self.r.price_chart_bars[0]["charging"])
        self.price.state = "unavailable"
        self.assertTrue(self.r.preferred_charge_now)
        self.price.state = "0.10"
        self.price.attributes["prices"] = [dict(s, price=-s["price"]) for s in self.full]
        self.assertFalse(self.r.using_saved_prices)
        self.assertFalse(self.r.preferred_charge_now)
        self.assertIsNotNone(self.r.next_charge_start)

    def test_saved_forecast_respects_soc_and_expiry(self):
        original = self.r.planned_minutes
        self.price.state = "unknown"
        self.now += timedelta(minutes=10)
        self.soc.state = "60"
        self.assertAlmostEqual(self.r.planned_minutes, original / 2)
        self.assertEqual(self.r.active_charge_slot.start, self.now)
        for state in ("unknown", "unavailable", "80"):
            self.soc.state = state
            self.assertEqual(self.r.requested_power_w, 0)
        self.now += timedelta(hours=19)
        self.assertFalse(self.r.using_saved_prices)

    def test_new_departure_and_rolling_mode_do_not_reuse_forecast(self):
        self.assertTrue(self.r.smart_plan_ready)
        self.price.state = "unavailable"
        self.r._settings["departure"] = (self.now + timedelta(hours=10)).isoformat()
        self.assertFalse(self.r.smart_plan_ready)
        self.price.state = "0.10"
        self.assertTrue(self.r.smart_plan_ready)
        self.r._settings["charging_mode"] = "smart_24h"
        self.price.state = "unavailable"
        self.assertFalse(self.r.smart_plan_ready)
        self.assertFalse(self.r.using_saved_prices)

    def test_deadline_without_any_prices_and_missing_soc(self):
        self.price.state = "unavailable"
        self.now = self.r.latest_start + timedelta(minutes=1)
        self.assertTrue(self.r.must_charge_now)
        self.assertEqual(self.r.requested_power_w, 3600)
        self.now += timedelta(minutes=21)
        self.assertEqual(self.r.departure_warning, "insufficient_time")
        self.soc.state = "unavailable"
        self.assertEqual(self.r.departure_warning, "soc_unavailable")
        self.assertEqual(self.r.requested_power_w, 0)

    def test_measured_power_and_progress_recover(self):
        self.r._track_progress()
        self.assertIsNone(self.r.departure_warning)
        self.now += timedelta(minutes=5)
        self.r._track_progress()
        self.assertEqual(self.r.departure_warning, "no_power")
        self.power.state = "0.2"
        self.r._track_progress()
        self.assertEqual(self.r.departure_warning, "low_power")
        self.power.state = "3.5"
        self.r._track_progress()
        self.assertIsNone(self.r.departure_warning)
        self.now += timedelta(minutes=11)
        self.r._track_progress()
        self.assertEqual(self.r.departure_warning, "no_soc_progress")
        self.soc.state = "41"
        self.r._track_progress()
        self.assertIsNone(self.r.departure_warning)
        self.r._settings["charging_mode"] = "off"
        self.r._track_progress()
        self.assertIsNone(self.r.departure_warning)
