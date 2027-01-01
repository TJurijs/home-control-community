"""Durable telemetry and alert transitions; disposable databases only."""
import gc
from pathlib import Path
import sqlite3
import tempfile
import unittest

from network_dashboard.telemetry import Telemetry


class TelemetryTests(unittest.TestCase):
    def test_collection_logs_report_source_outcomes_without_measurements_or_secrets(self):
        self.telemetry.source_result('network',True)
        self.telemetry.source_result('myuplink',False)
        rows=self.telemetry.collection_logs()
        self.assertEqual([r['source'] for r in rows],['myuplink','network'])
        self.assertEqual([r['success'] for r in rows],[False,True])
        self.assertEqual(set(rows[0]),{'source','checked_at','success'})

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'telemetry.sqlite3'
        self.telemetry = Telemetry(self.path)

    def tearDown(self):
        gc.collect()
        self.temp.cleanup()

    def sample(self):
        return {'devices': [{'name': 'SHK200S', 'id': 'private-vendor-id', 'points': [
            {'parameterId': '40004', 'value': 8.5, 'parameterUnit': '°C', 'timestamp': '2026-10-01T12:00:00+00:00',
             'password': 'DO-NOT-COPY'}]}]}, {'devices': [
            {'id': 'tuya-0123456789abcdef', 'temperature': 21.5, 'target': 22, 'battery': 85,
             'online': True, 'checked_at': '2026-10-01T11:00:00+00:00', 'local_key': 'DO-NOT-COPY'}]}

    def test_capture_separates_collection_from_sensor_time_and_deduplicates(self):
        pump, smartlife = self.sample()
        self.telemetry.capture(pump, smartlife)
        self.telemetry.capture(pump, smartlife)
        rows = self.telemetry.history('heat-pump', '40004')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['value'], 8.5)
        self.assertEqual(rows[0]['reported_at'], '2026-10-01T12:00:00+00:00')
        self.assertNotEqual(rows[0]['collected_at'], rows[0]['reported_at'])
        self.assertNotIn('DO-NOT-COPY', str(rows))
        self.assertNotIn('private-vendor-id', str(rows))
        thermostat = self.telemetry.history('tuya-0123456789abcdef', 'temperature')
        self.assertEqual(thermostat[0]['unit'], '°C')
        self.assertEqual(self.telemetry.history('pump-outdoor', 'temperature')[0]['value'], 8.5)

    def test_history_persists_across_repository_restart(self):
        self.telemetry.capture(*self.sample())
        reopened = Telemetry(self.path)
        self.assertEqual(reopened.history('heat-pump')[0]['value'], 8.5)
        for bad in (0, 1001, True, '1'):
            with self.subTest(limit=bad), self.assertRaises(ValueError):
                reopened.history('heat-pump', limit=bad)
        with self.assertRaises(ValueError):
            reopened.history('', limit=1)

    def test_recent_transient_failure_does_not_open_an_alert(self):
        self.telemetry.source_result('myuplink', True)
        self.telemetry.source_result('myuplink', False, stale_seconds=900)
        self.assertEqual(self.telemetry.alerts(), [])

    def test_persistent_failure_is_deduplicated_and_recovery_is_recorded(self):
        self.telemetry.source_result('myuplink', False, stale_seconds=0)
        self.telemetry.source_result('myuplink', False, stale_seconds=0)
        alerts = self.telemetry.alerts()
        self.assertEqual(len(alerts), 1)
        self.assertTrue(alerts[0]['active'])
        opened = alerts[0]['opened_at']
        self.telemetry.source_result('myuplink', True)
        recovered = self.telemetry.alerts()[0]
        self.assertFalse(recovered['active'])
        self.assertEqual(recovered['opened_at'], opened)
        self.assertIsNotNone(recovered['recovered_at'])
        self.assertEqual(Telemetry(self.path).alerts()[0], recovered)

    def test_future_schema_is_refused(self):
        db = sqlite3.connect(self.path)
        try:
            db.execute('UPDATE schema_version SET version=999'); db.commit()
        finally:
            db.close()
        with self.assertRaises(ValueError):
            Telemetry(self.path)


if __name__ == '__main__':
    unittest.main()
