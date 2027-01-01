"""Credential-free durable measurement history and source health alerts."""
from datetime import datetime, timezone, timedelta
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import threading

PUMP_METRICS = {
    'pump-circuit-1': {'target': '43009', 'supply': '40071', 'return': '40152', 'slope': '47007', 'offset': '47011'},
    'pump-circuit-2': {'target': '43008', 'supply': '40007', 'return': '40129', 'slope': '47006', 'offset': '47010'},
    'pump-outdoor': {'temperature': '40004', 'average_temperature': '40067'},
    'pump-electrical': {'power_kw': '32486', 'current_l1': '40083', 'current_l2': '40081', 'current_l3': '40079'},
}
SOLAR_DAILY_METRIC = 'solar_daily_kwh'


def stamp():
    return datetime.now(timezone.utc).isoformat()


class Telemetry:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != 'nt':
            self.path.parent.chmod(0o700)
        self.lock = threading.RLock()
        with self._db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS schema_version(version INTEGER NOT NULL);
            INSERT INTO schema_version SELECT 1 WHERE NOT EXISTS(SELECT 1 FROM schema_version);
            CREATE TABLE IF NOT EXISTS measurements(
              id INTEGER PRIMARY KEY, collected_at TEXT NOT NULL, device TEXT NOT NULL,
              metric TEXT NOT NULL, value_json TEXT NOT NULL, unit TEXT,
              reported_at TEXT NOT NULL, source TEXT NOT NULL,
              UNIQUE(device,metric,reported_at,value_json));
            CREATE INDEX IF NOT EXISTS measurement_lookup ON measurements(device,metric,collected_at);
            CREATE TABLE IF NOT EXISTS source_health(
              source TEXT PRIMARY KEY, last_success TEXT, last_attempt TEXT, error INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS alerts(
              id TEXT PRIMARY KEY, source TEXT NOT NULL, active INTEGER NOT NULL,
              opened_at TEXT, recovered_at TEXT, message TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS collection_log(id INTEGER PRIMARY KEY, source TEXT NOT NULL, checked_at TEXT NOT NULL, success INTEGER NOT NULL);
            ''')
            if db.execute('SELECT version FROM schema_version').fetchone()[0] != 1:
                raise ValueError('Unsupported telemetry database schema')
        if os.name != 'nt':
            self.path.chmod(0o600)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.execute('PRAGMA busy_timeout=10000')
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db
        finally:
            db.close()

    def capture(self, pump, smartlife, *, solar=None):
        now = stamp()
        rows = []
        for device in pump.get('devices', []):
            # Stable public name for one verified controller; API ID not needed by agents.
            identity = 'heat-pump' if device.get('name') == 'SHK200S' else device.get('id')
            for p in device.get('points', []):
                if p.get('parameterId') and p.get('timestamp') and p.get('value') is not None:
                    rows.append((now, identity, str(p['parameterId']), json.dumps(p['value']),
                                 p.get('parameterUnit'), p['timestamp'], 'myuplink'))
            if device.get('name') == 'SHK200S':
                points = {p.get('parameterId'): p for p in device.get('points', [])}
                for card, aliases in PUMP_METRICS.items():
                    for metric, key in aliases.items():
                        point = points.get(key, {})
                        if point.get('timestamp') and point.get('value') is not None:
                            rows.append((now, card, metric, json.dumps(point['value']), point.get('parameterUnit'), point['timestamp'], 'myuplink'))
        for device in smartlife.get('devices', []):
            for metric in ('temperature', 'target', 'battery', 'online', 'mode', 'power'):
                if device.get(metric) is not None and device.get('checked_at'):
                    rows.append((now, device['id'], metric, json.dumps(device[metric]),
                                 '°C' if metric in {'temperature', 'target'} else '%' if metric == 'battery' else None,
                                 device['checked_at'], 'smartlife'))
        if solar:
            from .solarman import DEVICE
            for metric, unit, timestamp in (
                ('solar_power_kw', 'kW', 'reported_at'), ('solar_today_kwh', 'kWh', 'checked_at')
            ):
                if solar.get(metric) is not None and solar.get(timestamp):
                    rows.append((now, DEVICE, metric, json.dumps(solar[metric]), unit,
                                 solar[timestamp], 'solarman'))
        with self.lock, self._db() as db:
            db.executemany('''INSERT OR IGNORE INTO measurements
              (collected_at,device,metric,value_json,unit,reported_at,source) VALUES(?,?,?,?,?,?,?)''', rows)
            if solar and solar.get('solar_previous_kwh') is not None:
                self._save_solar_days(db, {solar['solar_previous_at']: solar['solar_previous_kwh']})

    def import_solar_days(self, days):
        with self.lock, self._db() as db:
            self._save_solar_days(db, days)

    @staticmethod
    def _save_solar_days(db, days):
        from .solarman import DEVICE
        rows = [(at, DEVICE, SOLAR_DAILY_METRIC, json.dumps(value, allow_nan=False), 'kWh', at, 'solarman')
                for at, value in days.items()]
        db.executemany('''DELETE FROM measurements WHERE collected_at=? AND device=? AND metric=?
                          AND value_json!=?''', (row[:4] for row in rows))
        db.executemany('''INSERT OR IGNORE INTO measurements
          (collected_at,device,metric,value_json,unit,reported_at,source) VALUES(?,?,?,?,?,?,?)''', rows)

    def import_solar_power(self, readings):
        from .solarman import DEVICE
        with self.lock, self._db() as db:
            db.executemany('''INSERT OR IGNORE INTO measurements
              (collected_at,device,metric,value_json,unit,reported_at,source) VALUES(?,?,?,?,?,?,?)''',
              ((at, DEVICE, 'solar_power_kw', json.dumps(value, allow_nan=False), 'kW', at, 'solarman')
               for at, value in readings.items()))

    def source_result(self, source, success, stale_seconds=900):
        now = stamp()
        with self.lock, self._db() as db:
            db.execute('INSERT INTO collection_log(source,checked_at,success) VALUES(?,?,?)',(source,now,int(bool(success))))
            db.execute('DELETE FROM collection_log WHERE id NOT IN (SELECT id FROM collection_log ORDER BY id DESC LIMIT 5000)')
            db.execute('''INSERT INTO source_health(source,last_success,last_attempt,error) VALUES(?,?,?,?)
              ON CONFLICT(source) DO UPDATE SET
              last_success=CASE WHEN excluded.error=0 THEN excluded.last_success ELSE source_health.last_success END,
              last_attempt=excluded.last_attempt,error=excluded.error''', (source, now if success else None, now, int(not success)))
            row = db.execute('SELECT last_success FROM source_health WHERE source=?', (source,)).fetchone()
            last = datetime.fromisoformat(row[0]) if row[0] else None
            active = not success and (last is None or (datetime.now(timezone.utc)-last).total_seconds() >= stale_seconds)
            identity = source + '-unavailable'
            old = db.execute('SELECT active FROM alerts WHERE id=?', (identity,)).fetchone()
            if active and (not old or not old[0]):
                db.execute('''INSERT INTO alerts(id,source,active,opened_at,message) VALUES(?,?,1,?,?)
                  ON CONFLICT(id) DO UPDATE SET active=1,opened_at=excluded.opened_at,recovered_at=NULL''',
                           (identity, source, now, 'Collection unavailable; check source authentication and connectivity.'))
            elif success and old and old[0]:
                db.execute('UPDATE alerts SET active=0,recovered_at=? WHERE id=?', (now, identity))

    def collection_logs(self):
        with self.lock,self._db() as db:
            rows=db.execute('SELECT source,checked_at,success FROM collection_log ORDER BY id DESC LIMIT 100').fetchall()
        return [{'source':r[0],'checked_at':r[1],'success':bool(r[2])} for r in rows]

    def history(self, device, metric=None, limit=100):
        if not isinstance(device, str) or not 1 <= len(device) <= 128 or type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError('Invalid history query')
        query = 'SELECT collected_at,device,metric,value_json,unit,reported_at,source FROM measurements WHERE device=?'
        params = [device]
        if metric is not None:
            if not isinstance(metric, str) or not 1 <= len(metric) <= 128:
                raise ValueError('Invalid metric')
            query += ' AND metric=?'
            params.append(metric)
        params.append(limit)
        with self.lock, self._db() as db:
            rows = db.execute(query+' ORDER BY id DESC LIMIT ?', params).fetchall()
        return [{'collected_at': r[0], 'device': r[1], 'metric': r[2], 'value': json.loads(r[3]),
                 'unit': r[4], 'reported_at': r[5], 'source': r[6]} for r in rows]

    def graph_history(self, device, metrics, hours):
        from .solarman import DEVICE
        daily_archive = device == DEVICE and metrics == [SOLAR_DAILY_METRIC]
        hourly = device == DEVICE and 'solar_hourly_kw' in metrics
        allowed_hours = (24, 168, 2160) if hourly else (0, 24, 168, 2160, 8784) if daily_archive else (0, 24, 168, 2160)
        if not isinstance(device,str) or not 1<=len(device)<=128 or hours not in allowed_hours or len(metrics)>8 or any(not isinstance(m,str) or not 1<=len(m)<=64 for m in metrics):
            raise ValueError('Invalid history selection')
        now = datetime.now(timezone.utc)
        cutoff = (now-timedelta(hours=hours)).isoformat() if hours else ''
        with self.lock,self._db() as db:
            if not hours:
                cutoff = db.execute('SELECT MIN(collected_at) FROM measurements WHERE device=?',(device,)).fetchone()[0] or now.isoformat()
            available=[r[0] for r in db.execute('SELECT DISTINCT metric FROM measurements WHERE device=? ORDER BY metric',(device,))]
            variable=[r[0] for r in db.execute('SELECT metric FROM measurements WHERE device=? GROUP BY metric HAVING COUNT(DISTINCT value_json)>1',(device,))]
            series=[]
            for metric in metrics:
                if device == DEVICE and metric == 'solar_hourly_kw':
                    rows = db.execute('''SELECT strftime('%Y-%m-%dT%H:00:00+00:00',reported_at) AS hour,
                      AVG(CAST(value_json AS REAL)), COUNT(*) FROM measurements
                      WHERE device=? AND metric='solar_power_kw' AND reported_at>=?
                      GROUP BY hour ORDER BY hour''', (device, cutoff)).fetchall()
                    series.append({'metric': metric, 'baseline': None, 'points': [
                        {'at': hour, 'reported_at': hour, 'value': round(value, 3), 'unit': 'kW', 'samples': count}
                        for hour, value, count in rows]})
                    continue
                rows=db.execute('''WITH samples AS (
                  SELECT collected_at,value_json,unit,reported_at,
                    ROW_NUMBER() OVER(ORDER BY collected_at,id) rn,COUNT(*) OVER() total
                  FROM measurements WHERE device=? AND metric=? AND collected_at>=?)
                  SELECT collected_at,value_json,unit,reported_at FROM samples
                  WHERE rn=1 OR rn=total OR (rn-1)%MAX(1,CAST((total+998)/999 AS INTEGER))=0 ORDER BY rn''',(device,metric,cutoff)).fetchall()
                before=db.execute('SELECT collected_at,value_json,unit,reported_at FROM measurements WHERE device=? AND metric=? AND collected_at<? ORDER BY collected_at DESC,id DESC LIMIT 1',(device,metric,cutoff)).fetchone()
                baseline={'at':before[0],'value':json.loads(before[1]),'unit':before[2],'reported_at':before[3]} if before else None
                series.append({'metric':metric,'points':[{'at':r[0],'value':json.loads(r[1]),'unit':r[2],'reported_at':r[3]} for r in rows],'baseline':baseline})
        return {'metrics':available,'variable_metrics':variable,'series':series,'window_start':cutoff,'hours':hours,
                'retention_days':None}

    def alerts(self, expected_sources=(), stale_seconds=900):
        with self.lock, self._db() as db:
            rows = db.execute('SELECT id,source,active,opened_at,recovered_at,message FROM alerts ORDER BY active DESC,opened_at DESC').fetchall()
            health = dict(db.execute('SELECT source,last_success FROM source_health').fetchall())
        result = [{**dict(zip(('id','source','active','opened_at','recovered_at','message'), r)),
                 'device': {'myuplink': 'heat-pump', 'smartlife': 'smartlife', 'network': 'network'}.get(r[1], r[1])}
                for r in rows]
        now = datetime.now(timezone.utc)
        for source in expected_sources:
            last = health.get(source)
            try:
                stale = last is None or (now - datetime.fromisoformat(last)).total_seconds() > stale_seconds
            except (ValueError, TypeError):
                stale = True
            if stale:
                result.append({'id': source + '-stale', 'source': source, 'active': True,
                               'device': {'myuplink': 'heat-pump'}.get(source, source),
                               'opened_at': last, 'recovered_at': None,
                               'message': 'No recent successful collection; readings may be stale.'})
        return result
