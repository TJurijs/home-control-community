"""Synthetic data for a disposable dashboard. No collectors or device writes."""
from datetime import datetime, timedelta, timezone
import json
from math import sin, pi

from .runtime import HomeRuntime, RuntimeActionError


class SampleHome(HomeRuntime):
    demo = True

    def __init__(self, root):
        super().__init__(root)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        stamp = now.isoformat()
        values = {43009: 35, 40071: 34.6, 40152: 29, 47007: 5, 47011: 2,
                  43008: 31, 40007: 30.5, 40129: 27, 47006: 4, 47010: 1,
                  40004: 4, 40067: 4, 32486: 1.76, 44701: 46, 40014: 44}
        points = [{'parameterId': str(key), 'value': value, 'timestamp': stamp}
                  for key, value in values.items()]
        points.append({'parameterId': '49994', 'strVal': 'Heating', 'timestamp': stamp})
        self.myuplink.result = {'devices': [{'name': 'SHK200S', 'id': 'example',
                                  'connection_state': 'Connected', 'points': points}],
                                'status': 'ok', 'checked_at': stamp,
                                'pump_alarms': {'status': 'ok', 'items': [], 'checked_at': stamp}}
        rooms = [{'id': f'tuya-{idx:016x}', 'smartlife': True, 'parent': 'smartlife',
                  'online': True, 'name': name, 'temperature': current, 'target': target,
                  'checked_at': stamp, 'reported_at': stamp, 'kind': 'thermostat', 'mode': 'manual'}
                 for idx, (name, current, target) in enumerate([
                     ('Living room', 22.5, 23), ('Bedroom', 20.2, 20), ('Studio', 21.7, 22)], 1)]
        self.smartlife.state = lambda: {'linked': True, 'devices': rooms, 'checked_at': stamp}
        self.solarman.state = lambda: {'saved': True, 'status': 'connected', 'checked_at': stamp}
        self.solarman.node = lambda: {'id': 'solar-plant', 'solar': True, 'kind': 'inverter',
                                    'parent': 'internet', 'name': 'Rooftop solar',
                                    'solar_power_kw': 3.2, 'solar_today_kwh': 12.8,
                                    'checked_at': stamp, 'reported_at': stamp}
        rows = []
        for step in range(7 * 96, -1, -1):
            at = (now - timedelta(minutes=step * 15)).isoformat()
            wave = sin(step * pi / 48)
            def record(device, metric, value, unit='°C'):
                rows.append((at, device, metric, json.dumps(round(value, 2)), unit, at, 'demo'))
            record('pump-outdoor', 'temperature', 4 + 3 * wave)
            record('solar-plant', 'solar_power_kw', max(0, 3.2 * sin(pi / 2 + step * pi / 48)), 'kW')
            record('pump-electrical', 'power_kw', 1.76 - 0.6 * wave, 'kW')
            for room in rooms:
                record(room['id'], 'temperature', room['temperature'] + 0.6 * wave + 0.16 * sin(step / 2))
                record(room['id'], 'target', room['target'])
            for card, target, supply, back in [(1, 35, 34.6, 29), (2, 31, 30.5, 27)]:
                for metric, value in [('supply', supply), ('return', back), ('target', target)]:
                    record(f'pump-circuit-{card}', metric, value - 1.5 * wave)
        with self.telemetry._db() as db:
            db.executemany('INSERT INTO measurements(collected_at,device,metric,value_json,unit,reported_at,source) VALUES(?,?,?,?,?,?,?)', rows)

    def start_collector(self, interval=1800):
        pass

    def execute_action(self, *args, **kwargs):
        raise RuntimeActionError("Demo mode has no device access.", 403)
