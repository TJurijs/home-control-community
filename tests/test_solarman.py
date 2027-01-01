from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from network_dashboard.solarman import DEVICE, MIN_INTERVAL, ORIGIN, SolarError, Solarman
from network_dashboard.telemetry import Telemetry


class Response:
    status_code = 200

    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return {'success': True, **self.data}


class SolarmanTests(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.root = folder
        from cryptography.fernet import Fernet
        import os
        key = Path(folder) / "test.key"
        key.write_bytes(Fernet.generate_key())
        key.chmod(0o600)
        self.enterContext(patch.dict(os.environ, HOME_MASTER_KEY_FILE=str(key)))
        self.enterContext(patch("network_dashboard.solarman.PLANT", ""))
        self.clock = 10
        self.now = datetime(2026, 11, 6, 22, 10, tzinfo=timezone.utc)
        self.report = self.now - timedelta(minutes=10)
        self.calls = []
        self.plants = [{'name': 'Cafe\u0301', 'id': 42}]
        self.energy = 1.788
        self.power = 0
        self.enterContext(patch('network_dashboard.solarman.ZoneInfo', return_value=timezone(timedelta(hours=2))))
        self.solar = Solarman(folder, session_factory=self.session, clock=lambda: self.clock, now=lambda: self.now)
        self.solar._save('application', {'app_id': 'test-app', 'app_secret': 'test-secret'})

    @contextmanager
    def session(self, origins, *, operation, maximum, max_requests):
        self.assertEqual(origins, {ORIGIN})
        self.assertEqual(max_requests, 3)
        yield self

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = {
            '/account/v1.0/token': {'access_token': 'test-token', 'expires_in': 86400},
            '/station/v1.0/list': {'total': len(self.plants), 'stationList': [
                {**plant, 'generationPower': self.power, 'lastUpdateTime': self.report.timestamp()}
                for plant in self.plants
            ]},
            '/station/v1.0/history': {'stationDataItems': [
                {'year': 2026, 'month': 11, 'day': 6, 'generationValue': 4.25},
                {'year': 2026, 'month': 11, 'day': 7, 'generationValue': self.energy},
            ]},
        }
        return Response(response[url.removeprefix(ORIGIN)])

    def connect(self):
        return self.solar.collect({'email': 'fixture@example.com', 'password': 'fake-password'})

    def test_connect_and_refresh_production(self):
        readings = self.connect()
        self.assertEqual(readings, {'solar_power_kw': 0, 'solar_today_kwh': 1.788, 'solar_day': '2026-11-07',
                                    'solar_previous_kwh': 4.25, 'solar_previous_at': '2026-11-06T10:00:00+00:00',
                                    'reported_at': self.report.isoformat(), 'checked_at': self.now.isoformat()})
        _, request = self.calls[0]
        self.assertEqual(request['params']['appId'], 'test-app')
        self.assertEqual(request['json']['password'], sha256(b'fake-password').hexdigest())
        self.assertEqual(request['json']['appSecret'], 'test-secret')
        self.assertEqual(self.calls[-1][1]['json'],
                         {'stationId': 42, 'timeType': 2, 'startTime': '2026-11-06', 'endTime': '2026-11-07'})
        self.assertNotIn('test-token', str(self.solar.state()))
        self.assertIsNone(self.solar.node()['online'])
        self.assertIsNone(self.solar.collect())
        self.clock += MIN_INTERVAL
        self.power = 650
        self.assertEqual(self.solar.collect()['solar_power_kw'], .65)
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(Solarman(self.root).node()['solar_power_kw'], .65)
        telemetry = Telemetry(Path(self.root) / 'measurements.sqlite')
        telemetry.capture({}, {}, solar=readings)
        history = telemetry.history(DEVICE, 'solar_today_kwh')
        self.assertEqual(history[0]['unit'], 'kWh')
        self.assertEqual(history[0]['value'], 1.788)
        self.assertEqual(telemetry.history(DEVICE, 'solar_daily_kwh')[0]['value'], 4.25)

    def test_all_history_preserves_old_samples_and_accepts_solar_corrections(self):
        telemetry = Telemetry(Path(self.root) / 'measurements.sqlite')
        at = (datetime.now(timezone.utc) - timedelta(days=500)).isoformat()
        with patch('network_dashboard.telemetry.stamp', return_value=at):
            telemetry.capture(
                {'devices': [{'id': 'fixture-pump', 'points': [{'parameterId': 1, 'value': 20, 'timestamp': at}]}]},
                {'devices': [{'id': 'fixture-tuya', 'temperature': 21, 'checked_at': at}]},
            )
        telemetry.import_solar_days({at: 2.3})
        telemetry.import_solar_days({at: 2.7})
        telemetry.capture({}, {})
        for device, metric, value in ((DEVICE, 'solar_daily_kwh', 2.7),
                                      ('fixture-pump', '1', 20), ('fixture-tuya', 'temperature', 21)):
            archive = telemetry.graph_history(device, [metric], 0)
            self.assertIsNone(archive['retention_days'])
            self.assertEqual([point['value'] for point in archive['series'][0]['points']], [value])

    def test_hourly_power_uses_sample_times(self):
        telemetry = Telemetry(Path(self.root) / 'measurements.sqlite')
        hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
        telemetry.import_solar_power({hour.isoformat(): 0.5, (hour + timedelta(minutes=10)).isoformat(): 1.5})
        points = telemetry.graph_history(DEVICE, ['solar_hourly_kw'], 24)['series'][0]['points']
        self.assertEqual(points, [{'at': hour.isoformat(), 'reported_at': hour.isoformat(),
                                  'value': 1.0, 'unit': 'kW', 'samples': 2}])

    def test_wrong_or_ambiguous_plant_does_not_replace_account(self):
        self.connect()
        before = (self.solar.root / 'account.dpapi').read_bytes()
        self.plants.append({'name': 'SOLARMAN', 'id': 43})
        self.clock += 61
        with self.assertRaisesRegex(SolarError, 'unique SOLARMAN'):
            self.connect()
        self.assertEqual((self.solar.root / 'account.dpapi').read_bytes(), before)
        self.assertEqual(self.solar.state()['status'], 'connected')
