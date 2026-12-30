"""Planner and actual runtime strategy tests without a Home Assistant install."""
import importlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).parents[1] / 'custom_components/smart_ev_charging'
pkg = ModuleType('_smart_ev_test')
pkg.__path__ = [str(ROOT)]
sys.modules[pkg.__name__] = pkg
NOW = datetime(2026, 10, 10, 12, tzinfo=timezone.utc)
dt = SimpleNamespace(now=lambda: NOW, parse_datetime=datetime.fromisoformat,
                     get_time_zone=lambda _: timezone.utc, DEFAULT_TIME_ZONE=timezone.utc)
modules = {
    'homeassistant': ModuleType('homeassistant'),
    'homeassistant.const': SimpleNamespace(Platform=SimpleNamespace(SENSOR='sensor', BINARY_SENSOR='binary_sensor', NUMBER='number', SELECT='select', DATETIME='datetime'), STATE_UNAVAILABLE='unavailable', STATE_UNKNOWN='unknown'),
    'homeassistant.config_entries': SimpleNamespace(ConfigEntry=object),
    'homeassistant.core': SimpleNamespace(Event=object, HomeAssistant=object, callback=lambda f: f),
    'homeassistant.helpers': ModuleType('homeassistant.helpers'),
    'homeassistant.helpers.event': SimpleNamespace(async_track_state_change_event=lambda *a: None, async_track_time_interval=lambda *a: None),
    'homeassistant.util': SimpleNamespace(dt=dt),
}
with patch.dict(sys.modules, modules):
    runtime_module = importlib.import_module('_smart_ev_test.coordinator')
    planner = importlib.import_module('_smart_ev_test.planner')
    models = importlib.import_module('_smart_ev_test.models')
    const = importlib.import_module('_smart_ev_test.const')


def prices(count=24, minutes=60):
    return tuple(models.PriceSlot(NOW + timedelta(minutes=i*minutes), NOW + timedelta(minutes=(i+1)*minutes), float(i)) for i in range(count))


class RollingPlannerTest(unittest.TestCase):
    def test_legacy_hours_setting_does_not_cap_required_charge(self):
        for hours in (4, 5, 16):
            plan = planner.calculate_rolling_plan(prices(), NOW, hours, 5*60, 3.6)
            self.assertTrue(plan.coverage_complete)
            self.assertEqual(plan.planned_minutes, 5*60)
            self.assertEqual([s.price for s in plan.slots], list(range(5)))

    def test_planner_uses_available_prices_beyond_24_hours(self):
        slots = list(prices(30))
        cheap = slots[25]
        slots[25] = models.PriceSlot(cheap.start, cheap.end, -1)
        plan = planner.calculate_rolling_plan(tuple(slots), NOW, 4, 60, 3.6)
        self.assertTrue(plan.coverage_complete)
        self.assertEqual([s.start for s in plan.slots], [cheap.start])

    def test_soc_need_shortens_hours(self):
        plan = planner.calculate_rolling_plan(prices(), NOW, 5, 75, 3.6)
        self.assertEqual(plan.planned_minutes, 75)
        self.assertEqual(plan.slots[-1].minutes, 15)

    def test_quarters_and_noncontiguous_negative_prices(self):
        slots = list(prices(96, 15))
        for i in (3, 8, 30, 70):
            s = slots[i]
            slots[i] = models.PriceSlot(s.start, s.end, -1)
        plan = planner.calculate_rolling_plan(tuple(slots), NOW, 1, 60, 3.6)
        self.assertEqual([s.start for s in plan.slots], [slots[i].start for i in (3,8,30,70)])
        self.assertLess(plan.estimated_cost, 0)

    def test_partial_current_interval_and_outside_horizon(self):
        slots = prices(26)
        now = NOW + timedelta(minutes=30)
        plan = planner.calculate_rolling_plan(slots, now, 1, 60, 3.6)
        self.assertEqual(plan.slots[0].start, now)
        self.assertEqual(plan.slots[0].minutes, 30)
        self.assertEqual(plan.planned_minutes, 60)
        self.assertTrue(all(now <= s.start < now+timedelta(hours=24) for s in plan.slots))

    def test_missing_prices_and_gap(self):
        # A continuous 23-hour source is valid: the price source sets the horizon.
        self.assertTrue(planner.calculate_rolling_plan(prices(23), NOW, 4, 300, 3.6).coverage_complete)
        for slots in (prices()[:10]+prices()[11:], ()):
            self.assertFalse(planner.calculate_rolling_plan(slots, NOW, 4, 300, 3.6).coverage_complete)

    def test_dst_uses_24_elapsed_hours(self):
        # Simulate the autumn offset change using aware instants on either side.
        local_now = datetime(2026, 10, 25, 0, tzinfo=timezone(timedelta(hours=2)))
        start = local_now.astimezone(timezone.utc)
        slots = tuple(models.PriceSlot(start+timedelta(hours=i), start+timedelta(hours=i+1), 1) for i in range(24))
        plan = planner.calculate_rolling_plan(slots, local_now, 24, 1440, 3.6)
        self.assertEqual(plan.planned_minutes, 1440)
        self.assertEqual(plan.slots[-1].end-start, timedelta(hours=24))

    def test_invalid_requirements(self):
        for duration in (-1, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                planner.calculate_rolling_plan(prices(), NOW, 4, duration, 3.6)
        with self.assertRaises(ValueError):
            planner.calculate_rolling_plan(prices(), NOW.replace(tzinfo=None), 4, 300, 3.6)


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.state = SimpleNamespace(state='40', attributes={})
        self.price = SimpleNamespace(state='0.10', attributes={'prices':[{'from':s.start, 'till':s.end, 'price':s.price} for s in prices()]})
        self.hass = SimpleNamespace(states=SimpleNamespace(get=lambda entity: self.state if entity == 'sensor.soc' else self.price), config=SimpleNamespace(time_zone='UTC'))
        entry = SimpleNamespace(data={'soc_entity':'sensor.soc', 'battery_capacity_kwh':28}, options={'charging_mode':'smart_24h','price_entity':'sensor.prices','charge_power_kw':3.6,'cheap_hours':4})
        self.r = runtime_module.SmartEVChargingRuntime(self.hass, entry)

    def test_health_records_completed_sessions_and_schedules_storage(self):
        self.r.entry.options.update(charger_connected_entity='binary_sensor.connected',
                                    charger_session_energy_entity='sensor.energy')
        connected = SimpleNamespace(state='on', attributes={})
        energy = SimpleNamespace(state='0', attributes={'unit_of_measurement': 'kWh'}, last_reported=NOW)
        self.state.last_reported = NOW
        states = {'sensor.soc': self.state, 'sensor.energy': energy,
                  'binary_sensor.connected': connected}
        self.hass.states.get = states.get
        saves = []
        self.r._health_store = SimpleNamespace(async_delay_save=lambda getter, delay: saves.append(getter()))
        for _ in range(3):
            connected.state, self.state.state, energy.state = 'on', '20', '0'
            self.r._update_battery_health()
            self.state.state, energy.state = '100', str(26.6 * 80 / 92)
            self.r._update_battery_health()
            connected.state = 'off'
            self.r._update_battery_health()
        self.assertAlmostEqual(self.r.battery_health.capacity, 26.6)
        self.assertEqual(len(saves[-1]['samples']), 3)

    def test_health_tracks_selected_soc_and_power_across_sleep(self):
        self.r.entry.options.update(soc_entity='sensor.wican',
                                    charger_connected_entity='binary_sensor.connected',
                                    charger_session_energy_entity='sensor.energy',
                                    charger_power_entity='sensor.power')
        soc = SimpleNamespace(state='30', last_reported=NOW)
        energy = SimpleNamespace(state='0', attributes={'unit_of_measurement': 'Wh'}, last_reported=NOW)
        power = SimpleNamespace(state='3.6', attributes={'unit_of_measurement': 'kW'}, last_reported=NOW)
        self.hass.states.get = {'sensor.wican': soc, 'sensor.soc': self.state,
            'binary_sensor.connected': SimpleNamespace(state='on'),
            'sensor.energy': energy, 'sensor.power': power}.get
        self.r._update_battery_health()
        self.assertIsNotNone(self.r.battery_health.active)
        soc.state, energy.state, power.state = '70', '12000', '0'
        self.r._update_battery_health()
        soc.last_reported = NOW - timedelta(hours=5)
        self.r._update_battery_health()
        self.assertAlmostEqual(self.r.battery_health.samples[0], 27.6)
        self.r.entry.options['soc_entity'] = 'sensor.soc'
        self.r._update_battery_health()
        self.assertEqual(self.r.battery_health.samples, [])

    def test_health_rejects_stale_soc(self):
        self.r.entry.options.update(charger_connected_entity='binary_sensor.connected',
                                    charger_session_energy_entity='sensor.energy')
        self.state.last_reported = NOW - timedelta(minutes=16)
        self.hass.states.get = {'sensor.soc': self.state,
            'binary_sensor.connected': SimpleNamespace(state='on'),
            'sensor.energy': SimpleNamespace(state='10', attributes={'unit_of_measurement':'kWh'}, last_reported=NOW)}.get
        self.r._update_battery_health()
        self.assertIsNone(self.r.battery_health.active)
        self.assertEqual(self.r.battery_health.reason, 'source_data_unavailable')

    def test_without_departure_starts_in_selected_slot(self):
        self.assertIsNone(self.r.departure)
        self.assertTrue(self.r.smart_plan_ready)
        self.assertTrue(self.r.preferred_charge_now)
        self.assertFalse(self.r.must_charge_now)
        self.assertEqual(self.r.requested_power_w, 3600)
        self.assertEqual(self.r.status, 'smart_charge_slot')
        self.assertIsNone(self.r.latest_start)

    def test_existing_deadline_never_forces_24h_mode(self):
        self.r._settings['departure'] = (NOW-timedelta(hours=1)).isoformat()
        self.price.attributes['prices'] = [{'from':s.start, 'till':s.end, 'price':100-s.price} for s in prices()]
        self.assertFalse(self.r.must_charge_now)
        self.assertFalse(self.r.preferred_charge_now)
        self.assertEqual(self.r.requested_power_w, 0)
        self.assertEqual(self.r.status, 'waiting_for_smart_slot')

    def test_missing_prices_waits_even_with_expired_deadline(self):
        self.r._settings['departure'] = (NOW-timedelta(hours=1)).isoformat()
        self.price.attributes['prices'] = self.price.attributes['prices'][:10] + self.price.attributes['prices'][11:]
        self.assertFalse(self.r.smart_plan_ready)
        self.assertEqual(self.r.requested_power_w, 0)
        self.assertEqual(self.r.status, 'waiting_for_price_data')

    def test_unavailable_price_source_does_not_use_old_attributes(self):
        self.price.state = 'unavailable'
        self.assertFalse(self.r.smart_plan_ready)
        self.assertEqual(self.r.requested_power_w, 0)
        self.assertEqual(self.r.status, 'waiting_for_price_data')

    def test_soc_loss_and_target(self):
        for value, status in [('unavailable', 'vehicle_data_unavailable'), ('80','target_reached')]:
            self.state.state = value
            self.assertEqual(self.r.requested_power_w, 0)
            self.assertEqual(self.r.status, status)

    def test_soc_source_override_and_fallback(self):
        self.assertEqual(self.r.current_soc, 40.0)
        self.assertIn('sensor.soc', self.r.configured_external_entity_ids)
        self.r.entry.options['soc_entity'] = 'sensor.wicanpro_soc'
        new_soc = SimpleNamespace(state='99.5', attributes={})
        self.hass.states.get = lambda entity: (
            new_soc if entity == 'sensor.wicanpro_soc'
            else self.state if entity == 'sensor.soc' else self.price
        )
        self.assertEqual(self.r.current_soc, 99.5)
        self.assertIn('sensor.wicanpro_soc', self.r.configured_external_entity_ids)
        self.assertNotIn('sensor.soc', self.r.configured_external_entity_ids)
        new_soc.state = 'unavailable'
        self.assertIsNone(self.r.current_soc)
        self.assertEqual(self.r.status, 'vehicle_data_unavailable')

    def test_existing_smart_mode_still_needs_departure(self):
        self.r._settings['charging_mode'] = 'smart'
        self.assertFalse(self.r.preferred_charge_now)
        self.assertEqual(self.r.status, 'departure_not_set')

    def test_legacy_hours_setting_does_not_truncate_charge_duration(self):
        self.r._settings['cheap_hours'] = 0.25
        self.assertTrue(self.r.smart_plan_ready)
        self.assertAlmostEqual(self.r.planned_minutes, self.r.charging_estimate.duration_minutes)
        self.assertGreater(self.r.planned_minutes, 15)

if __name__ == '__main__':
    unittest.main()
