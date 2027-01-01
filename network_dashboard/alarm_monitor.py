"""Read-only alarm checks and local incident history."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
import sqlite3
import threading
import time

INTERVAL = 300
AVAILABILITY_GRACE = 20 * 60
REMINDER = 21600


def iso(now):
    return datetime.fromtimestamp(now, timezone.utc).isoformat()


class MonitorStore:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS monitor_state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS monitor_incidents(
              identity TEXT PRIMARY KEY, generation INTEGER NOT NULL, active INTEGER NOT NULL,
              severity TEXT, last_notice REAL NOT NULL, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS monitor_events(
              id TEXT PRIMARY KEY, created REAL NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL);
            ''')
        if os.name != 'nt':
            path.chmod(0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA busy_timeout=20000')
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def get(db, key, default=None):
        row = db.execute('SELECT value FROM monitor_state WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    @staticmethod
    def put(db, key, value):
        db.execute('INSERT OR REPLACE INTO monitor_state VALUES(?,?)', (key, json.dumps(value)))

    def enqueue(self, db, key, kind, body, now, investigate=False, channels=()):
        inserted = db.execute('INSERT OR IGNORE INTO monitor_events VALUES(?,?,?,?)',
                             (key, now, kind, json.dumps(body))).rowcount
        return bool(inserted)

    def observe(self, observation, now=None):
        now = time.time() if now is None else now
        new_alarm = False
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.put(db, 'last_attempt', now)
            self.put(db, 'observation', observation)
            ok = observation.get('status') == 'ok'
            connected = observation.get('connection_state') == 'Connected'
            if ok:
                self.put(db, 'last_cloud_success', now)
            self._availability(db, 'cloud', ok and connected, now,
                               'Pump cloud connection is unavailable or disconnected.')
            # A disconnected device cannot confirm that the physical pump is
            # alarm-free, even if the vendor returns an empty cached list.
            alarms_ok = ok and connected and observation.get('alarms_status') == 'ok'
            # One connectivity notice also covers unavailable alarm reads; avoid
            # two identical outage warnings in each delivery channel.
            if ok and connected:
                self._availability(db, 'alarm-check', alarms_ok, now,
                                   'Pump alarm monitoring is unavailable; alarm state is unknown.')
            if not alarms_ok and not (ok and connected and observation.get('items')):
                return
            if alarms_ok: self.put(db, 'last_alarm_success', now)
            current = set()
            for item in observation.get('items', []):
                identity = hashlib.sha256(json.dumps([item.get('id'), item.get('createdDatetime')],
                                                    sort_keys=True).encode()).hexdigest()
                current.add(identity)
                old = db.execute('SELECT * FROM monitor_incidents WHERE identity=?', (identity,)).fetchone()
                new = not old or not old['active']
                new_alarm = new_alarm or new
                generation = (old['generation'] + 1) if old and new else old['generation'] if old else 1
                severity = str(item.get('severity'))
                # Public API Alarm.severity is 1..100, with 1 MOST severe.
                try:
                    number = int(severity)
                    prior = int(old['severity']) if old else number
                    increased = bool(old and old['active'] and 1 <= number < prior <= 100)
                except (TypeError, ValueError):
                    increased = False
                due = new or increased or now - old['last_notice'] >= REMINDER
                kind = 'alarm-new' if new else 'alarm-escalated' if increased else 'alarm-reminder'
                last_notice = now if due else old['last_notice']
                db.execute('INSERT OR REPLACE INTO monitor_incidents VALUES(?,?,?,?,?,?)',
                           (identity, generation, 1, severity, last_notice, json.dumps(item)))
                if due:
                    key = f'{identity}:{generation}:{kind}:{int(now) if not new else 0}'
                    self.enqueue(db, key, kind, {'alarm': item, 'observed_at': iso(now)}, now, new)
            for old in db.execute('SELECT * FROM monitor_incidents WHERE active=1').fetchall():
                if not alarms_ok or old['identity'] in current:
                    continue
                db.execute('UPDATE monitor_incidents SET active=0 WHERE identity=?', (old['identity'],))
                self.enqueue(db, f"{old['identity']}:{old['generation']}:cleared", 'alarm-cleared',
                             {'alarm': json.loads(old['data']), 'observed_at': iso(now),
                              'note': 'Alarm no longer reported active. This does not confirm heating recovery.'}, now)
            if new_alarm: self.put(db, 'alarm_refresh', {'at': now, 'status': 'pending'})
        return new_alarm

    def _availability(self, db, key, healthy, now, message):
        previous = self.get(db, key, {})
        if healthy:
            if previous.get('notified'):
                self.enqueue(db, f"{key}:{previous['since']}:recovered", 'monitor-recovered',
                             {'message': key + ' is available again.', 'observed_at': iso(now)}, now)
            self.put(db, key, {})
            return
        since = previous.get('since', now)
        notified = previous.get('notified', False)
        if now - since >= AVAILABILITY_GRACE and now - previous.get('last_notice', 0) >= (REMINDER if notified else 0):
            self.enqueue(db, f'{key}:{since}:{int(now)}', 'monitor-unavailable',
                         {'message': message, 'unavailable_since': iso(since), 'observed_at': iso(now)}, now)
            previous.update(notified=True, last_notice=now)
        self.put(db, key, {**previous, 'since': since})

    def state(self):
        with self.db() as db:
            observation = self.get(db, 'observation', {})
            last = self.get(db, 'last_attempt')
            successful = self.get(db, 'last_alarm_success')
            fresh = last is not None and time.time() - last < INTERVAL * 2 + 60
            good = (fresh and observation.get('status') == 'ok' and
                    observation.get('connection_state') == 'Connected' and observation.get('alarms_status') == 'ok')
            items = [json.loads(r[0]) for r in db.execute('SELECT data FROM monitor_incidents WHERE active=1')]
            return {'interval_seconds': INTERVAL, 'status': 'ok' if good else 'unknown',
                    'checked_at': iso(last) if last is not None else None,
                    'last_success': iso(successful) if successful is not None else None,
                    'connection_state': observation.get('connection_state', 'Unknown') if fresh else 'Unknown',
                    'items': items, 'reset_available': False,
                    'external_notifications': 'Use an external monitor.'}


class AlarmMonitor:
    def __init__(self, runtime):
        self.runtime = runtime
        self.store = MonitorStore(runtime.root / 'alarm-monitor.sqlite3')
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True, name='pump-alarm-monitor')

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        operation = self.runtime.myuplink.alarm_operation
        if operation: operation.cancelled.set()
        self.thread.join(timeout=5)

    def _loop(self):
        delay = 0
        while not self.stop_event.wait(delay):
            started = time.monotonic()
            delay = INTERVAL
            if not self.runtime.myuplink.state().get('saved'):
                continue
            try:
                observation = self.runtime.myuplink.check_alarms()
                if observation is None:  # Owner/full collection currently owns the connector.
                    delay = 10
                    continue
                new_alarm = self.store.observe(observation)
                if new_alarm:
                    status = 'skipped-busy'
                    try:
                        if not self.runtime.action_lock.locked() and not self.stop_event.is_set():
                            result = self.runtime.execute_action('myuplink.refresh', 'heat-pump', {})
                            status = result.get('status', 'unknown')
                    except Exception:
                        status = 'unavailable'
                    with self.store.db() as db:
                        self.store.put(db, 'alarm_refresh', {'at': time.time(), 'status': status})
                delay = max(1, INTERVAL - (time.monotonic()-started), observation.get('retry_after', 0))
            except Exception:
                # Keep the worker alive; do not invent an empty alarm list.
                try:
                    self.store.observe({'status': 'unknown', 'alarms_status': 'unknown'})
                except Exception:
                    pass  # Watchdog notices an expired heartbeat, including storage failure.
