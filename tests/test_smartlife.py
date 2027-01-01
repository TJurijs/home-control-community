import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

from network_dashboard.smartlife import SmartLife, SmartLifeError, controls, public_id, temperature, validate_command


def spec(kind='Integer', **values):
    return {'type': kind, 'values': json.dumps(values)}


def thermostat():
    return {'id': 'private-id', 'name': 'Room', 'category': 'wk', 'sub': True, 'online': True,
            'status': {'temp_current': 225, 'temp_set': 23, 'switch': True, 'child_lock': False},
            'status_range': {'temp_current': spec(scale=1), 'temp_set': spec(scale=0)},
            'functions': {'temp_set': spec(min=5, max=35, scale=0, step=1),
                          'switch': spec('Boolean'), 'mode': spec('Enum', range=['auto', 'manual'])}}


class SmartLifeTests(unittest.TestCase):
    def test_outdoor_sensor_uses_scaled_tuya_measurement_without_controls(self):
        with tempfile.TemporaryDirectory() as folder:
            service = SmartLife(Path(folder))
            service.rows = [
                {'id': 'gw', 'category': 'wg2', 'name': 'Gateway'},
                {'id': 'sensor', 'name': 'Outside Temperature', 'category': 'wsdcg',
                 'sub': True, 'online': True, 'status': {'va_temperature': -62},
                 'status_range': {'va_temperature': spec(scale=1)}},
            ]
            sensor, = service.state()['devices']
            self.assertEqual(sensor['kind'], 'temperature_sensor')
            self.assertEqual(sensor['temperature'], -6.2)
            self.assertIsNone(sensor['target'])
            self.assertEqual(sensor['controls'], {})

    def test_final_read_conflict_never_dispatches(self):
        with tempfile.TemporaryDirectory() as folder:
            row = thermostat()
            device = NS(**{k: v for k, v in row.items() if k not in {'functions', 'status_range'}})
            device.function = {k: NS(**v) for k, v in row['functions'].items()}
            device.status_range = {k: NS(**v) for k, v in row['status_range'].items()}
            manager = Mock(device_map={'private-id': device})
            manager.device_repository.query_devices_by_ids.return_value = [device]
            manager.customer_api.post.return_value = {'success': True}
            service = SmartLife(Path(folder), manager_factory=lambda: manager, pause=lambda _: None)
            service._save = Mock()
            service.rows = [row]
            for final in (25, None, float('nan')):
                device.status = {**row['status'], 'temp_set': final}
                service._work(public_id('private-id'), {'code': 'temp_set', 'value': 23, 'expected': 22})
                manager.customer_api.post.assert_not_called()
                self.assertIn('no command sent', service.error)
            device.status = {**row['status'], 'temp_set': 220}
            device.status_range['temp_set'] = NS(**spec(scale=1))
            service._work(public_id('private-id'), {'code': 'temp_set', 'value': 23, 'expected': 22})
            manager.customer_api.post.assert_called_once()

    def test_current_and_target_temperatures_use_independent_scales(self):
        row = thermostat()
        self.assertEqual(temperature(row, 'temp_current'), 22.5)
        self.assertEqual(temperature(row, 'temp_set'), 23)
        self.assertEqual(validate_command(row, {'code': 'temp_set', 'value': 24}), {'code': 'temp_set', 'value': 24})
        row['functions']['temp_set'] = spec(min=50, max=300, scale=1, step=5)
        self.assertEqual(validate_command(row, {'code': 'temp_set', 'value': 22.5})['value'], 225)

    def test_no_arbitrary_commands_or_out_of_range_or_fractional_steps(self):
        row = thermostat()
        for payload in ({'code': 'factory_reset', 'value': True}, {'code': 'temp_set', 'value': 50},
                        {'code': 'temp_set', 'value': 22.5}, {'code': 'temp_set', 'value': True},
                        {'code': 'temp_set', 'value': float('nan')}, {'code': 'switch', 'value': 1},
                        {'code': 'mode', 'value': 'holiday'}, {'code': 'switch', 'value': True, 'id': 'other'}):
            with self.subTest(payload=payload), self.assertRaises(SmartLifeError):
                validate_command(row, payload)
        row['category'] = 'cz'
        self.assertFalse(controls(row))

    def test_state_never_exposes_external_ids_keys_or_raw_account(self):
        with tempfile.TemporaryDirectory() as folder:
            service = SmartLife(Path(folder))
            row = thermostat()
            row.update(local_key='SECRET', checked_at='2026-10-29T12:00:00Z')
            service.rows = [row, {'id': 'gw', 'category': 'wg2', 'name': 'Gateway'},
                            {'id': 'pc', 'category': 'cz', 'name': 'PC', 'sub': False}]
            state = service.state()
            self.assertEqual(len(state['devices']), 1)
            self.assertEqual(state['devices'][0]['temperature'], 22.5)
            text = json.dumps(state)
            self.assertNotIn('SECRET', text)
            self.assertNotIn('private-id', text)
            self.assertEqual(state['devices'][0]['parent'], 'smartlife')

    def test_controls_refresh_capabilities_and_send_only_once(self):
        with tempfile.TemporaryDirectory() as folder:
            row = thermostat()
            device = NS(**{k: v for k, v in row.items() if k not in {'functions', 'status_range'}})
            device.function = {k: NS(**v) for k, v in row['functions'].items()}
            device.status_range = {k: NS(**v) for k, v in row['status_range'].items()}
            manager = Mock(device_map={'private-id': device})
            manager.device_repository.query_devices_by_ids.return_value = [device]
            manager.customer_api.post.return_value = {'success': True}
            service = SmartLife(Path(folder), manager_factory=lambda: manager, pause=lambda _: None)
            service.rows = [row]
            service._save = Mock()
            service._work(public_id('private-id'), {'code': 'temp_set', 'value': 24})
            manager.customer_api.post.assert_called_once_with('/v1.1/m/thing/private-id/commands', None, {'commands':[{'code':'temp_set','value':24}]})
            self.assertEqual(service.outcome['delivery'], 'accepted')
            self.assertEqual(service.outcome['confirmation'], 'pending')
            self.assertEqual(service.rows[0]['status']['temp_set'], 23)  # no optimistic success
            manager.customer_api.post.reset_mock(); device.online = False
            service._work(public_id('private-id'), {'code': 'temp_set', 'value': 24})
            manager.customer_api.post.assert_not_called()

    def test_offline_read_retries_are_bounded_and_preserve_last_online_time(self):
        with tempfile.TemporaryDirectory() as folder:
            row = thermostat();row['online'] = False;row['last_online_at'] = '2026-10-28T12:00:00Z'
            device = NS(**{k: v for k, v in row.items() if k not in {'functions', 'status_range'}})
            device.function = {};device.status_range = {}
            manager = Mock(device_map={'private-id': device})
            manager.device_repository.query_devices_by_ids.return_value = [device]
            manager.customer_api.post.return_value = {'success': True}
            manager.device_repository.query_devices_by_ids.return_value = [device]
            service = SmartLife(Path(folder), pause=lambda _: None)
            service.rows = [row];service._save = Mock()
            service._read(manager)
            self.assertEqual(manager.device_repository.query_devices_by_ids.call_count, 2)
            self.assertEqual(service.rows[0]['last_online_at'], '2026-10-28T12:00:00Z')


if __name__ == '__main__':
    unittest.main()
