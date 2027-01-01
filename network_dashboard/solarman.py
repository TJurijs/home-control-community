"""Read-only SOLARMAN Smart plant monitoring."""
from datetime import datetime, time as wall_time, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import threading
import time
from unicodedata import normalize
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

from .cloud_transport import BoundedSession
from .operations import Operation
from .storage import atomic_write, protect, unprotect

ORIGIN = 'https://globalapi.solarmanpv.com'
import os
PLANT = os.getenv('SOLARMAN_PLANT','').strip()
ZONE = os.getenv('SOLARMAN_TIMEZONE','UTC')
DEVICE = 'solar-plant'
MIN_INTERVAL = 600


class SolarError(ValueError):
    pass


class SolarThrottle(SolarError):
    pass


class SolarBusy(SolarError):
    pass


def _number(value):
    if type(value) in (int, float) and 0 <= value <= 1e15:
        return value
    return None


def _timestamp(value, now):
    try:
        if isinstance(value, bool):
            return None
        stamp = datetime.fromtimestamp(float(value), timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None
    return stamp.isoformat() if datetime(2000, 1, 1, tzinfo=timezone.utc) <= stamp <= now + timedelta(minutes=5) else None


class SolarClient:
    """Fixed provider routes and bounded vendor responses."""
    def __init__(self, session):
        self.session = session

    def _read(self, path, values, token=None, app_id=None):
        params = {'language': 'en'}
        if app_id is not None:
            params['appId'] = app_id
        headers = {'Authorization': 'Bearer ' + token} if token else {}
        try:
            reply = self.session.post(ORIGIN + path, params=params, json=values, headers=headers)
            if reply.status_code == 429:
                raise SolarThrottle('SOLARMAN rate limit reached. Try again later.')
            if reply.status_code in (401, 403):
                raise SolarError('SOLARMAN refused access. Check the approved account and app credentials.')
            reply.raise_for_status()
            body = reply.json()
        except SolarError:
            raise
        except (requests.RequestException, ValueError, OSError):
            raise SolarError('Could not read the SOLARMAN service.') from None
        if not isinstance(body, dict) or body.get('success') is not True:
            message = 'SOLARMAN refused sign-in. Check the account and approved app credentials.' if app_id else 'SOLARMAN did not return the requested readings.'
            raise SolarError(message)
        return body

    def token(self, application, account):
        body = self._read('/account/v1.0/token', {
            'appSecret': application['app_secret'], 'email': account['email'],
            'password': account['password_hash'],
        }, app_id=application['app_id'])
        token = body.get('access_token')
        if not isinstance(token, str) or not 1 <= len(token) <= 8192 or not token.isascii() or not all(32 < ord(c) < 127 for c in token):
            raise SolarError('SOLARMAN did not return a usable access token.')
        try:
            lifetime = int(body.get('expires_in', 3600))
        except (TypeError, ValueError, OverflowError):
            lifetime = 3600
        return token, min(60 * 86400, max(0, lifetime - 60))

    def plant(self, token):
        body = self._read('/station/v1.0/list', {'page': 1, 'size': 50}, token)
        rows = body.get('stationList')
        if not isinstance(rows, list) or (type(body.get('total')) is int and body['total'] > len(rows)):
            raise SolarError('Could not verify a unique SOLARMAN plant on this account.')
        matches = [r for r in rows if isinstance(r, dict) and isinstance(r.get('name'), str)
                   and (not PLANT or normalize('NFC', r['name'].strip()).casefold() == normalize('NFC',PLANT).casefold())]
        if len(matches) != 1 or type(matches[0].get('id')) is not int or matches[0]['id'] <= 0:
            raise SolarError('Could not verify a unique SOLARMAN plant on this account.')
        return matches[0]

    def readings(self, token, plant, now):
        power = _number(plant.get('generationPower'))
        reported_at = _timestamp(plant.get('lastUpdateTime'), now)
        if power is None or reported_at is None:
            raise SolarError('SOLARMAN did not provide a dated production reading.')
        try:
            local = ZoneInfo(ZONE)
            today = now.astimezone(local).date()
        except ZoneInfoNotFoundError:
            raise SolarError('The dashboard needs valid SOLARMAN_TIMEZONE data for daily solar totals.') from None
        yesterday = today - timedelta(days=1)
        history = self._read('/station/v1.0/history', {
            'stationId': plant['id'], 'timeType': 2, 'startTime': yesterday.isoformat(), 'endTime': today.isoformat(),
        }, token)
        rows = history.get('stationDataItems')
        if rows is None and 'stationDataItems' in history:
            rows = []
        if not isinstance(rows, list):
            raise SolarError('SOLARMAN did not return daily production data.')
        def energy(day):
            totals = [r for r in rows if isinstance(r, dict) and (r.get('year'), r.get('month'), r.get('day')) ==
                      (day.year, day.month, day.day)]
            return _number(totals[0].get('generationValue')) if len(totals) == 1 else None
        archive_at = datetime.combine(yesterday, wall_time(12), local).astimezone(timezone.utc).isoformat()
        return {'solar_power_kw': power / 1000,
                'solar_today_kwh': energy(today), 'solar_previous_kwh': energy(yesterday),
                'solar_previous_at': archive_at,
                'solar_day': today.isoformat(), 'reported_at': reported_at, 'checked_at': now.isoformat()}


class Solarman:
    def __init__(self, root, *, session_factory=BoundedSession, clock=time.monotonic, now=None):
        self.root = Path(root) / 'solarman'
        self.session_factory = session_factory
        self.clock = clock
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.lock = threading.Lock()
        self.cancelled = threading.Event()
        self.operation = None
        self.token = None
        self.token_until = 0
        self.next_read = 0
        self.next_setup = 0
        self.error = None
        try:
            readings = self._load('account').get('readings')
            self.latest = readings if isinstance(readings, dict) else None
        except SolarError:
            self.latest = None

    def _load(self, name):
        try:
            path = self.root / (name + '.dpapi')
            if path.stat().st_size > 32768:
                raise ValueError()
            value = json.loads(unprotect(path.read_bytes()))
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (OSError, ValueError):
            raise SolarError('SOLARMAN configuration or saved readings are unavailable.') from None

    def _save(self, name, value):
        try:
            atomic_write(self.root / (name + '.dpapi'), protect(json.dumps(value, allow_nan=False).encode()))
        except (OSError, ValueError):
            raise SolarError('Could not save protected SOLARMAN data.') from None

    @property
    def linked(self):
        return (self.root / 'account.dpapi').is_file()

    def state(self):
        return {'saved': self.linked, 'application_ready': (self.root / 'application.dpapi').is_file(),
                'checked_at': (self.latest or {}).get('checked_at'), 'error': self.error,
                'busy': self.lock.locked(),
                'status': 'error' if self.error else 'connected' if self.linked and self.latest else 'not_connected'}

    def node(self):
        latest = self.latest
        if not self.linked or not latest:
            return None
        fields = ('solar_power_kw', 'solar_today_kwh', 'solar_day', 'reported_at', 'checked_at')
        return {'id': DEVICE, 'name': (PLANT or 'Rooftop') + ' solar', 'kind': 'inverter', 'parent': 'internet',
                'solar': True, 'keep_visible': True, 'status': 'unknown',
                'online': None, **{key: latest.get(key) for key in fields}}

    def close(self):
        self.cancelled.set()
        if self.operation:
            self.operation.cancelled.set()

    def collect(self, credentials=None):
        if not self.lock.acquire(blocking=False):
            raise SolarBusy('A SOLARMAN check is already running.')
        setup = credentials is not None
        previous_token = self.token
        previous_expiry = self.token_until
        try:
            if self.cancelled.is_set():
                raise SolarError('SOLARMAN collection is stopping.')
            if not setup and self.clock() < self.next_read:
                return None
            if setup and self.clock() < self.next_setup:
                raise SolarError('Wait a minute before trying another SOLARMAN sign-in.')
            if setup:
                email, password = credentials.get('email'), credentials.get('password')
                if set(credentials) != {'email', 'password'} or not isinstance(email, str) or not isinstance(password, str) or not 1 <= len(password) <= 1024 or not 3 <= len(email.strip()) <= 254 or '@' not in email or any(ord(c)<32 for c in email):
                    raise SolarError('Enter the email and password for your SOLARMAN Smart account.')
                account = {'email': email.strip(), 'password_hash': sha256(password.encode()).hexdigest()}
                self.next_setup = self.clock() + 60
                self.token = None
            else:
                account = self._load('account')
            application = self._load('application')
            if not all(isinstance(application.get(key), str) and 1 <= len(application[key]) <= 512
                       for key in ('app_id', 'app_secret')):
                raise SolarError('The approved SOLARMAN app credentials need to be provisioned.')
            self.operation = Operation(seconds=30)
            with self.session_factory({ORIGIN}, operation=self.operation, maximum=500_000, max_requests=3) as session:
                client = SolarClient(session)
                if not self.token or self.clock() >= self.token_until:
                    self.token, lifetime = client.token(application, account)
                    self.token_until = self.clock() + lifetime
                plant = client.plant(self.token)
                if not setup and plant['id'] != account['station_id']:
                    raise SolarError('The SOLARMAN plant changed. Reconnect the account to verify it.')
                account['station_id'] = plant['id']
                data = client.readings(self.token, plant, self.now())
            if self.cancelled.is_set():
                raise SolarError('SOLARMAN collection is stopping.')
            self._save('account', {**account, 'readings': data})
            self.latest = data
            self.error = None
            self.next_read = self.clock() + MIN_INTERVAL
            return data
        except (SolarError, KeyError, TypeError, UnicodeError) as error:
            if setup:
                self.token, self.token_until = previous_token, previous_expiry
                if isinstance(error, SolarThrottle):
                    self.next_setup = self.clock() + 3600
            else:
                self.token = None
                self.next_read = self.clock() + (3600 if isinstance(error, SolarThrottle) else 1800)
            message = str(error) if isinstance(error, SolarError) else 'SOLARMAN configuration is unavailable.'
            if not setup or not self.linked:
                self.error = message
            raise SolarError(message) from None
        finally:
            self.operation = None
            self.lock.release()
